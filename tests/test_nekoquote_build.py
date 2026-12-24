"""NekoQuote 构建器的月份边界（离线）。"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[1]))
from src.nekoquote import build, lua_table


def _snowflake(dt: datetime) -> str:
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def test_merge_raw_accepts_2027_tweet(monkeypatch, tmp_path):
    class FakeDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 1, 1, tzinfo=tz)

    monkeypatch.setattr(build, "datetime", FakeDateTime)
    monkeypatch.setattr(build, "DATA", tmp_path)
    tid = _snowflake(datetime(2027, 1, 1, tzinfo=build.JST))
    (tmp_path / "tweets.json").write_text(
        json.dumps({tid: {"text": "test", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    buckets = {}
    assert build.merge_raw(buckets, set()) == 1
    assert list(buckets) == ["2027-01"]


def test_month_validation_rejects_future_but_accepts_current():
    now = datetime(2026, 12, 15, tzinfo=build.JST)
    assert build.is_valid_tweet_month("2026-12", now)
    assert not build.is_valid_tweet_month("2027-01", now)


def _merge_attribution(monkeypatch, tmp_path, zh_record):
    tid = _snowflake(datetime(2026, 10, 1, tzinfo=build.JST))
    (tmp_path / "tweets.json").write_text(
        json.dumps({tid: {"text": "原文", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    (tmp_path / "zh.json").write_text(json.dumps({tid: zh_record}), encoding="utf-8")
    monkeypatch.setattr(build, "DATA", tmp_path)
    buckets = {}
    build.merge_raw(buckets, set())
    return buckets["2026-10"][0]["fields"][0][2]


def test_translation_requires_recorded_attribution(monkeypatch, tmp_path):
    with pytest.raises(KeyError):
        _merge_attribution(monkeypatch, tmp_path, {"zh": "旧译"})


def test_translation_attribution_uses_recorded_model(monkeypatch, tmp_path):
    src = _merge_attribution(
        monkeypatch,
        tmp_path,
        {"zh": "译文", "provider": "kimi", "model": "k3.1-pro"},
    )
    assert " · 译：Kimi k3.1-pro" in src


def _tid_at(dt: datetime) -> str:
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def test_parse_table_full_envelope_and_lossless_fields():
    lua = r"""
-- header
--[=[ long
comment ]=]
local p = {} -- after decl
p.list = { { t = '译\'文', src = "2026-01-02 https://twitter.com/nezumiironyanko/status/123", extra = "未知" }, {src='x', jt=[=[多行 } " \n
第二行]=]} }
-- tail
return p -- end
"""
    parsed = build.parse_table(lua)
    assert len(parsed) == 2
    f0, block0 = parsed[0]
    assert [name for name, _, _ in f0] == ["t", "src", "extra"]
    assert f0[0][2] == r"译\'文"
    assert lua_table.unescape(f0[0][2]) == "译'文"
    assert build.fget(f0, "src") == (
        "2026-01-02 https://twitter.com/nezumiironyanko/status/123"
    )
    assert build.fget(f0, "extra") == "未知"
    assert block0.startswith("{") and block0.endswith("}")

    f1 = parsed[1][0]
    jt = next((q, r) for n, q, r in f1 if n == "jt")
    assert jt[0] == "[=["
    assert r"\n" in jt[1] and "\n第二行" in jt[1]

    emitted = build.emit_table([{"fields": fields} for fields, _ in parsed])
    assert [fields for fields, _ in build.parse_table(emitted)] == [
        fields for fields, _ in parsed
    ]


def test_parse_table_accepts_real_empty_table_only():
    assert build.parse_table(build.emit_table([])) == []
    assert build.parse_table("local p = {} p.list = { } return p") == []


def test_parse_table_semicolons_and_tricky_escaped_delimiters():
    lua = r"""local p = {}; p . list = { { src = "a\"};b" --[[ mid ]] , t = 'x\'y' }; { src = "b" } }; return p; -- tail"""
    parsed = build.parse_table(lua)
    assert len(parsed) == 2
    f0 = parsed[0][0]
    assert [n for n, _, _ in f0] == ["src", "t"]
    assert build.fget(f0, "src") == r"a\"};b"
    assert lua_table.unescape(build.fget(f0, "t")) == "x'y"
    emitted = build.emit_table([{"fields": f} for f, _ in parsed])
    assert [f for f, _ in build.parse_table(emitted)] == [f for f, _ in parsed]


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "partial",
        "local p = {} p.list = {{}} return p",
        'local p = {} p.list = {{jt="缺来源"}} return p',
        'local p = {} p.list = {{src=" "}} return p',
        "BASE",
        "local p = {}\n\np.list = {\n",
        "local p = {}\np.list = {}\nreturn p\nfoo = 1",
        "local p = {}\np.list = {}\n",
        "local p = {}\np.list = {}\nreturn q",
        'p.list = { {src="a"} } return p',
        'local p = {}\np.list = { {src="a", src="b"} }\nreturn p',
        'local p = {}\np.list = { {src="a\nb"} }\nreturn p',
        'local p = {}\np.list = { {src="a} }\nreturn p',
        "local p = {}\np.list = { {src=[=[abc]} }\nreturn p",
        "local p = {} --[[ unclosed\np.list = {} return p",
        'local p = {}\np.list = { "not a table" }\nreturn p',
        "local p = {}\np.list = { {src = 123} }\nreturn p",
        "local p = {} foo()\np.list = {} return p",
        'local p = {}\np.list = { {src="a"} {src="b"} }\nreturn p',
        'local p = {}\np.list = { {end="x"} }\nreturn p\n',
        "local p = {x=1}\np.list = {}\nreturn p",
    ],
)
def test_parse_table_rejects_incomplete_or_unsupported(bad):
    with pytest.raises(ValueError):
        build.parse_table(bad)


@pytest.mark.parametrize(
    ("raw", "value"),
    [
        ("plain", "plain"),
        (r"a\"b\\c", 'a"b\\c'),
        (r"\n\r\t\a\b\f\v", "\n\r\t\x07\x08\x0c\x0b"),
        (r"\x41\66", "AB"),
        (r"\0007\255\x41F", "\x007ÿAF"),
        ("尾部\\", "尾部\\"),
        ("\\\r甲", "\n甲"),
        ("\\\n", "\n"),
        ("\\\r\n", "\n"),
        ("a\\z  \n\t b", "ab"),
        (r"\q", r"\q"),
    ],
)
def test_unescape_lua_values(raw, value):
    assert lua_table.unescape(raw) == value
    assert build.unescape(raw) == value


@pytest.mark.parametrize("escape", [r"\x", r"\x0", r"\x0G", r"\256"])
def test_invalid_numeric_escape_reports_original_offset(escape):
    with pytest.raises(ValueError, match="offset 3"):
        lua_table.unescape(r"甲\n" + escape)


def test_esc_uses_unambiguous_lua51_decimal_controls():
    assert build.esc("\x001\x1f\x7f") == r"\0001\031\127"


def test_build_and_translate_agree_on_escaped_src(tmp_path):
    base = tmp_path / "lua_base"
    base.mkdir()
    (base / "2026-01.lua").write_text(
        r'local p = {} p.list = {{src="https://x.com/nezumiironyanko/status\047123"}} return p',
        encoding="utf-8",
    )
    assert (
        build.base_status_ids(tmp_path)
        == build._load_base_buckets(tmp_path)[1]
        == {"123"}
    )


def test_esc_unescape_round_trip_escapes_newlines():
    value = "a\\b\"c'd\nline2\r\n\t\x00中🙂"
    raw = build.esc(value)
    assert "\n" not in raw and "\r" not in raw
    assert lua_table.unescape(raw) == value


def test_build_main_escapes_translation_newlines(tmp_path):
    dt = datetime(2026, 10, 1, 12, tzinfo=build.JST)
    tid = _tid_at(dt)
    (tmp_path / "lua_base").mkdir()
    (tmp_path / "tweets.json").write_text(
        json.dumps({tid: {"text": "原文", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    zh_text = '第一行\n第二行\\引号"'
    (tmp_path / "zh.json").write_text(
        json.dumps(
            {tid: {"zh": zh_text, "provider": "kimi", "model": "k3"}},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    build.main(data=tmp_path)
    parsed = build.parse_table(
        (tmp_path / "lua" / "2026-10.lua").read_text(encoding="utf-8")
    )
    (fields,) = [f for f, _ in parsed]
    t_raw = build.fget(fields, "t")
    assert t_raw is not None
    assert lua_table.unescape(t_raw) == zh_text


def test_is_valid_tweet_month_converts_now_to_jst():
    boundary_utc = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)  # 2027-01-01 00:00 JST
    assert build.is_valid_tweet_month("2027-01", boundary_utc)
    assert build.is_valid_tweet_month("2026-12", boundary_utc)
    before_utc = datetime(2026, 12, 31, 14, 59, tzinfo=UTC)
    assert not build.is_valid_tweet_month("2027-01", before_utc)


def test_snowflake_jst_exact_month_boundary():
    boundary = datetime(2026, 12, 31, 15, 0, tzinfo=UTC)
    tid = _tid_at(boundary)
    assert build.snowflake_jst(tid).strftime("%Y-%m-%d %H:%M") == "2027-01-01 00:00"
    prev_tid = str(int(tid) - (1 << 22))  # 早 1 毫秒
    assert build.snowflake_jst(prev_tid).strftime("%Y-%m") == "2026-12"


def test_main_lua_enumerates_through_jst_month():
    assert "os.date('!%Y'))" not in build.MAIN
    assert "os.date('!%m'))" not in build.MAIN
    assert "9 * 3600" in build.MAIN or "32400" in build.MAIN


def test_base_status_ids_reads_only_src(tmp_path):
    base = tmp_path / "lua_base"
    base.mkdir()
    entries = [
        {
            "fields": [
                (
                    "jt",
                    '"',
                    "见 https://twitter.com/nezumiironyanko/status/222",
                ),
                ("src", '"', "https://twitter.com/nezumiironyanko/status/111"),
            ]
        },
        {
            "fields": [
                ("src", '"', "https://x.com/nezumiironyanko/status/333"),
            ]
        },
        {
            "fields": [
                ("src", '"', "https://twitter.com/other/status/444"),
            ]
        },
    ]
    (base / "2026-01.lua").write_text(build.emit_table(entries), encoding="utf-8")
    assert build.base_status_ids(tmp_path) == {"111", "333"}


def test_build_main_allows_empty_lua_base_and_cleans_stale(tmp_path):
    dt = datetime(2026, 10, 2, tzinfo=build.JST)
    tid = _tid_at(dt)
    (tmp_path / "tweets.json").write_text(
        json.dumps({tid: {"text": "新推", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    outdir = tmp_path / "lua"
    outdir.mkdir()
    (outdir / "1999-01.lua").write_text("stale", encoding="utf-8")
    (outdir / "2026-09.lua").write_text("stale", encoding="utf-8")

    build.main(data=tmp_path)

    assert not (outdir / "1999-01.lua").exists()
    assert not (outdir / "2026-09.lua").exists()
    assert sorted(f.name for f in outdir.glob("*.lua")) == ["2026-10.lua"]
    assert (tmp_path / "main.lua").is_file()


def test_build_main_default_data_and_keeps_single_standard_empty_month(
    monkeypatch, tmp_path
):
    base = tmp_path / "lua_base"
    base.mkdir()
    (base / "2026-10.lua").write_text(build.emit_table([]), encoding="utf-8")
    (tmp_path / "tweets.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(build, "DATA", tmp_path)

    build.main(data=None)

    files = list((tmp_path / "lua").glob("*.lua"))
    assert [f.name for f in files] == ["2026-10.lua"]
    assert files[0].read_text(encoding="utf-8") == build.emit_table([])


def test_build_problem_log_reports_real_count(tmp_path, capsys):
    tid = _tid_at(datetime(2026, 1, 2, 8, tzinfo=build.JST))
    entries = [
        {
            "fields": [
                ("src", '"', f"https://twitter.com/nezumiironyanko/status/{tid}"),
            ]
        },
        {"fields": [("src", '"', "编者注：无日期抄录")]},
    ]
    base = tmp_path / "lua_base"
    base.mkdir()
    (base / "2026-01.lua").write_text(build.emit_table(entries), encoding="utf-8")
    (tmp_path / "tweets.json").write_text("{}", encoding="utf-8")

    build.main(data=tmp_path)

    out = capsys.readouterr().out
    assert "问题 1" in out
    assert "问题 0" not in out


def test_build_sort_breaks_ties_deterministically(tmp_path):
    ms_dt = datetime(2026, 10, 2, 3, 4, tzinfo=build.JST)
    base_id = int(_tid_at(ms_dt))
    t1, t2 = str(base_id + 1), str(base_id + 2)
    (tmp_path / "tweets.json").write_text(
        json.dumps(
            {
                t2: {"text": "第二条", "author": "nezumiironyanko"},
                t1: {"text": "第一条", "author": "nezumiironyanko"},
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    build.main(data=tmp_path)
    parsed = build.parse_table(
        (tmp_path / "lua" / "2026-10.lua").read_text(encoding="utf-8")
    )
    srcs = [build.fget(fields, "src") or "" for fields, _ in parsed]
    assert t1 in srcs[0] and t2 in srcs[1]

    base = tmp_path / "lua_base"
    base.mkdir()
    (tmp_path / "tweets.json").write_text("{}", encoding="utf-8")
    undated = [
        {
            "fields": [
                ("t", '"', "同"),
                ("src", '"', "爱蜜莉雅2017生日会 b"),
            ]
        },
        {
            "fields": [
                ("t", '"', "同"),
                ("src", '"', "爱蜜莉雅2017生日会 a"),
            ]
        },
    ]
    (base / "2017-09.lua").write_text(build.emit_table(undated), encoding="utf-8")
    build.main(data=tmp_path)
    parsed = build.parse_table(
        (tmp_path / "lua" / "2017-09.lua").read_text(encoding="utf-8")
    )
    srcs = [build.fget(fields, "src") or "" for fields, _ in parsed]
    assert srcs == ["爱蜜莉雅2017生日会 a", "爱蜜莉雅2017生日会 b"]
