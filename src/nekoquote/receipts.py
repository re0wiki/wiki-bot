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
    return _parse_months(json.loads(p.read_text(encoding="utf-8")), "月表确认回执")


def _parse_months(raw, label: str) -> dict[str, str]:
    if (
        not isinstance(raw, dict)
        or raw.get("version") != 1
        or not isinstance(raw.get("months"), dict)
    ):
        raise ValueError(f"{label}格式无效")
    months = raw["months"]
    for month, text in months.items():
        if (
            not isinstance(month, str)
            or not MONTH_RE.fullmatch(month)
            or not isinstance(text, str)
        ):
            raise ValueError(f"{label}月份或正文无效")
    return dict(months)


def intent_path(data: Path) -> Path:
    return Path(data) / "deploy_intents.json"


def load_intents(data: Path) -> dict[str, str]:
    """返回 ``{月份: 保存前持久化的目标稿}``；不是已读回回执。"""
    months, _ = _read_intents(data)
    return months


def _read_intents(data: Path) -> tuple[dict[str, str], dict[str, str | None]]:
    p = intent_path(data)
    if not p.exists():
        return {}, {}
    raw = json.loads(p.read_text(encoding="utf-8"))
    months = _parse_months(raw, "月表部署意图")
    raw_base = raw.get("baselines", {})
    if not isinstance(raw_base, dict):
        raise TypeError("月表部署意图基线证据无效")
    baselines: dict[str, str | None] = {}
    for month, base_text in raw_base.items():
        if (
            not isinstance(month, str)
            or not MONTH_RE.fullmatch(month)
            or (base_text is not None and not isinstance(base_text, str))
        ):
            raise ValueError("月表部署意图基线证据无效")
        if month in months:
            baselines[month] = base_text
    return months, baselines


def load_intent_baselines(data: Path) -> dict[str, str | None]:
    """返回意图记录时该月事前已核基线（回执优先，否则 lua_live）；``None`` 表示原无此页。"""
    _, baselines = _read_intents(data)
    return baselines


def _write_intents(
    data: Path, months: dict[str, str], baselines: dict[str, str | None]
) -> None:
    payload: dict = {"version": 1, "months": months}
    kept_base = {m: b for m, b in baselines.items() if m in months}
    if kept_base:
        payload["baselines"] = kept_base
    write_json(intent_path(data), payload)


def _confirmed_baseline(data: Path, month: str) -> str | None:
    receipt_text = load(data).get(month)
    if receipt_text is not None:
        return receipt_text
    live = Path(data) / "lua_live" / f"{month}.lua"
    if live.is_file():
        return live.read_text(encoding="utf-8")
    return None


def record_intent(data: Path, month: str, text: str) -> None:
    if not isinstance(month, str) or not MONTH_RE.fullmatch(month):
        raise ValueError("月表部署意图月份无效")
    intents, baselines = _read_intents(data)
    intents[month] = text
    baselines[month] = _confirmed_baseline(data, month)
    _write_intents(data, intents, baselines)


def discard_intent(data: Path, month: str) -> None:
    p = intent_path(data)
    if not p.exists():
        return
    intents, baselines = _read_intents(data)
    if month not in intents and month not in baselines:
        return
    intents.pop(month, None)
    baselines.pop(month, None)
    if intents:
        _write_intents(data, intents, baselines)
    else:
        p.unlink()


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
    discard_intent(data, month)
