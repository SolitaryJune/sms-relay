#!/usr/bin/env python3
"""SMS relay receiver + TOTP (2FA) code server.

iPhone Shortcut POSTs forwarded SMS text here; other AIs read the latest
codes via GET. The same service also serves TOTP (authenticator) codes
from secrets stored in totp.json, so AIs can fetch a current 2FA code
without the user retyping a 30-second code. Stdlib only.

Endpoints (all under the /sms prefix when proxied, or bare locally):
  POST /sms            {"token","text","sender"?} -> {"ok":true,"code","ts"}
  GET  /sms/latest?token=...&n=5  -> {"ok":true,"count","latest":[...]}
  GET  /sms/health    -> {"ok":true}
  GET  /2fa/list?token=...        -> {"ok":true,"accounts":[{"id","issuer","name"}]}
  GET  /2fa?token=...&account=<id> -> {"ok":true,"account","issuer","code","valid_for","period"}

Configuration (env vars; defaults suit a bare-metal install, Docker sets
SMS_HOST=0.0.0.0 and passes the token):
  SMS_HOST       bind address            (default 127.0.0.1)
  SMS_PORT       bind port               (default 18765)
  SMS_TOKEN      auth token              (if unset, read from SMS_TOKEN_FILE)
  SMS_TOKEN_FILE token file path         (default ./token)
  SMS_INBOX      inbox file path         (default ./inbox.jsonl)
  SMS_MAX_KEEP   max messages retained   (default 500)
  SMS_TOTP_FILE  TOTP secrets file       (default ./totp.json)
  SMS_2FA_TOKEN  token for /2fa endpoints (if unset, falls back to SMS_TOKEN)
Storage: inbox.jsonl (last SMS_MAX_KEEP messages kept).
Secrets: totp.json (chmod 600, never committed) holds
  [{"id","issuer","name","secret"(base32),"digits","period","algorithm"}].
"""
import base64
import hashlib
import hmac
import json
import os
import re
import struct
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

BASE = os.path.dirname(os.path.abspath(__file__))
INBOX = os.environ.get("SMS_INBOX") or os.path.join(BASE, "inbox.jsonl")
TOKEN_FILE = os.environ.get("SMS_TOKEN_FILE") or os.path.join(BASE, "token")
TOTP_FILE = os.environ.get("SMS_TOTP_FILE") or os.path.join(BASE, "totp.json")
HOST = os.environ.get("SMS_HOST") or "127.0.0.1"
PORT = int(os.environ.get("SMS_PORT") or 18765)
MAX_KEEP = int(os.environ.get("SMS_MAX_KEEP") or 500)
CODE_RE = re.compile(r"(?<!\d)(\d{4,8})(?!\d)")
KEYWORD_CODE_RE = re.compile(r"(验证码|校验码|动态码|验证代码|code)[^0-9]{0,12}(\d{4,8})")
ALGS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


def load_token():
    env_token = os.environ.get("SMS_TOKEN") or ""
    if env_token:
        return env_token.strip()
    with open(TOKEN_FILE, encoding="utf-8") as f:
        return f.read().strip()


def load_2fa_token():
    """Token accepted by the /2fa endpoints: a dedicated one if set,
    otherwise the same token as the SMS endpoints."""
    env_token = os.environ.get("SMS_2FA_TOKEN") or ""
    if env_token:
        return env_token.strip()
    return load_token()


def load_totp_accounts():
    if not os.path.exists(TOTP_FILE):
        return []
    with open(TOTP_FILE, encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def totp_code(secret_b32, digits=6, period=30, algorithm="SHA1"):
    """RFC 6238 TOTP. Returns (code, seconds_remaining)."""
    secret = base64.b32decode(secret_b32.upper() + "=" * (-len(secret_b32) % 8))
    now = int(time.time())
    counter = now // period
    msg = struct.pack(">Q", counter)
    digest = hmac.new(secret, msg, ALGS.get(algorithm.upper(), hashlib.sha1)).digest()
    off = digest[-1] & 0x0F
    num = struct.unpack(">I", digest[off:off + 4])[0] & 0x7FFFFFFF
    code = str(num % (10 ** digits)).zfill(digits)
    return code, period - (now % period)


def extract_code(text):
    m = KEYWORD_CODE_RE.search(text)
    if m:
        return m.group(2)
    m = CODE_RE.search(text)
    return m.group(1) if m else None


def read_inbox():
    if not os.path.exists(INBOX):
        return []
    with open(INBOX, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def append_msg(sender, text):
    msg = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "sender": sender or "",
        "text": text,
        "code": extract_code(text),
    }
    with open(INBOX, "a", encoding="utf-8") as f:
        f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    rows = read_inbox()
    if len(rows) > MAX_KEEP:
        with open(INBOX, "w", encoding="utf-8") as f:
            for r in rows[-MAX_KEEP:]:
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return msg


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self, token):
        if not token:
            return False
        try:
            return hmac.compare_digest(token, load_token())
        except FileNotFoundError:
            return False

    def _auth_2fa(self, token):
        if not token:
            return False
        try:
            return hmac.compare_digest(token, load_2fa_token())
        except FileNotFoundError:
            return False

    def _totp_list(self, q):
        token = (q.get("token") or [""])[0]
        if not self._auth_2fa(token):
            return self._send(403, {"ok": False, "error": "bad token"})
        accts = load_totp_accounts()
        return self._send(200, {"ok": True, "count": len(accts),
                                "accounts": [{"id": a.get("id"), "issuer": a.get("issuer", ""),
                                              "name": a.get("name", "")} for a in accts]})

    def _totp_code(self, q):
        token = (q.get("token") or [""])[0]
        if not self._auth_2fa(token):
            return self._send(403, {"ok": False, "error": "bad token"})
        want = (q.get("account") or [""])[0]
        if not want:
            return self._send(400, {"ok": False, "error": "missing account (use id from /2fa/list)"})
        accts = load_totp_accounts()
        hit = next((a for a in accts if a.get("id") == want), None)
        if hit is None:
            hit = next((a for a in accts if a.get("name") == want), None)
        if hit is None:
            return self._send(404, {"ok": False, "error": "unknown account"})
        try:
            code, valid_for = totp_code(hit["secret"], int(hit.get("digits") or 6),
                                        int(hit.get("period") or 30),
                                        str(hit.get("algorithm") or "SHA1"))
        except Exception as e:
            return self._send(500, {"ok": False, "error": f"bad secret: {e}"})
        return self._send(200, {"ok": True, "account": hit.get("id"),
                                "issuer": hit.get("issuer", ""), "name": hit.get("name", ""),
                                "code": code, "valid_for": valid_for,
                                "period": int(hit.get("period") or 30)})

    def do_GET(self):
        p = urlparse(self.path)
        path = p.path.rstrip("/") or "/"
        if path in ("/health", "/sms/health"):
            return self._send(200, {"ok": True})
        if path in ("/2fa/list", "/sms/2fa/list"):
            return self._totp_list(parse_qs(p.query))
        if path in ("/2fa", "/sms/2fa"):
            return self._totp_code(parse_qs(p.query))
        if path in ("/latest", "/sms/latest"):
            q = parse_qs(p.query)
            token = (q.get("token") or [""])[0]
            if not self._auth(token):
                return self._send(403, {"ok": False, "error": "bad token"})
            try:
                n = max(1, min(50, int((q.get("n") or ["5"])[0])))
            except ValueError:
                n = 5
            rows = read_inbox()
            return self._send(200, {"ok": True, "count": len(rows), "latest": rows[-n:][::-1]})
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        p = urlparse(self.path)
        path = p.path.rstrip("/") or "/"
        if path not in ("/sms", "/"):
            return self._send(404, {"ok": False, "error": "not found"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        raw = self.rfile.read(length) if length > 0 else b""
        q = parse_qs(p.query)
        # Token: JSON body > X-Sms-Token header > ?token= query.
        token = (q.get("token") or [""])[0] or (self.headers.get("X-Sms-Token") or "")
        text = ""
        sender = ""
        data = None
        try:
            data = json.loads(raw.decode("utf-8")) if raw else None
        except Exception:
            data = None
        if isinstance(data, dict):
            token = str(data.get("token") or "") or token
            text = str(data.get("text") or "")
            sender = str(data.get("sender") or "")
        if not text:
            # Raw-text body (iOS Shortcut posts the SMS text as-is).
            text = raw.decode("utf-8", "replace").strip()
        if not self._auth(token):
            return self._send(403, {"ok": False, "error": "bad token"})
        if not text:
            return self._send(400, {"ok": False, "error": "empty text"})
        msg = append_msg(sender, text)
        return self._send(200, {"ok": True, "code": msg["code"], "ts": msg["ts"]})


if __name__ == "__main__":
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
