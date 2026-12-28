"""自动/显式 bootstrap 重建不吞已签名待发补译、不复活人工删除的离线回归。"""

import contextlib
import io
import json
import re
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import pywikibot as pwb

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_nekoquote_fxtwitter import FakeSession, page, status
from test_nekoquote_pull_wiki import (
    OCT_DOC,
    OCT_TITLE,
    SEP_TITLE,
    TID,
    TID2,
    make_world,
)

from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd
from src.nekoquote import (
    bootstrap,
    build,
    chain,
    deploy,
    pull_wiki,
    receipts,
    translate,
    verify_rt,
)
from src.nekoquote import state as nq_state
from src.nekoquote.llm import OpenAIConfig
from src.nekoquote.lua_table import field_value, parse_table
from src.scripts import re0_nekoquote as auto

O = OCT_TITLE
S = SEP_TITLE
D_DOC = OCT_DOC
A = TID
B = TID2

PREV = str(int(A) - 1)
C = str(int(B) + 1)
NAMES = {A: "甲原文", B: "乙原文", C: "丙原文"}
WORDS = {A: "贝阿托莉丝", B: "乙译", C: "丙译"}
CREDIT = " · 译：OpenAI fixture"
CONF = build_cmd(next(j.cmd for j in jobs if j.name == "nekoquote"))[2:]


def _target_rows(text: str, tid: str) -> list[dict[str, str]]:
    out = []
    for fields, _ in parse_table(text):
        if tid in field_value(fields, "src"):
            out.append({k: field_value(fields, k) for k, _, _ in fields})
    return out


def _watermark(d: Path) -> str | None:
    state = json.loads((d / "sync_state.json").read_text(encoding="utf-8"))
    return state.get("last_original_id")


def _make_instance(monkeypatch, tmp_path):
    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    for mod in (auto, translate, chain):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(auto.config, "simulate", False)
    monkeypatch.setattr(pwb, "argvu", CONF[:])
    monkeypatch.setattr(pwb, "info", lambda *args, **kwargs: None)
    monkeypatch.setattr(pwb, "_sites", {})

    state = SimpleNamespace(
        d=data,
        h=harness,
        w=wiki,
        mp=monkeypatch,
        paid=[],
        online=True,
        feed=[A, PREV],
        stages=[],
    )
    bootstrap.write_json(auto.STATE, {"source": auto.SOURCE, "last_original_id": PREV})

    def session_factory():
        items = [status(t, NAMES.get(t, "旧原文")) for t in state.feed]
        return FakeSession([page(items), page(items)])

    monkeypatch.setattr(auto, "make_session", session_factory)

    def fake_get_config(*args, **kwargs):
        if not state.online:
            raise FileNotFoundError("offline fixture without key")
        return OpenAIConfig("test-key", "fixture", "low")

    def fake_chat(prompt, *args, **kwargs):
        items = re.findall(r"(?m)^(\d+)\t([^\n]+)$", prompt)
        assert items, prompt[-180:]
        rev = {v: k for k, v in NAMES.items()}
        tids = [rev[j] for _, j in items]
        state.paid.append(tids)
        return "\n".join(f"{i}\t{WORDS[tid]}" for (i, _), tid in zip(items, tids))

    monkeypatch.setattr(translate, "get_config", fake_get_config)
    monkeypatch.setattr(translate, "chat", fake_chat)

    def fake_subprocess_run(args, **kwargs):
        assert args[:2] == [sys.executable, "-m"]
        assert args[2].startswith("src.nekoquote.")
        assert kwargs["env"]["NEKOQUOTE_LOCKED_DATA"] == str(data.resolve())
        name = args[2].rsplit(".", 1)[1]
        state.stages.append(name)
        err = ""
        with monkeypatch.context() as mp:
            mp.setenv("NEKOQUOTE_LOCKED_DATA", str(data.resolve()))
            try:
                rc = {
                    "translate": lambda: translate._run_translation() or 0,
                    "build": lambda: build.main(data) or 0,
                    "verify_rt": lambda: verify_rt.main(data),
                    "deploy": deploy.main,
                }[name]() or 0
            except OSError as exc:
                err = str(exc)
                rc = 1
        return SimpleNamespace(returncode=rc, stdout="", stderr=err)

    monkeypatch.setattr(chain, "subprocess", SimpleNamespace(run=fake_subprocess_run))
    return state


def _call(func) -> int | str:
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        try:
            return func() or 0
        except SystemExit as exc:
            return exc.code if isinstance(exc.code, int) else str(exc)


def _auto_main(monkeypatch) -> int | str:
    monkeypatch.setattr(pwb, "_sites", {})
    return _call(auto.main)


def _local_files(d: Path) -> dict[Path, bytes]:
    return {
        p.relative_to(d): p.read_bytes()
        for p in d.rglob("*")
        if p.is_file() and p.name != "state.lock"
    }


def _strip_a_translation(text: str, tid: str = A) -> str:
    rows = []
    for fields, _ in parse_table(text):
        if tid in field_value(fields, "src"):
            fields = [
                (n, q, r.partition(" · 译：")[0]) for n, q, r in fields if n != "t"
            ]
        rows.append({"fields": fields})
    return build.emit_table(rows).rstrip("\n")


def _change_wiki(state, title: str, text: str) -> None:
    assert state.w[title] != text
    state.w[title] = text
    state.h.revisions[title] = state.h.revisions.get(title, 0) + 1


def _seed_failed_backfill(state) -> None:
    """A 先以日文上线；配置可用后 A 补译与 B 同批已署名落盘但月表保存失败。"""
    d = state.d
    state.online = False
    assert _auto_main(state.mp) == 0
    a_online = _target_rows(state.w[O], A)[0]
    assert "t" not in a_online and CREDIT not in a_online["src"]

    state.online = True
    state.feed = [B, A, PREV]
    state.h.behavior["fail_titles_once"] = {O: ConnectionError("no commit")}
    rc = _auto_main(state.mp)
    assert rc != 0 and rc is not False
    assert (d / "chain_pending.json").exists()
    assert _watermark(d) == A
    zh = json.loads((d / "zh.json").read_text(encoding="utf-8"))
    assert zh[A]["zh"] == WORDS[A]
    assert zh[A]["provider"] == "openai" and zh[A]["model"] == "fixture"
    assert not _target_rows(state.w[O], B)
    assert state.paid == [[A, B]]


@pytest.mark.parametrize("lost", ["none", "base_file", "live_folder", "bad_manifest"])
def test_auto_rebuild_keeps_signed_backfill_identity_and_finishes(
    monkeypatch, tmp_path, lost
):
    state = _make_instance(monkeypatch, tmp_path)
    _seed_failed_backfill(state)
    d = state.d

    if lost == "base_file":
        (d / "lua_base" / "2026-09.lua").unlink()
    elif lost == "live_folder":
        (d / "lua_live").rename(d / "unavailable_live")
    elif lost == "bad_manifest":
        (d / "lua_base.complete").write_text("truncated", encoding="utf-8")
    assert bootstrap.needed() is (lost != "none")

    state.feed = [C, B, A, PREV]
    codes = [
        _auto_main(monkeypatch),
        _auto_main(monkeypatch),
        _call(pull_wiki.main),
        _call(lambda: verify_rt.main(d)),
        _call(deploy.main),
    ]
    assert codes == [0, 0, 0, 0, 0], codes

    assert _watermark(d) == C
    assert not (d / "chain_pending.json").exists()
    assert not (d / "month_moves.json").exists()
    assert bootstrap.needed() is False

    remote = {tid: _target_rows(state.w[O], tid) for tid in (A, B, C)}
    for tid, word in ((A, WORDS[A]), (B, WORDS[B]), (C, WORDS[C])):
        assert len(remote[tid]) == 1
        assert remote[tid][0].get("t") == word
        assert remote[tid][0]["src"].endswith(CREDIT)
    # 增量身份未被基线吞掉，后续补译仍由 tweets.json + zh.json 驱动。
    assert not ({A, B, C} & build.base_status_ids(d))
    cached = json.loads((d / "zh.json").read_text(encoding="utf-8"))[A]
    assert cached == {"zh": WORDS[A], "provider": "openai", "model": "fixture"}
    # A、B 的补译不重复请求模型，只为新到的 C 付费。
    assert state.paid == [[A, B], [C]]


def test_explicit_bootstrap_does_not_absorb_pending_backfill(monkeypatch, tmp_path):
    state = _make_instance(monkeypatch, tmp_path)
    _seed_failed_backfill(state)
    d = state.d
    assert not bootstrap.needed()

    # 显式 bootstrap 在基线健康时也不吞待发增量身份或清空 pending。
    bootstrap.run()
    assert not bootstrap.needed()
    assert A not in build.base_status_ids(d)
    assert (d / "chain_pending.json").exists()
    zh = json.loads((d / "zh.json").read_text(encoding="utf-8"))
    assert zh[A]["zh"] == WORDS[A]

    state.feed = [C, B, A, PREV]
    assert _auto_main(monkeypatch) == 0
    for tid, word in ((A, WORDS[A]), (B, WORDS[B]), (C, WORDS[C])):
        row = _target_rows(state.w[O], tid)[0]
        assert row.get("t") == word and row["src"].endswith(CREDIT)
    assert state.paid == [[A, B], [C]]


def test_manual_cleared_translation_not_resurrected_by_rebuild(monkeypatch, tmp_path):
    state = _make_instance(monkeypatch, tmp_path)
    # 首轮就带配置：A 已带译文与署名上线并进入 lua_live。
    assert _auto_main(monkeypatch) == 0
    assert _target_rows(state.w[O], A)[0].get("t") == WORDS[A]

    # 人工在 wiki 上删掉 A 的译文行与署名。
    entries = []
    for fields, _ in parse_table(state.w[O]):
        if A in field_value(fields, "src"):
            fields = [
                (n, q, r.partition(" · 译：")[0]) for n, q, r in fields if n != "t"
            ]
        entries.append({"fields": fields})
    _change_wiki(state, O, build.emit_table(entries).rstrip("\n"))
    (state.d / "lua_base.complete").write_text("{broken", encoding="utf-8")
    assert bootstrap.needed()

    before_files = {
        p.relative_to(state.d): p.read_bytes()
        for p in state.d.rglob("*")
        if p.is_file() and p.name != "state.lock"
    }
    before_wiki = dict(state.w)
    paid_before = list(state.paid)

    with pytest.raises(ValueError, match="人工删除|人工清空|pull_wiki"):
        bootstrap.run()

    after_files = {
        p.relative_to(state.d): p.read_bytes()
        for p in state.d.rglob("*")
        if p.is_file() and p.name != "state.lock"
    }
    assert after_files == before_files
    assert state.w == before_wiki
    assert "t" not in _target_rows(state.w[O], A)[0]
    assert state.paid == paid_before

    # 自动入口同样拒绝并保留现场，不清 pending、不推进水位。
    monkeypatch.setattr(pwb, "_sites", {})
    with pytest.raises((ValueError, SystemExit)):
        auto.main()
    assert "t" not in _target_rows(state.w[O], A)[0]
    assert _watermark(state.d) == A


def test_missing_live_and_no_pending_refuses_unprovable_backfill(monkeypatch, tmp_path):
    state = _make_instance(monkeypatch, tmp_path)
    _seed_failed_backfill(state)
    d = state.d
    shutil.rmtree(d / "lua_live")
    (d / "chain_pending.json").unlink()

    base_before = {p.name: p.read_bytes() for p in (d / "lua_base").glob("*.lua")}
    manifest_before = (d / "lua_base.complete").read_bytes()
    zh_before = (d / "zh.json").read_bytes()
    wiki_before = dict(state.w)
    with pytest.raises(ValueError, match="无法区分人工清空与待发补译"):
        bootstrap.run()

    assert {
        p.name: p.read_bytes() for p in (d / "lua_base").glob("*.lua")
    } == base_before
    assert (d / "lua_base.complete").read_bytes() == manifest_before
    assert (d / "zh.json").read_bytes() == zh_before
    assert not (d / "lua_live").exists()
    assert state.w == wiki_before
    assert state.paid == [[A, B]]


def test_manually_deleted_online_row_not_resurrected_by_rebuild(monkeypatch, tmp_path):
    state = _make_instance(monkeypatch, tmp_path)
    state.online = False
    assert _auto_main(monkeypatch) == 0
    assert _target_rows(state.w[O], A)

    # 人工从 wiki 删掉整条已上线增量；本地 tweets.json/zh.json 仍在。
    entries = [
        {"fields": fields}
        for fields, _ in parse_table(state.w[O])
        if A not in field_value(fields, "src")
    ]
    _change_wiki(state, O, build.emit_table(entries).rstrip("\n"))
    (state.d / "lua_base.complete").write_text("{broken", encoding="utf-8")

    with pytest.raises(ValueError, match="人工删推|复活"):
        bootstrap.run()
    assert not _target_rows(state.w[O], A)
    assert bootstrap.needed()


def test_pure_fresh_environment_bootstrap_keeps_manifest_and_no_backlog(
    monkeypatch, tmp_path
):
    state = _make_instance(monkeypatch, tmp_path)
    d = state.d
    for name in ("lua_base", "lua_live", "lua"):
        if (d / name).exists():
            shutil.rmtree(d / name)
    for name in (
        "lua_base.complete",
        "tweets.json",
        "zh.json",
        "main.lua",
        "sync_state.json",
        "chain_pending.json",
    ):
        (d / name).unlink(missing_ok=True)
    state.w.pop(O, None)
    state.w.pop(D_DOC, None)
    assert bootstrap.needed()

    # 播种取时间线最大原创 B；本轮不因重建吃存量也不请求翻译。
    state.feed = [B, A, PREV]
    saved_pages = list(state.h.saved)
    with (
        contextlib.redirect_stdout(io.StringIO()),
        contextlib.redirect_stderr(io.StringIO()),
    ):
        monkeypatch.setattr(pwb, "_sites", {})
        auto.main()

    assert bootstrap.needed() is False
    assert (d / "lua_base" / "2026-09.lua").is_file()
    assert (d / "lua_live" / "2026-09.lua").is_file()
    assert S in state.w and not _target_rows(state.w[S], A)
    seeded = json.loads((d / "sync_state.json").read_text(encoding="utf-8"))
    assert seeded == {"source": auto.SOURCE, "last_original_id": B}
    tw = json.loads((d / "tweets.json").read_text(encoding="utf-8"))
    assert B not in tw
    assert state.paid == []
    assert state.h.saved == saved_pages


@pytest.mark.parametrize("mode", ["clear_t", "delete_row"])
def test_unrelated_pending_does_not_prove_cleared_or_deleted_a_online(
    monkeypatch, tmp_path, mode
):
    """A 曾带译文上线，人工清译文/删整行且 live 丢失，另有 B 在途也不得复活 A。"""
    state = _make_instance(monkeypatch, tmp_path)
    d = state.d
    assert _auto_main(monkeypatch) == 0
    assert _target_rows(state.w[O], A)[0].get("t") == WORDS[A]

    if mode == "clear_t":
        _change_wiki(state, O, _strip_a_translation(state.w[O]))
    else:
        kept = [
            {"fields": fields}
            for fields, _ in parse_table(state.w[O])
            if A not in field_value(fields, "src")
        ]
        _change_wiki(state, O, build.emit_table(kept).rstrip("\n"))

    # 无关新 B 入库形成只含 B 的 pending（A 不在 pending ids 中）。
    state.feed = [B, A, PREV]
    assert _auto_main(monkeypatch) != 0
    pending_info = json.loads((d / "chain_pending.json").read_text(encoding="utf-8"))
    assert pending_info["ids"] == [B]
    assert not _target_rows(state.w[O], B)
    shutil.rmtree(d / "lua_live")
    assert bootstrap.needed()

    before_files = _local_files(d)
    before_wiki = dict(state.w)
    paid_before = list(state.paid)

    with pytest.raises(ValueError, match="人工删|人工清空|无法区分|pull_wiki|核对线上"):
        bootstrap.run()

    assert _local_files(d) == before_files
    assert state.w == before_wiki
    assert not (d / "lua_live").exists()
    assert _watermark(d) == A
    assert state.paid == paid_before

    monkeypatch.setattr(pwb, "_sites", {})
    with pytest.raises((ValueError, SystemExit)):
        auto.main()
    assert _target_rows(state.w[O], A) == (
        [] if mode == "delete_row" else _target_rows(before_wiki[O], A)
    )
    assert _watermark(d) == A
    assert (d / "chain_pending.json").is_file()


def test_legacy_intent_without_baseline_evidence_refuses_live_loss(
    monkeypatch, tmp_path
):
    """旧格式 deploy_intents.json 只有目标稿、无事前基线证据：live 丢失时拒绝猜测。"""
    state = _make_instance(monkeypatch, tmp_path)
    _seed_failed_backfill(state)
    d = state.d
    shutil.rmtree(d / "lua_live")
    raw = json.loads((d / "deploy_intents.json").read_text(encoding="utf-8"))
    assert raw["months"]
    (d / "deploy_intents.json").write_text(
        json.dumps({"version": 1, "months": raw["months"]}, ensure_ascii=False),
        encoding="utf-8",
    )

    before_files = _local_files(d)
    before_wiki = dict(state.w)
    with pytest.raises(ValueError, match="无法区分人工清空与待发补译"):
        bootstrap.run()
    assert _local_files(d) == before_files
    assert state.w == before_wiki
    assert _watermark(d) == A
    assert (d / "chain_pending.json").is_file()


@pytest.mark.parametrize("lost", ["base_file", "live_folder", "bad_manifest"])
def test_untranslated_a_rebuilds_before_config_and_backfills_later(
    monkeypatch, tmp_path, lost
):
    """未翻译 A 上线后先重建基线，A 不进 lua_base；开配置后正常补译且带署名。"""
    state = _make_instance(monkeypatch, tmp_path)
    d = state.d
    state.online = False
    assert _auto_main(monkeypatch) == 0
    assert "t" not in _target_rows(state.w[O], A)[0]
    assert A not in build.base_status_ids(d)

    if lost == "base_file":
        (d / "lua_base" / "2026-09.lua").unlink()
    elif lost == "live_folder":
        (d / "lua_live").rename(d / "unavailable_live")
    else:
        (d / "lua_base.complete").write_text("truncated", encoding="utf-8")
    assert bootstrap.needed()

    # 配置仍不可用：重建及自动续跑均成功，A 不被基线吞掉也不请求翻译。
    assert _auto_main(monkeypatch) == 0
    assert bootstrap.needed() is False
    assert A not in build.base_status_ids(d)
    assert "t" not in _target_rows(state.w[O], A)[0]
    assert _watermark(d) == A and not (d / "chain_pending.json").exists()
    assert state.paid == []

    # 开启配置后 A 的补译与 B 一并上线，A 不被重复请求或重复收录。
    state.online = True
    state.feed = [B, A, PREV]
    assert _auto_main(monkeypatch) == 0
    for tid in (A, B):
        row = _target_rows(state.w[O], tid)[0]
        assert row.get("t") == WORDS[tid] and row["src"].endswith(CREDIT)
    assert A not in build.base_status_ids(d)
    assert state.paid == [[A, B]]


def test_tombstone_kept_out_of_base_and_not_resurrected_after_rebuild(
    monkeypatch, tmp_path
):
    """pull_wiki 已记 zh_deleted 墓碑后，即使 live 丢失且有 B 在途也不复活、不入基线。"""
    state = _make_instance(monkeypatch, tmp_path)
    d = state.d
    assert _auto_main(monkeypatch) == 0
    _change_wiki(state, O, _strip_a_translation(state.w[O]))
    assert _call(pull_wiki.main) == 0
    zh = json.loads((d / "zh.json").read_text(encoding="utf-8"))
    assert zh[A].get("zh_deleted") is True and "zh" not in zh[A]

    # 本地另有已译好但未发的 B 批次，模拟无关 pending 在途。
    tw = json.loads((d / "tweets.json").read_text(encoding="utf-8"))
    nq_state.store_batch(d / "tweets.json", tw, {B: NAMES[B]}, auto.SOURCE)
    zh[B] = {"zh": WORDS[B], "provider": "kimi", "model": "fixture"}
    nq_state.write_json(d / "zh.json", zh)
    shutil.rmtree(d / "lua_live")
    assert bootstrap.needed()

    paid_before = list(state.paid)
    bootstrap.run()
    assert bootstrap.needed() is False
    assert A not in build.base_status_ids(d)
    assert "t" not in _target_rows(state.w[O], A)[0]
    assert CREDIT not in _target_rows(state.w[O], A)[0]["src"]
    zh_after = json.loads((d / "zh.json").read_text(encoding="utf-8"))
    assert zh_after[A] == zh[A]

    state.online = True
    state.feed = [B, A, PREV]
    assert _auto_main(monkeypatch) == 0
    row_a = _target_rows(state.w[O], A)[0]
    assert "t" not in row_a and CREDIT not in row_a["src"]
    assert _target_rows(state.w[O], B)[0].get("t") == WORDS[B]
    later_paid = [tid for batch in state.paid[len(paid_before) :] for tid in batch]
    assert A not in later_paid


def test_receipts_intent_baseline_evidence_lifecycle(tmp_path):
    """意图接口不变；基线优先回执否则 lua_live，discard 同步清理且兼容旧文件。"""
    d = tmp_path
    (d / "lua_live").mkdir()
    (d / "lua_live" / "2026-10.lua").write_text("live-oct\n", encoding="utf-8")
    receipts.record_intent(d, "2026-10", "intent-1")
    assert receipts.load_intents(d) == {"2026-10": "intent-1"}
    assert receipts.load_intent_baselines(d) == {"2026-10": "live-oct\n"}

    receipts.record(d, "2026-10", "receipt-oct")
    receipts.record_intent(d, "2026-10", "intent-2")
    assert receipts.load_intent_baselines(d)["2026-10"] == "receipt-oct"

    receipts.record_intent(d, "2026-09", "intent-sep")
    receipts.discard_intent(d, "2026-10")
    assert receipts.load_intents(d) == {"2026-09": "intent-sep"}
    assert receipts.load_intent_baselines(d) == {"2026-09": None}

    receipts.discard(d, "2026-09")
    assert not receipts.intent_path(d).exists()

    # 旧版仅含 version/months 的文件可读，无意图基线证据。
    receipts.intent_path(d).write_text(
        json.dumps({"version": 1, "months": {"2026-10": "legacy"}}),
        encoding="utf-8",
    )
    assert receipts.load_intents(d) == {"2026-10": "legacy"}
    assert receipts.load_intent_baselines(d) == {}
    receipts.discard_intent(d, "2026-10")
    assert not receipts.intent_path(d).exists()


@pytest.mark.parametrize("tamper", [False, True])
def test_q_backfill_intent_evidence_matches_local_pending(
    monkeypatch, tmp_path, tamper
):
    """q 补译在 live 丢失时凭当前月意图恢复；意图与本地待发值不一致即拒绝。"""
    state = _make_instance(monkeypatch, tmp_path)
    d = state.d
    qid = "4567890"
    tw = {
        A: {"text": NAMES[A], "author": "nezumiironyanko", "reply_to": qid},
        qid: {"text": "@fan 提问原文", "author": "fan"},
        B: {"text": NAMES[B], "author": "nezumiironyanko"},
    }
    nq_state.write_json(d / "tweets.json", tw)
    nq_state.write_json(auto.STATE, {"source": auto.SOURCE, "last_original_id": A})
    build.main(d)
    assert _call(deploy.main) == 0

    zh = {qid: {"qzh": "提问译文"}}
    nq_state.write_json(d / "zh.json", zh)
    nq_state.mark_pending(d / "chain_pending.json", {"ids": [B]})
    build.main(d)

    state.h.behavior["fail_titles_once"] = {O: ConnectionError("no commit")}
    with pytest.raises(ConnectionError, match="no commit"):
        deploy.main()
    assert "2026-10" in receipts.load_intents(d)
    assert receipts.load_intent_baselines(d)["2026-10"] is not None
    shutil.rmtree(d / "lua_live")
    assert bootstrap.needed()

    if tamper:
        zh[qid]["qzh"] = "本地后来改过的补译"
        nq_state.write_json(d / "zh.json", zh)
        before_files = _local_files(d)
        with pytest.raises(ValueError, match="无法区分人工清空与待发补译"):
            bootstrap.run()
        assert _local_files(d) == before_files
        assert not (d / "lua_live").exists()
        assert (d / "chain_pending.json").is_file()
        return

    bootstrap.run()
    assert bootstrap.needed() is False
    assert A not in build.base_status_ids(d)
    build.main(d)
    rows = [
        r for r in _target_rows((d / "lua/2026-10.lua").read_text(encoding="utf-8"), A)
    ]
    assert len(rows) == 1 and rows[0].get("q") == "提问译文"
    assert (d / "chain_pending.json").is_file()
