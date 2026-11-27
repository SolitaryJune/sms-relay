# sms-relay

Forward iPhone SMS verification codes to your own server, and let other AIs
(or scripts) read them back over HTTPS — so you stop pasting codes by hand.

## How it works

```
iPhone (Shortcuts automation)
│ SMS arrives containing "验证码"
│ Shortcut: Get Text from Input → Get Contents of URL (POST, body = text)
▼
Your server — sms-relay (this repo, Python stdlib only)
│ POST /sms → stores the message, extracts the code
│ GET /sms/latest?token=…&n=5 → returns the newest codes as JSON
▼
Any AI / script with the token reads the latest code
```

The receiver is a single Python file with zero dependencies. It stores
messages in a local JSONL inbox (last 500 by default) and extracts the
verification code from the text (matches 验证码 / 校验码 / 动态码 / code
followed by 4–8 digits, otherwise the first 4–8 digit run).

## Quick start (Docker Compose)

```bash
cp.env.example.env
# Edit.env: set SMS_TOKEN to a long random token, e.g. openssl rand -hex 16
docker compose up -d --build
curl http://127.0.0.1:18765/health # {"ok": true}
```

Or plain Docker:

```bash
docker build -t sms-relay.
docker run -d --name sms-relay --restart unless-stopped \
-e SMS_TOKEN='your-long-random-token' \
-p 127.0.0.1:18765:18765 \
-v sms-data:/data \
sms-relay
```

The service binds to localhost only by default. Put nginx or Caddy in front
for HTTPS (see below).

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `SMS_HOST` | `127.0.0.1` | Bind address (`0.0.0.0` inside Docker) |
| `SMS_PORT` | `18765` | Bind port |
| `SMS_TOKEN` | — | Auth token. If unset, read from `SMS_TOKEN_FILE` |
| `SMS_TOKEN_FILE` | `./token` | Path to a file containing the token |
| `SMS_INBOX` | `./inbox.jsonl` | Path to the message store |
| `SMS_MAX_KEEP` | `500` | Max messages retained |

## API

All endpoints work with or without a `/sms` prefix (the prefix is for when
a reverse proxy mounts the service under `/sms`).

### `POST /sms` — receive a message

Accepts a JSON body or a raw-text body (what the iOS Shortcut sends).

```bash
# raw text, token in the query (how the Shortcut sends it)
curl -X POST 'https://sms.example.com/sms?token=<TOKEN>' \
-H 'Content-Type: text/plain; charset=utf-8' \
--data-raw '您的验证码是 123456，5分钟内有效。'

# JSON, token in the body
curl -X POST 'https://sms.example.com/sms' \
-H 'Content-Type: application/json' \
-d '{"token": "<TOKEN>", "text": "您的验证码是 123456", "sender": ""}'
```

Response: `{"ok": true, "code": "123456", "ts": "2026-11-27T03:50:08+00:00"}`.
Wrong token → `403`; empty text → `400`.

### `GET /sms/latest?token=…&n=5` — read the newest codes

```bash
curl 'https://sms.example.com/sms/latest?token=<TOKEN>&n=5'
```

Response:

```json
{"ok": true, "count": 1, "latest": [
{"ts": "2026-11-27T04:03:10+00:00", "sender": "",
"text": "您的验证码是 123456，5分钟内有效。",
"code": "123456"}
]}
```

`n` defaults to 5, max 50, newest first. Check `ts` to confirm the code is
fresh — verification codes usually expire in 5–15 minutes.

### `GET /sms/health` — health check (no token needed)

Returns `{"ok": true}`.

## iOS Shortcut setup

1. In the Shortcuts app, create a shortcut named e.g. "Forward SMS Code":
- **Get Text from Input**
- **Get Contents of URL**: method `POST`, URL
`https://sms.example.com/sms?token=<TOKEN>`, expand it, set the request
body to **File** (the input text becomes the raw body), and add a header
`Content-Type: text/plain; charset=utf-8`.
2. Create an automation: **When I receive a message** → sender "Anyone",
message contains `验证码` → **Run Immediately** → run the shortcut.
(One automation matches one keyword; add more automations for
动态码 / 校验码 if needed.)
3. Allow untrusted shortcuts if importing a `.shortcut` file
(Settings → Shortcuts → Allow Untrusted Shortcuts).

## Putting it behind HTTPS

The receiver itself speaks plain HTTP on localhost. Terminate TLS in a
reverse proxy, e.g. nginx:

```nginx
server {
listen 443 ssl http2;
server_name sms.example.com;
ssl_certificate /etc/letsencrypt/live/sms.example.com/fullchain.pem;
ssl_certificate_key /etc/letsencrypt/live/sms.example.com/privkey.pem;
location /sms {
proxy_pass http://127.0.0.1:18765;
proxy_http_version 1.1;
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
proxy_set_header X-Forwarded-Proto https;
client_max_body_size 1m;
}
location / { return 404;}
}
```

Use certbot with the DNS-01 challenge for the certificate if the host has no
public web server, or HTTP-01 if it does.

## Security notes

- The token is a bearer credential for both writing and reading codes.
Share it only with the AIs / people that need it, and rotate it if it leaks.
- Do not expose the receiver directly to the internet without TLS and the
token. Bind it to localhost and proxy through nginx/Caddy.
- The inbox keeps the last 500 messages on disk; codes are short-lived, but
treat the file as sensitive.

## License

MIT. See [LICENSE](LICENSE).
