"""已上线增量保护、补译三方回写与月表与 /doc 中断恢复（离线）。"""

import json
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import load_module
from test_nekoquote_fxtwitter import FakeSession, page, status
from test_nekoquote_pull_wiki import (
    OCT_DOC,
    OCT_TITLE,
    SEP_TITLE,
    _raw_rec,
    make_world,
)

from src.nekoquote import build, chain, pull_wiki, verify_rt
from src.nekoquote import deploy as deploy_mod
from src.nekoquote import state as nq_state
from src.nekoquote.lua_table import field_value
from src.tools.audit_translation_log import _build_replay

TID_A = "2105311705297846272"
TID_B = "2105311705297846273"
QID = "456"


def _zh(text):
    return {"zh": text, "provider": "kimi", "model": "K3"}


def _read(data: Path, name: str):
    return json.loads((data / name).read_text(encoding="utf-8"))


def _write(data: Path, name: str, value):
    nq_state.write_json(data / name, value)


def _add_local_backfill(data: Path, tid: str, text: str) -> None:
    zh = _read(data, "zh.json")
    zh[tid] = _zh(text)
    _write(data, "zh.json", zh)


@pytest.mark.parametrize(
    "fault",
    ["stale_raw", "missing_zh_file", "empty_zh", "strip_credit", "drop_q"],
)
def test_verify_and_direct_deploy_reject_unproven_live_loss(
    monkeypatch, tmp_path, fault
):
    tw = {
        TID_A: {**_raw_rec("原文甲"), "reply_to": QID},
        QID: {"text": "@fan 提问甲", "author": "fan"},
    }
    zh = {TID_A: _zh("译文甲"), QID: {"qzh": "提问译文甲"}}
    data, h, w = make_world(monkeypatch, tmp_path, tw, zh)
    online_before = w[OCT_TITLE]
    live_before = (data / "lua_live/2026-10.lua").read_bytes()

    if fault == "stale_raw":
        _write(data, "tweets.json", {QID: tw[QID]})
    elif fault == "missing_zh_file":
        (data / "zh.json").unlink()
    elif fault == "empty_zh":
        _write(data, "zh.json", {})
    elif fault == "drop_q":
        zh = _read(data, "zh.json")
        zh.pop(QID)
        _write(data, "zh.json", zh)

    build.main(data)
    if fault == "strip_credit":
        p = data / "lua/2026-10.lua"
        p.write_text(
            p.read_text(encoding="utf-8").replace(" · 译：Kimi K3", ""),
            encoding="utf-8",
        )

    saved_before = list(h.saved)
    assert verify_rt.main(data) == 1
    assert deploy_mod.main() == 1
    assert w[OCT_TITLE] == online_before
    assert OCT_DOC in w
    assert h.saved == saved_before
    assert (data / "lua_live/2026-10.lua").read_bytes() == live_before


def test_verify_live_snapshot_respects_multiset(monkeypatch, tmp_path):
    data, _, _ = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    lua_path = data / "lua/2026-10.lua"
    single = build.parse_table(lua_path.read_text(encoding="utf-8"))
    live_text = build.emit_table([{"fields": single[0][0]}, {"fields": single[0][0]}])
    (data / "lua_live/2026-10.lua").write_text(live_text, encoding="utf-8")
    assert verify_rt.main(data) == 1
    assert deploy_mod.main() == 1


@pytest.mark.parametrize("fault", ["none", "missing_translations", "stale_raw_lost_zh"])
def test_auto_chain_does_not_lose_live_translation_or_advance_watermark(
    monkeypatch, tmp_path, fault
):
    data, _, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    bot = load_module("neko_auto_recovery", "src/scripts/re0_nekoquote.py")
    translate = load_module("neko_translate_recovery", "src/nekoquote/translate.py")
    monkeypatch.setattr(bot, "STATE", data / "sync_state.json")
    monkeypatch.setattr(bot, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(bot, "script_args", lambda: None)
    monkeypatch.setattr(bot.config, "simulate", False)
    for mod in (chain, bot, translate):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(
        translate, "get_config", Mock(side_effect=FileNotFoundError("offline"))
    )
    _write(data, "sync_state.json", {"source": bot.SOURCE, "last_original_id": TID_A})

    if fault in ("missing_translations", "stale_raw_lost_zh"):
        # 本地 zh.json 丢失/退回旧快照且时间线重拉只拿回原文：旧中文仍不能丢。
        _write(data, "zh.json", {})
        if fault == "stale_raw_lost_zh":
            _write(data, "tweets.json", {})
    online_before = w[OCT_TITLE]
    live_before = (data / "lua_live/2026-10.lua").read_bytes()

    sess = FakeSession(
        [
            page([status(int(TID_B), "原文乙"), status(int(TID_A), "原文甲")])
            for _ in range(4)
        ]
    )
    monkeypatch.setattr(bot, "make_session", lambda: sess)

    def stage(args, **kw):
        name = args[2].rsplit(".", 1)[-1]
        code = {
            "translate": translate._run_translation,
            "build": lambda: build.main(data),
            "verify_rt": lambda: verify_rt.main(data),
            "deploy": deploy_mod.main,
        }[name]() or 0
        return SimpleNamespace(returncode=code, stdout="", stderr="")

    monkeypatch.setattr(chain, "subprocess", SimpleNamespace(run=stage))
    if fault == "none":
        bot.main()
        assert "译文甲" in w[OCT_TITLE] and "原文乙" in w[OCT_TITLE]
        assert _read(data, "sync_state.json")["last_original_id"] == TID_B
        assert not bot.PENDING.exists()
    else:
        with pytest.raises(SystemExit):
            bot.main()
        assert w[OCT_TITLE] == online_before
        assert (data / "lua_live/2026-10.lua").read_bytes() == live_before
        assert _read(data, "sync_state.json")["last_original_id"] == TID_A
        assert bot.PENDING.exists()


def test_backfill_and_rule_normalization_still_pass_live_checks(monkeypatch, tmp_path):
    data, _, w = make_world(monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {})
    assert all(
        field_value(fields, "t") == "" for fields, _ in build.parse_table(w[OCT_TITLE])
    )

    # 先发日文后的本地补译可以上线。
    _add_local_backfill(data, TID_A, "贝阿托莉丝")
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy_mod.main() == 0
    assert 't = "贝阿托莉丝"' in w[OCT_TITLE]

    # 常驻译名归一后的译文同样允许，署名不变。
    replay = _build_replay(Counter())
    w[OCT_TITLE] = replay(w[OCT_TITLE]).rstrip("\n")
    assert "碧翠丝" in w[OCT_TITLE] and " · 译：Kimi K3" in w[OCT_TITLE]
    tw = _read(data, "tweets.json")
    tw[TID_B] = _raw_rec("原文乙")
    _write(data, "tweets.json", tw)
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy_mod.main() == 0
    assert "碧翠丝" in w[OCT_TITLE] and "原文乙" in w[OCT_TITLE]


@pytest.mark.parametrize("normalize", [False, True])
@pytest.mark.parametrize(
    "sequence",
    [
        ["retry"],
        ["pull", "deploy"],
        ["retry", "pull", "deploy"],
        ["pull", "retry"],
        ["pull", "pull", "retry"],
    ],
)
def test_confirmed_month_decoupled_from_doc_survives_restart_pull_and_rules(
    monkeypatch, tmp_path, normalize, sequence
):
    data, h, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    del w[OCT_DOC]
    h.revisions.pop(OCT_DOC, None)
    h.behavior["fail_titles_once"] = {OCT_DOC: RuntimeError("doc unavailable")}
    tw = _read(data, "tweets.json")
    tw[TID_B] = _raw_rec("原文乙")
    zh = _read(data, "zh.json")
    zh[TID_B] = _zh("贝阿托莉丝" if normalize else "正常译文乙")
    _write(data, "tweets.json", tw)
    _write(data, "zh.json", zh)
    nq_state.mark_pending(data / "chain_pending.json", {"ids": [TID_B]})
    build.main(data)

    with pytest.raises(RuntimeError, match="doc unavailable"):
        deploy_mod.main()
    live_after_fail = (data / "lua_live/2026-10.lua").read_text(encoding="utf-8")
    assert TID_B not in live_after_fail  # /doc 未确认前不推进 lua_live
    assert TID_B in w[OCT_TITLE]  # 但月表已读回上线
    receipt_path = data / "deploy_receipts.json"
    assert receipt_path.is_file()

    # 模拟进程重启后由另一任务执行 fix:translation。
    if normalize:
        w[OCT_TITLE] = _build_replay(Counter())(w[OCT_TITLE])

    results = []
    for step in sequence:
        if step == "pull":
            results.append(pull_wiki.main())
        else:
            results.append(deploy_mod.main())
    assert all(code == 0 for code in results)
    assert OCT_DOC in w and "{{NekoQuoteDoc}}" in w[OCT_DOC]
    assert TID_B in w[OCT_TITLE]
    assert ("碧翠丝" if normalize else "正常译文乙") in w[OCT_TITLE]
    assert (data / "lua_live/2026-10.lua").read_bytes() == (
        data / "lua/2026-10.lua"
    ).read_bytes()
    assert (
        not receipt_path.exists()
        or json.loads(receipt_path.read_text(encoding="utf-8")).get("months", {}) == {}
    )


@pytest.mark.parametrize("lost", ["readback", "receipt"])
@pytest.mark.parametrize("pull", [False, True])
def test_new_month_crash_before_receipt_preserves_doc_debt(
    monkeypatch, tmp_path, lost, pull
):
    from src.nekoquote import receipts

    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    del wiki[OCT_DOC]
    harness.revisions.pop(OCT_DOC)
    _write(data, "tweets.json", {TID_A: _raw_rec("原文甲")})
    nq_state.mark_pending(data / "chain_pending.json", {"ids": [TID_A]})
    build.main(data)
    with monkeypatch.context() as m:
        fail = Mock(side_effect=ConnectionError("lost"))
        if lost == "readback":
            m.setattr(deploy_mod, "_readback", fail)
        else:
            m.setattr(receipts, "record", fail)
        with pytest.raises(ConnectionError, match="lost"):
            deploy_mod.main()
    assert TID_A in wiki[OCT_TITLE] and OCT_DOC not in wiki
    assert not receipts.load(data)
    if pull:
        assert pull_wiki.main() == 0
    assert deploy_mod.main() == deploy_mod.main() == 0
    assert harness.saved == [OCT_TITLE, OCT_DOC]
    assert wiki[OCT_DOC] == "{{NekoQuoteDoc}}"


@pytest.mark.parametrize(
    "hidden",
    [
        "<!--{{NekoQuoteDoc}}-->",
        "<nowiki>{{NekoQuoteDoc}}</nowiki>",
        "{{{NekoQuoteDoc}}}",
        "{{#if:|{{NekoQuoteDoc}}}}",
    ],
)
def test_doc_requires_active_template(monkeypatch, tmp_path, hidden):
    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    wiki[OCT_DOC] = hidden
    _write(data, "tweets.json", {TID_A: _raw_rec("原文甲")})
    build.main(data)
    harness.behavior["tamper_save"] = {OCT_DOC: hidden}
    assert deploy_mod.main() == 1
    harness.behavior.clear()
    assert deploy_mod.main() == 0
    assert wiki[OCT_DOC] == hidden + "\n\n{{NekoQuoteDoc}}"
    assert harness.saved == [OCT_TITLE, OCT_DOC, OCT_DOC]


@pytest.mark.parametrize("call", ["{{ NekoQuoteDoc }}", "{{模板:NekoQuoteDoc}}"])
def test_doc_does_not_duplicate_an_active_call(monkeypatch, tmp_path, call):
    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    wiki[OCT_DOC] = "说明\n" + call
    _write(data, "tweets.json", {TID_A: _raw_rec("原文甲")})
    build.main(data)
    assert deploy_mod.main() == 0
    assert harness.saved == [OCT_TITLE]


def test_unconfirmed_month_readback_never_writes_receipt_or_live(monkeypatch, tmp_path):
    data, h, _ = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    tw = _read(data, "tweets.json")
    tw[TID_B] = _raw_rec("原文乙")
    _write(data, "tweets.json", tw)
    build.main(data)
    h.behavior["tamper_save"] = {OCT_TITLE: "SERVER REJECTED EDIT"}
    live_before = (data / "lua_live/2026-10.lua").read_bytes()

    assert deploy_mod.main() == 1
    assert (data / "lua_live/2026-10.lua").read_bytes() == live_before
    assert not (data / "deploy_receipts.json").exists()


@pytest.mark.parametrize("live_edit", ["other_month", "same_month"])
@pytest.mark.parametrize("field", ["t", "q"])
def test_pull_keeps_never_online_local_backfill_and_merges_it(
    monkeypatch, tmp_path, live_edit, field
):
    tw = {
        TID_A: {**_raw_rec("日文回答"), "reply_to": QID},
        QID: {"text": "@fan 日文提问", "author": "fan"},
    }
    zh = {TID_A: _zh("已有正文译文")} if field == "q" else {}
    data, _, w = make_world(monkeypatch, tmp_path, tw, zh)

    # 本地刚完成的补译（含 q 或 t），尚未上线；lua_live 对应字段尚不存在。
    zh_local = _read(data, "zh.json")
    if field == "t":
        zh_local[TID_A] = _zh("本地待发补译")
        check_text = "本地待发补译"
    else:
        zh_local[QID] = {"qzh": "本地待发提问译文"}
        check_text = "本地待发提问译文"
    _write(data, "zh.json", zh_local)
    build.main(data)
    assert check_text not in w[OCT_TITLE]

    if live_edit == "same_month":
        w[OCT_TITLE] = w[OCT_TITLE].replace("日文回答", "人工校正日文")
        marker = "人工校正日文"
    else:
        w[SEP_TITLE] = w[SEP_TITLE].replace("九月基线", "九月人工校对")
        marker = "九月人工校对"

    assert pull_wiki.main() == 0
    after_pull = _read(data, "zh.json")
    if field == "t":
        assert after_pull[TID_A]["zh"] == check_text
        assert "zh_deleted" not in after_pull[TID_A]
        assert after_pull[TID_A]["provider"] == "kimi"
    else:
        assert after_pull[QID]["qzh"] == check_text
        assert "qzh_deleted" not in after_pull[QID]

    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy_mod.main() == 0
    assert check_text in w[OCT_TITLE]
    assert marker in (w[OCT_TITLE] if live_edit == "same_month" else w[SEP_TITLE])
    assert w[OCT_TITLE].count(check_text) == 1


def test_pull_preserves_explicit_clear_over_local_pending_backfill(
    monkeypatch, tmp_path
):
    data, _, w = make_world(monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {})
    _add_local_backfill(data, TID_A, "本地待发补译")
    build.main(data)
    # 人工在线上显式清空为 t = ""（不是单纯缺行），必须尊重。
    w[OCT_TITLE] = w[OCT_TITLE].replace("    },", '      t = "",\n    },')

    assert pull_wiki.main() == 0
    rec = _read(data, "zh.json")[TID_A]
    assert "zh" not in rec and rec["zh_deleted"] is True
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy_mod.main() == 0
    assert "本地待发补译" not in w[OCT_TITLE]


def test_pull_shared_pending_q_across_months_not_duplicated(monkeypatch, tmp_path):
    nov_id = str(int(TID_B) + (32 * 86400000 << 22))
    tw = {
        TID_A: {**_raw_rec("甲"), "reply_to": QID},
        nov_id: {**_raw_rec("乙"), "reply_to": QID},
        QID: {"text": "@fan 共同提问", "author": "fan"},
    }
    data, _, w = make_world(monkeypatch, tmp_path, tw, {})
    nov_title = "Module:NekoQuote/2026-11"
    w[nov_title] = (
        (data / "lua" / "2026-11.lua").read_text(encoding="utf-8").rstrip("\n")
    )
    w[nov_title + "/doc"] = "{{NekoQuoteDoc}}"

    zh_local = _read(data, "zh.json")
    zh_local[QID] = {"qzh": "跨月待发问句"}
    _write(data, "zh.json", zh_local)
    w[SEP_TITLE] = w[SEP_TITLE].replace("九月基线", "九月校对")  # 触发别的月份 pull
    # 另改十月已上线 jt 使本批线上部分确实需要回写
    w[OCT_TITLE] = w[OCT_TITLE].replace("甲", "甲校")

    assert pull_wiki.main() == 0
    rec = _read(data, "zh.json")[QID]
    assert rec["qzh"] == "跨月待发问句" and not rec.get("qzh_deleted")
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy_mod.main() == 0
    assert w[OCT_TITLE].count("跨月待发问句") == 1
    assert w[nov_title].count("跨月待发问句") == 1


@pytest.mark.parametrize("after_doc_save", [True, False])
def test_interruption_around_doc_and_local_snapshot_commit_is_idempotent(
    monkeypatch, tmp_path, after_doc_save
):
    data, h, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    del w[OCT_DOC]
    h.revisions.pop(OCT_DOC, None)
    tw = _read(data, "tweets.json")
    tw[TID_B] = _raw_rec("原文乙")
    _write(data, "tweets.json", tw)
    build.main(data)

    from src.nekoquote import receipts as receipts_mod

    real_record_live = deploy_mod._record_live
    real_record = receipts_mod.record
    if after_doc_save:
        # /doc 已保存并读回，写 lua_live 前进程中断。
        monkeypatch.setattr(
            deploy_mod,
            "_record_live",
            Mock(side_effect=KeyboardInterrupt("hard stop")),
        )
        with pytest.raises(KeyboardInterrupt):
            deploy_mod.main()
        assert OCT_DOC in w
        assert (data / "deploy_receipts.json").is_file()
        # pull 与重启后再部署：不再重复保存月表或 /doc，只收尾本地快照。
        assert pull_wiki.main() == 0
        h.saved.clear()
        monkeypatch.setattr(deploy_mod, "_record_live", real_record_live)
    else:
        # 月表已读回、准备记回执前中断：线上已是新稿但尚无回执，重试仍收敛。
        monkeypatch.setattr(
            receipts_mod,
            "record",
            Mock(side_effect=KeyboardInterrupt("hard stop")),
        )
        with pytest.raises(KeyboardInterrupt):
            deploy_mod.main()
        assert TID_B in w[OCT_TITLE]
        assert OCT_DOC not in w
        h.saved.clear()
        monkeypatch.setattr(receipts_mod, "record", real_record)

    assert deploy_mod.main() == 0
    assert OCT_DOC in w and "{{NekoQuoteDoc}}" in w[OCT_DOC]
    assert (data / "lua_live/2026-10.lua").read_bytes() == (
        data / "lua/2026-10.lua"
    ).read_bytes()
    assert (
        not (data / "deploy_receipts.json").exists()
        or not json.loads((data / "deploy_receipts.json").read_text(encoding="utf-8"))[
            "months"
        ]
    )
    if after_doc_save:
        assert h.saved == []


@pytest.mark.parametrize("fault", ["lose_zh", "lose_entry"])
def test_pending_doc_receipt_snapshot_also_blocks_local_loss(
    monkeypatch, tmp_path, fault
):
    data, h, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    del w[OCT_DOC]
    h.revisions.pop(OCT_DOC, None)
    h.behavior["fail_titles_once"] = {OCT_DOC: RuntimeError("doc unavailable")}
    tw = _read(data, "tweets.json")
    tw[TID_B] = _raw_rec("原文乙")
    zh = _read(data, "zh.json")
    zh[TID_B] = _zh("译文乙")
    _write(data, "tweets.json", tw)
    _write(data, "zh.json", zh)
    build.main(data)
    with pytest.raises(RuntimeError, match="doc unavailable"):
        deploy_mod.main()

    # 月表已上线但 /doc 未确认期间，本地再退回不含 TID_B/译文乙 的状态：
    # 已读回回执同样阻止 verify_rt 与直接 deploy 覆盖线上。
    tw.pop(TID_B)
    _write(data, "tweets.json", tw)
    zh.pop(TID_B)
    _write(data, "zh.json", {} if fault == "lose_zh" else zh)
    build.main(data)
    online_before = w[OCT_TITLE]
    saved_before = list(h.saved)
    assert verify_rt.main(data) == 1
    assert deploy_mod.main() == 1
    assert w[OCT_TITLE] == online_before
    assert h.saved == saved_before


@pytest.mark.parametrize("entry", ["deploy", "pull"])
def test_pending_doc_rollback_is_not_an_unpublished_tweet(monkeypatch, tmp_path, entry):
    data, h, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    old = w[OCT_TITLE]
    del w[OCT_DOC]
    h.behavior["fail_titles_once"] = {OCT_DOC: RuntimeError("doc unavailable")}
    _write(data, "tweets.json", {TID_A: _raw_rec("原文甲"), TID_B: _raw_rec("原文乙")})
    nq_state.mark_pending(data / "chain_pending.json", {"ids": [TID_B]})
    build.main(data)
    with pytest.raises(RuntimeError, match="doc unavailable"):
        deploy_mod.main()
    assert TID_B in w[OCT_TITLE]
    w[OCT_TITLE] = old  # 编辑者回退已读回的月表，不能按过期的 lua_live 自动覆盖。
    before = (data / "deploy_receipts.json").read_bytes()
    saved = list(h.saved)
    assert (deploy_mod.main() if entry == "deploy" else pull_wiki.main()) == 1
    assert w[OCT_TITLE] == old and h.saved == saved
    assert (data / "deploy_receipts.json").read_bytes() == before


def test_pull_receipt_and_live_are_one_local_commit(monkeypatch, tmp_path):
    from src.nekoquote import receipts

    data, _, w = make_world(
        monkeypatch, tmp_path, {TID_A: _raw_rec("原文甲")}, {TID_A: _zh("译文甲")}
    )
    receipts.record(data, "2026-10", w[OCT_TITLE])
    before = (data / "lua_live/2026-10.lua").read_bytes()
    w[OCT_TITLE] = w[OCT_TITLE].replace("原文甲", "原文甲人工更正")
    original = Path.replace

    def interrupt(path, target):
        if (
            path.name == "deploy_receipts.json"
            and path.parent.name.startswith(".pull-")
            and path.parent.name != ".pull-backup"
        ):
            raise PermissionError("occupied")
        return original(path, target)

    with monkeypatch.context() as m:
        m.setattr(Path, "replace", interrupt)
        assert pull_wiki.main() == 1
    assert (data / "lua_live/2026-10.lua").read_bytes() == before
    assert "人工更正" not in receipts.load(data)["2026-10"]
    assert pull_wiki.main() == 0
    assert "人工更正" in receipts.load(data)["2026-10"]


@pytest.mark.parametrize("field", ["t", "q"])
def test_old_nonempty_copy_is_not_evidence_of_automatic_normalization(
    monkeypatch, tmp_path, field
):
    tw = {
        TID_A: {**_raw_rec("原文甲"), "reply_to": QID},
        QID: {"text": "@fan 提问甲", "author": "fan"},
    }
    zh = {TID_A: _zh("完整译文甲"), QID: {"qzh": "完整问题甲"}}
    data, h, w = make_world(monkeypatch, tmp_path, tw, zh)
    old = w[OCT_TITLE]
    if field == "t":
        zh[TID_A]["zh"] = "旧译"
    else:
        zh[QID]["qzh"] = "旧问"
    _write(data, "zh.json", zh)
    build.main(data)
    assert deploy_mod.main() == 1
    assert not h.saved and w[OCT_TITLE] == old


@pytest.mark.parametrize("normalized", ["oct", "nov", "both"])
def test_shared_question_normalization_converges_across_months(
    monkeypatch, tmp_path, normalized
):
    november_id = str(int(TID_A) + (32 * 86400000 << 22))
    november = "Module:NekoQuote/2026-11"
    tw = {
        TID_A: {**_raw_rec("甲"), "reply_to": QID},
        november_id: {**_raw_rec("乙"), "reply_to": QID},
        QID: {"text": "@fan 提问", "author": "fan"},
    }
    zh = {QID: {"qzh": "贝阿托莉丝是谁"}}
    data, h, w = make_world(monkeypatch, tmp_path, tw, zh)
    w[november + "/doc"] = "{{NekoQuoteDoc}}"
    replay = _build_replay(Counter())
    for key, title in (("oct", OCT_TITLE), ("nov", november)):
        if normalized in (key, "both"):
            w[title] = replay(w[title])
    extra = TID_B if normalized == "oct" else str(int(november_id) + 1)
    tw[extra] = _raw_rec("新记录")
    _write(data, "tweets.json", tw)
    build.main(data)
    assert deploy_mod.main() == 0
    assert _read(data, "zh.json")[QID]["qzh"] == "碧翠丝是谁"
    assert all("碧翠丝是谁" in w[t] for t in (OCT_TITLE, november))
    assert len(set(h.saved)) == len(h.saved)
    h.saved.clear()
    assert deploy_mod.main() == 0 and not h.saved
