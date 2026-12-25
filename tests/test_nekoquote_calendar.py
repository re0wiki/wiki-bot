"""播出日历与实况标记刷新（离线）。"""

import json
from datetime import datetime
from types import SimpleNamespace

import pytest

import pywikibot as pwb
from src.nekoquote import build, epcalendar, epmarks

DATE_51 = "August 25, 2026"
DATE_52 = "September 1, 2026"
DATE_53 = "September 8, 2026"


def _snowflake(dt: datetime) -> str:
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


@pytest.fixture
def cal_env(monkeypatch, tmp_path):
    dates = {
        "Episode 51": DATE_51,
        "Episode 52": DATE_52,
        "Episode 53": DATE_53,
        "Episode 54": "TBA",
    }
    raw_text = {n: "{{Infobox\n| Air Date = " + d + "\n}}" for n, d in dates.items()}
    exists = set(dates)

    monkeypatch.setattr(epcalendar, "DATA", tmp_path)
    monkeypatch.setattr(epmarks, "DATA", tmp_path)
    monkeypatch.setattr(pwb, "Site", lambda *a, **k: object())
    monkeypatch.setattr(
        pwb,
        "Page",
        lambda site, title: SimpleNamespace(
            exists=lambda: title in exists,
            text=raw_text.get(title, ""),
        ),
    )
    monkeypatch.setattr("sys.argv", ["tool"])

    # 三集首播窗口内各一条带 tag 推文，另加一条无 tag 推文作负对照。
    ts = {
        _snowflake(datetime(2026, 8, 26, 12, tzinfo=build.JST)): "51",
        _snowflake(datetime(2026, 9, 1, 16, tzinfo=build.JST)): "52",
        _snowflake(datetime(2026, 9, 8, 18, tzinfo=build.JST)): "53",
    }
    tweets = {
        tid: {"text": f"#rezeroneko 第{ep}集", "author": "nezumiironyanko"}
        for tid, ep in ts.items()
    }
    plain_tid = _snowflake(datetime(2026, 9, 2, 12, tzinfo=build.JST))
    tweets[plain_tid] = {"text": "无标记推文", "author": "nezumiironyanko"}
    (tmp_path / "tweets.json").write_text(
        json.dumps(tweets, ensure_ascii=False), encoding="utf-8"
    )
    (tmp_path / "lua_base").mkdir()

    tids = {ep: tid for tid, ep in ts.items()}
    return SimpleNamespace(
        path=tmp_path,
        raw=raw_text,
        exists=exists,
        tids=tids,
        plain_tid=plain_tid,
    )


def _mark_and_build_bytes(env):
    epcalendar.main()
    epmarks.main()
    build.main(env.path)
    return (
        (env.path / "ep_calendar.json").read_bytes(),
        (env.path / "ep_marks.json").read_bytes(),
    )


def test_calendar_parse_failure_preserves_known_marks_and_build(cal_env, capsys):
    cal_bytes, marks_bytes = _mark_and_build_bytes(cal_env)
    marks = json.loads(marks_bytes.decode("utf-8"))
    assert marks[cal_env.tids["51"]] == "S3第51集"
    assert marks[cal_env.tids["52"]] == "S3第52集"
    assert marks[cal_env.tids["53"]] == "S3第53集"
    assert cal_env.plain_tid not in marks
    cal_data = json.loads(cal_bytes.decode("utf-8"))
    assert cal_data["52"] == DATE_52 and cal_data["54"] is None
    assert "S3第52集" in (cal_env.path / "lua/2026-09.lua").read_text(encoding="utf-8")

    # 52 集改成等值但当前正则不支持的写法。
    cal_env.raw["Episode 52"] = "{{Infobox\n| Air Date = 2026年9月1日\n}}"
    with pytest.raises(ValueError) as exc_info:
        epcalendar.main()
    assert "52" in str(exc_info.value)
    assert DATE_52 in str(exc_info.value)
    capsys.readouterr()
    assert (cal_env.path / "ep_calendar.json").read_bytes() == cal_bytes

    # 重算标记与构建仍保留已知标记。
    epmarks.main()
    build.main(cal_env.path)
    after_marks = json.loads(
        (cal_env.path / "ep_marks.json").read_text(encoding="utf-8")
    )
    assert after_marks[cal_env.tids["52"]] == "S3第52集"
    assert "S3第52集" in (cal_env.path / "lua/2026-09.lua").read_text(encoding="utf-8")


@pytest.mark.parametrize("mode", ["missing_page", "blank", "tba", "unparsed"])
def test_known_date_disappearing_is_not_silently_written(cal_env, mode):
    cal_bytes, _ = _mark_and_build_bytes(cal_env)

    if mode == "missing_page":
        cal_env.exists.discard("Episode 52")
    elif mode == "blank":
        cal_env.raw["Episode 52"] = "{{Infobox\n| Air Date = \n}}"
    elif mode == "tba":
        cal_env.raw["Episode 52"] = "{{Infobox\n| Air Date = TBA\n}}"
    else:
        cal_env.raw["Episode 52"] = "{{Infobox\n| Air Date = 9/1/2026\n}}"

    with pytest.raises(ValueError, match="52"):
        epcalendar.main()
    assert (cal_env.path / "ep_calendar.json").read_bytes() == cal_bytes

    epmarks.main()
    build.main(cal_env.path)
    marks = json.loads((cal_env.path / "ep_marks.json").read_text(encoding="utf-8"))
    assert marks[cal_env.tids["52"]] == "S3第52集"
    assert "S3第52集" in (cal_env.path / "lua/2026-09.lua").read_text(encoding="utf-8")


def test_calendar_distinguishes_unannounced_from_loss_and_accepts_updates(cal_env):
    _mark_and_build_bytes(cal_env)
    # 未公布集仍写 null；新公布的合法未来日期正常写入；改期到另一合法日期允许。
    cal_env.raw["Episode 53"] = "{{Infobox\n| Air Date = September 10, 2026\n}}"
    cal_env.raw["Episode 54"] = "{{Infobox\n| Air Date = January 5, 2027\n}}"
    epcalendar.main()
    cal = json.loads((cal_env.path / "ep_calendar.json").read_text(encoding="utf-8"))
    assert cal["53"] == "September 10, 2026"
    assert cal["54"] == "January 5, 2027"

    cal_env.raw["Episode 54"] = "{{Infobox\n| Air Date = \n}}"
    # 54 曾是未来已公布日期，清空同样属于既有日期消失。
    with pytest.raises(ValueError, match="54"):
        epcalendar.main()


def test_epmarks_invalid_calendar_date_keeps_old_marks_file(cal_env):
    _mark_and_build_bytes(cal_env)
    before = (cal_env.path / "ep_marks.json").read_bytes()
    cal_path = cal_env.path / "ep_calendar.json"
    broken = json.loads(cal_path.read_text(encoding="utf-8"))
    broken["52"] = "2026-09-01-bad"
    cal_path.write_text(json.dumps(broken), encoding="utf-8")

    with pytest.raises(ValueError):
        epmarks.main()
    assert (cal_env.path / "ep_marks.json").read_bytes() == before


@pytest.mark.parametrize(
    "air",
    [
        "\n| Other Date = September 12, 2026",
        "<!-- September 14, 2026 -->",
        "TBA\n| Air Date = September 18, 2026",
    ],
)
def test_calendar_cannot_borrow_an_inactive_or_other_date(cal_env, air):
    before, _ = _mark_and_build_bytes(cal_env)
    cal_env.raw["Episode 52"] = "{{Infobox\n| Air Date = " + air + "\n}}"
    with pytest.raises(ValueError, match="52"):
        epcalendar.main()
    assert (cal_env.path / "ep_calendar.json").read_bytes() == before
