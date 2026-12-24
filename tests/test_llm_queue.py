"""选页队列：全量刷新、懒更新与失败降级均走真实磁盘（离线）。"""

import json
import os
from types import SimpleNamespace

import pytest
import requests
from repo_loader import load_module

import pywikibot

lt = load_module("llm_queue", "src/tools/llm_translate.py")
WEEK = 7 * 86400
REAL_EVALUATE = lt.evaluate_candidate
REAL_GET_PAGE = lt.get_page
REAL_NOUN_CLUES = lt.noun_clues


@pytest.fixture
def queue(tmp_path, monkeypatch):
    path = tmp_path / "queue.json"
    monkeypatch.setattr(lt, "QUEUE", path)
    monkeypatch.setattr(lt, "WORK", tmp_path / "work")
    clock = [1_800_000_000]
    monkeypatch.setattr(lt, "time", SimpleNamespace(time=lambda: clock[0]))
    members = {"旧页": "2020-01-01", "重定向": "2021-01-01"}
    calls = []

    def category_members():
        calls.append("refresh")
        return list(members)

    def evaluate(item):
        calls.append(item["title"])
        if item["title"] == "重定向":
            return "drop"
        item["cold"] = str(clock[0])  # 每个 tick 均触发懒修复

    monkeypatch.setattr(lt, "category_members", category_members)
    monkeypatch.setattr(lt, "_latest_human_revisions", lambda titles: (members, 0))
    monkeypatch.setattr(lt, "scan_markers", lambda titles: {})
    monkeypatch.setattr(lt, "evaluate_candidate", evaluate)
    return path, clock, members, calls


def test_lazy_prepare_cannot_postpone_full_refresh(queue):
    path, clock, members, calls = queue
    lt.cmd_refresh()
    members["新增"] = "2022-01-01"
    for _ in range(7):
        lt.cmd_daily()
        assert calls.count("refresh") == 1 and "新增" not in calls
        assert calls.count("重定向") == 1
        clock[0] += 86400
        os.utime(path, (clock[0], clock[0]))
    lt.cmd_daily()
    assert calls.count("refresh") == 2 and calls.count("新增") == 1
    assert calls.count("旧页") == 8


def test_legacy_queue_survives_failure_and_retries_despite_lazy_write(
    queue, monkeypatch, capsys
):
    path, _, members, calls = queue
    path.write_text('[{"title": "旧页", "cold": "2020-01-01"}]', encoding="utf-8")
    members["新页"] = "2023-01-01"
    with monkeypatch.context() as m:
        m.setattr(lt, "scan_markers", lambda titles: fail_refresh())
        lt.cmd_daily()
        assert "沿用旧队列" in capsys.readouterr().out
        assert calls == ["refresh", "旧页"]
    lt.cmd_daily()
    assert calls.count("refresh") == 2 and "新页" in calls
    lt.cmd_status()
    assert "queue: 2," in capsys.readouterr().out


def fail_refresh():
    raise RuntimeError("刷新中断")


def test_queue_and_success_time_replaced_together(queue, monkeypatch):
    path, clock, members, calls = queue
    lt.cmd_refresh()
    original = path.read_bytes()
    clock[0] += WEEK
    members["新页"] = "2024-01-01"
    with monkeypatch.context() as m:
        m.setattr(os, "replace", lambda *args: fail_refresh())
        with pytest.raises(RuntimeError, match="刷新中断"):
            lt.cmd_refresh()
        assert path.read_bytes() == original
        assert list(path.parent.iterdir()) == [path]
    lt.cmd_daily()
    assert calls.count("refresh") == 3 and "新页" in calls


@pytest.mark.parametrize("old", [None, "invalid", json.dumps([{}])])
def test_failed_first_refresh_never_reports_prepared(queue, monkeypatch, old, capsys):
    path, _, _, calls = queue
    if old is not None:
        path.write_text(old, encoding="utf-8")
    monkeypatch.setattr(lt, "category_members", fail_refresh)
    with pytest.raises(RuntimeError, match="刷新中断"):
        lt.cmd_daily()
    assert not calls and "队列已空" not in capsys.readouterr().out
    assert path.exists() == (old is not None)


def test_empty_refresh_preserves_existing_queue(queue):
    path, _, members, _ = queue
    lt.cmd_refresh()
    before = path.read_bytes()
    members.clear()
    with pytest.raises(RuntimeError, match="有效成员"):
        lt.cmd_refresh()
    assert path.read_bytes() == before


def test_daily_propagates_prepare_failure(queue, monkeypatch):
    def fail_prepare():
        raise SystemExit("备料中断")

    monkeypatch.setattr(lt, "cmd_prepare", fail_prepare)
    with pytest.raises(SystemExit, match="备料中断"):
        lt.cmd_daily()


# ------------------------------------------------------------ 单页隔离、en 源与重排恢复


def _real_candidate_env(tmp_path, monkeypatch, zh_pages, en_pages, queue_items):
    """真实 evaluate_candidate/write_work_files 的离线环境，外部转换与 API 打桩。"""
    monkeypatch.setattr(lt, "WORK", tmp_path / "work")
    path = tmp_path / "queue.json"
    monkeypatch.setattr(lt, "QUEUE", path)
    lt.save_json(path, {"items": queue_items, "refreshed_at": 1_800_000_000})
    monkeypatch.setattr(lt, "evaluate_candidate", REAL_EVALUATE)
    monkeypatch.setattr(lt, "resolve_links", lambda body: ({}, []))
    monkeypatch.setattr(lt, "convert_en_body", lambda body, zh, mapping, title: body)
    monkeypatch.setattr(lt, "known_nouns", lambda body, conv: [])
    monkeypatch.setattr(lt, "noun_clues", lambda body, conv, mapping: ["clue line"])
    monkeypatch.setattr(
        lt, "real_colds", lambda titles: {t: "2024-01-01" for t in titles}
    )
    reads = []

    def get_page(base, title):
        reads.append((base, title))
        if base == lt.ZH_API:
            val = zh_pages.get(title)
            return (
                (val, 10, "2026-01-01T00:00:00Z")
                if val is not None
                else (None, None, None)
            )
        assert base == lt.EN_API
        val = en_pages.get(title)
        return (
            (val, 100, "2026-01-01T00:00:00Z")
            if val is not None
            else (None, None, None)
        )

    monkeypatch.setattr(lt, "get_page", get_page)
    return path, lt.WORK, reads


def _healthy_zh(en):
    return f"{{{{Init}}}}\n旧稿正文。\n[[en:{en}]]\n"


def _healthy_en(tag="A"):
    return f"This is source prose {tag} with enough length to exceed twenty chars.\n"


def test_complex_category_at_head_is_quarantined_and_next_page_prepared(
    tmp_path, monkeypatch, capsys
):
    bad_en = _healthy_en("A") + "{{#if:1|\n[[Category:A]]\n}}\n"
    _path, work, reads = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA"), "乙": _healthy_zh("EnB")},
        {"EnA": bad_en, "EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )
    monkeypatch.setattr(
        pywikibot,
        "Page",
        lambda *a: (_ for _ in ()).throw(AssertionError("隔离候选不得写 wiki")),
    )
    lt.cmd_prepare()
    out = capsys.readouterr().out
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert not (work / f"{lt.slugify('甲')}.meta.json").exists()
    assert "agent 规则" in out and "requeue" in out and "甲" in out
    quarantine = json.loads((work / "_quarantine.json").read_text(encoding="utf-8"))
    assert "甲" in quarantine and "分类" in quarantine["甲"]["reason"]
    # 队列保留该页但隔离，第二次 prepare 不再反复首选重查甲
    lt.clean_work(lt.slugify("乙"))
    reads.clear()
    lt.cmd_prepare()
    assert not any(t == "甲" for b, t in reads if b == lt.ZH_API)
    assert (work / "_quarantine.json").exists()


def test_zh_inline_complex_category_also_isolated(tmp_path, monkeypatch):
    zh_bad = "{{Init}}\n正文。\n[[Category:A]] [[Category:B]]\n[[en:EnA]]\n"
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": zh_bad, "乙": _healthy_zh("EnB")},
        {"EnA": _healthy_en("A"), "EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )
    # write_work_files 阶段对 zh 做分类拆分；确保能走到写文件阶段
    monkeypatch.setattr(lt, "split_en_body", lambda text: _healthy_en("body"))
    lt.cmd_prepare()
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert not (work / f"{lt.slugify('甲')}.meta.json").exists()
    assert not list(work.glob(f"{lt.slugify('甲')}.*")), (
        "失败备料不得留下半成品 meta/正文"
    )


def test_noun_clues_failure_isolated_without_half_written_meta(
    tmp_path, monkeypatch, capsys
):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA"), "乙": _healthy_zh("EnB")},
        {"EnA": _healthy_en("A"), "EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )

    def clues(body, conv, mapping):
        if "prose A " in body:
            raise lt.CandidatePageError("search endpoint broken for A")
        return ["B clue"]

    monkeypatch.setattr(lt, "noun_clues", clues)
    lt.cmd_prepare()
    out = capsys.readouterr().out
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert "B clue" in out and "agent 规则" in out and "requeue" in out
    assert not list(work.glob(f"{lt.slugify('甲')}.*")), (
        "noun_clues 失败后不得残留半成品 WIP"
    )
    quarantine = json.loads((work / "_quarantine.json").read_text(encoding="utf-8"))
    assert "甲" in quarantine and "search endpoint broken" in quarantine["甲"]["reason"]


def test_systemic_errors_still_propagate_in_prepare(tmp_path, monkeypatch):
    _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    monkeypatch.setattr(
        lt,
        "evaluate_candidate",
        lambda item: (_ for _ in ()).throw(RuntimeError("HTTP 429")),
    )
    with pytest.raises(RuntimeError, match="HTTP 429"):
        lt.cmd_prepare()


def test_missing_rules_section_propagates_before_walk(tmp_path, monkeypatch):
    _, work, reads = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    doc = tmp_path / "doc.md"
    doc.write_text("# 没有 agent 规则小节\n", encoding="utf-8")
    monkeypatch.setattr(lt, "RULES_DOC", doc)
    with pytest.raises(RuntimeError, match="agent 规则"):
        lt.cmd_prepare()
    assert not reads and not work.exists()


def test_zh_deleted_drops_from_queue_and_dash_marker_redates_cold(
    tmp_path, monkeypatch
):
    zh_dash = "{{Init}}\n旧稿正文。\n<!-- LLM: revid -; 2026-05-01T00:00:00+00:00 -->\n"
    _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"已删": None, "无源": zh_dash},
        {},
        [
            {"title": "已删", "cold": "2019-01-01T00:00:00"},
            {"title": "无源", "cold": "2020-01-01T00:00:00"},
        ],
    )
    # 无源页 get_page 键名需匹配：_real_candidate_env 用 zh_pages.get(title)
    it = {"title": "无源", "cold": "2020-01-01T00:00:00"}
    assert REAL_EVALUATE(it) is None and it["cold"] == "2026-05-01T00:00:00+00:00"
    lt.cmd_prepare()
    saved_items, _ = lt.load_queue()
    assert [q["title"] for q in saved_items] == ["无源"]
    assert saved_items[0]["cold"] == "2026-05-01T00:00:00+00:00"


def test_en_title_anchor_and_redirect_final_revid(monkeypatch):
    zh = "<!-- [[en:CommentedOut]] -->\n{{Init}}\n旧稿。\n[[en:Old#History]]\n"
    en_body = "Final target body text that is long enough to be substantial.\n"
    seen = []

    def fake_api(base, **params):
        seen.append((base, params))
        if base == lt.ZH_API:
            assert "redirects" not in params
            return {
                "query": {
                    "pages": [
                        {
                            "title": "角色:甲",
                            "revisions": [
                                {
                                    "revid": 5,
                                    "timestamp": "2026-01-01T00:00:00Z",
                                    "slots": {"main": {"content": zh}},
                                }
                            ],
                        }
                    ]
                }
            }
        assert base == lt.EN_API
        assert params.get("redirects") == "1", "en 源必须跟随重定向到最终目标"
        assert params["titles"] == "Old"
        return {
            "query": {
                "pages": [
                    {
                        "title": "FinalTarget",
                        "revisions": [
                            {
                                "revid": 777,
                                "timestamp": "2026-01-01T00:00:00Z",
                                "slots": {"main": {"content": en_body}},
                            }
                        ],
                    }
                ]
            }
        }

    monkeypatch.setattr(lt, "api", fake_api)
    monkeypatch.setattr(lt, "real_colds", lambda titles: {"角色:甲": "2024-01-01"})
    cand = lt.evaluate_candidate({"title": "角色:甲", "cold": "2020-01-01"})
    assert cand is not None and cand[4] == "Old" and cand[5] == 777
    assert all("CommentedOut" not in p["titles"] for _, p in seen)


def test_zh_get_page_does_not_follow_redirects(monkeypatch):
    seen = []

    def fake_api(base, **params):
        seen.append(params)
        return {
            "query": {
                "pages": [
                    {
                        "title": "甲",
                        "revisions": [
                            {
                                "revid": 9,
                                "timestamp": "t",
                                "slots": {"main": {"content": "#REDIRECT [[乙]]"}},
                            }
                        ],
                    }
                ]
            }
        }

    monkeypatch.setattr(lt, "api", fake_api)
    text, revid, _ = lt.get_page(lt.ZH_API, "甲")
    assert text.startswith("#REDIRECT") and "redirects" not in seen[0]
    item = {"title": "甲", "cold": "2020-01-01"}
    monkeypatch.setattr(lt, "get_page", lambda *a: (text, revid, "t"))
    assert lt.evaluate_candidate(item) == "drop"


def test_en_invalid_title_is_not_stamped_and_does_not_block_queue(
    tmp_path, monkeypatch
):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("Bad|Title"), "乙": _healthy_zh("EnB")},
        {"EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )

    # en_title 会剥管道，用 API 直接返回 invalid 模拟非法标题
    def get_page(base, title):
        if base == lt.ZH_API:
            if title == "甲":
                return _healthy_zh("BadTitle"), 10, "2026-01-01"
            return _healthy_zh("EnB"), 20, "2026-01-01"
        if title == "BadTitle":
            raise lt.CandidatePageError("无效或跨站标题：BadTitle")
        return _healthy_en("B"), 100, "2026-01-01"

    monkeypatch.setattr(lt, "get_page", get_page)
    monkeypatch.setattr(
        lt,
        "stamp_page",
        lambda *a, **k: (_ for _ in ()).throw(
            AssertionError("invalid en 不得打同步标记")
        ),
    )
    lt.cmd_prepare()
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert not (work / f"{lt.slugify('甲')}.meta.json").exists()
    quarantine = json.loads((work / "_quarantine.json").read_text(encoding="utf-8"))
    assert "甲" in quarantine


def test_get_page_invalid_response_raises_not_missing(monkeypatch):
    monkeypatch.setattr(
        lt,
        "api",
        lambda *a, **k: {"query": {"pages": [{"title": "Bad", "invalid": True}]}},
    )
    with pytest.raises(ValueError):
        lt.get_page(lt.EN_API, "Bad")


def test_requeue_bypasses_existing_marker_and_archives_wip(
    tmp_path, monkeypatch, capsys
):
    zh_marked = (
        "{{Init}}\n未通过核验的正文。\n"
        "<!-- LLM: revid 100; 2026-06-01T00:00:00+00:00 -->\n[[en:EnA]]\n"
    )
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": zh_marked},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    # 首次因标记与 en revid 100 一致被视为已同步；旧 meta 模拟遗留未通过核验的 WIP
    monkeypatch.setattr(lt, "resolve_wip", lambda: None)
    slug = lt.slugify("甲")
    work.mkdir(parents=True, exist_ok=True)
    (work / f"{slug}.meta.json").write_text('{"title": "甲"}', encoding="utf-8")
    (work / f"{slug}.zh.txt").write_text("旧现场", encoding="utf-8")
    assert REAL_EVALUATE({"title": "甲", "cold": "2020-01-01"}) is None

    # 先放入隔离记录，requeue 应同时清隔离、归档旧 WIP 并强制绕过旧标记
    lt.save_json(work / "_quarantine.json", {"甲": {"reason": "previous failure"}})
    lt.cmd_requeue(slug)
    assert not (work / "_quarantine.json").exists()
    archived = list((work / "archive").glob(f"{slug}*"))
    assert len(archived) == 2, f"旧 WIP 应归档保留而非删除：{archived}"
    # requeue 把旧 meta 移出活动 work 根目录；清理准备期间的排除项
    lt.cmd_prepare()
    capsys.readouterr()
    new_meta = json.loads((work / f"{slug}.meta.json").read_text(encoding="utf-8"))
    assert new_meta["title"] == "甲" and "published" not in new_meta
    assert not (work / "_requeue.json").exists(), "一次性强制重备标记消费后应清除"


def test_requeue_not_consumed_when_another_page_is_selected(tmp_path, monkeypatch):
    marked = "<!-- LLM: revid 100; 2026-06-01T00:00:00+00:00 -->\n"
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": marked + _healthy_zh("A"), "乙": _healthy_zh("B")},
        {t: _healthy_en(t) for t in ("A", "B")},
        [{"title": title, "cold": "2020-01-01"} for title in ("甲", "乙")],
    )
    monkeypatch.setattr(
        lt, "real_colds", lambda titles: {"甲": "2025-01-01", "乙": "2023-01-01"}
    )
    lt.cmd_requeue("甲")
    lt.cmd_prepare()
    assert (work / "乙.meta.json").exists()
    assert "甲" in lt._load_requeue()


def test_quarantined_wip_is_not_overwritten_by_same_slug(tmp_path, monkeypatch):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"A B": _healthy_zh("B")},
        {"B": _healthy_en()},
        [{"title": "A B", "cold": "2020-01-01"}],
    )
    lt.save_json(work / "A_B.meta.json", {"title": "A:B"})
    lt._quarantine_add("A:B", "待核", "wip")
    lt.cmd_prepare()
    assert lt.load_json(work / "A_B.meta.json", {}) == {"title": "A:B"}
    assert "A B" in lt._load_quarantine()
    lt.cmd_requeue("A B")
    assert lt.load_json(work / "A_B.meta.json", {}) == {"title": "A:B"}


def test_parent_tab_quote_adjacent_is_candidate_not_auto_skipped(monkeypatch):
    """审查原反例：同行 {{Parent Tab}}{{Quote|...}} 不得被骨架自动判空并打标。"""
    body = "{{Parent Tab}}{{Quote|Text that absolutely must not be lost.}}"
    zh = "{{Init}}\n旧稿\n[[en:Example]]"
    skips = []

    def get(base, t):
        if base == lt.ZH_API:
            return zh, 5, "2026-01-01"
        return body, 102, "2026-01-01"

    monkeypatch.setattr(lt, "get_page", get)
    monkeypatch.setattr(lt, "stamp_page", lambda *a: skips.append(a))
    monkeypatch.setattr(lt, "real_colds", lambda titles: {"甲": "2026-01-01"})
    r = lt.evaluate_candidate({"title": "甲", "cold": "2026-01-01"})
    assert r is not None and "Quote|Text that absolutely must not be lost." in r[6]
    assert not skips


def test_daily_isolates_head_and_still_prepares_next_without_failing(
    tmp_path, monkeypatch
):
    bad_en = "{{#if:1|\n[[Category:A]]\n}}\n" + _healthy_en("A")
    path, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA"), "乙": _healthy_zh("EnB")},
        {"EnA": bad_en, "EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )
    lt.save_json(
        path,
        {
            "items": [
                {"title": "甲", "cold": "2020-01-01T00:00:00"},
                {"title": "乙", "cold": "2021-01-01T00:00:00"},
            ],
            "refreshed_at": lt.time.time(),
        },
    )
    lt.cmd_daily()  # 不抛 SystemExit/异常即正常退出码 0
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()


def test_noun_clues_systemic_http_429_propagates(tmp_path, monkeypatch):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    monkeypatch.setattr(
        lt,
        "noun_clues",
        lambda *a: (_ for _ in ()).throw(
            RuntimeError("HTTP 429：Retry-After 3600 秒，停止本轮")
        ),
    )
    with pytest.raises(RuntimeError, match="HTTP 429"):
        lt.cmd_prepare()
    assert not (work / "_quarantine.json").exists()


def test_noun_clues_systemic_connection_error_propagates(tmp_path, monkeypatch):
    _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    monkeypatch.setattr(
        lt,
        "noun_clues",
        lambda *a: (_ for _ in ()).throw(requests.ConnectionError("network down")),
    )
    with pytest.raises(requests.ConnectionError):
        lt.cmd_prepare()


def test_requeue_by_title_clears_candidate_quarantine(tmp_path, monkeypatch):
    bad_en = "{{#if:1|\n[[Category:A]]\n}}\n" + _healthy_en("A")
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": bad_en},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    lt.cmd_prepare()
    assert (work / "_quarantine.json").exists()
    lt.cmd_requeue("甲")  # 传准确标题也可
    assert (
        not (work / "_quarantine.json").exists() and (work / "_requeue.json").exists()
    )
    lt.cmd_prepare()  # 再次真实评估（仍坏则重新隔离，但不能因残留状态报错）
    assert not (work / "_requeue.json").exists()
    assert (work / "_quarantine.json").exists()


def test_real_get_page_invalid_en_isolated_without_stamp(tmp_path, monkeypatch):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("BadEn"), "乙": _healthy_zh("EnB")},
        {},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )
    monkeypatch.setattr(lt, "evaluate_candidate", REAL_EVALUATE)
    monkeypatch.setattr(lt, "get_page", REAL_GET_PAGE)

    def fake_api(base, **params):
        if base == lt.EN_API:
            if params["titles"] == "BadEn":
                return {
                    "query": {
                        "pages": [
                            {"title": "BadEn", "invalid": True, "invalidreason": "bad"}
                        ]
                    }
                }
            return {
                "query": {
                    "pages": [
                        {
                            "title": "EnB",
                            "revisions": [
                                {
                                    "revid": 50,
                                    "timestamp": "t",
                                    "slots": {"main": {"content": _healthy_en("B")}},
                                }
                            ],
                        }
                    ]
                }
            }
        t = params["titles"]
        zh = _healthy_zh("BadEn" if t == "甲" else "EnB")
        return {
            "query": {
                "pages": [
                    {
                        "title": t,
                        "revisions": [
                            {
                                "revid": 10,
                                "timestamp": "t",
                                "slots": {"main": {"content": zh}},
                            }
                        ],
                    }
                ]
            }
        }

    monkeypatch.setattr(lt, "api", fake_api)
    monkeypatch.setattr(
        lt, "stamp_page", lambda *a: (_ for _ in ()).throw(AssertionError("不得打标"))
    )
    lt.cmd_prepare()
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert not (work / f"{lt.slugify('甲')}.meta.json").exists()


def test_en_residual_redirect_after_follow_is_not_auto_stamped(tmp_path, monkeypatch):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("Loop"), "乙": _healthy_zh("EnB")},
        {"Loop": "#REDIRECT [[Loop]]", "EnB": _healthy_en("B")},
        [
            {"title": "甲", "cold": "2020-01-01T00:00:00"},
            {"title": "乙", "cold": "2021-01-01T00:00:00"},
        ],
    )
    monkeypatch.setattr(
        lt,
        "stamp_page",
        lambda *a: (_ for _ in ()).throw(AssertionError("重定向源不得打标")),
    )
    lt.cmd_prepare()
    assert (work / f"{lt.slugify('乙')}.meta.json").exists()
    assert not (work / f"{lt.slugify('甲')}.meta.json").exists()


def test_real_get_json_long_retry_after_makes_single_request(monkeypatch):
    calls = []

    def fake_get(url, params=None, headers=None, timeout=None):
        calls.append(headers)
        return SimpleNamespace(
            status_code=429,
            headers={"Retry-After": "3600"},
            raise_for_status=lambda: None,
            json=dict,
        )

    monkeypatch.setattr(lt.S, "get", fake_get)
    monkeypatch.setattr(lt.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="429"):
        lt.api(lt.ZH_API, titles="X")
    assert len(calls) == 1 and calls[0]["User-Agent"]


def test_noun_clues_http200_mediawiki_error_propagates_not_quarantined(
    tmp_path, monkeypatch
):
    """真实 get_json 收到 HTTP 200 但 payload 含 error 时抛 RuntimeError，须整轮传播。"""
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": "Zephyrion Quill fought here.\n" + _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    monkeypatch.setattr(lt, "noun_clues", REAL_NOUN_CLUES)
    monkeypatch.setattr(lt.wiki_http, "_resume_after", 0.0)
    monkeypatch.setattr(lt.wiki_http, "_last_start", float("-inf"))

    def fake_get(url, params=None, headers=None, timeout=None):
        return SimpleNamespace(
            status_code=200,
            headers={},
            raise_for_status=lambda: None,
            json=lambda: {"error": {"code": "badparams", "info": "search broken"}},
        )

    monkeypatch.setattr(lt.S, "get", fake_get)
    with pytest.raises(RuntimeError, match="MediaWiki API 错误"):
        lt.cmd_prepare()
    assert "甲" not in lt._load_quarantine()
    assert not list(work.glob("*.meta.json"))


def test_noun_clues_assertion_error_propagates_not_quarantined(tmp_path, monkeypatch):
    _, work, _ = _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"甲": _healthy_zh("EnA")},
        {"EnA": _healthy_en("A")},
        [{"title": "甲", "cold": "2020-01-01T00:00:00"}],
    )
    monkeypatch.setattr(
        lt,
        "noun_clues",
        lambda *a: (_ for _ in ()).throw(AssertionError("clue code invariant")),
    )
    with pytest.raises(AssertionError, match="clue code invariant"):
        lt.cmd_prepare()
    assert "甲" not in lt._load_quarantine()
    assert not list(work.glob("*.meta.json"))


def test_auto_skip_missing_en_keeps_forced_requeue_on_stamp_baseline_error(
    tmp_path, monkeypatch
):
    zh_no_en = "{{Init}}\n旧稿正文，没有英文源链接。\n"
    _real_candidate_env(
        tmp_path,
        monkeypatch,
        {"无源": zh_no_en},
        {},
        [{"title": "无源", "cold": "2020-01-01"}],
    )
    lt.cmd_requeue("无源")
    item = {"title": "无源", "cold": "2020-01-01"}

    def bump_baseline(*a, **k):
        raise lt.StampBaselineError("zh 基线已变化")

    monkeypatch.setattr(lt, "stamp_page", bump_baseline)
    assert lt.evaluate_candidate(item) is None
    assert "无源" in lt._load_requeue(), "打标基线竞争失败时不得消费强制重备请求"

    monkeypatch.setattr(lt, "stamp_page", lambda *a, **k: None)
    item2 = {"title": "无源", "cold": "2020-01-01"}
    assert lt.evaluate_candidate(item2) is None
    assert "无源" not in lt._load_requeue(), "打标成功后才消费强制重备请求"
