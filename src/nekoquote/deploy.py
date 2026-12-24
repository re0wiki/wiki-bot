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
from pathlib import Path

import wikitextparser as wtp

import pywikibot
from pywikibot.exceptions import EditConflictError
from src.wiki_text import active_text, normalize

from . import DATA, bootstrap, build, migrations, receipts, verify_rt
from .lua_table import field_value, parse_table
from .publication import publish
from .pull_wiki import question_id, rule_only_tq_replay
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
    """仅合并从已确认快照可重放的译名差异。部署确认前不推进 lua_live。"""
    if not rule_only_tq_replay(baseline, online):
        return False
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


def _deploy_month(
    site, month: str, confirmed: str | None = None, *, transfer: str | None = None
) -> bool:
    live = DATA / "lua_live" / f"{month}.lua"
    title = f"Module:NekoQuote/{month}"
    p = pywikibot.Page(site, title)
    online = p.text
    p_exists = p.exists()
    if not p_exists and (live.exists() or confirmed is not None):
        print(
            f"  {month} 线上月表已不存在但有部署基线（疑似人工删页）；不自动重建，中止",
            flush=True,
        )
        return False
    content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
    # 迁移已进入撤旧阶段时，不因最后一次回执丢失而倒退到中间稿。
    if (
        transfer is not None
        and not same_wiki_text(online, content)
        and (confirmed is None or not same_wiki_text(confirmed, content))
    ):
        content = transfer
    if (
        p_exists
        and (live.exists() or confirmed is not None)
        and not same_wiki_text(online, content)
    ):
        # /doc 未确认时，已回读月表才是最新基线；不可把人工回退认成旧快照未变。
        baseline = (
            confirmed if confirmed is not None else live.read_text(encoding="utf-8")
        )
        if not same_wiki_text(online, baseline):
            if transfer is not None:
                print(f"  {month} 跨月迁移期间线上已变，请核对现场，中止", flush=True)
                return False
            if not _align_rule_drift(DATA, month, online, baseline):
                print(
                    f"  {month} 线上内容与上次部署快照不一致；先运行 pull_wiki 合并，中止",
                    flush=True,
                )
                return False
            content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
            print(f"  {month} 已合并 fix:translation 的 t/q 归一", flush=True)
    needs_save = not same_wiki_text(online, content)
    if not needs_save:
        # 快照滞后导致的「假变更」：内容已与线上一致，省一次写请求；
        # /doc 仍需检查，覆盖上次月表成功而 /doc 失败的重试。
        print(f"  {month} ≡（与线上一致，仅快照滞后或已写入）", flush=True)
    else:
        if p_exists and not live.exists() and confirmed is None:
            print(
                f"  {month} 线上页面已存在但无部署基线；人工核对后再部署，中止",
                flush=True,
            )
            return False
        # 意图先于请求持久化，即使已落账而月表回执缺失，pull 也不能漏掉 /doc。
        receipts.require_doc(DATA, month)
        p.text = content
        t0 = time.perf_counter()
        try:
            save_guarded(p, summary="语录月表增量更新", createonly=not p_exists)
        except EditConflictError:
            print(f"  {month} 保存冲突；线上已变化，未覆盖，中止", flush=True)
            return False
        print(f"  {month} ✓ ({time.perf_counter() - t0:.1f}s)", flush=True)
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
            site, month, receipts.load(DATA).get(month), transfer=text
        ):
            return False
    for month, text in plan.final.items():
        if plan.copies.get(month) == text:
            continue
        if not _deploy_month(
            site, month, receipts.load(DATA).get(month), transfer=text
        ):
            return False
    for month in plan.final:
        if not _deploy_doc(site, month):
            return False
    plan.finish(DATA)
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
