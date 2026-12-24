"""NekoQuote wiki 回写的删除语义（离线）。"""

import json
import runpy
import sys
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest
from filelock import FileLock

import pywikibot as pwb

sys.path.insert(0, str(Path(__file__).parents[1]))
from test_nekoquote_deploy import FakeSite, FakeWiki

import src.nekoquote as pkg
from src.nekoquote import (
    bootstrap,
    build,
    deploy,
    llm,
    pull_wiki,
    verify_rt,
)
from src.nekoquote import state as nq_state
from src.tools.audit_translation_log import _build_replay

TID = "2105311705297846272"  # 2026-10-01
QID = "456"
SRC = f"https://twitter.com/nezumiironyanko/status/{TID}"


def test_empty_translation_is_removed():
    zh = {TID: {"zh": "旧译"}}
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    fields = [("src", '"', SRC), ("jt", '"', "原文"), ("t", '"', "")]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert "zh" not in zh[TID]


def test_missing_fields_are_removed_and_not_rebuilt(monkeypatch, tmp_path):
    zh = {TID: {"zh": "旧译"}, QID: {"qzh": "提问译文"}}
    tw = {
        TID: {
            "text": "原文",
            "author": "nezumiironyanko",
            "reply_to": QID,
        },
        QID: {"text": "提问", "author": "fan"},
    }
    fields = [("src", '"', SRC)]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (2, 2)
    assert "text" not in tw[TID] and "text" not in tw[QID]
    assert "zh" not in zh[TID] and "qzh" not in zh[QID]

    monkeypatch.setattr(build, "DATA", tmp_path)
    (tmp_path / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (tmp_path / "zh.json").write_text(json.dumps(zh), encoding="utf-8")
    buckets = {}
    assert build.merge_raw(buckets, set()) == 1
    names = [name for name, _, _ in buckets["2026-10"][0]["fields"]]
    assert names == ["src"]


def test_new_wiki_translation_creates_updates_and_deletes_local_record():
    zh = {}
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}

    fields = [("src", '"', SRC), ("jt", '"', "原文"), ("t", '"', "人工译文")]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[TID]["zh"] == "人工译文"

    fields[-1] = ("t", '"', "修订译文")
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[TID]["zh"] == "修订译文"

    assert pull_wiki.writeback_entry("2026-10", fields[:-1], zh, tw) == (1, 0)
    assert "zh" not in zh[TID]
    assert zh[TID]["zh_deleted"] is True


def run_translate_without_llm(monkeypatch, tmp_path, tw, zh):
    (tmp_path / "lua_base").mkdir(exist_ok=True)
    (tmp_path / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (tmp_path / "zh.json").write_text(json.dumps(zh), encoding="utf-8")
    monkeypatch.setattr(pkg, "DATA", tmp_path)
    monkeypatch.setattr(build, "DATA", tmp_path)
    monkeypatch.setattr(
        llm,
        "get_config",
        lambda provider: ("https://example.invalid", "key", "model"),
    )

    def unexpected_chat(*args, **kwargs):
        raise AssertionError("被人工删除的译文不应重新调用 LLM")

    monkeypatch.setattr(llm, "chat", unexpected_chat)
    monkeypatch.delitem(sys.modules, "src.nekoquote.translate", raising=False)
    monkeypatch.setattr(sys, "argv", ["translate"])
    runpy.run_module("src.nekoquote.translate", run_name="__main__")


def test_deleted_answer_is_not_regenerated_or_rebuilt(monkeypatch, tmp_path):
    zh = {TID: {"zh": "旧译"}}
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    fields = [("src", '"', SRC), ("jt", '"', "原文")]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[TID]["zh_deleted"] is True

    run_translate_without_llm(monkeypatch, tmp_path, tw, zh)
    buckets = {}
    assert build.merge_raw(buckets, set()) == 1
    names = [name for name, _, _ in buckets["2026-10"][0]["fields"]]
    assert names == ["src", "jt"]


def test_deleted_question_is_not_regenerated_or_rebuilt(monkeypatch, tmp_path):
    zh = {
        TID: {"zh": "回答译文", "provider": "kimi", "model": "K3"},
        QID: {"qzh": "旧提问译文"},
    }
    tw = {
        TID: {
            "text": "原文",
            "author": "nezumiironyanko",
            "reply_to": QID,
        },
        QID: {"text": "提问", "author": "fan"},
    }
    fields = [
        ("src", '"', SRC),
        ("jt", '"', "原文"),
        ("jq", '"', "提问"),
        ("t", '"', "回答译文"),
    ]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[QID]["qzh_deleted"] is True

    run_translate_without_llm(monkeypatch, tmp_path, tw, zh)
    buckets = {}
    assert build.merge_raw(buckets, set()) == 1
    names = [name for name, _, _ in buckets["2026-10"][0]["fields"]]
    assert "q" not in names
    assert "jq" in names and "t" in names


def test_explicit_empty_answer_without_record_is_suppressed(monkeypatch, tmp_path):
    zh = {}
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    fields = [("src", '"', SRC), ("jt", '"', "原文"), ("t", '"', "")]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[TID]["zh_deleted"] is True and "zh" not in zh[TID]

    run_translate_without_llm(monkeypatch, tmp_path, tw, zh)
    buckets = {}
    build.merge_raw(buckets, set())
    names = [name for name, _, _ in buckets["2026-10"][0]["fields"]]
    assert "t" not in names


def test_explicit_empty_question_without_record_is_suppressed(monkeypatch, tmp_path):
    zh = {TID: {"zh": "回答译文", "provider": "kimi", "model": "K3"}}
    tw = {
        TID: {
            "text": "原文",
            "author": "nezumiironyanko",
            "reply_to": QID,
        },
        QID: {"text": "提问", "author": "fan"},
    }
    fields = [
        ("src", '"', SRC),
        ("jt", '"', "原文"),
        ("jq", '"', "提问"),
        ("q", '"', ""),
        ("t", '"', "回答译文"),
    ]
    assert pull_wiki.writeback_entry("2026-10", fields, zh, tw) == (1, 0)
    assert zh[QID]["qzh_deleted"] is True and "qzh" not in zh[QID]

    run_translate_without_llm(monkeypatch, tmp_path, tw, zh)
    buckets = {}
    build.merge_raw(buckets, set())
    names = [name for name, _, _ in buckets["2026-10"][0]["fields"]]
    assert "q" not in names and "t" in names


OLD_LIVE = build.emit_table([])


def run_pull_wiki_with_online(
    monkeypatch, tmp_path, tw, zh, online, live_text, before=None, extra_online=None
):
    base_dir = tmp_path / "lua_base"
    base_dir.mkdir(exist_ok=True)
    complete = tmp_path / "lua_base.complete"
    live_dir = tmp_path / "lua_live"
    live_dir.mkdir(exist_ok=True)
    extra_online = dict(extra_online or {})
    if not complete.exists():
        # 另一张真实非空基线支持测试单月空表；不让更早的完整性门禁掩盖回写断言。
        sep = extra_online.setdefault(
            "2026-09", build.emit_table([{"fields": [("src", '"', "2026-09-01")]}])
        )
        for directory in (base_dir, live_dir):
            (directory / "2026-09.lua").write_text(sep, encoding="utf-8")
        bootstrap.write_complete(base_dir, complete)
    (tmp_path / "zh.json").write_text(json.dumps(zh), encoding="utf-8")
    (tmp_path / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (tmp_path / "lua_live" / "2026-10.lua").write_text(live_text, encoding="utf-8")

    page_texts = {**extra_online, "2026-10": online}
    fake_pages = {
        month: SimpleNamespace(text=text.rstrip("\n"))
        for month, text in sorted(page_texts.items())
    }

    monkeypatch.setattr(pkg, "DATA", tmp_path)
    monkeypatch.setattr(pull_wiki, "DATA", tmp_path)
    monkeypatch.setattr(build, "DATA", tmp_path)
    monkeypatch.setattr(pwb, "Site", lambda *args: object())
    monkeypatch.setattr(pull_wiki, "collect_pages", lambda site: fake_pages)
    monkeypatch.setattr(
        pull_wiki.pagegenerators, "PreloadingGenerator", lambda pages: pages
    )
    if before:
        before()
    return pull_wiki._main()


@pytest.mark.parametrize("has_old", [False, True])
def test_no_false_provenance_or_poisoned_json(monkeypatch, tmp_path, has_old):
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    record = {"zh": "模型译文", "provider": "kimi", "model": "K3"}
    zh = {TID: record} if has_old else {}
    entry = build.raw_tweet_entry(TID, tw[TID], None)
    if has_old:
        build._add_translation(entry, record)
        entry["fields"].pop()
    entry["fields"].append(("t", '"', "人工译文"))
    online = build.emit_table([entry])
    assert (
        run_pull_wiki_with_online(monkeypatch, tmp_path, tw, zh, online, OLD_LIVE) == 1
    )
    assert json.loads((tmp_path / "zh.json").read_bytes()) == zh
    assert (tmp_path / "lua_live/2026-10.lua").read_text() == OLD_LIVE


@pytest.mark.parametrize(
    "bad", ["", "local p = {}\n\np.list = {", build.emit_table([])]
)
def test_failed_pull_preserves_good_baseline(monkeypatch, tmp_path, bad):
    base = tmp_path / "lua_base"
    base.mkdir()
    good = build.emit_table([build.raw_tweet_entry(TID, {"text": "原文"}, None)])
    original = base / "2026-10.lua"
    original.write_text(good, encoding="utf-8")
    before = original.read_bytes()
    assert run_pull_wiki_with_online(monkeypatch, tmp_path, {}, {}, bad, good) == 1
    assert original.read_bytes() == before


def test_pull_and_chain_use_the_same_manifest(monkeypatch, tmp_path):
    from src.nekoquote import bootstrap

    monkeypatch.setattr(bootstrap, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "BASE", tmp_path / "lua_base")
    monkeypatch.setattr(bootstrap, "COMPLETE", tmp_path / "lua_base.complete")
    bootstrap.BASE.mkdir()
    old = build.emit_table(
        [{"fields": [("src", '"', "2026-10-01"), ("jt", '"', "原文")]}]
    )
    (bootstrap.BASE / "2026-10.lua").write_text(old, encoding="utf-8")
    bootstrap.write_complete()
    new = old.replace("原文", "新原文")
    assert run_pull_wiki_with_online(monkeypatch, tmp_path, {}, {}, new, old) == 0
    assert not bootstrap.needed()
    assert json.loads(bootstrap.COMPLETE.read_bytes()) == bootstrap.complete_manifest(
        bootstrap.BASE
    )


def test_pull_wiki_refreshes_replayable_live_snapshot(monkeypatch, tmp_path):
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    online = build.emit_table([build.raw_tweet_entry(TID, tw[TID], None)])
    assert (
        run_pull_wiki_with_online(
            monkeypatch, tmp_path, tw, {TID: {"zh": "旧译"}}, online, online
        )
        == 0
    )
    assert (tmp_path / "lua_live" / "2026-10.lua").read_text(encoding="utf-8") == online


def test_pull_replays_existing_empty_month_without_creating_missing_months(
    monkeypatch, tmp_path
):
    online = "local p = {}\n\np.list = {}\n\nreturn p\n"
    base = tmp_path / "lua_base"
    base.mkdir()
    (base / "2026-10.lua").write_text(online, encoding="utf-8")

    assert run_pull_wiki_with_online(monkeypatch, tmp_path, {}, {}, online, online) == 0
    for directory in ("lua", "lua_live"):
        months = {p.name: p for p in (tmp_path / directory).glob("*.lua")}
        assert set(months) == {"2026-09.lua", "2026-10.lua"}
        month = months["2026-10.lua"]
        assert month.read_text(encoding="utf-8") == online


def test_unparseable_month_is_not_an_empty_month(monkeypatch, tmp_path):
    base = tmp_path / "lua_base"
    base.mkdir()
    broken = "local p = {}\n\np.list = {\n"
    (base / "2026-10.lua").write_text(broken, encoding="utf-8")

    assert (
        run_pull_wiki_with_online(monkeypatch, tmp_path, {}, {}, broken, OLD_LIVE) == 1
    )
    assert not (tmp_path / "lua" / "2026-10.lua").exists()
    assert (tmp_path / "lua_live" / "2026-10.lua").read_text(
        encoding="utf-8"
    ) == OLD_LIVE


def test_unreplayable_online_edit_is_rejected_before_live_refresh(
    monkeypatch, tmp_path
):
    tw = {TID: {"text": "原文", "author": "nezumiironyanko"}}
    entry = build.raw_tweet_entry(TID, tw[TID], None)
    entry["fields"][0] = ("src", '"', entry["fields"][0][2] + " · 人工复核")
    online = build.emit_table([entry])
    assert (
        run_pull_wiki_with_online(monkeypatch, tmp_path, tw, {}, online, OLD_LIVE) == 1
    )
    assert (tmp_path / "lua_live" / "2026-10.lua").read_text(
        encoding="utf-8"
    ) == OLD_LIVE


def test_stale_output_cannot_participate_in_replay(monkeypatch, tmp_path):
    online = build.emit_table([build.raw_tweet_entry(TID, {"text": "线上独有"}, None)])
    sep_online = build.emit_table(
        [{"fields": [("src", '"', "2026-09-01"), ("jt", '"', "九月基线")]}]
    )
    (tmp_path / "lua_base").mkdir()
    (tmp_path / "lua_base/2026-09.lua").write_text(sep_online, encoding="utf-8")

    def inject_stale():
        outdir = tmp_path / "lua"
        outdir.mkdir()
        (outdir / "2026-10.lua").write_text(online, encoding="utf-8")

    assert (
        run_pull_wiki_with_online(
            monkeypatch,
            tmp_path,
            {},
            {},
            online,
            OLD_LIVE,
            before=inject_stale,
            extra_online={"2026-09": sep_online},
        )
        == 1
    )
    assert (tmp_path / "lua/2026-10.lua").read_text(encoding="utf-8") == online
    assert (tmp_path / "lua_live" / "2026-10.lua").read_text(
        encoding="utf-8"
    ) == OLD_LIVE


def test_missing_raw_entry_aborts_without_writing(monkeypatch, tmp_path):
    (tmp_path / "lua_base").mkdir()
    (tmp_path / "zh.json").write_text("{}", encoding="utf-8")
    (tmp_path / "tweets.json").write_text(
        json.dumps({TID: {"text": "原文", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(pkg, "DATA", tmp_path)

    class FakeSite:
        def allpages(self, **kwargs):
            return []

    monkeypatch.setattr(pwb, "Site", lambda *args: FakeSite())
    monkeypatch.delitem(sys.modules, "src.nekoquote.pull_wiki")
    monkeypatch.setattr(sys, "argv", ["pull_wiki"])
    try:
        runpy.run_module("src.nekoquote.pull_wiki", run_name="__main__")
    except SystemExit as exc:
        code = int(exc.code or 0)
    else:
        code = 0
    assert code == 1
    assert (
        json.loads((tmp_path / "tweets.json").read_text(encoding="utf-8"))[TID]["text"]
        == "原文"
    )


OCT = "2026-10"
OCT_TITLE = f"Module:NekoQuote/{OCT}"
OCT_DOC = f"{OCT_TITLE}/doc"
SEP_TITLE = "Module:NekoQuote/2026-09"
TID2 = "2105311705297846273"


def make_world(monkeypatch, tmp_path, tw, zh):
    data = tmp_path / "data"
    (data / "lua_base").mkdir(parents=True)
    base_sep = build.emit_table(
        [
            {
                "fields": [
                    ("src", '"', "2026-09-01 [https://example.com 基线]"),
                    ("jt", '"', "九月基线"),
                ]
            }
        ]
    )
    (data / "lua_base" / "2026-09.lua").write_text(base_sep, encoding="utf-8")
    (data / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (data / "zh.json").write_text(json.dumps(zh), encoding="utf-8")
    (data / "ep_marks.json").write_text("{}", encoding="utf-8")
    build.main(data)
    (data / "lua_live").mkdir()
    for p in (data / "lua").glob("*.lua"):
        (data / "lua_live" / p.name).write_bytes(p.read_bytes())
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")
    wiki = {
        "Module:NekoQuote": build.MAIN.rstrip("\n"),
        SEP_TITLE: (data / "lua/2026-09.lua").read_text(encoding="utf-8").rstrip("\n"),
        OCT_DOC: "{{NekoQuoteDoc}}",
        "Module:NekoQuote/2026-09/doc": "{{NekoQuoteDoc}}",
    }
    for p in (data / "lua").glob("*.lua"):
        wiki[f"Module:NekoQuote/{p.stem}"] = p.read_text(encoding="utf-8").rstrip("\n")
    harness = FakeWiki(wiki, {})

    monkeypatch.setattr(pkg, "DATA", data)
    for mod in (pull_wiki, build, deploy, verify_rt):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(bootstrap, "DATA", data)
    monkeypatch.setattr(bootstrap, "BASE", data / "lua_base")
    monkeypatch.setattr(bootstrap, "COMPLETE", data / "lua_base.complete")
    monkeypatch.setattr(pwb, "Site", lambda *a, **k: FakeSite())
    monkeypatch.setattr(pwb, "Page", lambda site, title: harness.page(title))
    monkeypatch.setattr(
        pull_wiki.pagegenerators, "PreloadingGenerator", lambda it: list(it)
    )

    def fake_collect(site):
        months = set()
        for key in wiki:
            if key.startswith("Module:NekoQuote/") and not key.endswith("/doc"):
                stem = key.rsplit("/", 1)[-1]
                if len(stem) == 7 and stem[4] == "-":
                    months.add(stem)
        return {
            m: SimpleNamespace(text=wiki[f"Module:NekoQuote/{m}"])
            for m in sorted(months)
        }

    monkeypatch.setattr(pull_wiki, "collect_pages", fake_collect)
    return data, harness, wiki


def _raw_rec(text):
    return {"text": text, "author": "nezumiironyanko"}


def test_pull_pending_merges_human_jt_keeps_pending_and_deploys(monkeypatch, tmp_path):
    zh1 = {"zh": "译文甲", "provider": "kimi", "model": "K3"}
    zh2 = {"zh": "译文乙", "provider": "kimi", "model": "K3"}
    data, _, wiki = make_world(
        monkeypatch, tmp_path, {TID: _raw_rec("原文甲")}, {TID: dict(zh1)}
    )

    # 同月新推入库但尚未部署：本地 lua 含 TID2，线上与 lua_live 不含。
    tw = {TID: _raw_rec("原文甲"), TID2: _raw_rec("原文乙")}
    zh = {TID: dict(zh1), TID2: dict(zh2)}
    (data / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (data / "zh.json").write_text(json.dumps(zh), encoding="utf-8")
    build.main(data)
    nq_state.mark_pending(data / "chain_pending.json", {"ids": [TID2]})

    # 同月线上有人改了已上线条目的 jt，deploy 因三方不一致拒绝。
    wiki[OCT_TITLE] = wiki[OCT_TITLE].replace("原文甲", "原文甲人工修订")
    online_before = wiki[OCT_TITLE]
    assert deploy.main() == 1
    assert wiki[OCT_TITLE] == online_before

    # pull_wiki 吸收线上 jt、验证已上线部分、保留未发 pending 并更新 live 快照。
    assert pull_wiki.main() == 0
    assert nq_state.pending_ids(data / "chain_pending.json") == {TID2}
    assert json.loads((data / "tweets.json").read_text())[TID2]["text"] == "原文乙"
    assert wiki[OCT_TITLE] == online_before  # pull 本身不写 wiki
    live_snap = (data / "lua_live/2026-10.lua").read_text(encoding="utf-8")
    assert live_snap == online_before + "\n"
    lua_now = (data / "lua/2026-10.lua").read_text(encoding="utf-8")
    assert "原文甲人工修订" in lua_now and "译文乙" in lua_now
    assert bootstrap.needed() is False
    assert verify_rt.main() == 0

    # 模拟重启后未部署先再次 pull：幂等且 pending 仍在。
    assert pull_wiki.main() == 0
    assert nq_state.pending_ids(data / "chain_pending.json") == {TID2}

    # 随后直接部署即可合并上线，且保留线上人工 jt 与新推。
    assert deploy.main() == 0
    assert "原文甲人工修订" in wiki[OCT_TITLE]
    assert "译文乙" in wiki[OCT_TITLE]
    assert (data / "lua_live/2026-10.lua").read_text(encoding="utf-8") == (
        data / "lua/2026-10.lua"
    ).read_text(encoding="utf-8")
    nq_state.clear_pending(data / "chain_pending.json")
    assert pull_wiki.main() == 0
    assert "译文乙" in (data / "lua/2026-10.lua").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "mode", ["empty", "legacy_dict", "other_id", "published_deleted"]
)
def test_pull_pending_does_not_forgive_unverified_missing(monkeypatch, tmp_path, mode):
    zh1 = {"zh": "译文甲", "provider": "kimi", "model": "K3"}
    zh2 = {"zh": "译文乙", "provider": "kimi", "model": "K3"}
    if mode == "published_deleted":
        # TID 已在 lua_live 上线；线上删掉 TID，pending 谎报 TID 未发也不能豁免。
        data, _, wiki = make_world(
            monkeypatch,
            tmp_path,
            {TID: _raw_rec("原文甲"), TID2: _raw_rec("原文乙")},
            {TID: dict(zh1), TID2: dict(zh2)},
        )
        entries = build.parse_table(wiki[OCT_TITLE])
        only_tid2 = build.emit_table(
            [{"fields": f} for f, _ in entries if TID not in str(f)]
        ).rstrip("\n")
        wiki[OCT_TITLE] = only_tid2
        nq_state.mark_pending(data / "chain_pending.json", {"ids": [TID]})
        old_live = (data / "lua_live/2026-10.lua").read_bytes()
        assert pull_wiki.main() == 1
        assert (data / "lua_live/2026-10.lua").read_bytes() == old_live
        return

    data, _, wiki = make_world(
        monkeypatch, tmp_path, {TID: _raw_rec("原文甲")}, {TID: dict(zh1)}
    )
    tw = {TID: _raw_rec("原文甲"), TID2: _raw_rec("原文乙")}
    (data / "tweets.json").write_text(json.dumps(tw), encoding="utf-8")
    (data / "zh.json").write_text(
        json.dumps({TID: dict(zh1), TID2: dict(zh2)}), encoding="utf-8"
    )
    pending = data / "chain_pending.json"
    if mode == "empty":
        pending.touch()
    elif mode == "legacy_dict":
        nq_state.write_json(pending, {})
    else:
        nq_state.mark_pending(pending, {"ids": ["9999999999999999999"]})
    old_live = (data / "lua_live/2026-10.lua").read_bytes()
    assert pull_wiki.main() == 1
    assert (data / "lua_live/2026-10.lua").read_bytes() == old_live
    assert pending.exists()


@pytest.mark.parametrize("kind", ["ok", "human_t", "human_jt_too", "human_src"])
def test_pull_rule_normalized_tq_keeps_model_attribution(monkeypatch, tmp_path, kind):
    qid = "456"
    tw = {
        TID: {**_raw_rec("贝阿托莉丝 原文"), "reply_to": qid},
        qid: {"text": "@fan 贝阿托莉丝 提问", "author": "fan"},
    }
    zh = {
        TID: {"zh": "贝阿托莉丝", "provider": "kimi", "model": "K3"},
        qid: {"qzh": "贝阿托莉丝是谁"},
    }
    data, _, wiki = make_world(monkeypatch, tmp_path, tw, zh)
    apply_rules = _build_replay(Counter())
    live_text = (data / "lua_live/2026-10.lua").read_text(encoding="utf-8")
    online = apply_rules(live_text).rstrip("\n")
    assert 't = "碧翠丝"' in online
    assert 't = "贝阿托莉丝"' not in online
    assert 'jt = "贝阿托莉丝 原文"' in online  # jq/jt 受保护不归一
    if kind == "human_t":
        online = online.replace('t = "碧翠丝"', 't = "人工私改"')
    elif kind == "human_jt_too":
        online = online.replace('jt = "贝阿托莉丝 原文"', 'jt = "人工改日文"')
    elif kind == "human_src":
        online = online.replace(" · 译：Kimi K3", " · 译：Kimi K3 人工加签")
    wiki[OCT_TITLE] = online
    old_zh_bytes = (data / "zh.json").read_bytes()

    rc = pull_wiki.main()
    if kind != "ok":
        assert rc == 1
        assert (data / "zh.json").read_bytes() == old_zh_bytes
        return

    assert rc == 0
    saved_zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved_zh[TID]["zh"] == "碧翠丝"
    assert saved_zh[TID]["provider"] == "kimi"
    assert saved_zh[TID]["model"] == "K3"
    assert saved_zh[qid]["qzh"] == "碧翠丝是谁"
    # 后续 build 保持线上归一结果，不对 zh.json 全局跑规则，也不反弹。
    build.main(data)
    rebuilt = (data / "lua/2026-10.lua").read_text(encoding="utf-8").rstrip("\n")
    assert rebuilt == online


@pytest.mark.parametrize("field", ["t", "q"])
@pytest.mark.parametrize("mode", ["empty", "remove"])
def test_pull_non_base_empty_or_removed_tq_tombstone_full_cycle(
    monkeypatch, tmp_path, field, mode
):
    qid = "456"
    tw = {
        TID: {**_raw_rec("日文回答"), "reply_to": qid},
        qid: {"text": "@fan 日文提问", "author": "fan"},
    }
    zh = {
        TID: {"zh": "中文回答", "provider": "kimi", "model": "K3"},
        qid: {"qzh": "中文提问"},
    }
    data, _, wiki = make_world(monkeypatch, tmp_path, tw, zh)
    assert not (data / "lua_base/2026-10.lua").exists()

    new_lines = []
    for line in wiki[OCT_TITLE].split("\n"):
        if line.strip().startswith(f"{field} = "):
            if mode == "empty":
                new_lines.append(f'      {field} = "",')
            # mode == "remove" 时直接删行
        else:
            new_lines.append(line)
    wiki[OCT_TITLE] = "\n".join(new_lines)
    online_text = wiki[OCT_TITLE]

    assert pull_wiki.main() == 0
    saved_zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    rec = saved_zh[TID if field == "t" else qid]
    key = "zh" if field == "t" else "qzh"
    assert key not in rec and rec[f"{key}_deleted"] is True
    if field == "t":
        assert "provider" not in rec and "model" not in rec
    assert (data / "lua_live/2026-10.lua").read_text(encoding="utf-8") == (
        online_text + "\n"
    )
    assert verify_rt.main() == 0

    # 完整链后续 build + deploy 可上线收敛，墓碑不被补回。
    build.main(data)
    assert verify_rt.main() == 0
    assert deploy.main() == 0
    assert (data / "lua_live/2026-10.lua").read_bytes() == (
        data / "lua/2026-10.lua"
    ).read_bytes()
    saved_zh2 = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved_zh2[TID if field == "t" else qid][f"{key}_deleted"] is True
    assert "日文回答" in wiki[OCT_TITLE]


@pytest.mark.parametrize("edit", ["format", "new_credit", "new_footnote"])
def test_tombstone_does_not_license_unrelated_changes(monkeypatch, tmp_path, edit):
    zh = {TID: {"zh": "译文", "provider": "kimi", "model": "K3"}}
    data, _, wiki = make_world(monkeypatch, tmp_path, {TID: _raw_rec("原文")}, zh)
    before = (data / "zh.json").read_bytes()
    text = wiki[OCT_TITLE].replace('t = "译文"', 't = ""')
    if edit == "format":
        text = text.replace("jt =", "jt  =")
    elif edit == "new_credit":
        text = text.replace("Kimi K3", "别人")
    else:
        text = text.replace("Kimi K3", "Kimi K3 · 须保留的人工注记")
    wiki[OCT_TITLE] = text
    assert pull_wiki.main() == 1
    assert (data / "zh.json").read_bytes() == before


@pytest.mark.parametrize("cause", ["build_error", "local_edit"])
def test_rule_alignment_never_publishes_partial_or_stale_state(
    monkeypatch, tmp_path, cause
):
    zh = {TID: {"zh": "贝阿托莉丝", "provider": "kimi", "model": "K3"}}
    tw = {TID: _raw_rec("原文")}
    data, harness, wiki = make_world(monkeypatch, tmp_path, tw, zh)
    wiki[OCT_TITLE] = _build_replay(Counter())(wiki[OCT_TITLE])
    tw[TID2] = _raw_rec("新推")
    nq_state.write_json(data / "tweets.json", tw)
    if cause == "local_edit":
        zh[TID]["zh"] = "待核实的另一译文"
        nq_state.write_json(data / "zh.json", zh)
    build.main(data)
    online = wiki.copy()
    lock_path = data / "state.lock"

    def snapshot():
        # Unix 释放锁后仍保留锁文件；它不属于发布数据。
        return {
            p: p.read_bytes() for p in data.rglob("*") if p.is_file() and p != lock_path
        }

    before = snapshot()
    if cause == "build_error":

        def fail_build(*args, **kwargs):
            raise OSError("no space")

        monkeypatch.setattr(build, "main", fail_build)
        with pytest.raises(OSError, match="no space"):
            deploy.main()
    else:
        assert deploy.main() == 1
    with FileLock(lock_path, timeout=0, is_singleton=False):
        assert before == snapshot()
    assert not harness.saved
    assert wiki == online
