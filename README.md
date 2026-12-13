# qr-receive

Show a QR code in your terminal that lets your phone send a photo or file
straight to this computer over the local network — no cloud, no app, no
account.

## Install

```
pip install .
```

(or, for local development: `pip install -e .`)

This pulls in the one dependency (`qrcode`) automatically and installs a
`qr-receive` command on your PATH.

## Usage

```
qr-receive                    # save received file into the current directory
qr-receive -o ~/Downloads     # save into a specific folder
qr-receive -p 8080            # use a fixed port instead of a random one
qr-receive -t 120             # give up after 120 seconds instead of 600
```

Scan the QR code with your phone (must be on the same Wi-Fi/network). You'll
see "Take a photo" and "Upload file" buttons. As soon as a file arrives, the
server shuts down and the QR code disappears from your terminal for good —
it's drawn on the alternate screen buffer, so there's nothing left in your
scrollback to find later.
