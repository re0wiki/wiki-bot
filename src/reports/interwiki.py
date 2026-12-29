"""复核已判定保留中文站直链的冲突。只影响报告分组，不参与同步决策。"""

import tomllib
from pathlib import Path

from src.wiki_read import page_text, query_pages
from src.wiki_text import declarations

REVIEW_FILE = Path(__file__).resolve().parents[2] / "docs" / "interwiki-reviewed.toml"


def reviewed_conflicts(site, events: list[tuple[str, ...]]) -> set[tuple[str, ...]]:
    with REVIEW_FILE.open("rb") as file:
        records = tomllib.load(file)
    matches = set()
    for event in events:
        if event[0] != "interwiki":
            continue
        _, source, lang, *candidates = event
        if source not in records:
            continue
        expected = records[source]["conflicts"].get(lang)
        if expected and sorted(candidates) == sorted(expected):
            matches.add(event)
    if not matches:
        return set()

    # 只批量回读候选吻合的中文来源。其他语种的直链也可能是冲突路径的起点。
    pages = query_pages(
        site,
        sorted({event[1] for event in matches}),
        prop="revisions",
        rvprop="content",
        rvslots="main",
    )
    langs = set(site.family.langs) - {site.code}
    unchanged = set()
    for title, page in pages.items():
        if "missing" in page or page["title"] != title:
            continue
        direct = [
            f"{lang}:{name}" for lang, name in declarations(page_text(page), langs)
        ]
        if direct and sorted(direct) == sorted(records[title]["direct"]):
            unchanged.add(title)
    return {event for event in matches if event[1] in unchanged}
