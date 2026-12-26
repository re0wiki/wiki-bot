"""检查实际替换后的残留，不额外扫站，不公开参数值。"""

import re

from pywikibot.fixes import CRAM_LANGS  # ty: ignore[unresolved-import]
from src.template_cleanup import _KEEP_RE, _is_target_param, _param_spans
from src.wiki_text import active_text

from . import add, link


def heading(title: str, text: str) -> None:
    if "注释" not in text or not re.search(r"(?im)^== *Notes? *==[ \t]*$", text):
        return
    visible = active_text(_KEEP_RE.sub("", text))
    if re.search(r"(?im)^== *Notes? *==[ \t]*$", visible) and re.search(
        r"(?m)^== *注释 *==[ \t]*$", visible
    ):
        add(f"{link(title)}：Note(s) 与「注释」并存，请核对引用分组后合并")


def params(title: str, text: str) -> None:
    if not re.search(
        r"(?i)\|\s*(?:previous|next|name_ja_romaji|(?:date|pages|isbn)_ja)\s*=", text
    ):
        return
    kept = [m.span() for m in _KEEP_RE.finditer(text)]
    for key, owner, start, end in _param_spans(text):
        if any(a < end and start < b for a, b in kept):
            continue
        if _is_target_param(key, owner):
            add(f"{link(title)}：信息框仍含 {key}，请核对参数边界后清理")
        elif owner == "infobox book" and key in ("date_ja", "pages_ja", "isbn_ja"):
            # 分册、连载与单行排版也用 br；只列能确认有不同语种的字段。
            value = active_text(text[start:end])
            if not re.search(r"<br\s*/?>", value, re.IGNORECASE):
                continue
            languages = {
                CRAM_LANGS[m]
                for m in re.findall(r"\(([^()]*)\)", value)
                if m in CRAM_LANGS
            }
            if len(languages) > 1:
                add(f"{link(title)}：{key} 仍含多种语言，请核对版本后拆分")


REVIEWERS = {"fix:heading": heading, "fix:para": params}
