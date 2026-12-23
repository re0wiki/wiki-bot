"""运行 ``uv run python -m src.nekoquote.pull_wiki`` 将 wiki 月表改动回写本地。

既有基线按月刷新；raw 条目的 jt/jq 对应作者和提问原文，t/q 对应 zh/qzh。
删除译文保留删除标记，无法如实署名的正文改动拒绝自动回写。仅在暂存目录
完整重放并逐月核对后发布源数据、构建产物、部署快照和基线清单。
"""

import json
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pywikibot
from pywikibot import pagegenerators

from . import DATA, bootstrap, build
from .build import STATUS_RE, parse_table, strip_tco
from .lua_table import field_value
from .publication import publish
from .state import state_lock, write_json

MONTH_RE = re.compile(r"^NekoQuote/(\d{4}-\d{2})$")
MENTION_RE = re.compile(r"^(@\w+\s*)+")
BR_RE = re.compile(r"\s*\r?\n\s*")


def proc_jt(text: str) -> str:
    """build.raw_tweet_entry 的 jt 生成变换。"""
    return BR_RE.sub("<br/>", strip_tco(text.strip()))


def proc_jq(text: str) -> str:
    """build.merge_raw 的 jq 生成变换。"""
    return strip_tco(BR_RE.sub("<br/>", MENTION_RE.sub("", text).strip()))


def collect_pages(site) -> dict:
    """wiki 上全部 NekoQuote/YYYY-MM 月表页 {月份: Page}。"""
    pages = {}
    for p in site.allpages(prefix="NekoQuote/", namespace=828):
        m = MONTH_RE.match(p.title(with_ns=False))
        if m:
            pages[m.group(1)] = p
    return pages


def refresh_base(month: str, text: str, base) -> bool | None:
    """lua_base 月份整文件刷新（wiki 月表是唯一权威副本；对齐 emit 的尾换行约定）。

    其条目由 lua_base 零变换重放，不做逐字段回写（见模块 docstring）。
    返回 None=非 lua_base 月份，True=有刷新，False=无变化。
    """
    bf = base / f"{month}.lua"
    if not bf.exists():
        return None
    if not text.endswith("\n"):
        text += "\n"
    if bf.read_text(encoding="utf-8") == text:
        return False
    bf.write_text(text, encoding="utf-8")
    return True


def question_id(tid: str, tw: dict) -> str | None:
    """回答推对应的非长月提问推 id。"""
    qid = tw[tid].get("reply_to")
    return qid if qid in tw and tw[qid].get("author") != "nezumiironyanko" else None


def add_translation_target(targets, created, zh, tid, field, key, present):
    """登记一个 t/q 回写目标；wiki 有该字段时允许新建本地记录。"""
    if tid not in zh and field not in present:
        return
    if tid not in zh:
        zh[tid] = {}
        created.add(tid)
    targets[field] = (zh[tid], key, None)


def build_targets(tid, qid, present, zh, tw):
    """构造字段名 → (目标 dict, key, 由现 text 重建的期望值)。"""
    targets = {"jt": (tw[tid], "text", proc_jt(tw[tid].get("text", "")))}
    created = set()
    add_translation_target(targets, created, zh, tid, "t", "zh", present)
    if qid:
        add_translation_target(targets, created, zh, qid, "q", "qzh", present)
        targets["jq"] = (tw[qid], "text", proc_jq(tw[qid].get("text", "")))
    return targets, created


def absent_value_skipped(name, rec, key, deleted_key, present, value) -> bool:
    """字段缺失且本地无值时跳过；显式空值与已抑制记录另行处理。"""
    return (
        not value
        and key not in rec
        and (name not in present or (deleted_key and rec.get(deleted_key)))
    )


def unchanged_value(rec, expected, deleted_key, cur, value) -> bool:
    """值未变化且没有待解除的删除标记。"""
    return (
        value == cur
        and (value or expected is not None)
        and (deleted_key is None or not rec.get(deleted_key))
    )


def field_changed(month, tid, name, target, present) -> bool:
    """回写一个字段；返回值表示是否发生实质变化。"""
    rec, key, expected = target
    cur = rec.get(key) if expected is None else expected
    deleted_key = f"{key}_deleted" if expected is None else None
    if name in present:
        quote, raw = present[name]
        value = raw if quote.startswith("[") else build.unescape(raw)
    else:
        value = ""
    if absent_value_skipped(name, rec, key, deleted_key, present, value):
        return False
    if unchanged_value(rec, expected, deleted_key, cur, value):
        return False
    print(f"  {month} {tid} {name}: {str(cur)[:60]!r} -> {value[:60]!r}")
    if value:
        rec[key] = value
        if deleted_key:
            rec.pop(deleted_key, None)
    else:
        rec.pop(key, None)
        if key == "zh":
            rec.pop("provider", None)
            rec.pop("model", None)
        if deleted_key:
            # 与「从未翻译」区分：人工删除后不得由下一轮 translate 再生。
            rec[deleted_key] = True
    return True


def writeback_entry(month: str, fields: list, zh: dict, tw: dict) -> tuple[int, int]:
    """单条目字段回写（非 lua_base 月份）。返回 (zh.json 改动数, tweets.json 改动数)。"""
    m = STATUS_RE.search(field_value(fields, "src"))
    if not m or m.group(1) not in tw:
        return 0, 0
    tid = m.group(1)
    present = {name: (quote, raw) for name, quote, raw in fields}
    targets, created = build_targets(tid, question_id(tid, tw), present, zh, tw)
    n_zh = n_tw = 0
    for name, target in targets.items():
        if not field_changed(month, tid, name, target, present):
            continue
        if target[2] is None:
            n_zh += 1
        else:
            n_tw += 1
    for created_tid in created:
        if not zh[created_tid]:
            del zh[created_tid]
    return n_zh, n_tw


def _stage_pages(stage, pages, zh, tw):
    """只改临时基线及内存记录。不能把人工增改的正文记到旧模型名下。"""
    base = stage / "lua_base"
    original_ids = build.base_status_ids(stage)
    online_pages = {}
    n_zh = n_tw = n_base = 0
    preloaded = pagegenerators.PreloadingGenerator(pages.values())
    for month, page in zip(pages, preloaded, strict=True):
        online = page.text.rstrip("\n") + "\n"
        entries = parse_table(online)
        baseline = base / f"{month}.lua"
        if baseline.exists():
            old = parse_table(baseline.read_text(encoding="utf-8"))
            if len(entries) < len(old):
                raise ValueError(f"{month} 基线条目数减少，请核实完整性")
        online_pages[month] = online
        for fields, _ in entries:
            match = STATUS_RE.search(field_value(fields, "src"))
            if not match or match[1] in original_ids or match[1] not in tw:
                continue
            tid = match[1]
            translated = field_value(fields, "t")
            if translated and translated != zh.get(tid, {}).get("zh"):
                raise ValueError(
                    f"{month} {tid} 人工新增或改写译文无法沿用模型署名，请核实来源"
                )
            changed_zh, changed_tw = writeback_entry(month, fields, zh, tw)
            n_zh += changed_zh
            n_tw += changed_tw
        if refresh_base(month, online, base):
            n_base += 1
    if missing := original_ids - build.base_status_ids(stage):
        raise ValueError(f"基线缺少既有推文：{sorted(missing)[:10]}")
    return online_pages, n_zh, n_tw, n_base


def _replay(stage, pages):
    zh = json.loads((DATA / "zh.json").read_text(encoding="utf-8"))
    tw = json.loads((DATA / "tweets.json").read_text(encoding="utf-8"))
    shutil.copytree(DATA / "lua_base", stage / "lua_base")
    if (DATA / "ep_marks.json").exists():
        shutil.copyfile(DATA / "ep_marks.json", stage / "ep_marks.json")
    online, n_zh, n_tw, n_base = _stage_pages(stage, pages, zh, tw)
    if not online:
        raise ValueError("未取得月表")
    # 不能用本次刚吸收的 raw 项反证旧库完整；逐条以线上 src 为准。
    local = {tid for tid, rec in tw.items() if rec.get("author") == "nezumiironyanko"}
    ids = {
        tid
        for text in online.values()
        for fields, _ in parse_table(text)
        for tid in STATUS_RE.findall(field_value(fields, "src"))
    }
    if missing := local - ids:
        raise ValueError(f"wiki 月表缺少本地 raw 条目：{sorted(missing)[:10]}")
    write_json(stage / "zh.json", zh)
    write_json(stage / "tweets.json", tw)
    build.main(stage)
    generated = {
        p.stem: p.read_text(encoding="utf-8") for p in (stage / "lua").glob("*.lua")
    }
    different = {
        m for m in online.keys() | generated.keys() if online.get(m) != generated.get(m)
    }
    missing_live = {p.stem for p in (DATA / "lua_live").glob("*.lua")} - online.keys()
    if different or missing_live:
        raise ValueError(f"月份缺失或无法逐字重放：{sorted(different | missing_live)}")
    shutil.copytree(stage / "lua", stage / "lua_live")
    bootstrap.write_complete(stage / "lua_base", stage / "lua_base.complete")
    publish(
        DATA,
        stage,
        (
            "lua_base",
            "zh.json",
            "tweets.json",
            "lua",
            "main.lua",
            "lua_live",
            "lua_base.complete",
        ),
    )
    print(
        f"重放核对 {len(online)} 张，基线刷新 {n_base} 张，zh.json 回写 {n_zh} 处，tweets.json 回写 {n_tw} 处"
    )


def _main() -> int:
    site = pywikibot.Site("zh", "re0")
    try:
        pages = collect_pages(site)
        with TemporaryDirectory(prefix=".pull-", dir=DATA) as directory:
            _replay(Path(directory), pages)
    except (ValueError, KeyError, OSError) as exc:
        print(f"回写失败，请核对后再运行：{exc}", file=sys.stderr)
        return 1
    return 0


def main() -> int:
    with state_lock(DATA):
        return _main()


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
