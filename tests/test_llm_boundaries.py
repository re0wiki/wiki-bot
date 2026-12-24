"""R12/R14 离线回归：嵌套内链、页首 To do 清理、打标意图恢复与 auto-skip 冲突分类。"""

import hashlib
import json
import sys
from types import SimpleNamespace

import pytest
import requests
from test_llm_publish import META, SLUG, FakeWiki, lt, make_work

from pywikibot.exceptions import EditConflictError, NoCreateError


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _read_meta(work):
    return json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))


# ------------------------------------------------------------ R12 嵌套内链


def test_nested_link_extraction_resolution_and_conversion(monkeypatch):
    src = (
        "[[File:Ok.jpg|thumb|[[Thing]]]] "
        "[[Outer|见 [[Inner|内层]]]] "
        "<!-- [[Ghost]] --> <nowiki>[[NoWikiThing]]</nowiki>"
    )
    targets = lt._resolvable_link_targets(src)
    assert {"Thing", "Outer", "Inner"} <= targets
    assert not {"File:Ok.jpg", "Ghost", "NoWikiThing"} & targets

    checked = lt._link_targets(src)
    assert {"File:Ok.jpg", "Thing", "Outer", "Inner"} <= checked
    assert "Ghost" not in checked and "NoWikiThing" not in checked

    monkeypatch.setattr(lt, "_resolve_link_bases", lambda bases: {"Thing": "角色:事物"})
    mapping, unresolved = lt.resolve_links(src)
    assert mapping.get("Thing") == "角色:事物"
    assert "Thing" not in unresolved

    out = lt.convert_links(src, {"Thing": "角色:事物", "Outer": "角色:外层"})
    assert "[[File:Ok.jpg|thumb|[[角色:事物|Thing]]]]" in out
    assert "[[角色:外层|见 [[Inner|内层]]]]" in out or "Inner" in out
    assert "[[Outer" not in out
    assert "<!-- [[Ghost]] -->" in out and "<nowiki>[[NoWikiThing]]</nowiki>" in out


def _install_online_revision(wiki, meta, work, draft, old):
    live = lt.finalize_new_text(draft, meta["en_revid"], old).rstrip("\n")
    wiki.content = live
    wiki.parentid = wiki.revid
    wiki.revid = 91
    wiki.parentid = 90
    wiki.comment = "LLM: revid 100（模型：test；更新）"


@pytest.mark.parametrize(
    "bad_suffix",
    [
        "[[File:Ok.jpg|thumb|[[非白名单页]]]]",
        "[[File:Ok.jpg|thumb]] [[非白名单页]]",
    ],
)
def test_disallowed_links_rejected_before_save_and_on_done(
    tmp_path, monkeypatch, bad_suffix
):
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("[[File:Ok.jpg]]\n原文", encoding="utf-8")
    draft = "{{Init}}\n\n新文。" + bad_suffix

    # 前置同套白名单：保存前拒绝，不写入线上
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="内链"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == [] and wiki.revid == 90
    assert (work / f"{SLUG}.meta.json").exists()

    # 事后独立核验：线上已有违规稿（旧版发布或外部落账）时 done 仍拒绝并保留 WIP
    (work / f"{SLUG}.new.txt").unlink()
    _install_online_revision(wiki, META, work, draft, old)
    with pytest.raises(SystemExit, match="内链"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()
    assert (work / f"{SLUG}.new.txt").exists() or list(work.iterdir())


def test_allowed_caption_and_nested_whitelisted_link_publish_to_done(
    tmp_path, monkeypatch
):
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    conv = "[[File:Ok.jpg]]\n[[角色:事物|Thing]] 原文"
    (work / f"{SLUG}.conv.txt").write_text(conv, encoding="utf-8")
    meta = dict(META, link_map={"Thing": "角色:事物"}, unresolved_links=["未建页"])
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    draft = (
        "{{Init}}\n\n新文。[[File:Ok.jpg|thumb|插画]]"
        "[[File:Ok.jpg|thumb|[[角色:事物|事物]]]] [[未建页]]"
    )
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1
    lt.cmd_done(SLUG)
    assert not list(work.iterdir())


# ------------------------------------------------------------ R12 页首 To do 与正文长度


TODO_CASES = [
    ("{{To do|AI翻译}}", "{{To do}}"),
    ("{{Template:To do|AI翻译；内容待补充}}", "{{Template:To do|内容待补充}}"),
    ("{{To do|\nAI翻译\n}}", "{{To do}}"),
    ("{{To do|AI翻译；}}", "{{To do}}"),
    ("{{To do|AI翻译；内容待补充；}}", "{{To do|内容待补充}}"),
    ("{{模板:To do|AI翻译；内容待补充}}", "{{To do|内容待补充}}"),
    (
        "{{To do|列表格式待整理；AI翻译；由 K3 翻译自英文站，待校对润色}}",
        "{{To do|列表格式待整理}}",
    ),
]


@pytest.mark.parametrize(("old_todo", "new_todo"), TODO_CASES)
def test_todo_variants_publish_then_done(tmp_path, monkeypatch, old_todo, new_todo):
    old = f"{old_todo}\n\n旧文。"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("原文", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(f"{new_todo}\n\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    assert len(wiki.saved) == 1 and not list(work.iterdir())


def test_todo_cleanup_keeps_business_text():
    assert (
        lt.strip_todo("{{Template:To do|AI翻译；内容待补充}}") == "{{To do|内容待补充}}"
    )
    assert lt.strip_todo("{{To do|AI翻译；}}") == "{{To do}}"
    assert lt.strip_todo("{{To do|\nAI翻译\n}}") == "{{To do}}"
    assert (
        lt.strip_todo("{{To do|列表格式待整理；AI 翻译保留；AI翻译}}")
        == "{{To do|列表格式待整理；AI 翻译保留}}"
    )


@pytest.mark.parametrize("bad_new", ["{{To do}}", "{{To do|AI翻译；内容待补充}}"])
def test_todo_wrong_cleanup_rejected_before_save_and_on_done(
    tmp_path, monkeypatch, bad_new
):
    # 反例：连保留段「内容待补充」一起删掉，或漏删 AI翻译，保存前与 done 均拒绝
    old = "{{Template:To do|AI翻译；内容待补充}}\n\n旧文。"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("原文", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(f"{bad_new}\n\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="页首"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved
    # 构造线上已存在该错误稿，验证 done 独立拒绝
    (work / f"{SLUG}.new.txt").unlink()
    _install_online_revision(wiki, META, work, f"{bad_new}\n\n新文。", old)
    with pytest.raises(SystemExit, match="页首"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


def test_substantial_body_excludes_masked_comment_whitespace():
    body = lt.split_en_body("==History==\n<!-- 123456789012345678901234567890 -->")
    assert not lt._has_substantial_body(body)
    assert not lt._has_substantial_body("==A very long section heading here==")
    assert lt._has_substantial_body("This is real prose longer than twenty chars.")


# ------------------------------------------------------------ R14 打标持久化与恢复


@pytest.mark.parametrize("interrupt", [True, False])
@pytest.mark.parametrize("problem", ["ok", "bad_parent", "bad_text"])
def test_skip_stamp_recovery_uses_parent_and_full_content(
    tmp_path, monkeypatch, problem, interrupt
):
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)

    def after():
        if problem == "bad_parent":
            wiki.parentid = 89
        elif problem == "bad_text":
            wiki.content = wiki.content.replace("旧文。", "另一正文。")
        if interrupt:
            raise ConnectionError("offline injected lost reply")

    wiki.after_save = after
    if interrupt:
        with pytest.raises(ConnectionError, match="lost reply"):
            lt.cmd_skip(SLUG, "测试")
        assert (work / f"{SLUG}.meta.json").exists()
        # 未决打标未核对前，拒绝重投 skip 或走内容发布
        with pytest.raises(SystemExit):
            lt.cmd_skip(SLUG, "测试")
        with pytest.raises(SystemExit):
            lt.cmd_publish(SLUG)
        with pytest.raises(SystemExit):
            lt.cmd_done(SLUG)
        assert len(wiki.saved) == 1
        lt.resolve_wip()
        if problem == "ok":
            assert not list(work.iterdir()), "正确落账的丢包打标应由 resolve_wip 收尾"
            assert META["title"] not in lt._load_quarantine()
        else:
            assert (work / f"{SLUG}.meta.json").exists(), "异常打标不得清掉 WIP"
            assert META["title"] in lt._load_quarantine()
        return

    if problem == "ok":
        lt.cmd_skip(SLUG, "测试")
        assert not list(work.iterdir())
        assert len(wiki.saved) == 1
    else:
        with pytest.raises(SystemExit, match="回读|父修订"):
            lt.cmd_skip(SLUG, "测试")
        assert (work / f"{SLUG}.meta.json").exists()
        assert META["title"] in lt._load_quarantine()
        lt.resolve_wip()
        assert (work / f"{SLUG}.meta.json").exists()
        assert len(wiki.saved) == 1


@pytest.mark.parametrize("problem", ["ok", "bad_parent", "bad_text"])
def test_legacy_stamp_wip_recovery_also_checks_parent_and_text(
    tmp_path, monkeypatch, problem
):
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    content = lt.add_marker(
        old, "<!-- LLM: revid 100; 2026-01-01T00:00:00Z -->"
    ).rstrip("\n")
    rev = {
        "revid": 101,
        "parentid": 90 if problem != "bad_parent" else 89,
        "user": lt.BOT,
        "comment": "LLM: revid 100 同步标记：无增量",
        "slots": {
            "main": {
                "content": (
                    content.replace("旧文。", "被改写的正文。")
                    if problem == "bad_text"
                    else content
                )
            }
        },
    }
    monkeypatch.setattr(
        lt,
        "api",
        lambda *a, **k: {"query": {"pages": [{"revisions": [rev]}]}},
    )
    lt.resolve_wip()
    if problem == "ok":
        assert not list(work.iterdir())
    else:
        assert (work / f"{SLUG}.meta.json").exists()
        assert META["title"] in lt._load_quarantine()


@pytest.mark.parametrize("exc_type", [EditConflictError, NoCreateError])
def test_skip_explicit_commit_rejection_keeps_wip_without_pending_stamp(
    tmp_path, monkeypatch, exc_type
):
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)

    def before():
        raise exc_type(0)

    wiki.before_save = before
    with pytest.raises(SystemExit):
        lt.cmd_skip(SLUG, "无增量")
    assert (work / f"{SLUG}.meta.json").exists()
    assert _read_meta(work) == META, "明确未写入时恢复原 meta，不留未决打标"
    assert not lt._load_quarantine()
    # 冲突解除后原入口可直接重试成功
    wiki.before_save = None
    lt.cmd_skip(SLUG, "无增量")
    assert not list(work.iterdir())
    assert len(wiki.saved) == 2
    assert wiki.saved[-1]["summary"] == "LLM: revid 100 同步标记：无增量"
    assert "<!-- LLM: revid 100;" in wiki.content


# ------------------------------------------------------------ R14 auto-skip 提交冲突分类


def _setup_queue_env(tmp_path, monkeypatch, zh_a="正文"):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(lt, "WORK", work)
    monkeypatch.setattr(lt, "QUEUE", work / "queue.json")
    monkeypatch.setattr(lt, "agent_rules", lambda: "offline")
    wiki = FakeWiki(monkeypatch, content=zh_a, revid=90, strict_base=True)
    asked, prepared = [], []

    def get(base, title):
        asked.append(title)
        if title == "A":
            if base == lt.ZH_API:
                return wiki.get_page(base, title)
            return ("Short.", 7, None) if "[[en:Short]]" in zh_a else (None, None, None)
        if title == "B":
            return "正文\n[[en:Test]]", 1, None
        if title == "Test":
            return "This is a regular article with a substantive body.", 1, None
        return None, None, None

    monkeypatch.setattr(lt, "get_page", get)
    monkeypatch.setattr(
        lt, "real_colds", lambda ts: {t: "2020-01-01T00:00:00+00:00" for t in ts}
    )
    monkeypatch.setattr(lt, "write_work_files", lambda best: prepared.append(best[1]))
    lt.save_json(
        lt.QUEUE,
        {
            "items": [
                {"title": t, "cold": "2020-01-01T00:00:00+00:00"}
                for t in ("Gone", "A", "B")
            ],
            "refreshed_at": 1_800_000_000,
        },
    )
    lt._save_requeue({"A": {"at": "2026-01-01T00:00:00Z"}})
    return work, wiki, asked, prepared


@pytest.mark.parametrize("exc_kind", ["conflict", "deleted"])
@pytest.mark.parametrize("branch", ["missing_en", "short_body"])
def test_auto_skip_commit_rejection_defers_only_a_and_keeps_queue_state(
    tmp_path, monkeypatch, exc_kind, branch
):
    zh_a = "正文" if branch == "missing_en" else "正文\n[[en:Short]]"
    _, wiki, asked, prepared = _setup_queue_env(tmp_path, monkeypatch, zh_a=zh_a)

    def before():
        if exc_kind == "conflict":
            wiki.revid += 1
        else:
            wiki.exists = False

    wiki.before_save = before
    lt.cmd_prepare()

    assert prepared == ["B"], "B 必须继续备料"
    remaining = lt.load_queue()[0]
    assert [it["title"] for it in remaining] == ["A", "B"], "Gone 必须从磁盘队列移除"
    assert remaining[0]["cold"] == "2020-01-01T00:00:00+00:00", "暂缓 A 不改冷度"
    assert "A" in lt._load_requeue(), "暂缓 A 不消费强制重备"
    assert "B" in asked
    assert "LLM: revid" not in wiki.content, "冲突/删除拒绝不得写入 A 的标记"


@pytest.mark.parametrize("failure", ["transport", "login", "post_save"])
def test_auto_skip_does_not_swallow_uncertain_or_login_failures(
    tmp_path, monkeypatch, failure
):
    _, wiki, _, prepared = _setup_queue_env(tmp_path, monkeypatch)

    if failure == "transport":

        def before():
            raise requests.ConnectionError("transport down before response")

        wiki.before_save = before
        with pytest.raises(requests.ConnectionError):
            lt.cmd_prepare()
    elif failure == "login":
        pwb_mod = sys.modules["pywikibot"]

        def bad_login():
            raise RuntimeError("login failed")

        def make_bad_site(*a):
            return SimpleNamespace(login=bad_login, user=lambda: None)

        monkeypatch.setattr(pwb_mod, "Site", make_bad_site)
        with pytest.raises(RuntimeError, match="login failed"):
            lt.cmd_prepare()
    else:
        wiki.after_save = lambda: (_ for _ in ()).throw(
            RuntimeError("ambiguous write outcome")
        )
        with pytest.raises(RuntimeError, match="ambiguous write outcome"):
            lt.cmd_prepare()

    assert prepared == [], "系统性/未决故障不得当作暂缓继续备 B"
    assert "A" in lt._load_requeue()


def test_empty_caption_does_not_bypass_nested_link_checks():
    link = "[[File:Ok.jpg|thumb|[[Thing|]]]]"
    assert lt._resolvable_link_targets(link) == {"Thing"}
    assert (
        lt.convert_links(link, {"Thing": "目标"}) == "[[File:Ok.jpg|thumb|[[目标|]]]]"
    )
    assert lt._link_targets(link) == {"Thing", "File:Ok.jpg"}
