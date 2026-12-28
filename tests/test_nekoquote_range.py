"""NekoQuote 主模块可枚举月份与存量迁移可见性回归（离线）。

Lua ``MAIN`` 与 ``bootstrap`` 均枚举 2010-01 至当前 JST 月；离线环境不执行
Scribunto，这里按同一区间模型核对查询/指定 ``table`` 枚举到的可见集合，并以
真实磁盘 bootstrap 重建核对空目录恢复。固定当前时点避免测试随年份漂移。
"""

import contextlib
import io
import json
import re
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from test_nekoquote_fxtwitter import FakeSession, page, status
from test_nekoquote_pull_wiki import SEP_TITLE, TID, make_world

import pywikibot as pwb
from src.nekoquote import bootstrap, build, chain, deploy, translate, verify_rt
from src.nekoquote import state as nq_state
from src.nekoquote.llm import OpenAIConfig
from src.nekoquote.lua_table import field_value, parse_table
from src.scripts import re0_nekoquote as auto

FIXED_NOW = datetime(2026, 11, 15, 12, 0, tzinfo=build.JST)
MONTH_FILE = re.compile(r"^(\d{4}-\d{2})$")


class _FixedDateTime(datetime):
    @classmethod
    def now(cls, tz=None):
        if tz is None:
            return FIXED_NOW.replace(tzinfo=None)
        return FIXED_NOW.astimezone(tz)


@pytest.fixture
def fixed_now(monkeypatch):
    monkeypatch.setattr(build, "datetime", _FixedDateTime)
    monkeypatch.setattr(bootstrap, "datetime", _FixedDateTime)
    return FIXED_NOW


def _enumerated_months(now: datetime = FIXED_NOW) -> set[str]:
    """MAIN data_names / bootstrap 共同覆盖的月份集合。"""
    assert "for y = 2010, y1 do" in build.MAIN
    current = now.astimezone(build.JST)
    months = set()
    year, month = 2010, 1
    while (year, month) <= (current.year, current.month):
        months.add(f"{year:04d}-{month:02d}")
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return months


def _tid_at_noon(date_text: str) -> str:
    dt = datetime.fromisoformat(date_text).replace(tzinfo=build.JST, hour=12)
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def _row(src: str, jt: str) -> dict[str, Any]:
    return {"fields": [("src", '"', src), ("jt", '"', jt)]}


def _table(*rows: dict[str, Any]) -> str:
    return build.emit_table(list(rows))


def _wiki_month_texts(w: dict[str, str]) -> dict[str, str]:
    out = {}
    for title, text in w.items():
        if title.startswith("Module:NekoQuote/") and not title.endswith("/doc"):
            stem = title.rsplit("/", 1)[-1]
            if MONTH_FILE.fullmatch(stem):
                out[stem] = text
    return out


def _dir_month_texts(directory: Path) -> dict[str, str]:
    if not directory.is_dir():
        return {}
    return {p.stem: p.read_text(encoding="utf-8") for p in directory.glob("*.lua")}


def _marker_hits(texts: dict[str, str], marker: str) -> Counter[str]:
    """按业务正文标志统计各月命中重数（Counter 键为月份）。"""
    hits: Counter[str] = Counter()
    for month, text in texts.items():
        for fields, _ in parse_table(text):
            if field_value(fields, "jt") == marker:
                hits[month] += 1
    return hits


def _total_rows(texts: dict[str, str]) -> Counter[tuple]:
    counter: Counter[tuple] = Counter()
    for text in texts.values():
        counter.update(tuple(fields) for fields, _ in parse_table(text))
    return counter


def _bootstrap_clean(monkeypatch, clean: Path) -> dict[str, str]:
    """从 make_world 绑定的同一内存 wiki 在全新空目录实跑 bootstrap。"""
    clean.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(bootstrap, "DATA", clean)
    monkeypatch.setattr(bootstrap, "BASE", clean / "lua_base")
    monkeypatch.setattr(bootstrap, "COMPLETE", clean / "lua_base.complete")
    bootstrap.main()
    assert not bootstrap.needed(), "空目录重建后基线仍被判为不完整"
    return _dir_month_texts(clean / "lua_base")


def test_enumerable_month_predicate_reuses_range_and_checks_shape():
    now = FIXED_NOW
    expected = {
        "2009-12": False,
        "2010-01": True,
        "2010-02": True,
        "2026-10": True,
        "2026-11": True,
        "2026-12": False,
        "2099-01": False,
        "2026-00": False,
        "2026-13": False,
        "2026-1": False,
        "": False,
        "not-month": False,
    }
    enumerated = _enumerated_months(now)
    for month, ok in expected.items():
        assert build.is_enumerable_month(month, now=now) is ok
        assert build.is_valid_tweet_month(month, now=now) is ok
        assert (month in enumerated) is ok


def test_build_keeps_out_of_range_derived_dates_in_valid_source_month(
    tmp_path, fixed_now, capsys
):
    early_tid = _tid_at_noon("2009-12-31")
    future_tid = _tid_at_noon("2099-01-01")
    rows = [
        _row(
            f"2009-12-31 https://twitter.com/nezumiironyanko/status/{early_tid}",
            "越界早期旧条目",
        ),
        _row(
            f"2099-01-01 https://twitter.com/nezumiironyanko/status/{future_tid}",
            "越界未来旧条目",
        ),
        _row("2010-01-01 起点", "起点正常迁移条目"),
        _row("编者注无日期", "无日期继承条目"),
    ]
    base = tmp_path / "lua_base"
    base.mkdir()
    (base / "2026-09.lua").write_text(_table(*rows), encoding="utf-8")
    (tmp_path / "tweets.json").write_text("{}", encoding="utf-8")

    build.main(tmp_path)

    out = capsys.readouterr().out
    assert "2009-12" in out and "2099-01" in out and "保留原月" in out
    assert not (tmp_path / "lua/2009-12.lua").exists()
    assert not (tmp_path / "lua/2099-01.lua").exists()

    september = {
        field_value(f, "jt")
        for f, _ in parse_table(
            (tmp_path / "lua/2026-09.lua").read_text(encoding="utf-8")
        )
    }
    assert {"越界早期旧条目", "越界未来旧条目", "无日期继承条目"} <= september
    january = [
        field_value(f, "jt")
        for f, _ in parse_table(
            (tmp_path / "lua/2010-01.lua").read_text(encoding="utf-8")
        )
    ]
    assert january == ["起点正常迁移条目"]


@pytest.mark.parametrize("bad_month", ["2009-12", "2099-01", "2026-13", "2026-00"])
def test_unenumerable_source_month_blocks_build_verify_and_deploy(
    monkeypatch, tmp_path, fixed_now, bad_month
):
    data, h, _ = make_world(monkeypatch, tmp_path, {}, {})
    before_lua = {p.name: p.read_bytes() for p in (data / "lua").glob("*.lua")}
    (data / "lua_base" / f"{bad_month}.lua").write_text(
        _table(_row("2026-09-01", "源月本身越界")), encoding="utf-8"
    )
    bootstrap.write_complete(data / "lua_base", data / "lua_base.complete")

    with pytest.raises(ValueError, match="可枚举|范围"):
        build.main(data)
    assert {
        p.name: p.read_bytes() for p in (data / "lua").glob("*.lua")
    } == before_lua, "非法源月不得留下半写产物"

    assert verify_rt.main(data) == 1
    assert deploy.main() == 1
    assert h.saved == [], "部署必须在写入任何页面之前拒绝"


@pytest.mark.parametrize("bad_month", ["2009-12", "2099-01"])
def test_verify_and_deploy_reject_unenumerable_lua_output_months(
    monkeypatch, tmp_path, fixed_now, bad_month
):
    data, h, _ = make_world(monkeypatch, tmp_path, {}, {})
    (data / "lua" / f"{bad_month}.lua").write_text(
        (data / "lua/2026-09.lua").read_text(encoding="utf-8"), encoding="utf-8"
    )

    with pytest.raises(ValueError, match="可枚举|范围"):
        verify_rt.verify(data)
    assert verify_rt.main(data) == 1
    assert deploy.main() == 1
    assert h.saved == []


@pytest.mark.parametrize("source_month", ["2026-09", "2026-10"])
@pytest.mark.parametrize(
    "src_date",
    [
        "2009-12-31",
        "2010-01-01",
        "2026-08-09",
        "2026-10-12",
        "2099-01-01",
        None,
    ],
)
@pytest.mark.parametrize("keep", [False, True])
def test_migration_visibility_matrix_and_clean_rebuild(
    monkeypatch, tmp_path, fixed_now, source_month, src_date, keep
):
    data, h, w = make_world(monkeypatch, tmp_path, {}, {})
    marker = f"唯一旧条目-{source_month}-{src_date}-{keep}"
    tid = _tid_at_noon(src_date) if src_date else None
    src_val = (
        f"{src_date} https://twitter.com/nezumiironyanko/status/{tid}"
        if src_date and tid
        else "旧来源，无定月"
    )
    rows = [_row(src_val, marker)]
    if keep:
        rows.append(_row(f"{source_month}-05 留守", f"留守-{source_month}"))
    source_title = f"Module:NekoQuote/{source_month}"
    w[source_title] = _table(*rows).rstrip("\n")
    h.revisions[source_title] = h.revisions.get(source_title, 0) + 1

    # 初始 lua_base / lua_live 与 wiki 完全对齐（模拟已上线基线）。
    bootstrap.main()
    assert not bootstrap.needed()
    assert _marker_hits(_dir_month_texts(data / "lua_base"), marker) == {
        source_month: 1
    }

    derived_month = src_date[:7] if src_date else source_month
    expected_month = (
        derived_month if derived_month in _enumerated_months() else source_month
    )
    assert expected_month in _enumerated_months()

    for pass_no in (1, 2):
        saved_before = list(h.saved)
        build.main(data)
        assert verify_rt.main(data) == 0
        assert deploy.main() == 0
        if pass_no == 2:
            assert h.saved == saved_before, "复跑不得重复写入或改动"

        wiki_months = _wiki_month_texts(w)
        hits = _marker_hits(wiki_months, marker)
        assert hits == {expected_month: 1}, (source_month, src_date, keep, hits)
        # 业务 ID / 字段多重集在全部月表（含不可枚举页）中也恰好一份，无重复发布。
        all_rows = _total_rows(wiki_months)
        expected_row = next(
            tuple(f)
            for text in wiki_months.values()
            for f, _ in parse_table(text)
            if field_value(f, "jt") == marker
        )
        assert all_rows[expected_row] == 1
        if tid:
            tid_rows = [
                fields
                for m, text in wiki_months.items()
                if m in _enumerated_months()
                for fields, _ in parse_table(text)
                if tid in field_value(fields, "src")
            ]
            assert len(tid_rows) == 1

        # 主模块与单月 table_filter 枚举都能取到（filter 在 data_names 内非空）。
        filter_names = [m for m in _enumerated_months() if m == expected_month]
        assert filter_names == [expected_month]

        assert _marker_hits(_dir_month_texts(data / "lua_live"), marker) == {
            expected_month: 1
        }
        assert _marker_hits(_dir_month_texts(data / "lua_base"), marker) == {
            expected_month: 1
        }
        if keep:
            assert f"留守-{source_month}" in w[source_title]
        elif expected_month != source_month:
            assert source_month in wiki_months
            assert parse_table(wiki_months[source_month]) == [], (
                "迁空原月须保留标准空表"
            )

    clean = tmp_path / f"clean-{source_month}-{src_date}-{keep}"
    clean_base = _bootstrap_clean(monkeypatch, clean)
    assert _marker_hits(clean_base, marker) == {expected_month: 1}
    assert _marker_hits(clean_base, f"留守-{source_month}") == (
        {source_month: 1} if keep else Counter()
    )
    # 空目录重建出的基线再跑 build，目标月仍在可枚举集合且重数不变。
    build.main(clean)
    assert _marker_hits(_dir_month_texts(clean / "lua"), marker) == {expected_month: 1}
    assert verify_rt.main(clean) == 0


def _auto_instance(monkeypatch, tmp_path, fixed_now, src_val, marker):
    data, h, w = make_world(monkeypatch, tmp_path, {}, {})
    for mod in (auto, translate, chain):
        monkeypatch.setattr(mod, "DATA", data)
    monkeypatch.setattr(auto, "STATE", data / "sync_state.json")
    monkeypatch.setattr(auto, "PENDING", data / "chain_pending.json")
    monkeypatch.setattr(auto.config, "simulate", False)
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(pwb, "argvu", ["re0_nekoquote", "-always"])
    monkeypatch.setattr(pwb, "info", lambda *a, **k: None)

    prev = str(int(TID) - 1)
    feed = [TID, prev]
    texts = {prev: "更早原文", TID: "十月新推原文"}
    monkeypatch.setattr(
        auto,
        "make_session",
        lambda: FakeSession([page([status(t, texts.get(t, "旧")) for t in feed])]),
    )
    nq_state.write_json(auto.STATE, {"source": auto.SOURCE, "last_original_id": prev})

    def cfg(*a, **k):
        return OpenAIConfig("test-key", "fixture", "low")

    def chat(prompt, *a, **kw):
        pairs = re.findall(r"(?m)^(\d+)\t([^\n]+)$", prompt)
        assert pairs, prompt[-180:]
        return "\n".join(f"{i}\t中译-{j}" for i, j in pairs)

    monkeypatch.setattr(translate, "get_config", cfg)
    monkeypatch.setattr(translate, "chat", chat)

    def run(args, **kw):
        assert args[:2] == [sys.executable, "-m"] and kw["env"][
            "NEKOQUOTE_LOCKED_DATA"
        ] == str(data.resolve())
        name = args[2].rsplit(".", 1)[1]
        rc = 0
        with pytest.MonkeyPatch.context() as mp:
            mp.setenv("NEKOQUOTE_LOCKED_DATA", str(data.resolve()))
            fn = {
                "translate": translate._run_translation,
                "build": lambda: build.main(data),
                "verify_rt": lambda: verify_rt.main(data),
                "deploy": deploy.main,
            }[name]
            rc = fn() or 0
        return SimpleNamespace(returncode=rc, stdout="", stderr="")

    monkeypatch.setattr(chain, "subprocess", SimpleNamespace(run=run))
    w[SEP_TITLE] = _table(_row(src_val, marker)).rstrip("\n")
    h.revisions[SEP_TITLE] = h.revisions.get(SEP_TITLE, 0) + 1
    bootstrap.main()
    return data, h, w


@pytest.mark.parametrize(
    ("src_date", "expected_month"),
    [
        ("2009-12-31", "2026-09"),
        ("2010-01-01", "2010-01"),
        ("2026-10-12", "2026-10"),
        ("2099-01-01", "2026-09"),
    ],
)
def test_auto_entry_keeps_migrated_quote_visible_and_rebuildable(
    monkeypatch, tmp_path, fixed_now, src_date, expected_month
):
    marker = f"旧标志-{src_date}"
    tid = _tid_at_noon(src_date)
    src_val = f"{src_date} https://twitter.com/nezumiironyanko/status/{tid}"
    data, h, w = _auto_instance(monkeypatch, tmp_path, fixed_now, src_val, marker)

    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()
    state_after = json.loads((data / "sync_state.json").read_text(encoding="utf-8"))
    assert state_after["last_original_id"] == TID
    assert not auto.PENDING.exists()
    assert _marker_hits(_wiki_month_texts(w), marker) == {expected_month: 1}
    assert expected_month in _enumerated_months()
    # 新推本身也已上线并进入 lua_live。
    assert build.status_ids(data / "lua_live").issuperset({TID})
    assert build.status_ids(data / "lua_live")  # lua_live 非空

    snapshot_w = dict(w)
    saved_count = len(h.saved)
    with contextlib.redirect_stdout(io.StringIO()):
        auto.main()
    assert w == snapshot_w
    assert len(h.saved) == saved_count
    assert (
        json.loads((data / "sync_state.json").read_text(encoding="utf-8"))
        == state_after
    )

    clean = tmp_path / "clean"
    clean_base = _bootstrap_clean(monkeypatch, clean)
    assert _marker_hits(clean_base, marker) == {expected_month: 1}
    tid_found = sum(
        1
        for text in clean_base.values()
        for fields, _ in parse_table(text)
        if tid in field_value(fields, "src")
    )
    assert tid_found == 1
    # 主模块与基线枚举共同可见：按集合核对，不依赖两份同源产物互比。
    visible_enumerated = {
        m: text for m, text in _wiki_month_texts(w).items() if m in _enumerated_months()
    }
    assert (
        sum(_marker_hits({m: t}, marker)[m] for m, t in visible_enumerated.items()) == 1
    )
