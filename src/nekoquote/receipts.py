"""月表已独立回读确认、但 ``/doc`` 尚待确认的持久回执。

回执只证明某月某份确切文本曾在服务端读回；不替代 ``lua_live``（``lua_live``
仍在月表与 ``/doc`` 都确认后才推进）。文件每次现读，进程重启后直接沿用。
"""

import json
import re
from pathlib import Path

from src.atomic_json import write_json

MONTH_RE = re.compile(r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")


def path(data: Path) -> Path:
    return Path(data) / "deploy_receipts.json"


def pending_docs(data: Path) -> set[str]:
    """操作意图不是已读回的月表。pull 可以推进 live，但不能核销文档。"""
    pending = data / "pending_docs.json"
    if not pending.exists():
        return set()
    months = json.loads(pending.read_text(encoding="utf-8"))
    if not isinstance(months, list) or not all(
        isinstance(m, str) and MONTH_RE.fullmatch(m) for m in months
    ):
        raise ValueError("文档待确认月份无效")
    return set(months)


def require_doc(data: Path, month: str) -> None:
    pending = pending_docs(data)
    if month not in pending:
        write_json(data / "pending_docs.json", sorted(pending | {month}))


def load(data: Path) -> dict[str, str]:
    """返回 ``{月份: 已读回月表文本}``；缺失返回空表，损坏则抛 ValueError。"""
    p = path(data)
    if not p.exists():
        return {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    if (
        not isinstance(raw, dict)
        or raw.get("version") != 1
        or not isinstance(raw.get("months"), dict)
    ):
        raise ValueError("月表确认回执格式无效")
    months = raw["months"]
    for month, text in months.items():
        if (
            not isinstance(month, str)
            or not MONTH_RE.fullmatch(month)
            or not isinstance(text, str)
        ):
            raise ValueError("月表确认回执月份或正文无效")
    return dict(months)


def record(data: Path, month: str, text: str) -> None:
    update(data, {month: text})


def update(data: Path, entries: dict[str, str]) -> None:
    if not entries:
        return
    months = load(data)
    months.update(entries)
    write_json(path(data), {"version": 1, "months": months})


def discard(data: Path, month: str) -> None:
    months = load(data)
    if month in months:
        del months[month]
        write_json(path(data), {"version": 1, "months": months})
    pending = pending_docs(data)
    if month in pending:
        write_json(data / "pending_docs.json", sorted(pending - {month}))
