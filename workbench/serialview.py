"""工作台的序列埠當機解碼：把一段文字交給 Hub 的 hub.serial.decode，結果回給頁面，「為什麼沒解」換成讀者的語言。工作台不找 ELF。"""
from hub import crashdecode
from hub.client import RpcError
from workbench.httpd import HttpError, json_response

MAX_TEXT = 1_000_000          # bytes: the text goes to the Hub in one message (link/session.py, 1 MiB with what is around it)
WORDS = {   # i18n 目錄不在這張單的範圍：白話直接寫在這裡（沒有目錄的鍵時 HttpError 的 message 也是照字顯示）
    "zh-TW": {"need": "請貼上一段當機文字。", "big": "文字太長了，請只貼當機那一段。", "failed": "這段文字現在解不出來（%s）。請稍後再試。"},
    "en": {"need": "Paste the crash text first.", "big": "That text is too long; paste only the crash block.", "failed": "The crash text could not be decoded right now (%s). Try again later."},
}


def _w(lang, key):
    return (WORDS.get(lang) or WORDS["en"])[key]


def mount(srv, decode):
    @srv.route("POST", "/api/serial/decode")
    async def serial_decode(req):
        text = req.json().get("text")
        if not isinstance(text, str) or not text.strip():
            raise HttpError(400, _w(req.lang, "need"))
        if len(text.encode("utf-8", "replace")) > MAX_TEXT:
            raise HttpError(400, _w(req.lang, "big"))
        try:
            r = await decode(text)
        except (RpcError, TimeoutError, ConnectionError) as e:      # the Hub refused or did not answer; anything else is an error of this program (workbench/httpd.py)
            return json_response({"ok": False, "error": _w(req.lang, "failed") % (str(e) or type(e).__name__)})
        return json_response({"ok": True, **r, "reason": crashdecode.reason_text(r, req.lang)})
