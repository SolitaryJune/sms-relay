# SMS relay receiver — iPhone Shortcut forwards SMS verification codes here,
# other AIs read them back over HTTPS. Python stdlib only, no dependencies.
FROM python:3.12-slim

WORKDIR /app
COPY server.py .

# The receiver binds 0.0.0.0 inside the container; the token comes from the
# SMS_TOKEN env var (compose) or a mounted token file (SMS_TOKEN_FILE).
ENV SMS_HOST=0.0.0.0 \
    SMS_PORT=18765 \
    SMS_INBOX=/data/inbox.jsonl

EXPOSE 18765

HEALTHCHECK --interval=30s --timeout=3s --start-period=5s --retries=3 \
  CMD python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:18765/health', timeout=2)"

CMD ["python3", "server.py"]
