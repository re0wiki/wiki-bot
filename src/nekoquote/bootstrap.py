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
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pywikibot

from . import DATA, build, receipts
from .build import STATUS_RE
from .lua_table import field_value, parse_table
from .publication import MOVE_JOURNAL
from .state import PENDING, pending_ids, state_lock, write_json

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


def needed(data: Path | None = None) -> bool:
    """重建、回写及部署共用完整性判定。损坏、缺失或未提交时拒绝沿用。"""
    if data is None:
        base, live = _targets()
        marker = COMPLETE
    else:
        base, live = data / "lua_base", data / "lua_live"
        marker = data / "lua_base.complete"
    if not _dir_entry_count(base) or not _dir_entry_count(live):
        return True
    if not marker.exists():
        # 无标记的兼容状态：备份仍在意味着有未提交发布。
        return any(_backup(t).exists() for t in (base, live))
    if not marker.is_file():
        return True
    try:
        ok, months = _parse_marker(marker.read_bytes())
        return not ok or (
            months is not None and complete_manifest(base)["months"] != months
        )
    except OSError:
        return True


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


def _load_local_dict(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(
            f"重建前读取 {path.name} 失败，拒绝猜测本地增量：{exc}"
        ) from exc
    if not isinstance(data, dict):
        raise TypeError(f"{path.name} 顶层不是对象，拒绝重建基线")
    return data


def _known_base_ids(directory: Path) -> set[str]:
    """重建时只依赖仍可解析的基线月表；损坏或缺失的月份不能作为证明。"""
    ids: set[str] = set()
    for path in directory.glob("*.lua"):
        try:
            entries = parse_table(path.read_text(encoding="utf-8"))
        except OSError, TypeError, ValueError:
            continue
        for fields, _ in entries:
            ids.update(STATUS_RE.findall(field_value(fields, "src")))
    return ids


def _row_tid(fields: list) -> str | None:
    match = STATUS_RE.search(field_value(fields, "src"))
    return match.group(1) if match else None


def _is_local_raw_row(fields: list, raw_ids: set[str], base_ids: set[str]) -> bool:
    tid = _row_tid(fields)
    return bool(tid and tid in raw_ids and tid not in base_ids)


def _auto_watermarked(data: Path) -> bool:
    p = data / "sync_state.json"
    if not p.is_file():
        return False
    try:
        state = json.loads(p.read_text(encoding="utf-8"))
    except OSError, UnicodeDecodeError, json.JSONDecodeError:
        return False
    wm = state.get("last_original_id") if isinstance(state, dict) else None
    return isinstance(wm, str) and wm.isdigit()


def _needs_incremental_identity(
    fields: list,
    tw: dict[str, Any],
    zh: dict[str, Any],
    p_ids: set[str],
) -> bool:
    """无自动水位的旧种子中，线上 raw 行仍承载未发补译、删除标记或在途身份。"""
    tid = _row_tid(fields)
    if not tid:
        return False
    if tid in p_ids:
        return True
    rec = zh.get(tid)
    rec = rec if isinstance(rec, dict) else {}
    online_t = field_value(fields, "t")
    if (rec.get("zh") and not rec.get("zh_deleted") and not online_t) or (
        rec.get("zh_deleted") and online_t
    ):
        return True
    qid = tw.get(tid, {}).get("reply_to")
    qrec = zh.get(qid) if isinstance(qid, str) else None
    qrec = qrec if isinstance(qrec, dict) else {}
    online_q = field_value(fields, "q")
    return bool(
        (qrec.get("qzh") and not qrec.get("qzh_deleted") and not online_q)
        or (qrec.get("qzh_deleted") and online_q)
    )


def _check_backfill_provenance(
    label: str,
    confirmed_has: bool,
    confirmed_known: bool,
    intent_proven: bool,
) -> None:
    """拒绝把疑似人工清空补回；只在可证明未发或当前意图完整核实时保留补译。"""
    if confirmed_has:
        raise ValueError(
            f"{label} 线上译文较已确认快照减少，疑似人工删除；"
            "拒绝凭本地缓存补译复活，请先核对线上或运行 pull_wiki"
        )
    if confirmed_known or intent_proven:
        return
    raise ValueError(
        f"{label} 本地有未上线补译但旧 live 快照不可覆盖，无法区分人工清空与待发补译；"
        "已保留原状态，请核对线上并恢复快照或先人工确认后再重建"
    )


def _row_index(rows: list[list]) -> dict[str, list[list]]:
    by_id: dict[str, list[list]] = {}
    for row in rows:
        if tid := _row_tid(row):
            by_id.setdefault(tid, []).append(row)
    return by_id


def _stage_base_tables(
    base_stage: Path,
    online_tables: dict[str, str],
    drop_row: Callable[[list], bool],
) -> list[list]:
    """写入去除本地增量的暂存基线，保留完整线上行供后续核对。"""
    online_rows: list[list] = []
    for month, text in online_tables.items():
        rows = [fields for fields, _ in parse_table(text)]
        kept = [fields for fields in rows if not drop_row(fields)]
        out = (
            text
            if len(kept) == len(rows)
            else build.emit_table([{"fields": f} for f in kept])
        )
        (base_stage / f"{month}.lua").write_text(out, encoding="utf-8")
        online_rows.extend(rows)
    return online_rows


@dataclass(frozen=True)
class _ConfirmedEvidence:
    """已确认快照中的条目 id、带正文译文的 id 与已确认提问译文 id。"""

    ids: set[str]
    t_ids: set[str]
    q_ids: set[str]


def _load_confirmed_evidence(data: Path, tw: dict[str, Any]) -> _ConfirmedEvidence:
    """回执月份以已读回回执为准，覆盖同月 lua_live 旧快照；缺失 live 视为空。"""
    rcpts = receipts.load(data)
    receipt_months = set(rcpts)
    live_dir = _targets()[1]
    confirmed_rows: list[list] = []
    if live_dir.is_dir():
        for path in sorted(live_dir.glob("*.lua")):
            if path.stem in receipt_months:
                continue
            try:
                entries = parse_table(path.read_text(encoding="utf-8"))
            except OSError, TypeError, ValueError:
                continue
            confirmed_rows.extend(fields for fields, _ in entries)
    # 回执本身必须严格解析；损坏的 live 月表才按缺证据跳过。
    for text in rcpts.values():
        confirmed_rows.extend(fields for fields, _ in parse_table(text))

    ids: set[str] = set()
    t_ids: set[str] = set()
    q_ids: set[str] = set()
    for f in confirmed_rows:
        tid = _row_tid(f)
        if not tid:
            continue
        ids.add(tid)
        if field_value(f, "t"):
            t_ids.add(tid)
        if field_value(f, "q") and tid in tw:
            qid = tw[tid].get("reply_to")
            if isinstance(qid, str):
                q_ids.add(qid)
    return _ConfirmedEvidence(ids, t_ids, q_ids)


def _zh_guard_for_online(
    zh: dict[str, Any], tw: dict[str, Any], online_rows: list[list]
) -> dict[str, dict[str, Any]]:
    # 线上已有非空译文的字段不允许借 zh_deleted 在重建产物里消失。
    zh_guard = {k: dict(v) for k, v in zh.items() if isinstance(v, dict)}
    for fields in online_rows:
        tid = _row_tid(fields)
        if not tid or tid not in tw:
            continue
        rec_guard = zh_guard.get(tid)
        if field_value(fields, "t") and rec_guard is not None:
            rec_guard.pop("zh_deleted", None)
        qid = tw[tid].get("reply_to")
        if field_value(fields, "q") and isinstance(qid, str):
            q_guard = zh_guard.get(qid)
            if q_guard is not None:
                q_guard.pop("qzh_deleted", None)
    return zh_guard


def _preview_base_merge(
    data: Path,
    base_stage: Path,
    tw: dict[str, Any],
    zh: dict[str, Any],
    online_rows: list[list],
) -> dict[str, list[tuple[str, list]]]:
    """在临时目录预演构建，核对线上内容无丢失并返回按月与 ID 索引的构建行。"""
    from .verify_rt import live_losses

    zh_guard = _zh_guard_for_online(zh, tw, online_rows)
    with TemporaryDirectory(prefix=".boot-check-", dir=data) as tmp:
        check_root = Path(tmp)
        shutil.copytree(base_stage, check_root / "lua_base")
        for name, obj in (("tweets.json", tw), ("zh.json", zh)):
            (check_root / name).write_text(
                json.dumps(obj, ensure_ascii=False), encoding="utf-8"
            )
        ep_src = data / "ep_marks.json"
        if ep_src.is_file():
            shutil.copyfile(ep_src, check_root / "ep_marks.json")
        build.main(check_root)
        built_pairs_by_id: dict[str, list[tuple[str, list]]] = {}
        built_rows: list[list] = []
        for f in sorted((check_root / "lua").glob("*.lua")):
            for fields, _ in parse_table(f.read_text(encoding="utf-8")):
                built_rows.append(fields)
                if row_tid := _row_tid(fields):
                    built_pairs_by_id.setdefault(row_tid, []).append((f.stem, fields))
    if losses := live_losses(online_rows, built_rows, zh_guard, tw):
        raise ValueError(f"重建基线合并后无法保留线上月表内容：{losses[:3]}")
    return built_pairs_by_id


class _IntentProofs:
    """当前在途批次的送存意图凭据；缓存按 ID 索引避免重复解析。"""

    def __init__(
        self, data: Path, online_tables: dict[str, str], has_pending: bool
    ) -> None:
        self._intents = receipts.load_intents(data)
        intent_baselines = receipts.load_intent_baselines(data)
        pending_doc_months = receipts.pending_docs(data)
        self._rows_cache: dict[str, dict[str, list[list]]] = {}
        self._intact_months: set[str] = set()
        if has_pending:
            for month in self._intents.keys() & pending_doc_months:
                baseline = intent_baselines.get(month)
                online = online_tables.get(month)
                if (
                    baseline is not None
                    and online is not None
                    and baseline.rstrip("\n") == online.rstrip("\n")
                ):
                    self._intact_months.add(month)

    def rows_for(self, month: str, tid: str) -> list[list]:
        """仅在本批未完且线上整表与保存前已核基线一致时采信意图。"""
        if month not in self._intact_months:
            return []
        if month not in self._rows_cache:
            rows = [row for row, _ in parse_table(self._intents[month])]
            self._rows_cache[month] = _row_index(rows)
        return self._rows_cache[month].get(tid, [])

    def proves(
        self, month: str, tid: str, field: str, value: str, src: str | None = None
    ) -> bool:
        return any(
            field_value(row, field) == value
            and (src is None or field_value(row, "src") == src)
            for row in self.rows_for(month, tid)
        )


def _check_missing_online_row(
    tid: str,
    pairs: list[tuple[str, list]],
    confirmed: _ConfirmedEvidence,
    intents: _IntentProofs,
    is_pending: bool,
) -> None:
    # 已确认上线过的条目缺失直接拒绝；未上线的条目仍须有同一 ID 的在途证据。
    if tid in confirmed.ids or not (
        is_pending or any(intents.rows_for(m, tid) for m, _ in pairs)
    ):
        raise ValueError(
            f"线上月表缺少本地条目 {tid}，疑似人工删推；"
            "拒绝从本地缓存复活，请先核对线上或运行 pull_wiki"
        )


def _check_online_backfill(
    tid: str,
    qid: Any,
    online_list: list[list],
    pairs: list[tuple[str, list]],
    confirmed: _ConfirmedEvidence,
    intents: _IntentProofs,
) -> None:
    t_pairs = [(m, r) for m, r in pairs if field_value(r, "t")]
    if t_pairs and not any(field_value(r, "t") for r in online_list):
        intent_ok = any(
            intents.proves(m, tid, "t", field_value(r, "t"), field_value(r, "src"))
            for m, r in t_pairs
        )
        _check_backfill_provenance(
            f"{tid} zh", tid in confirmed.t_ids, tid in confirmed.ids, intent_ok
        )
    if isinstance(qid, str):
        q_pairs = [(m, r) for m, r in pairs if field_value(r, "q")]
        if q_pairs and not any(field_value(r, "q") for r in online_list):
            intent_ok = any(
                intents.proves(m, tid, "q", field_value(r, "q")) for m, r in q_pairs
            )
            _check_backfill_provenance(
                f"{qid} qzh", qid in confirmed.q_ids, tid in confirmed.ids, intent_ok
            )


def _prepare_incremental_baseline(
    data: Path,
    base_stage: Path,
    online_tables: dict[str, str],
) -> int:
    """重建 lua_base 时保留本地 raw 增量身份，并预演验证补译与署名不丢不错复活。

    lua_live 始终写线上实际文本；已有自动水位的本地 raw 增量全部由 lua_base
    剔除，继续由 tweets.json + zh.json 构建与补译；无自动水位的旧种子仍只在
    承载补译、删除标记或在途身份时剔除。
    """
    tw = _load_local_dict(data / "tweets.json")
    zh = _load_local_dict(data / "zh.json")
    raw_ids = {
        tid
        for tid, rec in tw.items()
        if isinstance(rec, dict) and rec.get("author") == "nezumiironyanko"
    }
    base_ids = _known_base_ids(_targets()[0])
    pending_path = data / PENDING.name
    has_pending = pending_path.exists()
    p_ids = pending_ids(pending_path)
    auto_tracked = _auto_watermarked(data)

    def drop_row(fields: list) -> bool:
        return _is_local_raw_row(fields, raw_ids, base_ids) and (
            auto_tracked or _needs_incremental_identity(fields, tw, zh, p_ids)
        )

    online_rows = _stage_base_tables(base_stage, online_tables, drop_row)
    if not raw_ids:
        return len(online_tables)

    online_by_id = _row_index(online_rows)
    confirmed = _load_confirmed_evidence(data, tw)
    built_pairs_by_id = _preview_base_merge(data, base_stage, tw, zh, online_rows)
    intents = _IntentProofs(data, online_tables, has_pending)
    for tid in sorted(raw_ids - base_ids):
        pairs = built_pairs_by_id.get(tid, [])
        if not pairs:
            continue
        online_list = online_by_id.get(tid, [])
        if not online_list:
            _check_missing_online_row(
                tid, pairs, confirmed, intents, is_pending=has_pending and tid in p_ids
            )
            continue
        qid = tw.get(tid, {}).get("reply_to")
        _check_online_backfill(tid, qid, online_list, pairs, confirmed, intents)
    return len(online_tables)


def run() -> None:
    if (DATA / MOVE_JOURNAL).exists():
        raise ValueError("跨月迁移未完成，须先恢复原批次，不能将中间稿作为基线")
    DATA.mkdir(parents=True, exist_ok=True)
    _recover_or_cleanup()
    # 提前校验本地源文件可读；在写暂存或发布前失败时保持原目录不动。
    _load_local_dict(DATA / "tweets.json")
    _load_local_dict(DATA / "zh.json")
    receipts.load(DATA)
    base_stage = DATA / "lua_base.staging"
    live_stage = DATA / "lua_live.staging"
    for stage in (base_stage, live_stage):
        if stage.exists():
            shutil.rmtree(stage)
        stage.mkdir(parents=True)

    online_tables: dict[str, str] = {}
    try:
        site = pywikibot.Site("zh", "re0")  # 只读，无需登录
        now = datetime.now(UTC).astimezone(JST)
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
                    online_tables[name] = text
                    (live_stage / f"{name}.lua").write_text(text, encoding="utf-8")
        n = _prepare_incremental_baseline(DATA, base_stage, online_tables)
        for name in ("tweets.json", "zh.json", "ep_marks.json"):
            f = DATA / name
            if not f.exists():
                write_json(f, {})
        _publish(base_stage, live_stage)
    except Exception:
        for stage in (base_stage, live_stage):
            if stage.exists():
                shutil.rmtree(stage, ignore_errors=True)
        raise
    print(f"bootstrap：从 wiki 重建 {n} 张月表基线 ✓")


def main() -> None:
    with state_lock(DATA):
        run()


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    main()
