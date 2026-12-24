"""部署：变更月表 + /doc 检查 + 主模块同步（对 lua_live 快照三方比对）。

每个月表与其 /doc 均确认落盘并经独立 Page 实例回读一致后，才原子更新该月
lua_live 快照；任一步失败保留旧快照，不重写人工差异、不复活已删月表。
"""

import os
import sys
import tempfile
import time
from pathlib import Path

import pywikibot
from pywikibot.exceptions import EditConflictError

from . import DATA
from .state import stage_lock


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


def _deploy_month(site, month: str) -> bool:
    content = (DATA / "lua" / f"{month}.lua").read_text(encoding="utf-8")
    live = DATA / "lua_live" / f"{month}.lua"
    title = f"Module:NekoQuote/{month}"
    p = pywikibot.Page(site, title)
    online = p.text
    p_exists = p.exists()
    if not p_exists and live.exists():
        print(
            f"  {month} 线上月表已不存在但有部署基线（疑似人工删页）；不自动重建，中止",
            flush=True,
        )
        return False
    needs_save = not same_wiki_text(online, content)
    createonly = False
    if not needs_save:
        # 快照滞后导致的「假变更」：内容已与线上一致，省一次写请求；
        # /doc 仍需检查，覆盖上次月表成功而 /doc 失败的重试。
        print(f"  {month} ≡（与线上一致，仅快照滞后或已写入）", flush=True)
    else:
        if live.exists():
            baseline = live.read_text(encoding="utf-8")
            if not same_wiki_text(online, baseline):
                print(
                    f"  {month} 线上内容与上次部署快照不一致；先运行 pull_wiki 合并，中止",
                    flush=True,
                )
                return False
        elif p_exists:
            print(
                f"  {month} 线上页面已存在但无部署基线；人工核对后再部署，中止",
                flush=True,
            )
            return False
        else:
            createonly = True
        p.text = content
        t0 = time.perf_counter()
        try:
            save_guarded(p, summary="语录月表增量更新", createonly=createonly)
        except EditConflictError:
            print(f"  {month} 保存冲突；线上已变化，未覆盖，中止", flush=True)
            return False
        print(f"  {month} ✓ ({time.perf_counter() - t0:.1f}s)", flush=True)
    ok, back = _readback(site, title)
    if not ok or not same_wiki_text(back, content):
        print(f"  {month} 独立回读与目标月表不一致；未确认部署，中止", flush=True)
        return False
    return True


def _deploy_doc(site, month: str) -> bool:
    # /doc：新非空月表补骨架（统一 Template:NekoQuoteDoc）；每次变更都幂等检查。
    title = f"Module:NekoQuote/{month}/doc"
    d = pywikibot.Page(site, title)
    if "{{NekoQuoteDoc}}" in d.text:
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
    if not ok or "{{NekoQuoteDoc}}" not in back:
        print(f"  {month}/doc 独立回读未确认骨架；未更新部署快照，中止", flush=True)
        return False
    return True


def main() -> int:
    site = pywikibot.Site("zh", "re0")
    site.login()
    if site.user() != "IchiSanNi":
        raise RuntimeError("语录部署账号不符")

    if not _sync_main_module(site):
        return 1
    print("主模块 ✓")

    changed = _changed_months()
    print(f"变更月表 {len(changed)} 张（vs 上次部署）")

    for month in changed:
        if not _deploy_month(site, month):
            return 1
        if not _deploy_doc(site, month):
            return 1
        _record_live(month)
    print("完成")
    return 0


if __name__ == "__main__":
    import argparse

    from . import bootstrap, verify_rt

    argparse.ArgumentParser(description=__doc__).parse_args()
    with stage_lock(DATA):
        if bootstrap.needed() or verify_rt.main():
            raise SystemExit("语录基线或重放校验失败，拒绝部署")
        sys.exit(main())
