"""Text helpers: HTML to plain text, normalizing names."""

import html
import re

_TAG = re.compile(r"<[^>]+>")
_BLOCK = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr|section)[^>]*>", re.I)
_WS = re.compile(r"[ \t\xa0]+")
_NL = re.compile(r"\n\s*\n+")


def strip_html(s, limit=8000):
    if not s:
        return ""
    s = html.unescape(s)
    if "<" in s:
        s = _BLOCK.sub("\n", s)
        s = _TAG.sub("", s)
        s = html.unescape(s)
    s = _WS.sub(" ", s)
    s = _NL.sub("\n\n", s).strip()
    return s[:limit]


def norm(s):
    """Lowercase alphanumerics only, for matching company/title names."""
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


_SUFFIX = re.compile(
    r"[,.]?\s+(?:inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|"
    r"technologies|technology|holdings|group|plc|gmbh|usa|us|international)\.?$",
    re.I,
)


def company_key(name):
    """Normalized company name that ignores suffixes like Inc / Corporation."""
    s = re.sub(r"\(.*?\)", "", name or "").strip()
    for _ in range(3):
        s2 = _SUFFIX.sub("", s).strip()
        if s2 == s:
            break
        s = s2
    return norm(s)
