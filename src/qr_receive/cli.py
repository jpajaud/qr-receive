"""
qr-receive — show a QR code in your terminal that lets your phone send a
photo or file straight to this computer over the local network.

How it works:
  1. Starts a small local web server and prints a QR code (pointing at
     http://<your-lan-ip>:<port>/<random-token>) using the terminal's
     "alternate screen" mode — the same trick full-screen tools like
     vim/less/htop use. While it's up, this is the only thing on screen.
  2. Scan it with your phone. You'll see two buttons: "Take a photo" and
     "Upload file".
  3. As soon as a file arrives, the server shuts down, the alternate
     screen is torn down, and your normal terminal (with its normal
     scrollback) is restored — the QR code is gone for good, not just
     scrolled past.

Requires:
    pip install qrcode

Usage:
    python3 qr_receive.py                  # save into ./ (current dir)
    python3 qr_receive.py -o ~/Downloads    # save into a specific folder
    python3 qr_receive.py -p 8080           # use a fixed port
"""

import argparse
import http.server
import io
import os
import secrets
import socket
import socketserver
import sys
import threading
from pathlib import Path

try:
    import qrcode
except ImportError:
    sys.exit("Missing dependency. Install it with:\n    pip install qrcode")


# --- ANSI helpers for the "disappearing" terminal screen -------------------
ALT_SCREEN_ON = "\033[?1049h"   # switch to alternate screen buffer
ALT_SCREEN_OFF = "\033[?1049l"  # switch back; alt screen content is discarded
HIDE_CURSOR = "\033[?25l"
SHOW_CURSOR = "\033[?25h"
CLEAR = "\033[2J\033[H"


def get_local_ip() -> str:
    """Best-effort discovery of this machine's LAN IP (so a phone on the
    same Wi-Fi/network can actually reach the server)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def build_page(token: str) -> str:
    return f"""<!doctype html>
<html>
<head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Send to computer</title>
<style>
  body {{
    font-family: -apple-system, system-ui, sans-serif;
    background: #111; color: #eee;
    display: flex; flex-direction: column; align-items: center; justify-content: center;
    height: 100vh; margin: 0; text-align: center; padding: 20px; box-sizing: border-box;
  }}
  h1 {{ font-size: 1.3em; margin-bottom: 30px; }}
  label {{
    display: block; width: 100%; max-width: 320px; padding: 18px; margin: 10px 0;
    background: #2563eb; color: white; border-radius: 12px; font-size: 1.1em; cursor: pointer;
  }}
  label.secondary {{ background: #374151; }}
  input[type=file] {{ display: none; }}
  #status {{ margin-top: 24px; font-size: 0.95em; color: #9ca3af; }}
</style>
</head>
<body>
  <h1>Send a file to your computer</h1>

  <label for="photoInput">📷 Take a photo</label>
  <input id="photoInput" type="file" accept="image/*" capture="environment">

  <label class="secondary" for="fileInput">📁 Upload file</label>
  <input id="fileInput" type="file">

  <div id="status"></div>

<script>
function send(file) {{
  if (!file) return;
  const status = document.getElementById('status');
  status.textContent = 'Sending...';
  const data = new FormData();
  data.append('file', file, file.name || 'photo.jpg');
  fetch('/{token}/upload', {{ method: 'POST', body: data }})
    .then(r => r.text())
    .then(t => {{ status.textContent = t; }})
    .catch(e => {{ status.textContent = 'Error: ' + e; }});
}}
document.getElementById('photoInput').addEventListener('change', e => send(e.target.files[0]));
document.getElementById('fileInput').addEventListener('change', e => send(e.target.files[0]));
</script>
</body>
</html>"""


def extract_file_from_multipart(body: bytes, content_type: str):
    """Minimal multipart/form-data parser — good enough for a single
    file field, without depending on the deprecated `cgi` module."""
    boundary = None
    for piece in content_type.split(";"):
        piece = piece.strip()
        if piece.startswith("boundary="):
            boundary = piece[len("boundary="):].strip('"')
    if not boundary:
        return None, None

    boundary_bytes = ("--" + boundary).encode()
    for part in body.split(boundary_bytes):
        part = part.strip(b"\r\n")
        if not part or part == b"--":
            continue
        if b"\r\n\r\n" not in part:
            continue
        header_blob, content = part.split(b"\r\n\r\n", 1)
        headers = header_blob.decode(errors="replace")
        if 'name="file"' in headers:
            filename = None
            for line in headers.split("\r\n"):
                if line.lower().startswith("content-disposition"):
                    for seg in line.split(";"):
                        seg = seg.strip()
                        if seg.startswith("filename="):
                            filename = seg[len("filename="):].strip('"')
            content = content.rstrip(b"\r\n")
            return filename, content
    return None, None


class UploadHandler(http.server.BaseHTTPRequestHandler):
    token = ""
    output_dir = Path(".")
    result = {}
    received_event = threading.Event()

    def log_message(self, fmt, *args):
        pass  # stay quiet; the QR screen owns the terminal

    def _respond(self, code: int, text: str):
        body = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
        self.wfile.flush()

    def do_GET(self):
        if self.path.strip("/") == self.token.strip("/"):
            body = build_page(self.token).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        if self.path != f"/{self.token}/upload":
            self.send_response(404)
            self.end_headers()
            return

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._respond(400, "Bad request")
            return

        length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(length)

        filename, content = extract_file_from_multipart(body, content_type)
        if not filename or content is None:
            self._respond(400, "No file received")
            return

        self.output_dir.mkdir(parents=True, exist_ok=True)
        safe_name = os.path.basename(filename) or "upload"
        dest = self.output_dir / safe_name
        counter = 1
        while dest.exists():
            stem, suffix = os.path.splitext(safe_name)
            dest = self.output_dir / f"{stem}_{counter}{suffix}"
            counter += 1

        with open(dest, "wb") as f:
            f.write(content)

        UploadHandler.result["path"] = dest
        self._respond(200, "Received. You can close this page.")
        UploadHandler.received_event.set()


class ReusableTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def render_qr_ascii(data: str) -> str:
    qr = qrcode.QRCode(border=1)
    qr.add_data(data)
    qr.make(fit=True)
    buf = io.StringIO()
    qr.print_ascii(out=buf, invert=True)
    return buf.getvalue()


def main():
    parser = argparse.ArgumentParser(description="Receive a photo/file from your phone via QR code.")
    parser.add_argument("-o", "--output-dir", default=".",
                         help="Where to save the received file (default: current directory)")
    parser.add_argument("-p", "--port", type=int, default=0,
                         help="Port to listen on (default: random free port)")
    parser.add_argument("-t", "--timeout", type=int, default=600,
                         help="Give up after this many seconds if nothing is received (default: 600)")
    args = parser.parse_args()

    output_dir = Path(args.output_dir).expanduser().resolve()
    token = secrets.token_urlsafe(12)

    UploadHandler.token = token
    UploadHandler.output_dir = output_dir
    UploadHandler.result = {}
    UploadHandler.received_event.clear()

    server = ReusableTCPServer(("0.0.0.0", args.port), UploadHandler)
    actual_port = server.server_address[1]

    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()

    ip = get_local_ip()
    url = f"http://{ip}:{actual_port}/{token}"
    qr_text = render_qr_ascii(url)

    received = False
    try:
        sys.stdout.write(ALT_SCREEN_ON + HIDE_CURSOR + CLEAR)
        sys.stdout.write("\n  Scan this QR code with your phone:\n\n")
        sys.stdout.write(qr_text)
        sys.stdout.write(f"\n  Or open manually: {url}\n")
        sys.stdout.write("\n  Waiting for a photo or file...  (Ctrl+C to cancel)\n")
        sys.stdout.flush()

        received = UploadHandler.received_event.wait(timeout=args.timeout)
    except KeyboardInterrupt:
        received = False
    finally:
        server.shutdown()
        server.server_close()
        # Leaving the alternate screen discards everything that was drawn
        # on it — the QR code is not recoverable via scrollback.
        sys.stdout.write(SHOW_CURSOR + ALT_SCREEN_OFF)
        sys.stdout.flush()

    if received:
        path = UploadHandler.result.get("path")
        print(f"✅ File received and saved to: {path}")
    else:
        print("⚠️  No file received (timed out or cancelled). Nothing was saved.")


if __name__ == "__main__":
    main()
