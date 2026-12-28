"""跨月迁移中断后的冻结批次恢复优先于翻译（F07，离线）。"""

import contextlib
import io
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_nekoquote_fxtwitter import FakeSession
from test_nekoquote_pull_wiki import (
    OCT_DOC,
    OCT_TITLE,
    SEP_TITLE,
    TID,
    TID2,
    make_world,
)

from src.nekoquote import (
    bootstrap,
    build,
    chain,
    deploy,
    merge,
    pull_wiki,
    resume,
    state,
    translate,
    verify_rt,
)
from src.nekoquote.llm import OpenAIConfig
from src.nekoquote.lua_table import field_value, parse_table
from src.scripts import re0_nekoquote as auto

A = TID
B = TID2
PREV = str(int(A) - 1)
NAMES = {A: "甲原文", B: "乙原文"}
WORDS = {A: "贝阿托莉丝", B: "乙译"}
BACKUP_NAME = ".move-resume-backup"


def _table(*rows: tuple[str, str]) -> str:
    entries = [{"fields": [("src", '"', date), ("jt", '"', jt)]} for date, jt in rows]
    return build.emit_table(entries).rstrip("\n")


def _load(data: Path, name: str):
    return json.loads((data / name).read_text(encoding="utf-8"))


def _lua_files(data: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted((data / "lua").glob("*.lua"))}


def _rows(wiki: dict[str, str], title: str) -> list[dict]:
    return [
        {k: field_value(f, k) for k, _q, _v in f}
        for f, _ in parse_table(wiki.get(title, ""))
    ]


def _target_rows(wiki: dict[str, str], tid: str) -> list[dict]:
    return [
        row
        for title in (SEP_TITLE, OCT_TITLE)
        for row in _rows(wiki, title)
        if f"/status/{tid}" in row.get("src", "")
    ]


def _moved_pages(wiki: dict[str, str]) -> list[str]:
    return [
        title for title in (SEP_TITLE, OCT_TITLE) if "跨月样例" in wiki.get(title, "")
    ]


def _instance(
    monkeypatch, tmp_path, *, online=False, sep_rows=(("2026-10-03", "跨月样例"),)
):
    d, h, w = make_world(monkeypatch, tmp_path, {}, {})
    w[SEP_TITLE] = _table(*sep_rows)
    w[OCT_TITLE] = _table(("2026-10-02", "十月基线"))
    h.revisions[SEP_TITLE] = h.revisions.get(SEP_TITLE, 1) + 1
    h.revisions[OCT_TITLE] = h.revisions.get(OCT_TITLE, 1) + 1
    w.pop(OCT_DOC, None)
    h.revisions.pop(OCT_DOC, None)
    bootstrap.main()
    assert not bootstrap.needed()

    monkeypatch.setattr(auto, "DATA", d)
    monkeypatch.setattr(translate, "DATA", d)
    monkeypatch.setattr(chain, "DATA", d)
    monkeypatch.setattr(auto, "STATE", d / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", d / "chain_pending.json")
    monkeypatch.setattr(merge, "DATA", d)
    monkeypatch.setattr(merge, "PENDING", d / "chain_pending.json")
    monkeypatch.setattr(auto, "script_args", lambda: None)
    monkeypatch.setattr(auto.config, "simulate", False)
    state.write_json(auto.STATE, {"source": auto.SOURCE, "last_original_id": PREV})

    x = SimpleNamespace(
        d=d,
        h=h,
        w=w,
        online=online,
        feed=[A, PREV],
        stages=[],
        paid=[],
    )
    monkeypatch.setattr(auto, "make_session", lambda: FakeSession([]))

    def fake_fetch(_session, *, stop_id=None, **_kw):
        found = {
            t: NAMES[t]
            for t in x.feed
            if t in NAMES and (stop_id is None or int(t) > int(stop_id))
        }
        newest = str(max([int(stop_id or 0), *[int(t) for t in x.feed]]))
        return found, newest

    monkeypatch.setattr(auto, "fetch_quotes", fake_fetch)

    def get_config(*_a, **_k):
        if not x.online:
            raise FileNotFoundError("fixture offline")
        return OpenAIConfig("test-key", "fixture", "low")

    by_text = {NAMES[t]: WORDS[t] for t in NAMES}

    def chat(prompt, *_a, **_kw):
        items = re.findall(r"(?m)^(\d+)\t([^\n]+)$", prompt)
        assert items and all(j in by_text for _i, j in items), prompt[-200:]
        x.paid.append([j for _i, j in items])
        return "\n".join(f"{i}\t{by_text[j]}" for i, j in items)

    monkeypatch.setattr(translate, "get_config", get_config)
    monkeypatch.setattr(translate, "chat", chat)

    def run_stage(args, **kw):
        assert args[:2] == [sys.executable, "-m"]
        assert args[2].startswith("src.nekoquote.")
        name = args[2].rsplit(".", 1)[1]
        assert kw["env"]["NEKOQUOTE_LOCKED_DATA"] == str(d.resolve())
        x.stages.append(name)
        err = ""
        rc = 0
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("NEKOQUOTE_LOCKED_DATA", str(d.resolve()))
            try:
                rc = {
                    "translate": translate._run_translation,
                    "build": lambda: build.main(d),
                    "verify_rt": lambda: verify_rt.main(d),
                    "deploy": deploy.main,
                }[name]() or 0
            except (OSError, ConnectionError) as exc:
                rc = 1
                err = str(exc)
        return SimpleNamespace(returncode=rc, stdout="", stderr=err)

    monkeypatch.setattr(chain, "subprocess", SimpleNamespace(run=run_stage))
    return x


def _trip_offline(x, monkeypatch):
    original = deploy._readback

    def readback(site, title):
        if title == OCT_TITLE and title in x.h.saved:
            raise ConnectionError("lost readback after copy")
        return original(site, title)

    with monkeypatch.context() as mp:
        mp.setattr(deploy, "_readback", readback)
        with (
            contextlib.redirect_stdout(io.StringIO()),
            pytest.raises(SystemExit),
        ):
            auto.main()
    assert (x.d / "month_moves.json").exists()
    assert (x.d / "chain_pending.json").exists()
    assert _moved_pages(x.w) == [SEP_TITLE, OCT_TITLE]


def _contaminate_f07_backfill(x):
    """复现旧坏链：未决迁移期间开启配置后 translate+build 改写冻结输入。"""
    x.online = True
    translate._run_translation()
    build.main(x.d)
    assert _load(x.d, "zh.json")[A]["zh"] == WORDS[A]
    assert verify_rt.main(x.d) == 1
    assert deploy.main() == 1
    assert pull_wiki.main() == 1
    assert (x.d / "month_moves.json").exists()


def _assert_recovered_clean(x):
    d, w = x.d, x.w
    assert not (d / "month_moves.json").exists()
    assert not (d / "chain_pending.json").exists()
    assert _moved_pages(w) == [OCT_TITLE]
    assert OCT_DOC in w and "NekoQuoteDoc" in w[OCT_DOC]
    row_a = _target_rows(w, A)
    assert len(row_a) == 1 and row_a[0].get("t") == WORDS[A]
    assert "OpenAI fixture" in row_a[0]["src"]
    assert _target_rows(w, B)[0].get("t") == WORDS[B]


@pytest.mark.parametrize("online_retry", [True, False])
def test_auto_enable_or_switch_recovers_move_before_translate(
    monkeypatch, tmp_path, online_retry
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    x.online = online_retry
    x.feed = [B, A, PREV]
    x.stages.clear()

    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()

    assert x.stages[0] == "deploy"
    assert x.stages.index("deploy") < x.stages.index("translate")
    assert not (x.d / "month_moves.json").exists()
    assert _moved_pages(x.w) == [OCT_TITLE]
    if not online_retry:
        # 无配置时恢复只发布日文原稿，不为 A 付费；随后开启配置进全链补译。
        assert x.paid == []
        assert _target_rows(x.w, A)[0].get("t") is None
        x.online = True
        with contextlib.redirect_stdout(io.StringIO()):
            chain.run_chain()
        x.feed = [B, A, PREV]
        with contextlib.redirect_stdout(io.StringIO()):
            auto.main()
    else:
        with contextlib.redirect_stdout(io.StringIO()):
            auto.main()
    _assert_recovered_clean(x)
    assert _load(x.d, "sync_state.json")["last_original_id"] == B
    assert sum(1 for c in x.paid if NAMES[A] in c) == 1
    w_after = x.w.copy()
    h_saved = len(x.h.saved)
    x.paid.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        assert pull_wiki.main() == 0
        assert deploy.main() == 0
        auto.main()
    assert x.w == w_after and len(x.h.saved) == h_saved and x.paid == []


def test_run_chain_non_full_stages_keep_original_contract(monkeypatch, tmp_path):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    x.stages.clear()
    w_before = x.w.copy()

    chain.run_chain(stages=("build", "verify_rt"))

    assert x.stages == ["build", "verify_rt"]
    assert (x.d / "month_moves.json").exists()
    assert x.w == w_before


@pytest.mark.parametrize("entry", ["chain", "auto", "merge"])
def test_f07_contaminated_backfill_recovers_without_repay_or_loss(
    monkeypatch, tmp_path, entry
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_zh_rec = _load(d, "zh.json")[A]

    with contextlib.redirect_stdout(io.StringIO()):
        if entry == "chain":
            chain.run_chain()
            # chain 不替调用方清 pending 标记；迁移记录由真实 deploy 收尾核销。
            assert not (d / "month_moves.json").exists()
            assert (d / "chain_pending.json").exists()
            assert _load(d, "zh.json")[A] == orig_zh_rec
            x.feed = [B, A, PREV]
            auto.main()
        elif entry == "auto":
            x.feed = [B, A, PREV]
            auto.main()
        else:
            export = tmp_path / "export"
            export.mkdir()
            (export / "messages.json").write_text(
                json.dumps(
                    [
                        {
                            "content": f"{NAMES[B]}\n[Link](https://x.com/nezumiironyanko/status/{B})"
                        }
                    ]
                ),
                encoding="utf-8",
            )
            watermark_before = _load(d, "sync_state.json")
            merge.main([str(export)])
            assert _load(d, "sync_state.json") == watermark_before
            x.feed = [B, A, PREV]

    _assert_recovered_clean(x)
    saved_zh = _load(d, "zh.json")[A]
    assert saved_zh["zh"] == orig_zh_rec["zh"]
    assert saved_zh["provider"] == orig_zh_rec["provider"]
    assert saved_zh["model"] == orig_zh_rec["model"]
    # 本地补译原样保留：A 的原文全程只付费送译一次，恢复不重复调用模型。
    assert sum(1 for c in x.paid if NAMES[A] in c) == 1

    w_done = x.w.copy()
    saved_len = len(x.h.saved)
    paid_count = len(x.paid)
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()
        auto.main()
        assert pull_wiki.main() == 0
        assert deploy.main() == 0
    assert x.w == w_done and len(x.h.saved) == saved_len
    assert len(x.paid) == paid_count


def test_failed_frozen_deploy_restores_backfills_and_stops_before_translate(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_zh_bytes = (d / "zh.json").read_bytes()
    orig_lua = _lua_files(d)
    original = deploy._readback
    failing = {"on": True}

    def readback(site, title):
        if failing["on"] and title == OCT_TITLE:
            raise ConnectionError("readback still unavailable")
        return original(site, title)

    monkeypatch.setattr(deploy, "_readback", readback)
    x.stages.clear()
    with pytest.raises(SystemExit, match="nekoquote.deploy 失败"):
        chain.run_chain()

    assert x.stages == ["deploy"]
    assert (d / "month_moves.json").exists()
    assert (d / "chain_pending.json").exists()
    assert (d / "zh.json").read_bytes() == orig_zh_bytes
    assert _lua_files(d) == orig_lua
    assert not (d / BACKUP_NAME).exists()

    failing["on"] = False
    x.stages.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        chain.run_chain()
        x.feed = [B, A, PREV]
        auto.main()
    _assert_recovered_clean(x)
    assert x.stages[0] == "deploy"
    assert sum(1 for c in x.paid if NAMES[A] in c) == 1


def test_hard_interrupt_during_staging_recovers_backup_on_next_entry(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_rec = _load(d, "zh.json")[A]

    with monkeypatch.context() as mp:
        mp.setattr(resume, "_restore", lambda _data: None)
        with resume.frozen_move_inputs(d) as staged:
            assert staged is True
            assert _load(d, "zh.json").get(A, {}).get("zh") is None

    assert (d / BACKUP_NAME).exists()
    assert _load(d, "zh.json").get(A, {}).get("zh") is None

    with contextlib.redirect_stdout(io.StringIO()):
        chain.run_chain()
    assert not (d / BACKUP_NAME).exists()
    assert _load(d, "zh.json")[A]["zh"] == WORDS[A]
    assert not (d / "month_moves.json").exists()
    # chain.run_chain 不盲删 pending；下一次自动入口确认后清除。
    assert (d / "chain_pending.json").exists()
    assert _target_rows(x.w, A)[0].get("t") == WORDS[A]
    assert sum(1 for c in x.paid if NAMES[A] in c) == 1
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()
    assert not (d / "chain_pending.json").exists()
    assert _load(d, "zh.json")[A]["model"] == orig_rec["model"]


def test_human_drift_with_pending_move_stops_without_translate_or_overwrite(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    d = x.d
    tw = _load(d, "tweets.json")
    tw[A]["text"] = "人工改写原文"
    state.write_json(d / "tweets.json", tw)
    x.online = True
    x.stages.clear()

    with pytest.raises(SystemExit):
        chain.run_chain()

    assert x.stages == ["deploy"]
    assert x.paid == []
    assert (d / "month_moves.json").exists()
    assert (d / "chain_pending.json").exists()


def test_human_online_drift_and_contaminated_backfill_not_overwritten(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_zh_bytes = (d / "zh.json").read_bytes()
    x.w[OCT_TITLE] = x.w[OCT_TITLE].replace("十月基线", "人工线上订正")
    x.h.revisions[OCT_TITLE] += 1
    x.stages.clear()

    with pytest.raises(SystemExit):
        chain.run_chain()

    assert x.stages == ["deploy"]
    assert "人工线上订正" in x.w[OCT_TITLE]
    assert (d / "zh.json").read_bytes() == orig_zh_bytes
    assert (d / "month_moves.json").exists()
    assert (d / "chain_pending.json").exists()


def test_contaminated_backfill_plus_local_input_drift_not_stripped_on_disk(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_zh_bytes = (d / "zh.json").read_bytes()
    tw = _load(d, "tweets.json")
    tw[A]["text"] = "本地人工改动后的原文"
    state.write_json(d / "tweets.json", tw)
    x.stages.clear()

    with pytest.raises(SystemExit):
        chain.run_chain()

    assert x.stages == ["deploy"]
    assert (d / "zh.json").read_bytes() == orig_zh_bytes
    assert _load(d, "zh.json")[A]["zh"] == WORDS[A]
    assert (d / "month_moves.json").exists()


def _snowflake(year: int, month: int, day: int) -> str:
    dt = datetime(year, month, day, 12, tzinfo=build.JST)
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def _final_row(tid: str, t: str | None = None, q: str | None = None) -> dict:
    fields = [
        (
            "src",
            '"',
            f"2026-10-01 [https://x.com/nezumiironyanko/status/{tid} 原推]",
        )
    ]
    if q is not None:
        fields.append(("q", '"', q))
    if t is not None:
        fields.append(("t", '"', t))
    return {"fields": fields}


def _signed(**kw) -> dict:
    return {"provider": "kimi", "model": "K3", **kw}


def test_unrelated_deployed_translation_and_contaminated_backfill_recover(
    monkeypatch, tmp_path
):
    x = _instance(
        monkeypatch,
        tmp_path,
        online=True,
        sep_rows=(("2026-09-03", "跨月样例"),),
    )
    d = x.d
    u_tid = _snowflake(2026, 11, 5)
    u_title = "Module:NekoQuote/2026-11"
    # 先用真实全链上线无关月 raw 译文（进入 lua_live 与 zh.json 缓存）
    orig_chat, orig_fetch = translate.chat, auto.fetch_quotes
    monkeypatch.setattr(
        translate,
        "chat",
        lambda prompt, *_a, **_kw: "\n".join(
            f"{i}\t十一月译文" for i, _j in re.findall(r"(?m)^(\d+)\t([^\n]+)$", prompt)
        ),
    )
    monkeypatch.setattr(
        auto,
        "fetch_quotes",
        lambda *_a, **_kw: ({u_tid: "十一月原文"}, u_tid),
    )
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()
    assert "十一月译文" in x.w[u_title]
    monkeypatch.setattr(translate, "chat", orig_chat)
    monkeypatch.setattr(auto, "fetch_quotes", orig_fetch)

    # 在无关月已上线后引入跨月归属变化：同一行字段在 SEP 基线/快照/线上同步改日期
    old_sep = (d / "lua_base/2026-09.lua").read_text(encoding="utf-8")
    new_sep = old_sep.replace("2026-09-03", "2026-10-03")
    assert new_sep != old_sep
    (d / "lua_base/2026-09.lua").write_text(new_sep, encoding="utf-8")
    (d / "lua_live/2026-09.lua").write_text(new_sep, encoding="utf-8")
    x.w[SEP_TITLE] = new_sep.rstrip("\n")
    x.h.revisions[SEP_TITLE] += 1
    bootstrap.write_complete(d / "lua_base", d / "lua_base.complete")
    assert not bootstrap.needed(d)

    state.write_json(auto.STATE, {"source": auto.SOURCE, "last_original_id": PREV})
    x.feed = [A, PREV]
    x.paid.clear()
    x.h.saved.clear()
    x.online = False
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    orig_u = _load(d, "zh.json")[u_tid]

    x.online = True
    x.feed = [B, A, PREV]
    x.stages.clear()
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()

    assert _load(d, "zh.json")[u_tid] == orig_u
    assert "十一月译文" in x.w[u_title]
    assert _moved_pages(x.w) == [OCT_TITLE]
    row_a = _target_rows(x.w, A)
    assert len(row_a) == 1 and row_a[0].get("t") == WORDS[A]
    assert not (d / "month_moves.json").exists()
    assert not (d / "chain_pending.json").exists()
    assert not (d / BACKUP_NAME).exists()

    w_done = x.w.copy()
    n_saved = len(x.h.saved)
    with contextlib.redirect_stdout(io.StringIO()):
        assert pull_wiki.main() == 0
        assert deploy.main() == 0
        auto.main()
    assert x.w == w_done and len(x.h.saved) == n_saved


def test_candidate_strips_only_signed_backfill_with_untranslated_final_rows(
    tmp_path,
):
    d = tmp_path
    t_missing = "100000000000000001"
    t_done = "100000000000000002"
    unsigned_tid = "100000000000000003"
    body_only_owner = "100000000000000005"
    c_no_q = "100000000000000011"
    c_has_q = "100000000000000012"
    c_half_a = "100000000000000013"
    c_half_b = "100000000000000014"
    q_no_q, q_has_q, q_no_child, q_half = (
        "200000000000000001",
        "200000000000000002",
        "200000000000000003",
        "200000000000000004",
    )
    final_rows = [
        _final_row(t_missing),
        _final_row(t_done, t="已有正文"),
        _final_row(unsigned_tid),
        _final_row(body_only_owner),
        _final_row(c_no_q),
        _final_row(c_has_q, q="已有问译"),
        _final_row(c_half_a),
        _final_row(c_half_b, q="半有问译"),
    ]
    saved = {
        "before": {},
        "final": {"2026-10": build.emit_table(final_rows)},
    }
    state.write_json(
        d / "tweets.json",
        {
            c_no_q: {
                "text": "c1",
                "author": "nezumiironyanko",
                "reply_to": q_no_q,
            },
            c_has_q: {
                "text": "c2",
                "author": "nezumiironyanko",
                "reply_to": q_has_q,
            },
            "999999999999999999": {
                "text": "outside",
                "author": "nezumiironyanko",
                "reply_to": q_no_child,
            },
            c_half_a: {
                "text": "c3",
                "author": "nezumiironyanko",
                "reply_to": q_half,
            },
            c_half_b: {
                "text": "c4",
                "author": "nezumiironyanko",
                "reply_to": q_half,
            },
        },
    )
    unrelated_key = "100000000000000099"
    orig = {
        t_missing: _signed(zh="补译正文"),
        t_done: _signed(zh="已有正文的归一值"),
        unsigned_tid: {"zh": "人工无署名译文"},
        unrelated_key: _signed(zh="无关月正文", qzh="无关月问译"),
        q_no_q: _signed(qzh="无值问译"),
        q_has_q: _signed(qzh="已有值问译", zh="不在final正文不受影响"),
        q_no_child: _signed(qzh="无子行问译"),
        q_half: _signed(qzh="半有值问译"),
        body_only_owner: _signed(zh="剥正文", qzh="留问译"),
    }

    out = resume._candidate_stripped_zh(d, saved, orig)

    assert out[t_missing] == {}
    assert out[t_done] == orig[t_done]
    assert out[unsigned_tid] == orig[unsigned_tid]
    assert out[unrelated_key] == orig[unrelated_key]
    assert out[q_no_q] == {}
    assert out[q_has_q] == orig[q_has_q]
    assert out[q_no_child] == orig[q_no_child]
    assert out[q_half] == orig[q_half]
    # 只剥 zh 时保留 qzh 及署名元数据
    assert out[body_only_owner] == {"qzh": "留问译", "provider": "kimi", "model": "K3"}


def _pretranslated_b(x):
    d = x.d
    tw = _load(d, "tweets.json")
    tw[B] = {"text": NAMES[B], "author": "nezumiironyanko"}
    state.write_json(d / "tweets.json", tw)
    zh = _load(d, "zh.json")
    zh[B] = _signed(zh="贝阿托莉丝")
    state.write_json(d / "zh.json", zh)


def test_clean_move_with_unrelated_cache_and_f06_zh_does_not_stage(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _pretranslated_b(x)
    _trip_offline(x, monkeypatch)
    d = x.d
    zh = _load(d, "zh.json")
    unrelated = "100000000000000099"
    zh[unrelated] = _signed(zh="无关缓存正文", qzh="无关缓存问译")
    zh[B]["zh"] = "贝阿托莉丝"  # final 已有 t 的译文保持原样，不剔除也不触发换入
    state.write_json(d / "zh.json", zh)

    calls = []
    real_stage = resume._stage_frozen_inputs

    def spy_stage(*args, **kwargs):
        calls.append(1)
        return real_stage(*args, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(resume, "_stage_frozen_inputs", spy_stage)
        with contextlib.redirect_stdout(io.StringIO()):
            chain.run_chain()

    assert calls == []
    assert not (d / "month_moves.json").exists()
    assert not (d / BACKUP_NAME).exists()
    after = _load(d, "zh.json")
    assert after[unrelated] == zh[unrelated]
    assert after[B]["zh"] == "贝阿托莉丝"


def test_f06_online_normalization_kept_with_contaminated_backfill(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _pretranslated_b(x)
    _trip_offline(x, monkeypatch)
    replay = verify_rt.translation_rules()
    normalized = replay(x.w[OCT_TITLE])
    assert "碧翠丝" in normalized
    x.w[OCT_TITLE] = normalized
    x.h.revisions[OCT_TITLE] += 1
    _contaminate_f07_backfill(x)

    x.online = True
    x.feed = [B, A, PREV]
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()

    d = x.d
    assert not (d / "month_moves.json").exists()
    assert not (d / "chain_pending.json").exists()
    assert not (d / BACKUP_NAME).exists()
    assert _moved_pages(x.w) == [OCT_TITLE]
    row_b = _target_rows(x.w, B)
    assert len(row_b) == 1 and row_b[0].get("t") == "碧翠丝"
    row_a = _target_rows(x.w, A)
    assert len(row_a) == 1 and row_a[0].get("t") == WORDS[A]
    assert _load(d, "zh.json")[B]["zh"] == "碧翠丝"
    assert sum(1 for c in x.paid if NAMES[A] in c) == 1

    w_done = x.w.copy()
    n_saved = len(x.h.saved)
    paid_n = len(x.paid)
    with contextlib.redirect_stdout(io.StringIO()):
        assert pull_wiki.main() == 0
        assert deploy.main() == 0
        auto.main()
    assert x.w == w_done and len(x.h.saved) == n_saved and len(x.paid) == paid_n


def _hard_kill_frozen_swap(x, monkeypatch) -> bytes:
    d = x.d
    orig_zh_bytes = (d / "zh.json").read_bytes()
    with monkeypatch.context() as mp:
        mp.setattr(resume, "_restore", lambda _data: None)
        with resume.frozen_move_inputs(d) as staged:
            assert staged is True
    assert (d / BACKUP_NAME).is_dir()
    assert (d / "zh.json").read_bytes() != orig_zh_bytes
    return orig_zh_bytes


@pytest.mark.parametrize(
    "kind",
    [
        "parent_name",
        "subdir_name",
        "backslash_name",
        "drive_name",
        "bad_zh_hash",
        "bad_lua_hash",
    ],
)
def test_backup_manifest_rejects_unsafe_names_and_invalid_hashes(
    monkeypatch, tmp_path, kind
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    _hard_kill_frozen_swap(x, monkeypatch)
    d = x.d
    b = d / BACKUP_NAME
    manifest = _load(b, "manifest.json")
    if kind == "parent_name":
        manifest["orig_lua"]["../evil.lua"] = manifest["orig_zh"]
        (b / "evil.lua").write_bytes(b"escaped")
    elif kind == "subdir_name":
        manifest["orig_lua"]["sub/x.lua"] = manifest["orig_zh"]
    elif kind == "backslash_name":
        manifest["orig_lua"]["sub\\x.lua"] = manifest["orig_zh"]
    elif kind == "drive_name":
        manifest["orig_lua"]["C:/x.lua"] = manifest["orig_zh"]
    elif kind == "bad_zh_hash":
        manifest["orig_zh"] = "not-a-sha256"
    elif kind == "bad_lua_hash":
        manifest["orig_lua"] = {k: "zzzz" for k in manifest["orig_lua"]}
    state.write_json(b / "manifest.json", manifest)

    before_zh = (d / "zh.json").read_bytes()
    before_lua = _lua_files(d)
    with pytest.raises(RuntimeError):
        resume.recover_interrupted(d)
    assert (d / "zh.json").read_bytes() == before_zh
    assert _lua_files(d) == before_lua
    assert not (d / "evil.lua").exists()
    assert (b / "manifest.json").exists()


def test_backup_half_cleaned_after_targets_restored_does_not_stuck(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    orig_zh_bytes = _hard_kill_frozen_swap(x, monkeypatch)
    d = x.d
    b = d / BACKUP_NAME
    real_rmtree = resume.shutil.rmtree

    def crash_mid_rmtree(path):
        p = Path(path)
        if p.name == BACKUP_NAME:
            assert not (p / "manifest.json").exists()
            (p / "zh.json").unlink(missing_ok=True)
            real_rmtree(p / "lua", ignore_errors=True)
            raise KeyboardInterrupt("simulated hard kill mid cleanup")
        return real_rmtree(path)

    with monkeypatch.context() as mp:
        mp.setattr(resume.shutil, "rmtree", crash_mid_rmtree)
        with pytest.raises(KeyboardInterrupt):
            resume.recover_interrupted(d)

    assert b.is_dir() and not (b / "manifest.json").exists()
    assert not (b / "zh.json").exists()
    assert (d / "zh.json").read_bytes() == orig_zh_bytes

    resume.recover_interrupted(d)
    assert not b.exists()
    assert (d / "zh.json").read_bytes() == orig_zh_bytes


def test_corrupt_backup_blob_rejected_before_writing_any_target(monkeypatch, tmp_path):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    _hard_kill_frozen_swap(x, monkeypatch)
    d = x.d
    b = d / BACKUP_NAME
    lua_names = sorted(p.name for p in (b / "lua").glob("*.lua"))
    assert lua_names
    (b / "lua" / lua_names[-1]).write_bytes(b"corrupted blob")

    frozen_zh = (d / "zh.json").read_bytes()
    before_lua = _lua_files(d)
    with pytest.raises(RuntimeError):
        resume.recover_interrupted(d)
    assert (d / "zh.json").read_bytes() == frozen_zh
    assert _lua_files(d) == before_lua
    assert b.is_dir()


@pytest.mark.parametrize("fail_at", ["zh", "lua"])
def test_swap_write_failure_rolls_back_all_files_and_cleans_backup(
    monkeypatch, tmp_path, fail_at
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d
    orig_zh_bytes = (d / "zh.json").read_bytes()
    orig_lua = _lua_files(d)
    real_write = resume._atomic_write_bytes
    counter = {"n": 0}

    def flaky(path, raw):
        p = Path(path)
        if fail_at == "zh" and p.parent == d and p.name == "zh.json":
            counter["n"] += 1
            if counter["n"] == 1:
                raise OSError("injected zh swap failure")
        if fail_at == "lua" and p.parent == d / "lua":
            counter["n"] += 1
            if counter["n"] == 2:
                raise OSError("injected mid-lua swap failure")
        return real_write(path, raw)

    monkeypatch.setattr(resume, "_atomic_write_bytes", flaky)
    with pytest.raises(OSError, match="injected"), resume.frozen_move_inputs(d):
        pytest.fail("换入中断不应进入受保护段")

    assert (d / "zh.json").read_bytes() == orig_zh_bytes
    assert _lua_files(d) == orig_lua
    assert not (d / BACKUP_NAME).exists()


def test_nested_and_inherited_locks_inside_swap_do_not_recover_early(
    monkeypatch, tmp_path
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d

    with state.state_lock(d):
        with resume.frozen_move_inputs(d) as staged:
            assert staged is True
            swapped_zh = (d / "zh.json").read_bytes()
            assert _load(d, "zh.json")[A].get("zh") is None
            with state.state_lock(d):
                pass
            with state.stage_lock(d):
                pass
            with monkeypatch.context() as mp:
                mp.setenv("NEKOQUOTE_LOCKED_DATA", str(d.resolve()))
                with state.stage_lock(d):
                    pass
            assert (d / "zh.json").read_bytes() == swapped_zh
            assert (d / BACKUP_NAME).is_dir()
        assert not (d / BACKUP_NAME).exists()
    assert (d / "zh.json").read_bytes() != swapped_zh


@pytest.mark.parametrize(
    "event", ["missing", "not_dict", "lost_id", "new_text", "deleted"]
)
def test_interrupted_recovery_preserves_conflicting_translation_and_backup(
    monkeypatch, tmp_path, event
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    original = _hard_kill_frozen_swap(x, monkeypatch)
    d = x.d
    path = d / "zh.json"
    if event == "missing":
        path.unlink()
    elif event == "not_dict":
        path.write_bytes(b"[]")
    else:
        cur = _load(d, "zh.json")
        if event == "lost_id":
            del cur[A]
        elif event == "new_text":
            cur[A]["zh"] = "人工译文"
        else:
            cur[A]["zh_deleted"] = True
        state.write_json(path, cur)
    current = path.read_bytes() if path.exists() else None
    with pytest.raises(RuntimeError, match="保留"):
        resume.recover_interrupted(d)
    assert (path.read_bytes() if path.exists() else None) == current
    assert (d / BACKUP_NAME / "zh.json").read_bytes() == original
    assert (d / "month_moves.json").exists()


def test_external_local_zh_edit_during_swap_not_overwritten(monkeypatch, tmp_path):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    d = x.d

    with resume.frozen_move_inputs(d) as staged:
        assert staged is True
        cur = _load(d, "zh.json")
        cur["外部新键"] = {"zh": "外部写入"}
        cur[A]["人工标记"] = "keep-me"
        state.write_json(d / "zh.json", cur)

    after = _load(d, "zh.json")
    assert after["外部新键"] == {"zh": "外部写入"}
    assert after[A]["人工标记"] == "keep-me"
    assert after[A]["zh"] == WORDS[A]
    assert after[A]["model"] == "fixture"
    assert not (d / BACKUP_NAME).exists()


@pytest.mark.parametrize("entry", ["deploy", "pull_wiki", "auto", "merge"])
def test_independent_entries_recover_hard_killed_backup_before_reading(
    monkeypatch, tmp_path, entry
):
    x = _instance(monkeypatch, tmp_path, online=False)
    _trip_offline(x, monkeypatch)
    _contaminate_f07_backfill(x)
    orig_zh_bytes = _hard_kill_frozen_swap(x, monkeypatch)
    d = x.d
    monkeypatch.delenv("NEKOQUOTE_LOCKED_DATA", raising=False)

    with contextlib.redirect_stdout(io.StringIO()):
        if entry == "deploy":
            seen = []
            real_verify = verify_rt.verify

            def spy_verify(root):
                seen.append(
                    (
                        not (d / BACKUP_NAME).exists(),
                        (d / "zh.json").read_bytes(),
                    )
                )
                return real_verify(root)

            monkeypatch.setattr(verify_rt, "verify", spy_verify)
            assert deploy.main() == 1
            assert seen and all(ok and raw == orig_zh_bytes for ok, raw in seen)
        elif entry == "pull_wiki":
            w_before = x.w.copy()
            assert pull_wiki.main() == 1
            assert (d / "zh.json").read_bytes() == orig_zh_bytes
            assert x.w == w_before
            return
        elif entry == "auto":
            x.online = True
            x.feed = [B, A, PREV]
            auto.main()
        else:
            export = tmp_path / "export"
            export.mkdir()
            (export / "messages.json").write_text("[]", encoding="utf-8")
            merge.main([str(export)])

    assert not (d / BACKUP_NAME).exists()
    if entry != "deploy":
        assert not (d / "month_moves.json").exists()
        assert not (d / "chain_pending.json").exists()
        assert _target_rows(x.w, A)[0].get("t") == WORDS[A]
