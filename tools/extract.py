"""HTML / 文本解析小工具（不引入 bs4/lxml，保持依赖最小）。"""

import json
import re
from html.parser import HTMLParser
from typing import Any, Optional

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.S | re.I)
_META_DESC_RE = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description|twitter:description)["\'][^>]*content=["\'](.*?)["\']',
    re.S | re.I,
)


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip = 0
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "svg"):
            self._skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style", "noscript", "svg") and self._skip > 0:
            self._skip -= 1

    def handle_data(self, data):
        if not self._skip and data.strip():
            self.parts.append(data.strip())


def strip_tags(text: str) -> str:
    return _WS_RE.sub(" ", _TAG_RE.sub(" ", text or "")).strip()


def page_meta(html: str) -> dict[str, str]:
    title = ""
    m = _TITLE_RE.search(html or "")
    if m:
        title = strip_tags(m.group(1))[:200]
    desc = ""
    m = _META_DESC_RE.search(html or "")
    if m:
        desc = strip_tags(m.group(1))[:300]
    return {"title": title, "description": desc}


def visible_text(html: str, limit: int = 1200) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        return strip_tags(html or "")[:limit]
    return _WS_RE.sub(" ", " ".join(parser.parts))[:limit].strip()


def try_json(text: str) -> Optional[Any]:
    s = (text or "").strip()
    if not s:
        return None
    try:
        return json.loads(s)
    except Exception:
        return None


def looks_like_llms_txt(text: str) -> bool:
    s = (text or "").strip()
    if len(s) < 40:
        return False
    head = s[:2000]
    return head.startswith("#") or ("## " in head and "http" in head)


def jsonld_count(html: str) -> int:
    return len(re.findall(r'application/ld\+json', html or "", re.I))
