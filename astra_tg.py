"""Layer 7a: minimal Telegram Bot API client (standard library only)."""
import json
import urllib.error
import urllib.request
import uuid

from astra_exchange import ExchangeError


class TelegramAPI:
    def __init__(self, token):
        self.token = token
        self.base = "https://api.telegram.org/bot%s/" % token

    def _open(self, req, timeout):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            raise ExchangeError("Telegram HTTP %s: %s" % (exc.code, exc.read().decode(errors="replace")[:150]))
        except Exception as exc:
            raise ExchangeError("Telegram connection problem: %s" % type(exc).__name__)

    def call(self, method, http_timeout=15, **params):
        req = urllib.request.Request(self.base + method, data=json.dumps(params).encode(),
                                     headers={"Content-Type": "application/json"})
        data = json.loads(self._open(req, http_timeout).decode())
        if not data.get("ok"):
            raise ExchangeError("Telegram error: %s" % data.get("description"))
        return data["result"]

    def _send_file(self, method, field, chat_id, filename, content, caption, mime):
        boundary = "----astra" + uuid.uuid4().hex
        parts = []
        for name, value in (("chat_id", str(chat_id)), ("caption", caption)):
            parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                          % (boundary, name, value)).encode())
        parts.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                      "Content-Type: %s\r\n\r\n" % (boundary, field, filename, mime)).encode())
        parts.append(content)
        parts.append(("\r\n--%s--\r\n" % boundary).encode())
        req = urllib.request.Request(self.base + method, data=b"".join(parts),
                                     headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary})
        data = json.loads(self._open(req, 60).decode())
        if not data.get("ok"):
            raise ExchangeError("Telegram error: %s" % data.get("description"))
        return data["result"]

    def send_document(self, chat_id, filename, content, caption=""):
        return self._send_file("sendDocument", "document", chat_id, filename, content, caption, "application/octet-stream")

    def send_photo(self, chat_id, filename, content, caption=""):
        return self._send_file("sendPhoto", "photo", chat_id, filename, content, caption, "image/png")

    def download_file(self, file_id):
        info = self.call("getFile", file_id=file_id)
        url = "https://api.telegram.org/file/bot%s/%s" % (self.token, info["file_path"])
        return self._open(urllib.request.Request(url), 60)
