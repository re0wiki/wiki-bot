"""混合基线/增量月份回写与基线清单门禁（离线）。"""

import json
import re
from pathlib import Path

import pytest
from test_nekoquote_pull_wiki import (
    OCT_TITLE,
    SEP_TITLE,
    SRC,
    TID,
    TID2,
    _raw_rec,
    make_world,
)

from src.nekoquote import (
    bootstrap,
    build,
    deploy,
    pull_wiki,
    verify_rt,
)
from src.nekoquote.llm import OpenAIConfig
from src.nekoquote.lua_table import field_value


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")


def _add_oct_base(data: Path) -> str:
    row = {
        "fields": [
            ("src", '"', "2026-10-05"),
            ("jt", '"', "十月基线"),
        ]
    }
    text = build.emit_table([row])
    (data / "lua_base/2026-10.lua").write_text(text, encoding="utf-8")
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")
    return text


def _setup_online_raw(monkeypatch, tmp_path, *, oct_has_base: bool, tw: dict, zh: dict):
    data, harness, wiki = make_world(monkeypatch, tmp_path, tw, zh)
    if oct_has_base:
        _add_oct_base(data)
    build.main(data)
    assert deploy.main() == 0
    assert bootstrap.needed() is False
    return data, harness, wiki


def _offline_translate(monkeypatch, data: Path, text: str) -> None:
    from src.nekoquote import translate

    monkeypatch.setattr(translate, "DATA", data)
    monkeypatch.setattr(
        translate, "get_config", lambda: OpenAIConfig("test-key", "fixture", "low")
    )

    def fake_chat(prompt, **kwargs):
        rows = [line for line in prompt.splitlines() if re.match(r"^\d+\t", line)]
        return "\n".join(f"{line.partition(chr(9))[0]}\t{text}" for line in rows)

    monkeypatch.setattr(translate, "chat", fake_chat)
    translate._run_translation()


def _entry_by_tid(lua_text: str, tid: str):
    for fields, _ in build.parse_table(lua_text):
        if f"/status/{tid}" in field_value(fields, "src"):
            return fields
    raise AssertionError(f"月表找不到推文 {tid}")


@pytest.mark.parametrize("oct_has_base", [False, True])
def test_r06_pull_keeps_untranslated_raw_in_queue_then_translates_and_deploys(
    monkeypatch, tmp_path, oct_has_base
):
    data, _, wiki = _setup_online_raw(
        monkeypatch,
        tmp_path,
        oct_has_base=oct_has_base,
        tw={TID2: _raw_rec("十月新推乙")},
        zh={},
    )
    assert f"/status/{TID2}" in wiki[OCT_TITLE]

    wiki[SEP_TITLE] = wiki[SEP_TITLE].replace("九月基线", "九月人工修订")
    assert pull_wiki.main() == 0

    assert TID2 not in build.base_status_ids(data)
    assert bootstrap.needed() is False
    oct_base = data / "lua_base/2026-10.lua"
    if oct_has_base:
        assert oct_base.exists()
        assert "十月基线" in oct_base.read_text(encoding="utf-8")
        assert TID2 not in oct_base.read_text(encoding="utf-8")
    else:
        assert not oct_base.exists()

    from src.nekoquote import translate

    tw_saved = json.loads((data / "tweets.json").read_text(encoding="utf-8"))
    by_text, _ = translate._collect_inputs(tw_saved, build.base_status_ids(data))
    assert by_text.get("十月新推乙") == [TID2]

    _offline_translate(monkeypatch, data, "译乙")
    saved_zh = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved_zh[TID2]["zh"] == "译乙"
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    assert "译乙" in wiki[OCT_TITLE] and "九月人工修订" in wiki[SEP_TITLE]


@pytest.mark.parametrize("provider, label", [("kimi", "Kimi"), ("openai", "OpenAI")])
@pytest.mark.parametrize("oct_has_base", [False, True])
def test_r06_signed_backfill_before_pull_survives_in_lua_and_deploy(
    monkeypatch, tmp_path, oct_has_base, provider, label
):
    data, harness, wiki = _setup_online_raw(
        monkeypatch,
        tmp_path,
        oct_has_base=oct_has_base,
        tw={TID2: _raw_rec("十月新推乙")},
        zh={},
    )
    _write_json(
        data / "zh.json",
        {TID2: {"zh": "译乙", "provider": provider, "model": "fixture"}},
    )
    build.main(data)
    assert "译乙" in (data / "lua/2026-10.lua").read_text(encoding="utf-8")
    assert "译乙" not in wiki[OCT_TITLE]

    wiki[SEP_TITLE] = wiki[SEP_TITLE].replace("九月基线", "九月人工修订")
    if oct_has_base:
        wiki[OCT_TITLE] = wiki[OCT_TITLE].replace("十月基线", "十月基线人工修订")

    assert pull_wiki.main() == 0
    rec = json.loads((data / "zh.json").read_text(encoding="utf-8"))[TID2]
    assert rec["zh"] == "译乙" and "zh_deleted" not in rec
    assert rec["provider"] == provider and rec["model"] == "fixture"
    assert TID2 not in build.base_status_ids(data)
    assert bootstrap.needed() is False

    lua_text = (data / "lua/2026-10.lua").read_text(encoding="utf-8")
    fields = _entry_by_tid(lua_text, TID2)
    assert field_value(fields, "t") == "译乙"
    assert field_value(fields, "src").endswith(f" · 译：{label} fixture")
    if oct_has_base:
        base_text = (data / "lua_base/2026-10.lua").read_text(encoding="utf-8")
        assert "十月基线人工修订" in base_text and TID2 not in base_text
    assert "九月人工修订" in (data / "lua/2026-09.lua").read_text(encoding="utf-8")

    # 重放与再次部署前均不丢补译；直接部署到隔离 wiki。
    assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    assert harness.saved
    assert "译乙" in wiki[OCT_TITLE] and f" · 译：{label} fixture" in wiki[OCT_TITLE]
    if oct_has_base:
        assert "十月基线人工修订" in wiki[OCT_TITLE]
    assert pull_wiki.main() == 0
    build.main(data)
    assert (
        field_value(_entry_by_tid((data / "lua/2026-10.lua").read_text(), TID2), "t")
        == "译乙"
    )


@pytest.mark.parametrize("oct_has_base", [False, True])
@pytest.mark.parametrize("mode", ["remove", "empty"])
def test_r06_explicit_delete_in_mixed_month_not_resurrected(
    monkeypatch, tmp_path, oct_has_base, mode
):
    data, _, wiki = _setup_online_raw(
        monkeypatch,
        tmp_path,
        oct_has_base=oct_has_base,
        tw={TID: _raw_rec("十月原文")},
        zh={TID: {"zh": "译乙", "provider": "kimi", "model": "K3"}},
    )
    lines = []
    for line in wiki[OCT_TITLE].split("\n"):
        if line.strip().startswith("t = "):
            if mode == "empty":
                lines.append('      t = "",')
        else:
            lines.append(line)
    wiki[OCT_TITLE] = "\n".join(lines)

    assert pull_wiki.main() == 0
    rec = json.loads((data / "zh.json").read_text(encoding="utf-8"))[TID]
    assert "zh" not in rec and rec["zh_deleted"] is True
    assert (
        field_value(_entry_by_tid((data / "lua/2026-10.lua").read_text(), TID), "t")
        == ""
    )

    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    assert "译乙" not in wiki[OCT_TITLE]
    assert pull_wiki.main() == 0
    rec2 = json.loads((data / "zh.json").read_text(encoding="utf-8"))[TID]
    assert "zh" not in rec2 and rec2["zh_deleted"] is True


def test_r06_shared_pending_qzh_and_pending_rows_verified(monkeypatch, tmp_path):
    nov_id = str(int(TID) + (32 * 86400000 << 22))
    qid = "456"
    tw = {
        TID: {**_raw_rec("十月回答"), "reply_to": qid},
        nov_id: {**_raw_rec("十一月回答"), "reply_to": qid},
        qid: {"text": "@fan 共同提问", "author": "fan"},
    }
    data, _, wiki = _setup_online_raw(
        monkeypatch, tmp_path, oct_has_base=True, tw=tw, zh={}
    )
    _write_json(data / "zh.json", {qid: {"qzh": "跨月待发提问"}})
    wiki[OCT_TITLE] = wiki[OCT_TITLE].replace("十月回答", "十月回答校")
    wiki["Module:NekoQuote/2026-11/doc"] = "{{NekoQuoteDoc}}"

    assert pull_wiki.main() == 0
    for month in ("2026-10", "2026-11"):
        rows = build.parse_table(
            (data / f"lua/{month}.lua").read_text(encoding="utf-8")
        )
        q_rows = [f for f, _ in rows if field_value(f, "q")]
        assert len(q_rows) == 1
        assert field_value(q_rows[0], "q") == "跨月待发提问"

    fields = [
        ("src", '"', f"2026-10-01 [{SRC} 原推] · 译：Kimi K3"),
        ("t", '"', "译乙"),
    ]
    pull_wiki._verify_pending_backfills(
        [fields],
        {(TID, "zh")},
        {TID: {"zh": "译乙", "provider": "kimi", "model": "K3"}},
        {TID: _raw_rec("十月回答")},
    )
    with pytest.raises(ValueError, match="署名"):
        pull_wiki._verify_pending_backfills(
            [fields],
            {(TID, "zh")},
            {TID: {"zh": "译乙", "provider": "kimi", "model": "other"}},  # 署名不符
            tw,
        )


@pytest.mark.parametrize("missing", [True, False])
def test_r08b_missing_base_month_blocks_pull_and_keeps_manifest(
    monkeypatch, tmp_path, missing
):
    data, harness, wiki = make_world(
        monkeypatch, tmp_path, {TID: _raw_rec("十月原文")}, {}
    )
    bootstrap.main()
    assert bootstrap.needed() is False
    oct_base = data / "lua_base/2026-10.lua"
    assert oct_base.exists()
    manifest_before = (data / "lua_base.complete").read_bytes()
    online_before = dict(wiki)

    def snapshot():
        return {
            p.relative_to(data): p.read_bytes()
            for p in data.rglob("*")
            if p.is_file() and p.name != "state.lock"
        }

    before = snapshot()
    if missing:
        oct_base.unlink()
        assert bootstrap.needed() is True
        before = snapshot()
        saved = list(harness.saved)
        assert pull_wiki.main() == 1
        assert snapshot() == before
        assert (data / "lua_base.complete").read_bytes() == manifest_before
        assert not oct_base.exists()
        assert bootstrap.needed() is True
        assert harness.saved == saved and wiki == online_before
    else:
        assert pull_wiki.main() == 0
        assert (data / "lua_base.complete").read_bytes() == manifest_before
        assert oct_base.exists() and bootstrap.needed() is False


@pytest.mark.parametrize("kind", ["content_edit", "extra_file", "bad_marker"])
def test_r08b_manifest_mismatch_or_corruption_is_not_resigned(
    monkeypatch, tmp_path, kind
):
    data, harness, _wiki = make_world(
        monkeypatch, tmp_path, {TID: _raw_rec("十月原文")}, {}
    )
    bootstrap.main()
    assert bootstrap.needed() is False

    if kind == "content_edit":
        oct_base = data / "lua_base/2026-10.lua"
        oct_base.write_text(
            oct_base.read_text(encoding="utf-8").replace("十月原文", "本地损坏改动"),
            encoding="utf-8",
        )
    elif kind == "extra_file":
        (data / "lua_base/2026-08.lua").write_text(
            build.emit_table([{"fields": [("src", '"', "2026-08-01")]}]),
            encoding="utf-8",
        )
    else:
        (data / "lua_base.complete").write_text("{broken", encoding="utf-8")

    manifest_before = (data / "lua_base.complete").read_bytes()
    base_before = {p.name: p.read_bytes() for p in (data / "lua_base").glob("*.lua")}
    assert bootstrap.needed() is True
    assert pull_wiki.main() == 1
    assert (data / "lua_base.complete").read_bytes() == manifest_before
    assert {
        p.name: p.read_bytes() for p in (data / "lua_base").glob("*.lua")
    } == base_before
    assert bootstrap.needed() is True and not harness.saved


def test_incremental_row_cannot_mask_a_lost_baseline_entry(monkeypatch, tmp_path):
    data, _, wiki = _setup_online_raw(
        monkeypatch, tmp_path, oct_has_base=True, tw={TID: _raw_rec("增量")}, zh={}
    )
    old = (data / "lua_base/2026-10.lua").read_bytes()
    wiki[OCT_TITLE] = build.emit_table(
        [{"fields": _entry_by_tid(wiki[OCT_TITLE], TID)}]
    )
    assert pull_wiki.main() == 1
    assert (data / "lua_base/2026-10.lua").read_bytes() == old


@pytest.mark.parametrize(
    "damage", ["no-base", "broken-live", "empty-base", "bad-manifest"]
)
def test_invalid_snapshot_stops_pull_before_connecting(monkeypatch, tmp_path, damage):
    data, _, _ = make_world(monkeypatch, tmp_path, {}, {})
    base = data / "lua_base/2026-09.lua"
    marker = data / "lua_base.complete"
    if damage == "no-base":
        base.unlink()
    elif damage == "broken-live":
        (data / "lua_live/2026-09.lua").write_text("broken", encoding="utf-8")
    elif damage == "empty-base":
        base.write_text(build.emit_table([]), encoding="utf-8")
        bootstrap.write_complete(data / "lua_base", marker)
    else:
        marker.write_text("{", encoding="utf-8")
    old = marker.read_bytes()
    assert bootstrap.needed()
    monkeypatch.setattr(
        pull_wiki.pywikibot, "Site", lambda *_: pytest.fail("不访问外部")
    )
    assert pull_wiki.main() == 1
    assert marker.read_bytes() == old
