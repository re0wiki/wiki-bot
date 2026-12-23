"""从 wiki 重建语录本地基线——新 clone 首次运行时的自愈入口。

wiki 月表是唯一权威副本；lua_base 缺失时把全部月表拉回本地（含已合流的
raw 推文条目——tweets.json 从空起步，既有条目的推 id 都在 src 里，
构建期的 id 级去重保证不会重复收录；增量链从空 tweets.json
起步即可正确工作）。抓取先逐页严格解析并在 staging 校验，发布时保留旧版本
备份，任一步失败都回滚，只有两张目录均发布成功才原子写完成标记。

完成标记兼容旧格式（``{}`` 或空文件，配合完整可解析的目录校验），新版写入
``{"version": 1, "months": {"YYYY-MM": "<文件字节 sha256>"}}`` 按月清单；清单在时
逐月核对文件名集合与 SHA-256。旧标记时代（无完成标记）但 ``lua_base`` 与
``lua_live`` 均完整可用的本地状态直接沿用，不无故重抓覆盖缓存。
"""

import hashlib
import json
import shutil
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pywikibot

from . import DATA
from .lua_table import parse_table
from .state import state_lock, write_json

BASE = DATA / "lua_base"
COMPLETE = DATA / "lua_base.complete"
JST = timezone(timedelta(hours=9))
MANIFEST_VERSION = 1


def complete_manifest(directory: Path) -> dict[str, Any]:
    """生成按月清单：``version=1`` + ``months``（月文件名 stem → 文件字节 SHA-256）。"""
    months: dict[str, str] = {}
    for f in sorted(Path(directory).glob("*.lua")):
        months[f.stem] = hashlib.sha256(f.read_bytes()).hexdigest()
    return {"version": MANIFEST_VERSION, "months": months}


def write_complete(
    directory: Path | None = None, path: Path | None = None
) -> dict[str, Any]:
    """从 ``directory``（默认 ``BASE``）计算清单并原子写入标记（默认 ``COMPLETE``）。"""
    source = BASE if directory is None else Path(directory)
    target = COMPLETE if path is None else Path(path)
    manifest = complete_manifest(source)
    write_json(target, manifest)
    return manifest


def _parse_marker(raw: bytes) -> tuple[bool, dict[str, str] | None]:
    """返回 (标记可读, 月清单)；``months=None`` 表示旧版 ``{}`` 或空标记。"""
    if not raw.strip():
        return True, None
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError, json.JSONDecodeError:
        return False, None
    if data == {}:
        return True, None
    if not isinstance(data, dict) or data.get("version") != MANIFEST_VERSION:
        return False, None
    months = data.get("months")
    if not isinstance(months, dict) or not months:
        return False, None
    for name, digest in months.items():
        if (
            not isinstance(name, str)
            or not isinstance(digest, str)
            or len(digest) != 64
            or any(c not in "0123456789abcdef" for c in digest)
        ):
            return False, None
    return True, months


def _dir_entry_count(directory: Path) -> int | None:
    """目录含 ≥1 张可严格解析的 ``*.lua`` 时返回总条目数，否则 None。"""
    try:
        if not directory.is_dir():
            return None
        files = sorted(directory.glob("*.lua"))
        if not files:
            return None
        total = 0
        for f in files:
            total += len(parse_table(f.read_text(encoding="utf-8")))
        return total
    except OSError, ValueError:
        return None


def _matches_manifest(months: dict[str, str]) -> bool:
    try:
        files = list(BASE.glob("*.lua"))
        if len(files) != len(months) or {f.stem for f in files} != set(months):
            return False
        for month, digest in months.items():
            content = (BASE / f"{month}.lua").read_bytes()
            if hashlib.sha256(content).hexdigest() != digest:
                return False
    except OSError:
        return False
    return True


def needed() -> bool:
    """基线或部署快照缺失、空、损坏、清单不符或未提交发布会阻断时返回 True。"""
    targets = _targets()
    base_total = _dir_entry_count(BASE)
    live_total = _dir_entry_count(targets[1])
    targets_ok = bool(base_total and live_total)
    backups_present = any(_backup(t).exists() for t in targets)

    if COMPLETE.exists():
        if not COMPLETE.is_file():
            return True
        try:
            raw = COMPLETE.read_bytes()
        except OSError:
            return True
        ok, months = _parse_marker(raw)
        if not ok:
            return True
        if months is not None:
            return not (targets_ok and _matches_manifest(months))
        return not targets_ok

    if backups_present:
        return True
    # 兼容尚无完成标记的旧状态：本地 lua_base/lua_live 完整可用即不重抓。
    return not targets_ok


def _targets() -> tuple[Path, Path]:
    return BASE, DATA / "lua_live"


def _backup(target: Path) -> Path:
    return target.with_name(target.name + ".backup")


def _remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


def _recover_or_cleanup() -> None:
    """未提交标记优先恢复备份；已提交状态仅在整体验证通过后才清多余备份。"""
    targets = _targets()
    if not COMPLETE.exists():
        for target in targets:
            backup = _backup(target)
            if backup.exists():
                _remove_path(target)
                backup.rename(target)
        return

    for target in targets:
        backup = _backup(target)
        if (
            _dir_entry_count(target) is None
            and backup.exists()
            and _dir_entry_count(backup) is not None
        ):
            _remove_path(target)
            backup.rename(target)

    if not needed():
        for target in targets:
            backup = _backup(target)
            if backup.exists():
                try:
                    _remove_path(backup)
                except OSError:
                    pass


def _validate_staged_pair(base_stage: Path, live_stage: Path) -> dict[str, Any]:
    base_total = _dir_entry_count(base_stage)
    live_total = _dir_entry_count(live_stage)
    if not base_total or not live_total:
        raise ValueError(
            f"待发布基线为空或不完整（base={base_total}, live={live_total}）"
        )
    return complete_manifest(base_stage)


def _publish(base_stage: Path, live_stage: Path) -> None:
    """先校验暂存基线并生成清单，再成对发布 base/live；任一步失败均回滚。"""
    manifest = _validate_staged_pair(base_stage, live_stage)
    had_complete = COMPLETE.exists()
    old_complete = COMPLETE.read_bytes() if COMPLETE.is_file() else None
    backups: list[tuple[Path, Path]] = []
    published: list[Path] = []
    COMPLETE.unlink(missing_ok=True)
    try:
        for target, stage in zip(_targets(), (base_stage, live_stage), strict=True):
            backup = _backup(target)
            if backup.exists():
                _remove_path(backup)
            if target.exists():
                target.rename(backup)
                backups.append((target, backup))
            stage.rename(target)
            published.append(target)
        write_json(COMPLETE, manifest)
    except Exception:
        for target in reversed(published):
            try:
                _remove_path(target)
            except OSError:
                pass
        for target, backup in reversed(backups):
            if backup.exists():
                backup.rename(target)
        if had_complete:
            # 标记恢复不走可能正是故障源的 write_json。
            if old_complete is not None:
                COMPLETE.write_bytes(old_complete)
            else:
                COMPLETE.touch(exist_ok=True)
        raise
    for _, backup in backups:
        if backup.exists():
            try:
                _remove_path(backup)
            except OSError:
                pass


def run() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    _recover_or_cleanup()
    base_stage = DATA / "lua_base.staging"
    live_stage = DATA / "lua_live.staging"
    for stage in (base_stage, live_stage):
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)

    site = pywikibot.Site("zh", "re0")  # 只读，无需登录
    now = datetime.now(UTC).astimezone(JST)
    n = 0
    for y in range(2010, now.year + 1):
        for m in range(1, 13):
            if (y, m) > (now.year, now.month):
                break
            name = f"{y}-{m:02d}"
            p = pywikibot.Page(site, f"Module:NekoQuote/{name}")
            if p.exists():
                raw_text = p.text
                if not isinstance(raw_text, str) or not raw_text.strip():
                    raise ValueError(f"线上月表为空文本：{name}")
                # MediaWiki 剥文件尾换行，构建器 emit 有——对齐到构建器约定，
                # 保证 lua_live 与首建产物一致，并在写入暂存前严格解析。
                text = raw_text if raw_text.endswith("\n") else raw_text + "\n"
                parse_table(text)
                (base_stage / f"{name}.lua").write_text(text, encoding="utf-8")
                (live_stage / f"{name}.lua").write_text(text, encoding="utf-8")
                n += 1
    for name in ("tweets.json", "zh.json", "ep_marks.json"):
        f = DATA / name
        if not f.exists():
            write_json(f, {})

    _publish(base_stage, live_stage)
    print(f"bootstrap：从 wiki 重建 {n} 张月表基线 ✓")


def main() -> None:
    with state_lock(DATA):
        run()


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
