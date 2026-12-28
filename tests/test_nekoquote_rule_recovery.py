"""未确认月表写入或跨月迁移被 fix:translation 归一插入后的离线恢复。"""

import json
import re
from collections import Counter

import pytest
from test_nekoquote_pull_wiki import (
    OCT_DOC,
    OCT_TITLE,
    SEP_TITLE,
    TID,
    TID2,
    _raw_rec,
    make_world,
)

from src.nekoquote import (
    bootstrap,
    build,
    chain,
    deploy,
    pull_wiki,
    receipts,
    state,
    translate,
    verify_rt,
)
from src.nekoquote.llm import OpenAIConfig
from src.nekoquote.lua_table import field_value, parse_table
from src.scripts import re0_nekoquote as auto
from src.tools.audit_translation_log import _build_replay

SEP_DOC = SEP_TITLE + "/doc"
C_TID = str(int(TID2) + 1)


def _zh(text):
    return {"zh": text, "provider": "kimi", "model": "K3"}


def _fields(src, jt, t=None):
    fields = [("src", '"', src), ("jt", '"', jt)]
    if t is not None:
        fields.append(("t", '"', t))
    return fields


def _emit(*rows):
    return build.emit_table([{"fields": list(row)} for row in rows])


def _target_rows(text, tid):
    return [
        {n: v for n, _, v in fields}
        for fields, _ in parse_table(text)
        if f"/status/{tid}" in field_value(fields, "src")
    ]


def _moved_count(text):
    return sum(
        field_value(fields, "jt") == "跨月样例" for fields, _ in parse_table(text)
    )


def _setup(monkeypatch, tmp_path, cross):
    a_row = _fields(f"https://twitter.com/nezumiironyanko/status/{TID}", "甲原文")
    data, h, w = make_world(monkeypatch, tmp_path, {TID: _raw_rec("甲原文")}, {})
    if cross:
        sep = (
            _fields("2026-09-01 [基线]", "留守"),
            _fields("2026-10-03 [基线]", "跨月样例"),
        )
        oct_base = (_fields("2026-10-02 [基线]", "十月旧基线"),)
        (data / "lua_base" / "2026-09.lua").write_text(_emit(*sep), encoding="utf-8")
        (data / "lua_base" / "2026-10.lua").write_text(
            _emit(*oct_base), encoding="utf-8"
        )
        live_sep = _emit(*sep)
        live_oct = _emit(a_row, *oct_base)
        (data / "lua_live" / "2026-09.lua").write_text(live_sep, encoding="utf-8")
        (data / "lua_live" / "2026-10.lua").write_text(live_oct, encoding="utf-8")
        w[SEP_TITLE] = live_sep.rstrip("\n")
        w[OCT_TITLE] = live_oct.rstrip("\n")
    for title in (SEP_DOC, OCT_DOC):
        w.pop(title, None)
        h.revisions.pop(title, None)
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")

    tw = {TID: _raw_rec("甲原文"), TID2: _raw_rec("乙原文")}
    zh = {TID: _zh("贝阿托莉丝"), TID2: _zh("乙译")}
    state.write_json(data / "tweets.json", tw)
    state.write_json(data / "zh.json", zh)
    build.main(data)
    state.mark_pending(data / "chain_pending.json", {"ids": [TID2]})
    state.write_json(
        data / "sync_state.json", {"source": auto.SOURCE, "last_original_id": TID}
    )
    assert verify_rt.main(data) == 0
    return data, h, w


def _trip(monkeypatch, data, h, fault, *, check_pending=True):
    with monkeypatch.context() as m:
        if fault == "read":
            original_read = deploy._readback
            failed = []

            def read(site, title):
                if title == OCT_TITLE and title in h.saved and not failed:
                    failed.append(True)
                    raise ConnectionError("lost readback")
                return original_read(site, title)

            m.setattr(deploy, "_readback", read)
            with pytest.raises(ConnectionError, match="lost readback"):
                deploy.main()
        elif fault == "receipt":
            original_record = receipts.record

            def record(d, month, text):
                if month == "2026-10":
                    raise PermissionError("lost receipt")
                return original_record(d, month, text)

            m.setattr(receipts, "record", record)
            with pytest.raises(PermissionError, match="lost receipt"):
                deploy.main()
        elif fault == "doc":
            h.behavior["fail_titles_once"] = {
                OCT_DOC: ConnectionError("doc unavailable")
            }
            with pytest.raises(ConnectionError, match="doc unavailable"):
                deploy.main()
        else:
            raise AssertionError(fault)
    if check_pending:
        assert (data / "chain_pending.json").exists()


def _normalize_online(w, title=OCT_TITLE):
    replay = _build_replay(Counter())
    normalized = replay(w[title]).rstrip("\n")
    assert normalized != w[title] and "碧翠丝" in normalized
    w[title] = normalized


def _assert_clean_converged(data, w, cross, tid_a_text="碧翠丝"):
    assert OCT_DOC in w and "{{NekoQuoteDoc}}" in w[OCT_DOC]
    assert not (data / "month_moves.json").exists()
    assert not receipts.load(data)
    assert receipts.pending_docs(data) == set()
    assert not receipts.load_intents(data)
    assert (data / "lua_live" / "2026-10.lua").read_bytes() == (
        data / "lua" / "2026-10.lua"
    ).read_bytes()
    assert verify_rt.main(data) == 0
    rows_a = _target_rows(w[OCT_TITLE], TID)
    assert len(rows_a) == 1 and rows_a[0].get("t") == tid_a_text
    assert rows_a[0]["src"].endswith(" · 译：Kimi K3")
    assert len(_target_rows(w[OCT_TITLE], TID2)) == 1
    assert _target_rows(w.get(SEP_TITLE, ""), TID) == []
    if cross:
        assert _moved_count(w[SEP_TITLE]) == 0
        assert _moved_count(w[OCT_TITLE]) == 1


@pytest.mark.parametrize("fault", ["read", "receipt"])
@pytest.mark.parametrize("legacy", [False, True])
def test_ordinary_unconfirmed_rule_normalization_recovers(
    monkeypatch, tmp_path, fault, legacy
):
    data, h, w = _setup(monkeypatch, tmp_path, cross=False)
    _trip(monkeypatch, data, h, fault)
    assert receipts.load(data) == {} and OCT_DOC not in w
    _normalize_online(w)
    if legacy:
        # 兼容旧版仅有 pending_docs、没有持久意图文件的未确认现场。
        (data / "deploy_intents.json").unlink(missing_ok=True)

    if legacy:
        assert pull_wiki.main() in (0, 1)
    assert deploy.main() == 0
    _assert_clean_converged(data, w, cross=False)

    h.saved.clear()
    build.main(data)
    assert pull_wiki.main() == deploy.main() == deploy.main() == 0
    assert h.saved == []


@pytest.mark.parametrize("fault", ["read", "receipt", "doc"])
def test_cross_month_rule_normalization_direct_deploy_and_pull(
    monkeypatch, tmp_path, fault
):
    data, h, w = _setup(monkeypatch, tmp_path, cross=True)
    _trip(monkeypatch, data, h, fault)
    assert (data / "month_moves.json").exists()
    _normalize_online(w)

    assert deploy.main() == 0
    _assert_clean_converged(data, w, cross=True)

    h.saved.clear()
    assert pull_wiki.main() == deploy.main() == deploy.main() == 0
    assert h.saved == [] and _target_rows(w[OCT_TITLE], TID)[0]["t"] == "碧翠丝"


@pytest.mark.parametrize("fault", ["read", "receipt"])
def test_cross_month_pull_does_not_absorb_unfinished_migration_or_rule_mix(
    monkeypatch, tmp_path, fault
):
    data, h, w = _setup(monkeypatch, tmp_path, cross=True)
    _trip(monkeypatch, data, h, fault)
    before_wiki = dict(w)
    tw_before = (data / "tweets.json").read_bytes()
    live_before = (data / "lua_live/2026-10.lua").read_bytes()
    assert pull_wiki.main() == 1
    assert w == before_wiki and (data / "month_moves.json").exists()
    assert (data / "tweets.json").read_bytes() == tw_before
    assert (data / "lua_live/2026-10.lua").read_bytes() == live_before

    _normalize_online(w)
    mixed = w[OCT_TITLE].replace('t = "乙译"', 't = "人工改乙"')
    assert mixed != w[OCT_TITLE]
    w[OCT_TITLE] = mixed
    before_wiki = dict(w)
    assert pull_wiki.main() == 1 and deploy.main() == 1
    assert w == before_wiki and (data / "month_moves.json").exists()


def test_swap_months_rule_normalization_recovers(monkeypatch, tmp_path):
    data, h, w = make_world(monkeypatch, tmp_path, {}, {})
    sep_rows = [
        _fields("2026-10-03 [基线]", "九月迁出", "贝阿托莉丝"),
        _fields("2026-09-01 [基线]", "九月留存"),
    ]
    oct_rows = [_fields("2026-09-05 [基线]", "十月迁出", "贝阿托莉丝")]
    w[SEP_TITLE] = _emit(*sep_rows).rstrip("\n")
    w[OCT_TITLE] = _emit(*oct_rows).rstrip("\n")
    w[OCT_DOC] = "{{NekoQuoteDoc}}"
    bootstrap.main()
    build.main(data)
    assert verify_rt.main(data) == 0

    real_read = deploy._readback
    with monkeypatch.context() as m:

        def read(site, title):
            if title == OCT_TITLE and title in h.saved:
                raise ConnectionError("cut after copy")
            return real_read(site, title)

        m.setattr(deploy, "_readback", read)
        with pytest.raises(ConnectionError, match="cut after copy"):
            deploy.main()

    _normalize_online(w, OCT_TITLE)
    assert deploy.main() == 0
    members_sep = Counter(field_value(f, "jt") for f, _ in parse_table(w[SEP_TITLE]))
    members_oct = Counter(field_value(f, "jt") for f, _ in parse_table(w[OCT_TITLE]))
    assert members_sep == {"十月迁出": 1, "九月留存": 1}
    assert members_oct == {"九月迁出": 1}
    moved_rows = [
        {n: v for n, _, v in f}
        for f, _ in parse_table(w[OCT_TITLE])
        if field_value(f, "jt") == "九月迁出"
    ]
    assert moved_rows[0]["t"] == "碧翠丝"
    assert not (data / "month_moves.json").exists()
    assert verify_rt.main(data) == 0
    build.main(data)
    assert (data / "lua" / "2026-10.lua").read_text(encoding="utf-8") == (
        data / "lua_live" / "2026-10.lua"
    ).read_text(encoding="utf-8")
    h.saved.clear()
    assert deploy.main() == deploy.main() == 0 and h.saved == []


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize(
    "mode", ["human_t", "human_jt", "human_credit", "rollback", "delete", "local_zh"]
)
def test_unconfirmed_rule_drift_never_overwrites_human_or_lost_target(
    monkeypatch, tmp_path, cross, mode
):
    data, h, w = _setup(monkeypatch, tmp_path, cross=cross)
    before_trip = dict(w)
    fault = "doc" if mode in ("doc", "rollback") else "read"
    _trip(monkeypatch, data, h, fault)
    if mode == "delete":
        del w[OCT_TITLE]
        h.revisions.pop(OCT_TITLE, None)
        before_wiki = dict(w)
        assert deploy.main() == 1
        assert w == before_wiki and OCT_TITLE not in w
        return

    _normalize_online(w)
    if mode == "human_t":
        w[OCT_TITLE] = w[OCT_TITLE].replace('t = "乙译"', 't = "人工改乙"')
        assert 't = "人工改乙"' in w[OCT_TITLE]
    elif mode == "human_jt":
        w[OCT_TITLE] = w[OCT_TITLE].replace("甲原文", "人工改日文")
    elif mode == "human_credit":
        w[OCT_TITLE] = w[OCT_TITLE].replace("Kimi K3", "别人")
    elif mode == "rollback":
        w[OCT_TITLE] = before_trip[OCT_TITLE]
    elif mode == "local_zh":
        zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
        zh[TID]["zh"] = "本地独立改译"
        state.write_json(data / "zh.json", zh)

    before_wiki = dict(w)
    before_saved = list(h.saved)
    assert deploy.main() == 1
    assert w[OCT_TITLE] == before_wiki.get(OCT_TITLE)
    assert (data / "chain_pending.json").exists()
    if cross:
        assert (data / "month_moves.json").exists()
        if mode != "local_zh":
            assert w == before_wiki and h.saved == before_saved
    else:
        assert w == before_wiki and h.saved == before_saved
        if mode != "local_zh":
            assert pull_wiki.main() == 1
            assert w == before_wiki


def _install_auto(monkeypatch, tmp_path, cross):
    data, h, w = _setup(monkeypatch, tmp_path, cross)
    for mod in (auto, chain, translate):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(auto.config, "simulate", False)
    monkeypatch.setattr(auto, "script_args", lambda: None)

    def fetch(session, *, stop_id, **kw):
        found = {}
        if C_TID not in json.loads((data / "tweets.json").read_text(encoding="utf-8")):
            found[C_TID] = "丙原文"
        return found, (C_TID if found else stop_id)

    monkeypatch.setattr(auto, "fetch_quotes", fetch)

    def cfg(*a, **k):
        return OpenAIConfig("test-key", "fixture", "low")

    def chat(prompt, *a, **kw):
        pairs = re.findall(r"(?m)^(\d+)\t([^\n]+)$", prompt)
        words = {"甲原文": "贝阿托莉丝", "乙原文": "乙译", "丙原文": "丙译"}
        return "\n".join(i + "\t" + words[j] for i, j in pairs)

    monkeypatch.setattr(translate, "get_config", cfg)
    monkeypatch.setattr(translate, "chat", chat)

    def run(args, **kw):
        name = args[2].rsplit(".", 1)[1]
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("NEKOQUOTE_LOCKED_DATA", str(data.resolve()))
            rc = {
                "translate": translate._run_translation,
                "build": lambda: build.main(data),
                "verify_rt": lambda: verify_rt.main(data),
                "deploy": deploy.main,
            }[name]() or 0
        return type("R", (), {"returncode": rc, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(
        chain, "subprocess", type("S", (), {"run": staticmethod(run)})()
    )
    return data, h, w


@pytest.mark.parametrize("cross", [False, True])
@pytest.mark.parametrize("fault", ["read", "receipt", "doc"])
def test_auto_pull_deploy_auto_sequence_recovers_normalized_unconfirmed_batch(
    monkeypatch, tmp_path, cross, fault
):
    data, h, w = _install_auto(monkeypatch, tmp_path, cross)
    with monkeypatch.context() as m:
        if fault == "read":
            original_read = deploy._readback
            hit = []

            def read(site, title):
                if title == OCT_TITLE and title in h.saved and not hit:
                    hit.append(True)
                    raise ConnectionError("lost readback")
                return original_read(site, title)

            m.setattr(deploy, "_readback", read)
        elif fault == "receipt":
            original_record = receipts.record

            def record(d, month, text):
                if month == "2026-10":
                    raise PermissionError("lost receipt")
                return original_record(d, month, text)

            m.setattr(receipts, "record", record)
        else:
            h.behavior["fail_titles_once"] = {
                OCT_DOC: ConnectionError("doc unavailable")
            }
        with pytest.raises((SystemExit, ConnectionError, PermissionError)):
            auto.main()

    assert (data / "chain_pending.json").exists()
    assert _target_rows(w[OCT_TITLE], TID)[0]["t"] == "贝阿托莉丝"
    _normalize_online(w)

    results = [
        _call_rc(auto.main),
        pull_wiki.main(),
        deploy.main(),
        _call_rc(auto.main),
    ]
    assert results == [0, 0, 0, 0], results
    _assert_clean_converged(data, w, cross=cross)
    assert len(_target_rows(w[OCT_TITLE], C_TID)) == 1
    assert (
        json.loads((data / "sync_state.json").read_text(encoding="utf-8"))[
            "last_original_id"
        ]
        == C_TID
    )
    saved = list(h.saved)
    assert _call_rc(auto.main) == deploy.main() == 0
    assert h.saved == saved


def test_finish_window_tamper_is_not_absorbed_as_rule_drift(monkeypatch, tmp_path):
    data, h, w = _setup(monkeypatch, tmp_path, cross=True)
    _trip(monkeypatch, data, h, "doc")
    _normalize_online(w)
    zh_before = (data / "zh.json").read_bytes()

    original_doc = deploy._deploy_doc
    tampered = []

    def doc(site, month):
        ok = original_doc(site, month)
        if ok and not tampered:
            tampered.append(True)
            w[OCT_TITLE] = w[OCT_TITLE].replace('t = "乙译"', 't = "窗口期人工改"')
            h.revisions[OCT_TITLE] = h.revisions.get(OCT_TITLE, 1) + 1
        return ok

    monkeypatch.setattr(deploy, "_deploy_doc", doc)
    assert deploy.main() == 1
    assert "窗口期人工改" in w[OCT_TITLE]
    assert (data / "zh.json").read_bytes() == zh_before
    assert (data / "month_moves.json").exists()
    assert receipts.load(data)


def test_unconfirmed_base_row_t_normalization_updates_base(monkeypatch, tmp_path):
    base_row = _fields("2026-10-02 [基线]", "十月旧基线", "贝阿托莉丝")
    data, h, w = make_world(monkeypatch, tmp_path, {TID: _raw_rec("甲原文")}, {})
    a_fields = list(parse_table(w[OCT_TITLE])[0][0])
    (data / "lua_base" / "2026-10.lua").write_text(_emit(base_row), encoding="utf-8")
    (data / "lua_live" / "2026-10.lua").write_text(
        _emit(base_row, a_fields), encoding="utf-8"
    )
    w[OCT_TITLE] = _emit(base_row, a_fields).rstrip("\n")
    w.pop(OCT_DOC, None)
    h.revisions.pop(OCT_DOC, None)
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")
    tw = {TID: _raw_rec("甲原文"), TID2: _raw_rec("乙原文")}
    state.write_json(data / "tweets.json", tw)
    state.write_json(data / "zh.json", {TID2: _zh("乙译")})
    build.main(data)
    state.mark_pending(data / "chain_pending.json", {"ids": [TID2]})
    assert verify_rt.main(data) == 0

    _trip(monkeypatch, data, h, "read")
    _normalize_online(w)
    assert deploy.main() == 0
    assert "碧翠丝" in w[OCT_TITLE]
    assert "碧翠丝" in (data / "lua_base" / "2026-10.lua").read_text(encoding="utf-8")
    assert (data / "lua_live" / "2026-10.lua").read_bytes() == (
        data / "lua" / "2026-10.lua"
    ).read_bytes()
    build.main(data)
    assert verify_rt.main(data) == 0
    assert "碧翠丝" in (data / "lua" / "2026-10.lua").read_text(encoding="utf-8")


def _call_rc(func):
    try:
        return func() or 0
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1


def _setup_swap(monkeypatch, tmp_path):
    data, h, w = make_world(monkeypatch, tmp_path, {}, {})
    sep = (
        _fields("2026-10-06 [基线]", "九月迁出", "贝阿托莉丝"),
        _fields("2026-09-02 [基线]", "留在九月"),
    )
    oct_rows = (
        _fields("2026-09-24 [基线]", "十月迁出", "贝阿托莉丝"),
        _fields("2026-10-17 [基线]", "留在十月"),
    )
    for month, rows in (("2026-09", sep), ("2026-10", oct_rows)):
        text = _emit(*rows)
        (data / "lua_base" / f"{month}.lua").write_text(text, encoding="utf-8")
        (data / "lua_live" / f"{month}.lua").write_text(text, encoding="utf-8")
    w[SEP_TITLE] = _emit(*sep).rstrip("\n")
    w[OCT_TITLE] = _emit(*oct_rows).rstrip("\n")
    for title in (SEP_DOC, OCT_DOC):
        w.pop(title, None)
        h.revisions.pop(title, None)
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")
    build.main(data)
    assert verify_rt.main(data) == 0
    return data, h, w


def _normalize_pages(w, titles):
    rules = verify_rt.translation_rules()
    changed = False
    for title in titles:
        normalized = rules(w[title]).rstrip("\n")
        if normalized != w[title]:
            w[title] = normalized
            changed = True
    assert changed


def _double_interrupt(monkeypatch, tmp_path, kind, fault):
    """副本/终稿送存中断 → 归一插单 → 重试获归一回执 → /doc 二次失败。"""
    if kind == "swap":
        data, h, w = _setup_swap(monkeypatch, tmp_path)
    else:
        data, h, w = _setup(monkeypatch, tmp_path, cross=True)
    _trip(monkeypatch, data, h, fault, check_pending=(kind != "swap"))
    _normalize_pages(w, (OCT_TITLE, SEP_TITLE))

    h.behavior["fail_titles_once"] = {OCT_DOC: ConnectionError("doc 2nd fail")}
    with pytest.raises(ConnectionError, match="doc 2nd fail"):
        deploy.main()

    rcpts = receipts.load(data)
    assert (data / "month_moves.json").exists()
    assert "2026-10" in rcpts and "碧翠丝" in rcpts["2026-10"]
    assert rcpts["2026-10"] == w[OCT_TITLE].rstrip("\n")
    assert "碧翠丝" not in (data / "lua" / "2026-10.lua").read_text(encoding="utf-8")
    assert receipts.pending_docs(data)
    return data, h, w


def _target_jt_rows(text, jt):
    return [
        {n: v for n, _, v in fields}
        for fields, _ in parse_table(text)
        if field_value(fields, "jt") == jt
    ]


@pytest.mark.parametrize("kind", ["move", "swap"])
@pytest.mark.parametrize("fault", ["read", "doc"])
def test_double_interrupt_normalized_receipt_move_and_swap(
    monkeypatch, tmp_path, kind, fault
):
    data, h, w = _double_interrupt(monkeypatch, tmp_path, kind, fault)
    month_saves = []
    real_save = deploy.save_guarded

    def track_save(page, **kwargs):
        if page.title in (SEP_TITLE, OCT_TITLE):
            month_saves.append(page.text)
        return real_save(page, **kwargs)

    monkeypatch.setattr(deploy, "save_guarded", track_save)
    h.saved.clear()
    assert deploy.main() == 0
    assert all("贝阿托莉丝" not in text for text in month_saves)
    if kind == "move":
        assert month_saves == []
        _assert_clean_converged(data, w, cross=True)
    else:
        # 线上两月已是归一终稿且回执一致：二次重试不得再写月表或回写未归一稿。
        assert (
            month_saves == [] and SEP_TITLE not in h.saved and OCT_TITLE not in h.saved
        )
        assert OCT_DOC in w and SEP_DOC in w
        assert not (data / "month_moves.json").exists()
        assert not receipts.load(data)
        assert receipts.pending_docs(data) == set()
        assert not receipts.load_intents(data)
        assert verify_rt.main(data) == 0
        assert _target_jt_rows(w[OCT_TITLE], "九月迁出")[0]["t"] == "碧翠丝"
        assert len(_target_jt_rows(w[OCT_TITLE], "九月迁出")) == 1
        assert len(_target_jt_rows(w[SEP_TITLE], "十月迁出")) == 1
        assert len(_target_jt_rows(w[SEP_TITLE], "留在九月")) == 1
        assert len(_target_jt_rows(w[OCT_TITLE], "留在十月")) == 1

    saved = list(h.saved)
    build.main(data)
    assert pull_wiki.main() == deploy.main() == deploy.main() == 0
    assert h.saved == saved


@pytest.mark.parametrize("kind", ["move", "swap"])
@pytest.mark.parametrize(
    "mode", ["human_t", "human_jt", "human_credit", "rollback", "tampered_receipt"]
)
def test_double_interrupt_normalized_receipt_rejects_impure_and_rollback(
    monkeypatch, tmp_path, kind, mode
):
    data, h, w = _double_interrupt(monkeypatch, tmp_path, kind, "doc")
    online_before = w[OCT_TITLE]
    if mode == "rollback":
        w[OCT_TITLE] = (
            (data / "lua_live" / "2026-10.lua").read_text(encoding="utf-8").rstrip("\n")
        )
    elif mode == "tampered_receipt":
        tampered = w[OCT_TITLE].replace('t = "碧翠丝"', 't = "人工改乙"', 1)
        assert tampered != w[OCT_TITLE]
        receipts.record(data, "2026-10", tampered)
    elif mode == "human_t":
        w[OCT_TITLE] = w[OCT_TITLE].replace('t = "碧翠丝"', 't = "人工改乙"', 1)
    elif mode == "human_jt":
        marker = "十月旧基线" if kind == "move" else "留在十月"
        w[OCT_TITLE] = w[OCT_TITLE].replace(marker, "人工改原文", 1)
    else:
        if kind == "move":
            w[OCT_TITLE] = w[OCT_TITLE].replace("Kimi K3", "人工署名", 1)
        else:
            w[OCT_TITLE] = w[OCT_TITLE].replace("[基线]", "[人工基线]", 1)

    if mode == "tampered_receipt":
        assert w[OCT_TITLE] == online_before
    else:
        assert w[OCT_TITLE] != online_before
    before_w = dict(w)
    before_rcpts = receipts.load(data)
    before_zh = (data / "zh.json").read_bytes()
    before_journal = (data / "month_moves.json").read_bytes()
    h.saved.clear()
    assert deploy.main() == 1
    assert h.saved == [] and w == before_w
    assert receipts.load(data) == before_rcpts
    assert (data / "zh.json").read_bytes() == before_zh
    assert (data / "month_moves.json").read_bytes() == before_journal


def test_ordinary_rule_readback_drift_does_not_modify_local_translation(
    monkeypatch, tmp_path
):
    data, h, w = _setup(monkeypatch, tmp_path, cross=False)
    _trip(monkeypatch, data, h, "read")
    _normalize_online(w)
    before = (data / "zh.json").read_bytes()
    second_read = deploy._readback

    def intervene(site, title):
        if title == OCT_TITLE:
            w[title] = w[title].replace("碧翠丝", "人工改译")
        return second_read(site, title)

    h.saved.clear()
    monkeypatch.setattr(deploy, "_readback", intervene)
    assert deploy.main() == 1
    assert "人工改译" in w[OCT_TITLE] and h.saved == []
    assert (data / "zh.json").read_bytes() == before
    assert not receipts.load(data) and receipts.load_intents(data)


def test_ordinary_existing_intent_rejects_later_local_rule_draft(monkeypatch, tmp_path):
    data, h, w = _setup(monkeypatch, tmp_path, cross=False)
    _trip(monkeypatch, data, h, "receipt")
    intent = receipts.load_intents(data)["2026-10"]
    assert not receipts.load(data)

    zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    zh[TID2]["zh"] = "贝阿托莉丝"
    state.write_json(data / "zh.json", zh)
    build.main(data)
    later_local = (data / "lua" / "2026-10.lua").read_text(encoding="utf-8")
    online = verify_rt.translation_rules()(later_local).rstrip("\n")
    assert "碧翠丝" in online
    assert pull_wiki.rule_only_tq_replay(later_local, online)
    assert not pull_wiki.rule_only_tq_replay(intent, online)

    w[OCT_TITLE] = online
    before_w = dict(w)
    before_zh = (data / "zh.json").read_bytes()
    before_lua = (data / "lua" / "2026-10.lua").read_bytes()
    h.saved.clear()
    assert deploy.main() == 1
    assert h.saved == [] and w == before_w
    assert (data / "zh.json").read_bytes() == before_zh
    assert (data / "lua" / "2026-10.lua").read_bytes() == before_lua
    assert (data / "chain_pending.json").exists()

    # 同一现场改为持久意图的纯规则重放后可以继续。
    w[OCT_TITLE] = verify_rt.translation_rules()(intent).rstrip("\n")
    assert deploy.main() == 0
    _assert_clean_converged(data, w, cross=False)


def test_ordinary_confirmed_receipt_rejects_old_intent_and_old_live_rules(
    monkeypatch, tmp_path
):
    # 旧意图：pull 等路径会更新回执而不重写旧 intent 文件；远端变为旧意图的规则重放。
    data, h, w = _setup(monkeypatch, tmp_path, cross=False)
    _trip(monkeypatch, data, h, "doc")
    confirmed = receipts.load(data)["2026-10"]
    old_intent = confirmed.replace("甲原文", "旧意图原文", 1)
    assert old_intent != confirmed
    receipts.record_intent(data, "2026-10", old_intent)

    online = verify_rt.translation_rules()(old_intent).rstrip("\n")
    assert pull_wiki.rule_only_tq_replay(old_intent, online)
    assert not pull_wiki.rule_only_tq_replay(confirmed, online)
    w[OCT_TITLE] = online

    before_w = dict(w)
    before_zh = (data / "zh.json").read_bytes()
    h.saved.clear()
    assert deploy.main() == 1
    assert h.saved == [] and w == before_w
    assert (data / "zh.json").read_bytes() == before_zh
    assert receipts.load(data)["2026-10"] == confirmed

    assert pull_wiki.main() == 1
    assert (data / "zh.json").read_bytes() == before_zh
    assert receipts.load(data)["2026-10"] == confirmed

    # 旧快照：已有确切回执后远端变成旧 lua_live 快照的规则重放。
    data2, h2, w2 = _setup(monkeypatch, tmp_path / "second", cross=False)
    _trip(monkeypatch, data2, h2, "doc")
    confirmed2 = receipts.load(data2)["2026-10"]
    # 回执覆盖同月 lua_live 参与快照核对；把带待归一译文的旧快照写入快照文件。
    old_live = (
        (data2 / "lua_live" / "2026-10.lua")
        .read_text(encoding="utf-8")
        .replace('jt = "甲原文"', 'jt = "甲原文", t = "贝阿托莉丝"', 1)
    )
    (data2 / "lua_live" / "2026-10.lua").write_text(old_live, encoding="utf-8")
    old_rules = verify_rt.translation_rules()(old_live).rstrip("\n")
    assert pull_wiki.rule_only_tq_replay(old_live, old_rules)
    assert not pull_wiki.rule_only_tq_replay(confirmed2, old_rules)
    w2[OCT_TITLE] = old_rules
    before_w2 = dict(w2)
    h2.saved.clear()
    assert deploy.main() == 1
    assert h2.saved == [] and w2 == before_w2
