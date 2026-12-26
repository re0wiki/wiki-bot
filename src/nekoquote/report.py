"""从已落账的语录状态重建待核清单，不调用翻译或发布接口。"""

import json
from pathlib import Path

from src import reports
from src.nekoquote import build
from src.nekoquote.fxtwitter import canonical_tweet_id, valid_tweet_id
from src.nekoquote.lua_table import parse_table
from src.nekoquote.translate import isolated_fields


def _months(directory: Path) -> None:
    files = sorted(directory.glob("*.lua"))
    if not files:
        raise ValueError("缺少已部署月表，不能重建语录报告")
    for file in files:
        entries = parse_table(file.read_text(encoding="utf-8"))
        for index, (fields, _) in enumerate(entries, 1):
            month, _, _ = build.derive_date(fields, file.stem)
            if month and not build.is_enumerable_month(month):
                page = reports.link("Module:NekoQuote/" + file.stem)
                reports.add(f"{page} 第 {index} 条：推算月份 {month} 越界，已保留原月")


def collect(data: Path, state: dict) -> None:
    """调用者持状态锁。只公开有效数字 ID、月表位置和处置类型。"""
    _months(data / "lua_live")
    existing = build.base_status_ids(data)
    tweets = json.loads((data / "tweets.json").read_text(encoding="utf-8"))
    skipped = {
        tid
        for tid, record in tweets.items()
        if record.get("author") == "nezumiironyanko"
        and tid not in existing
        and not valid_tweet_id(tid)
    }
    invalid = 0
    for item in skipped.union(state.get("unresolved_ids", [])):
        if tid := canonical_tweet_id(item):
            reports.add(
                f"[https://x.com/nezumiironyanko/status/{tid} {tid}]：原创 ID 或月份待核"
            )
        else:
            invalid += 1
    for item, field in isolated_fields(data, tweets, existing | skipped):
        if tid := canonical_tweet_id(item):
            reports.add(
                f"[https://x.com/i/status/{tid} {tid}]：{field}翻译已隔离，需人工复核"
            )
        else:
            invalid += 1
    if invalid:
        reports.add(f"另有 {invalid} 条无效 ID，请核查本地语录状态")
