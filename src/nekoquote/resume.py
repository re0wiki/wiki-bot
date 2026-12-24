"""未决跨月迁移恢复：在真实 deploy 收尾前提供经逐字验证的冻结输入视图。

仅在调用方持有 ``state.lock`` 且存在 ``month_moves.json`` 时由 chain 调用。
若 zh.json 已混入旧坏链生成的未发补译，只剔除原 final 中有该 ID 但没有 t 的
已签名正文补译，以及确有子行且子行均无 q 的已签名 qzh，不动无关月、已有译文
或人工改动。候选在暂存目录重建并完整 verify_rt，且 ``before``/``final`` 与原
journal 完全一致才短暂换入真实输入跑真实 deploy 子阶段；无差异不换入。
原 zh.json 与 lua 在换入前落盘持久备份，换入与 deploy 全程包在 try/finally 内；
进程硬杀后由最外层 state_lock 在读数据前恢复。恢复先校验清单安全文件名与
所需备份哈希再写现场：deploy 已合法归一写入的 zh.json 只合回被剥且仍缺失的
字段（并重建派生 lua），其余不覆盖；已恢复文件不因备份半清理缺 blob 卡死。
"""

import copy
import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from src.atomic_json import write_json

from . import bootstrap, build, verify_rt
from .build import STATUS_RE
from .lua_table import field_value, parse_table
from .publication import MOVE_JOURNAL

BACKUP_NAME = ".move-resume-backup"
MANIFEST_VERSION = 1
_COPY_FILES = (
    "tweets.json",
    "ep_marks.json",
    "deploy_receipts.json",
    "pending_docs.json",
    "chain_pending.json",
    MOVE_JOURNAL,
)


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def _atomic_write_bytes(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=path.parent
    )
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    finally:
        Path(tmp_name).unlink(missing_ok=True)


def _is_digest(value: object) -> bool:
    return (
        isinstance(value, str)
        and len(value) == 64
        and all(c in "0123456789abcdef" for c in value)
    )


def _safe_lua_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name.endswith(".lua")
        and "/" not in name
        and "\\" not in name
        and ":" not in name
        and name not in (".", "..")
        and Path(name).name == name
    )


def _read_manifest(backup: Path) -> dict | None:
    manifest_path = backup / "manifest.json"
    if not manifest_path.is_file():
        return None
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise RuntimeError(
            f"迁移恢复备份清单无效；已保留备份未覆盖现场：{backup}"
        ) from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("version") != MANIFEST_VERSION
        or not _is_digest(manifest.get("orig_zh"))
        or not _is_digest(manifest.get("frozen_zh"))
        or not isinstance(manifest.get("orig_lua"), dict)
        or not isinstance(manifest.get("frozen_lua"), dict)
        or not all(
            _safe_lua_name(k) and _is_digest(v)
            for d in (manifest["orig_lua"], manifest["frozen_lua"])
            for k, v in d.items()
        )
    ):
        raise RuntimeError(f"迁移恢复备份清单无效；已保留备份未覆盖现场：{backup}")
    stripped = manifest.get("stripped", {})
    if not isinstance(stripped, dict) or not all(
        isinstance(k, str)
        and isinstance(v, list)
        and all(x in ("zh", "qzh", "provider", "model") for x in v)
        for k, v in stripped.items()
    ):
        raise RuntimeError(
            f"迁移恢复备份清单 stripped 无效；已保留备份未覆盖现场：{backup}"
        )
    return manifest


def _backup_blob(backup: Path, rel: Path, expected_sha: str) -> bytes:
    try:
        raw = (backup / rel).read_bytes()
    except OSError as exc:
        raise RuntimeError(
            f"迁移恢复备份缺少 {rel}，且现场尚未恢复到原稿；保留 {backup} 待核对"
        ) from exc
    if _sha256(raw) != expected_sha:
        raise RuntimeError(f"迁移恢复备份 {rel} 哈希不符；保留 {backup} 未覆盖现场")
    return raw


def _read_restore_manifest(data: Path) -> tuple[Path, dict] | None:
    backup = data / BACKUP_NAME
    if not backup.exists():
        return None
    if not backup.is_dir():
        raise RuntimeError(f"迁移恢复备份不是目录；保留 {backup} 待核对")
    manifest = _read_manifest(backup)
    if manifest is None:
        # manifest 最后原子落盘；没有 manifest 说明尚未开始换入。
        shutil.rmtree(backup)
        return None
    return backup, manifest


def _merge_stripped_fields(
    original: dict, merged: dict, stripped: dict[str, list[str]], backup: Path
) -> None:
    # 只合回换入时剥离的字段。若对应译文、署名或删除标记已变，不能把
    # 原署名嫁接到人工译文上，也不能把故障期间的删除当作尚未翻译。
    for owner, fields in stripped.items():
        saved, current = original.get(owner), merged.get(owner)
        if owner not in original or owner not in merged:
            raise RuntimeError(f"迁移恢复缺少 {owner} 的记录；保留 {backup}")
        if not isinstance(saved, dict) or not isinstance(current, dict):
            raise TypeError(f"迁移恢复 {owner} 的记录格式无效；保留 {backup}")
        for field in fields:
            if (
                field not in saved
                or (field in current and current[field] != saved[field])
                or (field in ("zh", "qzh") and current.get(f"{field}_deleted"))
            ):
                raise RuntimeError(f"迁移恢复 {owner} 的 {field} 冲突；保留 {backup}")
            current[field] = saved[field]


def _plan_zh_restore(
    backup: Path, zh_path: Path, manifest: dict
) -> tuple[bytes | None, bool]:
    orig_zh_sha: str = manifest["orig_zh"]
    frozen_zh_sha: str = manifest["frozen_zh"]
    stripped: dict[str, list[str]] = manifest.get("stripped", {})
    zh_cur_sha = _sha256(zh_path.read_bytes()) if zh_path.is_file() else None
    if zh_cur_sha == orig_zh_sha:
        # 已是原稿：不重复写，也不依赖可能已被半清理删除的备份 blob。
        return None, False
    if zh_cur_sha == frozen_zh_sha:
        return _backup_blob(backup, Path("zh.json"), orig_zh_sha), False

    orig_zh_raw = _backup_blob(backup, Path("zh.json"), orig_zh_sha)
    try:
        original = json.loads(orig_zh_raw.decode("utf-8"))
        merged = json.loads(zh_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"迁移恢复 zh.json 读取失败；保留 {backup} 待核对") from exc
    if not isinstance(original, dict) or not isinstance(merged, dict) or not stripped:
        raise RuntimeError(f"迁移恢复缺少可核对的译文记录；保留 {backup}")
    _merge_stripped_fields(original, merged, stripped, backup)
    zh_out = (
        orig_zh_raw
        if merged == original
        else json.dumps(merged, ensure_ascii=False).encode("utf-8")
    )
    return zh_out, True


def _plan_lua_restore(
    backup: Path, lua_cur: dict[str, bytes], manifest: dict, rebuild: bool
) -> tuple[dict[str, bytes], bool]:
    orig_lua: dict[str, str] = manifest["orig_lua"]
    frozen_lua: dict[str, str] = manifest["frozen_lua"]
    if not rebuild:
        for name, raw in lua_cur.items():
            allowed = {orig_lua.get(name), frozen_lua.get(name)} - {None}
            if _sha256(raw) not in allowed:
                rebuild = True
                break
    lua_writes: dict[str, bytes] = {}
    if not rebuild:
        for name, expected in orig_lua.items():
            cur_sha = _sha256(lua_cur[name]) if name in lua_cur else None
            if cur_sha != expected:
                lua_writes[name] = _backup_blob(backup, Path("lua") / name, expected)
    return lua_writes, rebuild


def _write_restored_lua(
    data: Path,
    lua_cur: dict[str, bytes],
    orig_lua: dict[str, str],
    rebuild: bool,
    lua_writes: dict[str, bytes],
) -> None:
    if rebuild:
        # deploy 已更新 lua_base/zh 或 lua 产物；按恢复后的源数据重建一致派生月表。
        build.main(data)
        return
    lua_dir = data / "lua"
    lua_dir.mkdir(parents=True, exist_ok=True)
    for name, raw in lua_writes.items():
        _atomic_write_bytes(lua_dir / name, raw)
    for name in lua_cur:
        if name not in orig_lua:
            (lua_dir / name).unlink(missing_ok=True)


def _restore(data: Path) -> None:
    loaded = _read_restore_manifest(data)
    if loaded is None:
        return
    backup, manifest = loaded
    lua_dir = data / "lua"
    lua_cur = (
        {p.name: p.read_bytes() for p in sorted(lua_dir.glob("*.lua")) if p.is_file()}
        if lua_dir.is_dir()
        else {}
    )

    # 先在内存备齐并校验所有需要的备份字节，全部哈希正确后才开始写现场。
    zh_out, lua_rebuild = _plan_zh_restore(backup, data / "zh.json", manifest)
    lua_writes, lua_rebuild = _plan_lua_restore(backup, lua_cur, manifest, lua_rebuild)
    if zh_out is not None:
        _atomic_write_bytes(data / "zh.json", zh_out)
    _write_restored_lua(data, lua_cur, manifest["orig_lua"], lua_rebuild, lua_writes)
    # 恢复已完成；若随后清理中断，下次只需清理残留文件。
    (backup / "manifest.json").unlink()
    shutil.rmtree(backup)


def recover_interrupted(data: Path) -> None:
    """下次持锁入口恢复上次硬杀遗留的暂存换入；无备份时不做任何事。"""
    _restore(data)


def _candidate_stripped_zh(data: Path, saved: dict, zh: dict) -> dict:
    """只挑原 final 无 t 行的已签名 zh 补译，以及确有子行且均无 q 的已签名 qzh。"""
    final = saved.get("final")
    if not isinstance(final, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in final.items()
    ):
        raise ValueError("跨月迁移记录 final 无效")
    final_rows_by_tid: dict[str, list[list]] = {}
    for text in final.values():
        for fields, _block in parse_table(text):
            match = STATUS_RE.search(field_value(fields, "src"))
            if match:
                final_rows_by_tid.setdefault(match.group(1), []).append(fields)

    tw_path = data / "tweets.json"
    tw = json.loads(tw_path.read_text(encoding="utf-8")) if tw_path.exists() else {}
    children: dict[str, list[str]] = {}
    if isinstance(tw, dict):
        for tid, rec in tw.items():
            if isinstance(rec, dict) and rec.get("author") == "nezumiironyanko":
                qid = rec.get("reply_to")
                if isinstance(qid, str):
                    children.setdefault(qid, []).append(tid)

    out = copy.deepcopy(zh)
    for owner, rec in out.items():
        if not isinstance(rec, dict):
            continue
        signed = (
            isinstance(rec.get("provider"), str)
            and bool(rec["provider"].strip())
            and isinstance(rec.get("model"), str)
            and bool(rec["model"].strip())
        )
        if not signed:
            continue
        stripped_here = False
        rows = final_rows_by_tid.get(owner, [])
        if (
            rec.get("zh")
            and not rec.get("zh_deleted")
            and rows
            and all(not field_value(r, "t") for r in rows)
        ):
            rec.pop("zh")
            stripped_here = True
        child_rows = [
            r for t in children.get(owner, []) for r in final_rows_by_tid.get(t, [])
        ]
        if (
            rec.get("qzh")
            and not rec.get("qzh_deleted")
            and child_rows
            and all(not field_value(r, "q") for r in child_rows)
        ):
            rec.pop("qzh")
            stripped_here = True
        if stripped_here and "zh" not in rec and "qzh" not in rec:
            rec.pop("provider", None)
            rec.pop("model", None)
    return out


def _stage_frozen_inputs(
    data: Path, zh_candidate: dict, saved: dict
) -> tuple[bytes, dict[str, bytes]] | None:
    with tempfile.TemporaryDirectory(prefix=".resume-check-", dir=data) as tmp:
        stage = Path(tmp)
        shutil.copytree(data / "lua_base", stage / "lua_base")
        if (data / "lua_live").is_dir():
            shutil.copytree(data / "lua_live", stage / "lua_live")
        for name in _COPY_FILES:
            src = data / name
            if src.is_file():
                shutil.copyfile(src, stage / name)
        write_json(stage / "zh.json", zh_candidate)
        bootstrap.write_complete(stage / "lua_base", stage / "lua_base.complete")
        build.main(stage)
        try:
            plan = verify_rt.verify(stage)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(
                f"  暂存剔除后仍不能逐字重放原迁移计划，走原 deploy 拒绝：{exc}",
                flush=True,
            )
            return None
        if (
            plan is None
            or saved.get("before") != plan.before
            or saved.get("final") != plan.final
        ):
            print(
                "  暂存剔除后的重建与原迁移计划不完全一致，不改写本地输入", flush=True
            )
            return None
        zh_raw = (stage / "zh.json").read_bytes()
        lua_map = {
            p.name: p.read_bytes() for p in sorted((stage / "lua").glob("*.lua"))
        }
        return zh_raw, lua_map


def _prepare(data: Path) -> tuple[bytes, dict[str, bytes], dict[str, list[str]]] | None:
    try:
        journal_path = Path(data) / MOVE_JOURNAL
        saved = json.loads(journal_path.read_text(encoding="utf-8"))
        if not isinstance(saved, dict) or not isinstance(saved.get("before"), dict):
            return None
        zh_path = data / "zh.json"
        if not zh_path.is_file():
            return None
        zh = json.loads(zh_path.read_text(encoding="utf-8"))
        if not isinstance(zh, dict):
            return None
        candidate = _candidate_stripped_zh(data, saved, zh)
        if candidate == zh:
            return None
        prepared = _stage_frozen_inputs(data, candidate, saved)
        if prepared is None:
            return None
        stripped = {
            k: sorted(set(o_rec) - set(candidate[k]))
            for k, o_rec in zh.items()
            if isinstance(o_rec, dict)
            and isinstance(candidate.get(k), dict)
            and set(o_rec) - set(candidate[k])
        }
        return prepared[0], prepared[1], stripped
    except (OSError, ValueError, TypeError, KeyError) as exc:
        print(f"  本地暂存预检未通过，直接交由原 deploy 校验：{exc}", flush=True)
        return None


@contextmanager
def frozen_move_inputs(data: Path) -> Generator[bool]:
    """需要时短暂换入已逐字验证的原迁移输入；无论成败退出都恢复完整补译。"""
    data = Path(data)
    recover_interrupted(data)
    prepared = _prepare(data)
    if prepared is None:
        yield False
        return

    frozen_zh_raw, frozen_lua, stripped = prepared
    orig_zh_raw = (data / "zh.json").read_bytes()
    lua_dir = data / "lua"
    orig_lua = (
        {p.name: p.read_bytes() for p in sorted(lua_dir.glob("*.lua")) if p.is_file()}
        if lua_dir.is_dir()
        else {}
    )
    backup = data / BACKUP_NAME
    backup.mkdir()

    try:
        _atomic_write_bytes(backup / "zh.json", orig_zh_raw)
        for name, raw in orig_lua.items():
            _atomic_write_bytes(backup / "lua" / name, raw)
        write_json(
            backup / "manifest.json",
            {
                "version": MANIFEST_VERSION,
                "orig_zh": _sha256(orig_zh_raw),
                "frozen_zh": _sha256(frozen_zh_raw),
                "orig_lua": {name: _sha256(raw) for name, raw in orig_lua.items()},
                "frozen_lua": {name: _sha256(raw) for name, raw in frozen_lua.items()},
                "stripped": stripped,
            },
        )

        _atomic_write_bytes(data / "zh.json", frozen_zh_raw)
        lua_dir.mkdir(parents=True, exist_ok=True)
        for current in lua_dir.glob("*.lua"):
            if current.is_file() and current.name not in frozen_lua:
                current.unlink()
        for name, raw in frozen_lua.items():
            _atomic_write_bytes(lua_dir / name, raw)

        yield True
    finally:
        _restore(data)
