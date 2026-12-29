"""按源码提取有效的跨语言声明；遮罩不改变原文坐标。"""

import re
from collections.abc import Iterator

from pywikibot.tools import first_upper

_DISABLED = re.compile(
    r"<!--.*?(?:-->|\Z)|"
    r"<(?P<tag>nowiki|pre|source|syntaxhighlight|math|code)\b[^>]*?"
    r"(?:/\s*>|>.*?(?:</(?P=tag)\s*>|\Z))",
    re.IGNORECASE | re.DOTALL,
)
_EN = re.compile(r"\[\[en:([^\[\]|#\n]+)(?:[#|][^\[\]\n]*)?\]\]", re.IGNORECASE)


def active_text(text: str) -> str:
    """仅供识别：写回时在原始源码上按区间切片，勿写回遮罩。"""
    return _DISABLED.sub(lambda m: re.sub(r"[^\r\n]", " ", m[0]), text)


def normalize(title: str) -> str:
    return first_upper(" ".join(title.replace("_", " ").split()))


def declarations(text: str, langs: set[str]) -> list[tuple[str, str]]:
    """按源码顺序取语言直链，保留标题大小写、章节和重复声明。"""
    return [
        (lang.lower(), name.strip())
        for lang, name in re.findall(
            r"\[\[([a-zA-Z-]+):([^\[\]|\n]+)(?:\|[^\[\]\n]*)?\]\]", active_text(text)
        )
        if lang.lower() in langs and name.strip()
    ]


def en_titles(text: str) -> Iterator[str]:
    """按源码顺序，不包含 [[:en:…]]、空目标、章节与显示文字。"""
    for match in _EN.finditer(active_text(text)):
        title = match[1].strip()
        if title and title.strip("_") and match[1] == text[slice(*match.span(1))]:
            yield title


def en_title(text: str) -> str | None:
    return next(en_titles(text), None)
