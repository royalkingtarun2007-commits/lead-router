"""Remove personal data before any text is sent to an AI model."""
import re

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"\+?\d[\d\s().-]{6,}\d")
_URL_TOKEN = re.compile(r"(https?://[^\s?]+)\?[^\s]+")


def redact(text):
    text = _EMAIL.sub("[EMAIL]", text or "")
    text = _PHONE.sub("[PHONE]", text)
    return _URL_TOKEN.sub(r"\1?[REDACTED]", text)
