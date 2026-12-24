"""部署：变更月表 + /doc 检查 + 主模块同步（对 lua_live 快照三方比对）。

月表独立回读确认后先写持久回执；该月 /doc 也确认后才推进 lua_live 并清回执。
因此 /doc 失败、进程重启、pull 推进快照或规则归一都不会漏补 /doc。直接调用
``main()`` 也执行基线与 verify_rt 前置校验，避免已上线增量在写入前丢失。
"""

import json
import os
import shutil
import sys
import tempfile
import time
from dataclasses import replace
from pathlib import Path

import wikitextparser as wtp

import pywikibot
from pywikibot.exceptions import EditConflictError
from src.wiki_text import active_text, normalize

from . import DATA, bootstrap, build, migrations, receipts, verify_rt
from .lua_table import field_value, parse_table
from .publication import publish
from .pull_wiki import question_id, rule_only_tq_replay
from .rule_recovery import apply_row_changes, only_tq_changes
from .state import stage_lock, write_json


def same_wiki_text(left: str, right: str) -> bool:
    """MediaWiki 会剥文件尾换行；内容比较忽略这一表示差异。"""
    return left.rstrip("\n") == right.rstrip("\n")


def save_guarded(page, *, summary: str, createonly: bool = False) -> None:
    """既有页绑定已读 revid；新页禁止覆盖检查后并发创建的内容。"""
    kwargs: dict = {"summary": summary, "bot": True}
    if createonly:
        kwargs["createonly"] = True
    else:
        kwargs["baserevid"] = page.latest_revision.revid
        kwargs["nocreate"] = True
    page.save(**kwargs)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _record_live(month: str) -> None:
    content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
    _atomic_write_text(DATA / "lua_live" / f"{month}.lua", content)


def _readback(site, title: str) -> tuple[bool, str]:
    """用新 Page 实例从服务端重读，不依赖先前对象或保存回执。"""
    fresh = pywikibot.Page(site, title)
    exists = fresh.exists()
    return exists, (fresh.text if exists else "")


def _sync_main_module(site) -> bool:
    # 主模块重生成（data_names 已程序化，直接推 emit 产物）
    main_src = (DATA / "main.lua").read_text(encoding="utf-8")
    p = pywikibot.Page(site, "Module:NekoQuote")
    if same_wiki_text(p.text, main_src):
        return True
    main_exists = p.exists()
    p.text = main_src
    try:
        save_guarded(p, summary="语录主模块同步", createonly=not main_exists)
    except EditConflictError:
        print("主模块保存冲突；线上已变化，未覆盖，中止", flush=True)
        return False
    ok, text = _readback(site, "Module:NekoQuote")
    if not ok or not same_wiki_text(text, main_src):
        print("主模块独立回读不一致；未确认部署，中止", flush=True)
        return False
    return True


def _changed_months() -> list[str]:
    # 变更月表 = emit 与上次部署快照（lua_live）不一致的
    changed = []
    for f in sorted((DATA / "lua").glob("*.lua")):
        live = DATA / "lua_live" / f.name
        if not live.exists() or not same_wiki_text(
            live.read_text(encoding="utf-8"), f.read_text(encoding="utf-8")
        ):
            changed.append(f.stem)
    return changed


def _align_raw_translations(changes, base_keys, tw, zh) -> bool:
    """只更新不在基线中的 raw 译文；不覆盖本地另改的值。"""
    for key, fields in changes.items():
        if key in base_keys or tuple(fields) in base_keys:
            continue
        match = build.STATUS_RE.search(field_value(fields, "src"))
        if not match or match[1] not in tw:
            return False
        tid = match[1]
        for name, owner, attr in (
            ("t", tid, "zh"),
            ("q", question_id(tid, tw), "qzh"),
        ):
            old, new = field_value(key, name), field_value(fields, name)
            if old == new:
                continue
            if not owner or not new or zh.get(owner, {}).get(attr) not in (old, new):
                return False
            zh[owner][attr] = new
    return True


def _align_rule_drift(data: Path, month: str, online: str, baseline: str) -> bool:
    """合并调用方已独立回读且确认可整表重放的译名差异，不推进 lua_live。"""
    changes = {
        tuple(old): new
        for (old, _), (new, _) in zip(
            parse_table(baseline), parse_table(online), strict=True
        )
        if old != new
    }
    if not changes:
        return False
    with tempfile.TemporaryDirectory(prefix=".align-", dir=data) as tmp:
        stage = Path(tmp)
        shutil.copytree(data / "lua_base", stage / "lua_base")
        for file in ("tweets.json", "ep_marks.json"):
            if (data / file).is_file():
                shutil.copyfile(data / file, stage / file)
        zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
        tw = json.loads((stage / "tweets.json").read_text(encoding="utf-8"))
        base = stage / "lua_base" / f"{month}.lua"
        base_entries = []
        if base.exists():
            base_entries = [
                fields for fields, _ in parse_table(base.read_text(encoding="utf-8"))
            ]
        # 同一条目可能重复；按原顺序保留多重集。上次提交本地后、月表确认前
        # 中断时，新值已经在基线中，仍可幂等重跑。
        base_keys = {tuple(fields) for fields in base_entries}
        if base_keys.intersection(changes):
            updated = [{"fields": changes.get(tuple(row), row)} for row in base_entries]
            base.write_text(build.emit_table(updated), encoding="utf-8")
        if not _align_raw_translations(changes, base_keys, tw, zh):
            return False
        write_json(stage / "zh.json", zh)
        build.main(stage)
        if verify_rt.main(stage):
            return False
        bootstrap.write_complete(stage / "lua_base", stage / "lua_base.complete")
        publish(
            data, stage, ("lua_base", "lua_base.complete", "zh.json", "lua", "main.lua")
        )
    return True


def _select_stage_content(
    online: str,
    local_content: str,
    *,
    p_exists: bool,
    confirmed: str | None,
    transfer: str | None,
    final_text: str | None,
) -> str:
    """选择本阶段目标稿，已完成的月份不回退到迁移中间稿。"""
    # 线上已是迁移终稿或其纯规则归一（含二次中断后的归一回执现场）时，不再因
    # 阶段循环把临时副本或未归一本地稿写回；直接走下方回读与回执确认。
    final_online = (
        final_text is not None
        and p_exists
        and (
            same_wiki_text(online, final_text)
            or rule_only_tq_replay(final_text, online)
        )
    )
    if final_online:
        return online
    # 迁移已进入撤旧阶段时，不因最后一次回执丢失而倒退到中间稿。
    if (
        transfer is not None
        and not same_wiki_text(online, local_content)
        and (confirmed is None or not same_wiki_text(confirmed, local_content))
    ):
        return transfer
    return local_content


def _merge_stage_drift(
    month: str,
    online: str,
    content: str,
    *,
    rule_base: str | None,
    unchanged_from_base: bool,
) -> str | None:
    """跨月阶段稿的三方核对；返回确认后的目标稿，无法确认或合并时返回 None。"""
    # 跨月阶段稿：线上已是本阶段目标稿的整表规则重放时，保留线上归一稿
    # 而不写回旧译名；成员完全相等的证据仅来自 rule_only_tq_replay。
    if rule_only_tq_replay(content, online):
        print(
            f"  {month} 线上为本阶段稿的 fix:translation 归一结果，保留并继续确认",
            flush=True,
        )
        return online
    if rule_base is not None and rule_only_tq_replay(rule_base, online):
        # 中间副本稿已被归一且线上含待撤出的副本外条目：撤旧稿仍须并入归一。
        changes = only_tq_changes(rule_base, online)
        merged = apply_row_changes(content, changes) if changes is not None else None
        if merged is None:
            print(f"  {month} 跨月迁移归一合并失败，中止", flush=True)
            return None
        return merged
    if unchanged_from_base:
        # 正常迁移推进：线上仍是已确认回执或原基线，写本阶段目标稿。
        return content
    print(f"  {month} 跨月迁移期间线上已变，请核对现场，中止", flush=True)
    return None


def _align_online_drift(
    site, title: str, month: str, online: str, refs: list[str | None]
) -> str | None:
    """普通月线上漂移：从候选来源找纯 t/q 规则归一并合入本地源数据，返回新本地稿。"""
    for cand in dict.fromkeys(refs):
        if cand is None or not rule_only_tq_replay(cand, online):
            continue
        # 在持久化对本地译文和基线的改动前，再独立核实线上整表。
        ok, back = _readback(site, title)
        if not ok or not same_wiki_text(back, online):
            print(f"  {month} 归一稿回读时已变化，保留现场，中止", flush=True)
            return None
        if _align_rule_drift(DATA, month, online, cand):
            content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
            print(f"  {month} 已合并 fix:translation 的 t/q 归一", flush=True)
            return content
    print(
        f"  {month} 线上内容与上次部署快照不一致；先运行 pull_wiki 合并，中止",
        flush=True,
    )
    return None


def _ordinary_refs(
    confirmed: str | None,
    intent: str | None,
    live: str | None,
    local: str,
    doc_pending: bool,
) -> list[str | None]:
    """确切回执优先；已有送存意图时，不能用后来改写的本地稿解释线上变化。"""
    if confirmed is not None:
        return [confirmed]
    if intent is None and doc_pending and live is not None:
        # 兼容仅登记文档待办、尚未保存精确送存稿的旧现场。
        return [live, local]
    return [intent, live]


def _save_month(page, month: str, content: str, *, createonly: bool) -> bool:
    """保存前登记送存意图；是否落账必须由调用方独立回读。"""
    receipts.require_doc(DATA, month)
    receipts.record_intent(DATA, month, content)
    page.text = content
    t0 = time.perf_counter()
    try:
        save_guarded(page, summary="语录月表增量更新", createonly=createonly)
    except EditConflictError:
        print(f"  {month} 保存冲突；线上已变化，未覆盖，中止", flush=True)
        return False
    print(f"  {month} ✓ ({time.perf_counter() - t0:.1f}s)", flush=True)
    return True


def _deploy_month(
    site,
    month: str,
    confirmed: str | None = None,
    *,
    transfer: str | None = None,
    rule_base: str | None = None,
    final_text: str | None = None,
) -> bool:
    live = DATA / "lua_live" / f"{month}.lua"
    title = f"Module:NekoQuote/{month}"
    p = pywikibot.Page(site, title)
    online = p.text
    p_exists = p.exists()
    intents = receipts.load_intents(DATA)
    pending_docs = receipts.pending_docs(DATA)
    authorized_intent = intents.get(month) if month in pending_docs else None
    if not p_exists and (live.exists() or confirmed is not None):
        print(
            f"  {month} 线上月表已不存在但有部署基线（疑似人工删页）；不自动重建，中止",
            flush=True,
        )
        return False
    local_content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
    content = _select_stage_content(
        online,
        local_content,
        p_exists=p_exists,
        confirmed=confirmed,
        transfer=transfer,
        final_text=final_text,
    )
    if (
        p_exists
        and not same_wiki_text(online, content)
        and (live.exists() or confirmed is not None or authorized_intent is not None)
    ):
        live_text = live.read_text(encoding="utf-8") if live.exists() else None
        base_ref = confirmed if confirmed is not None else live_text
        unchanged = base_ref is not None and same_wiki_text(online, base_ref)
        if transfer is not None:
            content = _merge_stage_drift(
                month,
                online,
                content,
                rule_base=rule_base,
                unchanged_from_base=unchanged,
            )
        elif not unchanged:
            refs = _ordinary_refs(
                confirmed,
                authorized_intent,
                live_text,
                local_content,
                month in pending_docs,
            )
            content = _align_online_drift(site, title, month, online, refs)
        if content is None:
            return False

    if same_wiki_text(online, content):
        # 月表已写而快照滞后时，仍要独立回读并补查 /doc。
        print(f"  {month} ≡（与线上一致，仅快照滞后或已写入）", flush=True)
    elif (
        p_exists
        and not live.exists()
        and confirmed is None
        and authorized_intent is None
    ):
        print(
            f"  {month} 线上页面已存在但无部署基线；人工核对后再部署，中止",
            flush=True,
        )
        return False
    elif not _save_month(p, month, content, createonly=not p_exists):
        return False
    ok, back = _readback(site, title)
    if not ok or not same_wiki_text(back, content):
        print(f"  {month} 独立回读与目标月表不一致；未确认部署，中止", flush=True)
        return False
    # 月表已读回：先记持久回执再补 /doc；/doc 失败也不丢这份线上证明。
    receipts.record(DATA, month, back)
    return True


def _has_doc(text: str) -> bool:
    """仅把活动源码中的独立模板调用视为骨架，形参与条件分支不作凭据。"""
    for template in wtp.parse(active_text(text)).templates:
        prefix, sep, name = template.name.partition(":")
        if sep and prefix.strip().casefold() not in {"template", "模板"}:
            continue
        if (
            normalize(name if sep else prefix) == "NekoQuoteDoc"
            and not template.ancestors()
        ):
            return True
    return False


def _deploy_doc(site, month: str) -> bool:
    # /doc：新非空月表补骨架（统一 Template:NekoQuoteDoc）；每次变更都幂等检查。
    title = f"Module:NekoQuote/{month}/doc"
    d = pywikibot.Page(site, title)
    if _has_doc(d.text):
        return True
    doc_exists = d.exists()
    # 既有 /doc 含人工内容时不整页清空，保留原文并补齐骨架模板。
    old_doc = d.text or ""
    d.text = (
        old_doc.rstrip("\n") + "\n\n{{NekoQuoteDoc}}"
        if old_doc.strip()
        else "{{NekoQuoteDoc}}"
    )
    try:
        save_guarded(d, summary="语录 /doc 骨架", createonly=not doc_exists)
    except EditConflictError:
        print(f"  {month}/doc 保存冲突；线上已变化，未覆盖，中止", flush=True)
        return False
    ok, back = _readback(site, title)
    if not ok or not _has_doc(back):
        print(f"  {month}/doc 独立回读未确认骨架；未更新部署快照，中止", flush=True)
        return False
    return True


def _align_migrated_sources(
    site, data: Path, plan: migrations.Plan
) -> tuple[migrations.Plan, dict | None] | None:
    """把已确认线上的纯 t/q 归一并入 zh.json/lua_base，并证明重建稿与线上逐字一致。

    返回可一次原子提交的 ``(新计划, 新 zh.json)``；任何线上再变、署名/成员变化
    或本地源数据独立改译导致无法对齐时都返回 None，不覆盖也不核销迁移记录。
    """
    online_texts: dict[str, str] = {}
    recorded = receipts.load(data)
    for month in plan.final:
        ok, text = _readback(site, f"Module:NekoQuote/{month}")
        # 收尾前独立重读必须仍等于本月部署时已核实的读回回执；不允许把窗口期内的
        # 人工改文当成规则归一吸进本地源数据。
        if not ok or month not in recorded or not same_wiki_text(text, recorded[month]):
            return None
        online_texts[month] = text.rstrip("\n")

    if all(same_wiki_text(plan.final[m], online_texts[m]) for m in plan.final):
        return plan, None

    with tempfile.TemporaryDirectory(prefix=".move-align-", dir=data) as tmp:
        stage = Path(tmp)
        shutil.copytree(data / "lua_base", stage / "lua_base")
        for file in ("tweets.json", "ep_marks.json"):
            if (data / file).is_file():
                shutil.copyfile(data / file, stage / file)
        zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
        tw = json.loads((stage / "tweets.json").read_text(encoding="utf-8"))

        changes: dict[tuple, tuple] = {}
        for month in plan.final:
            part = only_tq_changes(plan.final[month], online_texts[month])
            if part is None:
                return None
            for key, value in part.items():
                if key in changes and changes[key] != value:
                    return None
                changes[key] = value

        new_base: dict[str, str] = {}
        base_keys: set[tuple] = set()
        for month, text in plan.base.items():
            rows = [fields for fields, _ in parse_table(text)]
            base_keys.update(tuple(row) for row in rows)
            new_base[month] = build.emit_table(
                [{"fields": list(changes.get(tuple(row), row))} for row in rows]
            )
        for month, text in new_base.items():
            (stage / "lua_base" / f"{month}.lua").write_text(text, encoding="utf-8")

        if not _align_raw_translations(changes, base_keys, tw, zh):
            return None
        write_json(stage / "zh.json", zh)
        build.main(stage)
        rebuilt = {
            month: (stage / "lua" / f"{month}.lua").read_text(encoding="utf-8")
            for month in plan.final
        }
        if any(not same_wiki_text(rebuilt[m], online_texts[m]) for m in plan.final):
            return None
        before_rows = [
            fields
            for text in plan.before.values()
            if text is not None
            for fields, _ in parse_table(text)
        ]
        dst_rows = [
            fields for text in rebuilt.values() for fields, _ in parse_table(text)
        ]
        # 非迁移月份不在 rebuilt 内，补入其余本地月表再核对已上线多重集。
        move_months = set(plan.final)
        dst_rows.extend(
            fields
            for path in (stage / "lua").glob("*.lua")
            if path.stem not in move_months
            for fields, _ in parse_table(path.read_text(encoding="utf-8"))
        )
        if verify_rt.live_losses(before_rows, dst_rows, zh, tw):
            return None

    return replace(plan, final=rebuilt, base=new_base), zh


def _migrate(site, plan: migrations.Plan) -> bool:
    """先确认每个目标月，再撤下原月条目。回执保留到文档也已确认。"""
    if not migrations.path(DATA).exists():
        # 不为已经被人工改动、无法执行的计划写入中间稿或锁死 pull。
        for month, expected in plan.before.items():
            exists, text = _readback(site, f"Module:NekoQuote/{month}")
            if (text.rstrip("\n") if exists else None) != expected:
                print(f"  {month} 迁移前线上与基线不符，请核对现场，中止", flush=True)
                return False
        plan.save(DATA)
    for month, text in plan.copies.items():
        if not _deploy_month(
            site,
            month,
            receipts.load(DATA).get(month),
            transfer=text,
            rule_base=text,
            final_text=plan.final.get(month),
        ):
            return False
    for month, text in plan.final.items():
        if plan.copies.get(month) == text:
            continue
        if not _deploy_month(
            site,
            month,
            receipts.load(DATA).get(month),
            transfer=text,
            rule_base=plan.copies.get(month),
            final_text=text,
        ):
            return False
    for month in plan.final:
        if not _deploy_doc(site, month):
            return False
    aligned = _align_migrated_sources(site, DATA, plan)
    if aligned is None:
        print("  跨月归一收尾核对未通过，保留迁移记录，中止", flush=True)
        return False
    final_plan, zh = aligned
    final_plan.finish(DATA, zh=zh)
    for month in plan.final:
        receipts.discard(DATA, month)
    return True


def main() -> int:
    with stage_lock(DATA):
        if bootstrap.needed():
            print("语录基线不完整，拒绝部署", flush=True)
            return 1
        try:
            plan = verify_rt.verify(DATA)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(f"语录部署校验失败：{exc}", flush=True)
            return 1
        return _deploy_all(plan)


def _deploy_all(plan: migrations.Plan | None = None) -> int:
    site = pywikibot.Site("zh", "re0")
    site.login()
    if site.user() != "IchiSanNi":
        raise RuntimeError("语录部署账号不符")

    if not _sync_main_module(site):
        return 1
    print("主模块 ✓")

    if plan and not _migrate(site, plan):
        return 1

    # 同一提问译文可被多个月份引用。合并后复查先前月份，同一稿不重复投递。
    processed = set()
    while True:
        changed = _changed_months()
        pending_receipts = receipts.load(DATA)
        months = sorted(
            set(changed) | set(pending_receipts) | receipts.pending_docs(DATA)
        )
        print(f"变更月表 {len(months)} 张（vs 上次部署/待补 doc 回执）")
        if not months:
            break
        for month in months:
            proposal = month, (DATA / "lua" / f"{month}.lua").read_bytes()
            if proposal in processed:
                print(f"{month} 出现重复部署稿；中止", flush=True)
                return 1
            processed.add(proposal)
            if not _deploy_month(site, month, pending_receipts.get(month)):
                return 1
            if not _deploy_doc(site, month):
                return 1
            _record_live(month)
            receipts.discard(DATA, month)
    print("完成")
    return 0


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(main())
