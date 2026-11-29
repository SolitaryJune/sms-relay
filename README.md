# sms-relay

Forward iPhone SMS verification codes to your own server, and let other AIs
(or scripts) read them back over HTTPS — so you stop pasting codes by hand.

It also serves TOTP (authenticator) codes from secrets you store on the
server, so AIs can fetch a current 2FA code without you retyping a
30-second code from your phone.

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

TOTP codes are computed on the fly (RFC 6238, stdlib `hmac`/`hashlib`)
from secrets in `totp.json` — the server never stores the codes, only the
secrets, and each code is valid for 30 seconds.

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
| `SMS_TOTP_FILE` | `./totp.json` | TOTP secrets file (see below) |
| `SMS_2FA_TOKEN` | — | Token for the `/2fa` endpoints; if unset, falls back to `SMS_TOKEN` |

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

### `GET /2fa/list?token=…` — list configured TOTP accounts

```bash
curl 'https://sms.example.com/sms/2fa/list?token=<TOKEN>'
```

Response:

```json
{"ok": true, "count": 2, "accounts": [
{"id": "google-example", "issuer": "Google", "name": "example@gmail.com"},
{"id": "github-example", "issuer": "GitHub", "name": "12345678"}
]}
```

Lists only the account labels — no secrets, no codes.

### `GET /2fa?token=…&account=<id>` — current TOTP code for one account

```bash
curl 'https://sms.example.com/sms/2fa?token=<TOKEN>&account=google-example'
```

Response:

```json
{"ok": true, "account": "google-example", "issuer": "Google",
"name": "example@gmail.com", "code": "123456", "valid_for": 18, "period": 30}
```

`code` is the current 6-digit TOTP code; `valid_for` is how many seconds
remain before it rolls over. Use the `id` from `/2fa/list` (the full account
name also works as a fallback). Unknown account → `404`; missing
`account` → `400`; wrong token → `403`.

## TOTP (2FA) setup

Create a `totp.json` next to `server.py` (chmod 600, **never commit it**):

```json
[
{"id": "google-example", "issuer": "Google", "name": "example@gmail.com",
"secret": "JBSWY3DPEHPK3PXP", "digits": 6, "period": 30, "algorithm": "SHA1"}
]
```

- `secret` is the base32 TOTP secret — the same value your authenticator
app holds. `digits` (6 or 8), `period` (usually 30) and `algorithm`
(`SHA1`/`SHA256`/`SHA512`) come from the account's TOTP setup.
- `id` is a short unique slug you choose; it is what `/2fa` takes.

How to get the secrets out of Google Authenticator: in the app, use the
export-accounts flow (it shows one QR code per batch). Each QR encodes an
`otpauth-migration://offline?data=…` URL whose `data` is a base64 protobuf
holding the secrets. Decode the QR, base64-decode `data`, and parse the
protobuf (`OtpParameters`: field 1 = secret bytes, field 2 = name,
field 3 = issuer). One account per entry; deduplicate by secret if the
same account was exported twice.

Because TOTP secrets are long-lived credentials (a leaked secret generates
valid codes indefinitely, until you rotate it at the provider), keep
`totp.json` at `600` and, if you share the service with other AIs, set a
separate `SMS_2FA_TOKEN` for the `/2fa` endpoints so the SMS token alone
cannot read 2FA codes.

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
- `totp.json` holds long-lived TOTP secrets: keep it `chmod 600`, never
commit it, and consider a separate `SMS_2FA_TOKEN` for the `/2fa`
endpoints (see TOTP setup above).

## License

MIT. See [LICENSE](LICENSE).
