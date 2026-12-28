"""运行 ``uv run python -m src.nekoquote.pull_wiki`` 将 wiki 月表改动回写本地。

既有基线按月刷新；非原基线的 raw 条目始终由 tweets.json 合流，不吞入 lua_base。
raw 条目的 jt/jq 对应作者和提问原文，t/q 对应 zh/qzh。
删除译文保留删除标记，无法如实署名的正文改动拒绝自动回写。仅在暂存目录
完整重放并逐月核对后发布源数据、构建产物、部署快照和基线清单。
"""

import copy
import json
import re
import shutil
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pywikibot
from pywikibot import pagegenerators

from . import DATA, bootstrap, build, receipts
from .build import STATUS_RE, parse_table, strip_tco
from .lua_table import field_value
from .publication import MOVE_JOURNAL, publish
from .state import PENDING, pending_ids, state_lock, write_json
from .verify_rt import live_losses, translation_rules

MONTH_RE = re.compile(r"^NekoQuote/(\d{4}-\d{2})$")
MENTION_RE = re.compile(r"^(@\w+\s*)+")
BR_RE = re.compile(r"\s*\r?\n\s*")


def _same_text(left: str, right: str) -> bool:
    return left.rstrip("\n") == right.rstrip("\n")


def rule_only_tq_replay(live_text: str, online_text: str) -> bool:
    """线上整表恰为已确认 live 的真实规则重放，且仅 t/q 字段值发生变化。"""
    try:
        live_entries = parse_table(live_text)
        online_entries = parse_table(online_text)
    except TypeError, ValueError:
        return False
    if _same_text(live_text, online_text) or len(live_entries) != len(online_entries):
        return False
    for (lf, _), (of, _) in zip(live_entries, online_entries, strict=True):
        if [n for n, _, _ in lf] != [n for n, _, _ in of]:
            return False
        for (ln, lq, lr), (on, oq, oraw) in zip(lf, of, strict=True):
            if ln != on or lq != oq:
                return False
            if ln not in ("t", "q") and lr != oraw:
                return False
    rules = translation_rules()
    try:
        replayed = rules(live_text)
        if not _same_text(online_text, replayed):
            return False
        # 幂等稳定：对齐后线上再次应用规则不再产生新差异。
        return _same_text(online_text, rules(online_text))
    except ValueError, TypeError, KeyError, RuntimeError:
        return False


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
    """lua_base 月份刷新为过滤后的原基线条目（对齐 emit 的尾换行约定）。

    原基线条目由 lua_base 零变换重放，不做逐字段回写；非原基线的本地 raw
    条目须排除在外，继续由 merge_raw 从 tweets.json 与 zh.json 生成。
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


def writeback_entry(
    month: str,
    fields: list,
    zh: dict,
    tw: dict,
    live_names: set[str] | None = None,
    local_only: set[tuple[str, str]] | None = None,
) -> tuple[int, int]:
    """单条目字段回写（非 lua_base 月份）。返回 (zh.json 改动数, tweets.json 改动数)。

    传入 ``live_names``（上次确认上线时非空的字段名集合）时按三方比较：线上缺行
    且上次上线也没有该字段，不视为人工删除，保留本地尚未部署的补译。
    """
    m = STATUS_RE.search(field_value(fields, "src"))
    if not m or m.group(1) not in tw:
        return 0, 0
    tid = m.group(1)
    qid = question_id(tid, tw)
    present = {name: (quote, raw) for name, quote, raw in fields}
    targets, created = build_targets(tid, qid, present, zh, tw)
    n_zh = n_tw = 0
    for name, target in targets.items():
        if live_names is not None and name not in present and name not in live_names:
            # 只有可构建（正文署名齐全）或提问的本地补译才作为待发补译保留；
            # 无署名的残缺 zh 记录仍走原清理逻辑，避免并入时因缺 provider/model 失败。
            rec = target[0]
            pending_backfill = (
                target[1] == "zh"
                and rec.get("zh")
                and rec.get("provider")
                and rec.get("model")
                and not rec.get("zh_deleted")
            ) or (target[1] == "qzh" and rec.get("qzh"))
            if target[2] is not None or pending_backfill:
                if local_only is not None and target[2] is None:
                    owner = tid if name == "t" else qid
                    if owner:
                        local_only.add((owner, target[1]))
                continue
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


def _live_field_names(text: str | None) -> dict[str, set[str]]:
    if not text:
        return {}
    try:
        entries = parse_table(text)
    except ValueError:
        return {}
    result: dict[str, set[str]] = {}
    for fields, _ in entries:
        match = STATUS_RE.search(field_value(fields, "src"))
        if match:
            result[match.group(1)] = {
                name for name, _, _ in fields if field_value(fields, name)
            }
    return result


def _is_raw_incremental(
    fields: list, original_ids: set[str], raw_ids: set[str]
) -> bool:
    match = STATUS_RE.search(field_value(fields, "src"))
    return bool(match and match[1] not in original_ids and match[1] in raw_ids)


def _stage_pages(stage, pages, zh, tw, confirmed=None, local_only=None):
    """只改临时基线及内存记录。不能把人工增改的正文记到旧模型名下。"""
    confirmed = confirmed or {}
    intents = receipts.load_intents(DATA)
    pending_docs = receipts.pending_docs(DATA)
    base = stage / "lua_base"
    original_ids = build.base_status_ids(stage)
    online_pages = {}
    n_zh = n_tw = n_base = 0
    raw_ids = {tid for tid, rec in tw.items() if rec.get("author") == "nezumiironyanko"}
    preloaded = pagegenerators.PreloadingGenerator(pages.values())
    for month, page in zip(pages, preloaded, strict=True):
        online = page.text.rstrip("\n") + "\n"
        entries = parse_table(online)
        live_text = confirmed.get(month)
        live_file = DATA / "lua_live" / f"{month}.lua"
        if live_text is None and live_file.is_file():
            live_text = live_file.read_text(encoding="utf-8")
        live_names = _live_field_names(live_text)
        rule_month = None
        online_pages[month] = online
        for fields, _ in entries:
            match = STATUS_RE.search(field_value(fields, "src"))
            if not match or match[1] in original_ids or match[1] not in tw:
                continue
            tid = match[1]
            translated = field_value(fields, "t")
            # 整表 == 已确认 live 的真实规则重放且仅 t/q 变化时，归一差异由下方
            # writeback 写回 zh.json（沿用 provider/model），稍后仍须逐字重放核对。
            if translated and translated != zh.get(tid, {}).get("zh"):
                if rule_month is None:
                    rule_month = live_text is not None and rule_only_tq_replay(
                        live_text, online
                    )
                    if (
                        not rule_month
                        and month not in confirmed
                        and month in pending_docs
                        and month in intents
                    ):
                        rule_month = rule_only_tq_replay(intents[month], online)
                if not rule_month:
                    raise ValueError(
                        f"{month} {tid} 人工新增或改写译文无法沿用模型署名，请核实来源"
                    )
            changed_zh, changed_tw = writeback_entry(
                month,
                fields,
                zh,
                tw,
                live_names=live_names.get(tid, set()),
                local_only=local_only,
            )
            n_zh += changed_zh
            n_tw += changed_tw
        base_entries = [
            {"fields": fields}
            for fields, _ in entries
            if not _is_raw_incremental(fields, original_ids, raw_ids)
        ]
        baseline = base / f"{month}.lua"
        if baseline.exists():
            old = parse_table(baseline.read_text(encoding="utf-8"))
            if len(base_entries) < len(old):
                raise ValueError(f"{month} 基线条目数减少，请核实完整性")
            if refresh_base(month, build.emit_table(base_entries), base):
                n_base += 1
    if missing := original_ids - build.base_status_ids(stage):
        raise ValueError(f"基线缺少既有推文：{sorted(missing)[:10]}")
    return online_pages, n_zh, n_tw, n_base


def _snapshot_rows(directory: Path):
    for path in directory.glob("*.lua"):
        for fields, _ in parse_table(path.read_text(encoding="utf-8")):
            yield fields


def _status_ids(rows) -> set[str]:
    return {
        tid for fields in rows for tid in STATUS_RE.findall(field_value(fields, "src"))
    }


def _matches_raw_month(month, online, generated, zh, tw, confirmed) -> bool:
    """只规范化已清空的译文字段和可从旧快照确认的原署名；其余字节必须相同。"""
    entries = parse_table(online)
    if online != build.emit_table([{"fields": fields} for fields, _ in entries]):
        return False
    live = DATA / "lua_live" / f"{month}.lua"
    if confirmed is None and live.is_file():
        confirmed = live.read_text(encoding="utf-8")
    sources = (
        {field_value(fields, "src") for fields, _ in parse_table(confirmed)}
        if confirmed is not None
        else set()
    )
    cleaned = []
    for fields, _ in entries:
        src = field_value(fields, "src")
        match = STATUS_RE.search(src)
        if not match or match[1] not in tw:
            cleaned.append({"fields": fields})
            continue
        tid = match[1]
        qid = question_id(tid, tw)
        t_deleted = zh.get(tid, {}).get("zh_deleted")
        q_deleted = qid and zh.get(qid, {}).get("qzh_deleted")
        kept = []
        for name, quote, raw in fields:
            if raw == "" and (
                (name == "t" and t_deleted) or (name == "q" and q_deleted)
            ):
                continue
            if name == "src" and t_deleted and src in sources:
                raw = raw.partition(" · 译：")[0]
            kept.append((name, quote, raw))
        cleaned.append({"fields": kept})
    return build.emit_table(cleaned) == generated


def _unpublished_ids(tw, online_rows, confirmed_receipts) -> set[str]:
    """线上缺失的本地 raw 必须有待发记录，且不能已在快照或回执中出现。"""
    # 不能用本次刚吸收的 raw 项反证旧库完整；逐条以线上 src 为准。
    local = {tid for tid, rec in tw.items() if rec.get("author") == "nezumiironyanko"}
    ids = _status_ids(online_rows)
    confirmed_pending = pending_ids(DATA / PENDING.name)
    candidates = confirmed_pending & local
    live_ids = _status_ids(_snapshot_rows(DATA / "lua_live")) if candidates else set()
    for text in confirmed_receipts.values():
        live_ids.update(_status_ids(fields for fields, _ in parse_table(text)))
    unpub_missing = (candidates - live_ids) - ids
    if missing := local - ids - unpub_missing:
        raise ValueError(f"wiki 月表缺少本地 raw 条目：{sorted(missing)[:10]}")
    return unpub_missing


def _replay_translations(zh, tw, online_rows, local_only):
    """验证线上稿时暂不带入待发补译；跨条目共享的提问译文须检查所有月份。"""
    published = set()
    for fields in online_rows:
        match = STATUS_RE.search(field_value(fields, "src"))
        if not match:
            continue
        tid = match[1]
        if field_value(fields, "t"):
            published.add((tid, "zh"))
        if field_value(fields, "q") and tid in tw and (qid := question_id(tid, tw)):
            published.add((qid, "qzh"))

    strip_fields = local_only - published
    zh_online = copy.deepcopy(zh)
    for owner, key in strip_fields:
        rec = zh_online.get(owner)
        if rec:
            rec.pop(key, None)
            if key == "zh":
                rec.pop("provider", None)
                rec.pop("model", None)
            if not rec:
                zh_online.pop(owner, None)
    return zh_online, strip_fields


def _verify_pending_backfills(
    merged_rows, pending_fields, zh, tw, base_ids: set[str] | None = None
) -> None:
    """逐项证明待发补译已合入最终月表，正文补译的署名也须与 zh.json 一致。"""
    base_ids = base_ids or set()
    by_tid: dict[str, list[list]] = {}
    by_qid: dict[str, list[list]] = {}
    for fields in merged_rows:
        match = STATUS_RE.search(field_value(fields, "src"))
        if not match:
            continue
        by_tid.setdefault(match[1], []).append(fields)
        if match[1] in base_ids:
            continue
        qid = question_id(match[1], tw)
        if qid:
            by_qid.setdefault(qid, []).append(fields)

    for owner, key in sorted(pending_fields):
        rec = zh.get(owner, {})
        if key == "zh":
            value = rec.get("zh") or ""
            provider, model = rec.get("provider"), rec.get("model")
            credit = (
                build.translation_credit(provider, model)
                if isinstance(provider, str)
                and isinstance(model, str)
                and provider.strip()
                and model.strip()
                else ""
            )
            rows = by_tid.get(owner, [])
            if (
                not value
                or not credit
                or not rows
                or any(
                    field_value(fields, "t") != value
                    or not field_value(fields, "src").endswith(f" · 译：{credit}")
                    for fields in rows
                )
            ):
                raise ValueError(f"待发补译或署名未完整进入月表：{owner} zh")
        else:
            value = rec.get("qzh") or ""
            rows = by_qid.get(owner, [])
            if (
                not value
                or not rows
                or any(field_value(fields, "q") != value for fields in rows)
            ):
                raise ValueError(f"待发提问补译未完整进入月表：{owner} qzh")


def _check_online_months(stage, online, zh_online, tw, confirmed_receipts) -> None:
    """核对已上线部分逐月可重放，且不丢失已确认的月份。"""
    generated = {
        p.stem: p.read_text(encoding="utf-8") for p in (stage / "lua").glob("*.lua")
    }
    different = set(online) ^ set(generated)
    for month in online.keys() & generated.keys():
        if online[month] == generated[month]:
            continue
        if not _matches_raw_month(
            month,
            online[month],
            generated[month],
            zh_online,
            tw,
            confirmed_receipts.get(month),
        ):
            different.add(month)
    missing_live = {p.stem for p in (DATA / "lua_live").glob("*.lua")} - online.keys()
    missing_live.update(confirmed_receipts.keys() - online.keys())
    if different or missing_live:
        raise ValueError(f"月份缺失或无法逐字重放：{sorted(different | missing_live)}")


def _replay(stage, pages):
    zh = json.loads((DATA / "zh.json").read_text(encoding="utf-8"))
    tw = json.loads((DATA / "tweets.json").read_text(encoding="utf-8"))
    shutil.copytree(DATA / "lua_base", stage / "lua_base")
    if (DATA / "ep_marks.json").exists():
        shutil.copyfile(DATA / "ep_marks.json", stage / "ep_marks.json")
    confirmed_receipts = receipts.load(DATA)
    local_only: set[tuple[str, str]] = set()
    online, n_zh, n_tw, n_base = _stage_pages(
        stage, pages, zh, tw, confirmed=confirmed_receipts, local_only=local_only
    )
    if not online:
        raise ValueError("未取得月表")
    online_rows = [
        fields for text in online.values() for fields, _ in parse_table(text)
    ]
    unpub_missing = _unpublished_ids(tw, online_rows, confirmed_receipts)
    zh_online, pending_fields = _replay_translations(zh, tw, online_rows, local_only)
    has_backfills = bool(pending_fields)

    # 先验证已上线部分。只在确有未发条目或待发补译时才需要第二次构建。
    published = {k: v for k, v in tw.items() if k not in unpub_missing}
    write_json(stage / "zh.json", zh_online)
    write_json(stage / "tweets.json", published)
    build.main(stage)
    _check_online_months(stage, online, zh_online, tw, confirmed_receipts)

    write_json(stage / "zh.json", zh)
    write_json(stage / "tweets.json", tw)
    if unpub_missing or has_backfills:
        build.main(stage)
        merged_rows = list(_snapshot_rows(stage / "lua"))
        if not unpub_missing <= _status_ids(merged_rows):
            raise ValueError("待部署条目未能完整合并到月表")
        if losses := live_losses(online_rows, merged_rows, zh, tw):
            raise ValueError(f"合并待发数据后线上内容未完整保留：{losses[:3]}")
        _verify_pending_backfills(
            merged_rows, pending_fields, zh, tw, build.base_status_ids(stage)
        )

    live_stage = stage / "lua_live"
    live_stage.mkdir()
    for month, text in online.items():
        (live_stage / f"{month}.lua").write_text(text, encoding="utf-8")
    bootstrap.write_complete(stage / "lua_base", stage / "lua_base.complete")
    targets = (
        "lua_base",
        "zh.json",
        "tweets.json",
        "lua",
        "main.lua",
        "lua_live",
        "lua_base.complete",
    )
    if confirmed_receipts:
        # 先验证并一起切换，避免中断留下与 lua_live 冲突的旧回执。
        receipts.update(stage, {m: online[m].rstrip("\n") for m in confirmed_receipts})
        targets += (receipts.path(stage).name,)
    publish(DATA, stage, targets)
    print(
        f"重放核对 {len(online)} 张，基线刷新 {n_base} 张，zh.json 回写 {n_zh} 处，tweets.json 回写 {n_tw} 处"
    )


def _main() -> int:
    if bootstrap.needed(DATA):
        print("本地基线、快照或清单不完整，先核对现场并另行恢复基线", file=sys.stderr)
        return 1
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
        if (DATA / MOVE_JOURNAL).exists():
            print("跨月迁移未完成，须先恢复原批次，不能回写中间稿", file=sys.stderr)
            return 1
        return _main()


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
