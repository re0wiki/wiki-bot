"""llm_translate 的 publish 子命令测试（离线，api/工作目录打桩，不触 wiki）。"""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from repo_loader import load_module

from pywikibot.exceptions import EditConflictError, NoCreateError

lt = load_module("llm_translate", "src/tools/llm_translate.py")
category = load_module("re0_category", "src/scripts/re0_category.py")

META = {
    "title": "角色:测试",
    "en_title": "Test",
    "en_revid": 100,
    "zh_revid": 90,
    "cold": "2020-01-01T00:00:00+00:00",
    "link_map": {},
    "unresolved_links": [],
}
SLUG = "角色_测试"


def make_work(tmp_path, monkeypatch, zh_text="{{Init}}\n\n旧文。\n"):
    work = tmp_path / "work"
    work.mkdir()
    (work / f"{SLUG}.meta.json").write_text(
        json.dumps(META, ensure_ascii=False), encoding="utf-8"
    )
    (work / f"{SLUG}.zh.txt").write_text(zh_text, encoding="utf-8")
    (work / f"{SLUG}.conv.txt").write_text("新文。\n", encoding="utf-8")
    monkeypatch.setattr(lt, "WORK", work)
    return work


def stub_live(monkeypatch, content):
    """打桩 get_page 用的 api()：返回指定最新源码。"""
    rev = {
        "revid": 95,
        "timestamp": "2026-01-01T00:00:00Z",
        "slots": {"main": {"content": content}},
    }
    monkeypatch.setattr(
        lt, "api", lambda *a, **k: {"query": {"pages": [{"revisions": [rev]}]}}
    )


class FakeWiki:
    """可写入的离线 wiki 状态；Page.save 只推进这个对象，不触网络。"""

    def __init__(
        self,
        monkeypatch,
        content="{{Init}}\n\n旧文。\n",
        revid=90,
        strict_base=False,
        use_session=False,
        trim_newline=False,
    ):
        self.content = content
        self.revid = revid
        self.parentid = revid - 1
        self.history = None
        self.saved = []
        self.comment = "LLM: revid 100（模型：test；更新）"
        self.strict_base = strict_base
        self.trim_newline = trim_newline
        self.before_save = None
        self.after_save = None
        self.exists = True
        monkeypatch.setattr(lt, "get_page", self.get_page)
        monkeypatch.setattr(lt, "api", self.api)
        monkeypatch.setattr(lt, "backlog_stats", lambda tagged: "统计")
        if not use_session:
            monkeypatch.setattr(lt, "execution_model", lambda: "test")
        monkeypatch.setitem(
            sys.modules,
            "pywikibot",
            SimpleNamespace(Site=self.make_site, Page=self.make_page),
        )

    def get_page(self, base, title):
        if not self.exists:
            return None, None, None
        return self.content, self.revid, "2026-01-01T00:00:00Z"

    def api(self, base, **params):
        assert params["prop"] == "revisions"
        if not self.exists:
            return {"query": {"pages": [{"missing": True}]}}
        if self.history is not None and str(params.get("rvlimit", "1")) != "1":
            return {"query": {"pages": [{"revisions": self.history[:20]}]}}
        rev = {
            "revid": self.revid,
            "parentid": self.parentid,
            "user": lt.BOT,
            "comment": self.comment,
            "timestamp": "2026-01-01T00:00:00Z",
            "slots": {"main": {"content": self.content}},
        }
        return {"query": {"pages": [{"revisions": [rev]}]}}

    def make_site(self, *args):
        wiki = self

        class FakeSite:
            def login(self):
                pass

            def user(self):
                return lt.BOT

        class FakePage:
            def __init__(self, site, title):
                self.text = wiki.content if wiki.exists else ""
                self.latest_revision_id = None

            def save(self, **kwargs):
                wiki.saved.append(kwargs)
                if wiki.before_save:
                    wiki.before_save()
                if not wiki.exists:
                    if kwargs.get("nocreate"):
                        raise NoCreateError(0)
                    wiki.exists = True
                if wiki.strict_base and kwargs.get("baserevid") != wiki.revid:
                    raise EditConflictError(0)
                wiki.parentid = wiki.revid
                wiki.revid += 1
                wiki.content = (
                    self.text.rstrip("\n") if wiki.trim_newline else self.text
                )
                wiki.comment = kwargs["summary"]
                self.latest_revision_id = wiki.revid
                if wiki.after_save:
                    wiki.after_save()

        self.page_class = FakePage
        return FakeSite()

    def make_page(self, site, title):
        return self.page_class(site, title)


def session_db(tmp_path, monkeypatch, models):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    monkeypatch.setenv("HERMES_SESSION_ID", "current")
    with closing(sqlite3.connect(tmp_path / "state.db")) as db:
        db.executescript("""
            CREATE TABLE session_model_usage(session_id, task, model, api_call_count);
            INSERT INTO session_model_usage VALUES ('other', '', 'previous', 1),
                ('current', 'title_generation', 'title-model', 1);
        """)
        db.executemany(
            "INSERT INTO session_model_usage VALUES ('current', '', ?, 1)",
            [(name,) for name in models],
        )
        db.commit()


@pytest.mark.parametrize("model", ["model-A", "provider/model-B.1"])
def test_publication_uses_executing_model(tmp_path, monkeypatch, model):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n新文。", encoding="utf-8")
    session_db(tmp_path, monkeypatch, [model])
    wiki = FakeWiki(monkeypatch, use_session=True)
    lt.cmd_publish(SLUG)
    assert wiki.comment.startswith(f"LLM: revid 100（模型：{model}；")
    lt.cmd_republish(SLUG)
    assert wiki.comment.startswith(f"LLM: revid 100（模型：{model}；")
    lt.stamp_page(META["title"], 100, "无增量", wiki.revid, wiki.content)
    assert wiki.comment == "LLM: revid 100 同步标记：无增量"
    assert wiki.saved[-1]["baserevid"] == wiki.revid - 1
    assert wiki.saved[-1]["nocreate"] is True


@pytest.mark.parametrize("models", [[], ["unknown"], ["A", "B"], ["坏\n摘要"]])
def test_no_reliable_attribution_no_save(tmp_path, monkeypatch, models):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n新文。", encoding="utf-8")
    session_db(tmp_path, monkeypatch, models)
    wiki = FakeWiki(monkeypatch, use_session=True)
    with pytest.raises(SystemExit, match="模型"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved


# ------------------------------------------------------------ finalize_new_text


def test_proofread_cat_appended_before_langlink():
    out = lt.finalize_new_text("正文。\n\n[[en:X]]\n", 100, "旧文。\n[[en:X]]")
    assert out.startswith("正文。\n\n[[Category:机翻待校对]]\n<!-- LLM:")
    assert out.endswith("\n\n[[en:X]]\n")


def test_proofread_cat_merges_into_existing_section():
    old = "正文。\n\n[[Category:新搬运待整理]]\n\n[[en:X]]\n"
    out = lt.finalize_new_text("正文。\n[[en:X]]", 100, old)
    assert "[[Category:新搬运待整理]]\n[[Category:机翻待校对]]" in out


def test_proofread_cat_already_present_noop():
    src = "正文。\n\n[[category:机翻待校对]]\n"  # 大小写不敏感
    out = lt.finalize_new_text(src, 100, src)
    assert out.startswith(src) and out.count("机翻待校对") == 1


def test_proofread_cat_no_tail():
    out = lt.finalize_new_text("正文。\n", 100, "旧文。")
    assert out.startswith("正文。\n\n[[Category:机翻待校对]]\n<!-- LLM:")


def test_finalize_stamps_marker_after_category_before_langlink():
    out = lt.finalize_new_text("正文。\n\n[[en:X]]\n", 100, "旧文。\n[[en:X]]")
    assert out.count("<!-- LLM: revid 100;") == 1
    assert (
        out.index("[[Category:机翻待校对]]")  # 分类由 finalize 机械挂上
        < out.index("<!-- LLM: revid 100;")
        < out.index("[[en:X]]")
    )


def test_finalize_strips_agent_supplied_markers():
    src = "正文。\n<!-- K3: revid 90; 2020-01-01 -->\n<!-- LLM: revid 91; 2020-06-01 -->\n"
    out = lt.finalize_new_text(src, 100, "旧文。")
    assert "revid 90" not in out and "revid 91" not in out
    assert out.count("LLM: revid") == 1 and "revid 100" in out


# ------------------------------------------------------------ cmd_publish 前置校验


def test_publish_binds_baseline_and_records_publication(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=95)
    lt.cmd_publish(SLUG)
    assert wiki.saved[0]["baserevid"] == 95
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert meta["published"] == {
        "revid": 96,
        "sha256": hashlib.sha256(wiki.content.encode("utf-8")).hexdigest(),
    }


def test_publish_conflict_keeps_wip_and_publication_metadata(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=95, strict_base=True)

    def concurrent_edit():
        wiki.revid = 96
        wiki.content += "\n他人编辑。\n"

    wiki.before_save = concurrent_edit
    with pytest.raises(EditConflictError):
        lt.cmd_publish(SLUG)
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert "published" not in meta
    assert list(work.iterdir())
    assert "他人编辑" in wiki.content and "新文" not in wiki.content


@pytest.mark.parametrize(
    "template",
    ["{{Quote|一句引语}}", "{{Infobox character| name = 菜月·昴}}"],
)
def test_publish_accepts_content_templates_as_body(tmp_path, monkeypatch, template):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.conv.txt").write_text(template + "\n", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(
        f"{{{{Init}}}}\n{template}\n", encoding="utf-8"
    )
    wiki = FakeWiki(monkeypatch)
    lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1


def test_republish_recovers_failed_done(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("新文。\n", encoding="utf-8")
    new_file = work / f"{SLUG}.new.txt"
    new_file.write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    # 线上已存在漏语言链接的已发布稿（构造线上错误），done 事后拒绝并保留现场
    bad_live = lt.finalize_new_text(
        new_file.read_text(encoding="utf-8"), 100, old
    ).rstrip("\n")
    wiki = FakeWiki(monkeypatch, bad_live, revid=91)
    wiki.parentid = 90
    meta = dict(
        META,
        published={
            "revid": 91,
            "sha256": hashlib.sha256(bad_live.encode("utf-8")).hexdigest(),
        },
    )
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    with pytest.raises(SystemExit, match="语言链接"):
        lt.cmd_done(SLUG)

    new_file.write_text("{{Init}}\n\n修正文。\n\n[[en:Test]]\n", encoding="utf-8")
    lt.cmd_republish(SLUG)
    assert len(wiki.saved) == 1 and wiki.saved[0]["baserevid"] == 91
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert meta["published"] == {
        "revid": 92,
        "sha256": hashlib.sha256(wiki.content.encode("utf-8")).hexdigest(),
    }
    lt.cmd_done(SLUG)
    assert not list(work.iterdir())


@pytest.mark.parametrize("trim_newline", [False, True])
def test_preserves_zh_categories_through_publication_and_sync(
    tmp_path, monkeypatch, trim_newline
):
    links = "[[de:Test]]\n[[en:Test]]"
    manual = "[[分類:人工甲|A]]\n[[分类:人工乙]]\n[[Category:新搬运待整理]]"
    old = (
        f"{{{{Init}}}}\n旧文。\n[[Category:已故角色]]\n{links}\n{manual}\n"
        "[[category:机翻待校对|X]]\n[[Category:机翻待校对]]\n"
    )
    work = tmp_path / "work"
    monkeypatch.setattr(lt, "WORK", work)
    body = lt.split_en_body("this is the source text.\n[[Category:English]]\n")

    def convert(en, zh, mapping, title):
        assert "English" not in en and "人工甲" not in zh
        return en

    monkeypatch.setattr(lt, "convert_en_body", convert)
    wiki = FakeWiki(monkeypatch, old, strict_base=True, trim_newline=trim_newline)
    lt.write_work_files((META["cold"], META["title"], old, 90, "Test", 100, body))
    assert (work / f"{SLUG}.zh.txt").read_text(encoding="utf-8") == old
    meta = json.loads((work / f"{SLUG}.meta.json").read_bytes())
    assert not {"head", "tail", "zh_body_len"} & meta.keys()
    draft = work / f"{SLUG}.new.txt"
    for command, content in [
        (lt.cmd_publish, "新文。"),
        (lt.cmd_republish, "修正。\n[[Category:English]]\n[[分类:机翻待校对]]"),
    ]:
        draft.write_text(f"{{{{Init}}}}\n{content}\n\n{links}\n", encoding="utf-8")
        command(SLUG)
        assert manual in wiki.content and "[[Category:已故角色]]" in wiki.content
        assert wiki.content.count("机翻待校对") == 1
        assert "[[category:机翻待校对|X]]" in wiki.content
        assert "English" not in wiki.content
        assert wiki.content.rstrip().endswith(links)
        lt.verify_edit(SLUG, meta)
    lt.cmd_done(SLUG)
    mapping = {"Deceased": "已故角色", "Emilia Camp": "爱蜜莉雅阵营"}
    managed = set(mapping) | set(mapping.values())
    args = (set(), ["Emilia Camp"], mapping, managed, set(), set())
    synced = category.compute_sync(wiki.content, *args)[0]
    assert synced and manual in synced and synced.rstrip().endswith(links)
    assert "已故角色" not in synced and "[[Category:爱蜜莉雅阵营]]" in synced
    assert synced.count("机翻待校对") == 1 and "English" not in synced
    assert category.compute_sync(synced, *args)[0] is None


@pytest.mark.parametrize("change", ["", "[[分类:人工|B]]", "[[Category:机翻待校对]]"])
def test_done_rejects_category_drift(tmp_path, monkeypatch, change):
    old = "{{Init}}\n正文。\n[[分类:人工|A]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("正文。", encoding="utf-8")
    live = old.replace("[[分类:人工|A]]", change)
    live += "[[Category:机翻待校对]]\n<!-- LLM: revid 100; 2026-01-01 -->"
    FakeWiki(monkeypatch, live, revid=101)
    with pytest.raises(SystemExit, match="分类"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


def test_publish_does_not_activate_commented_categories(tmp_path, monkeypatch):
    old = "{{Init}}\n旧文。\n<!--\n[[Category:隐藏]]\n-->\n[[:Category:链接]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, old)
    lt.cmd_publish(SLUG)
    assert "隐藏" not in wiki.content and "链接" not in wiki.content


def test_nested_category_is_not_moved_to_unconditional_footer(tmp_path, monkeypatch):
    old = "{{Init}}\n旧文。\n{{#if:1|\n[[Category:条件分类]]\n}}\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, old)
    with pytest.raises(ValueError, match="分类"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved


def test_republish_refuses_post_publish_drift(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    new_file = work / f"{SLUG}.new.txt"
    new_file.write_text("{{Init}}\n\n修正文。\n", encoding="utf-8")
    published = lt.finalize_new_text("{{Init}}\n\n已发布。\n", 100, "旧文。")
    meta_path = work / f"{SLUG}.meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["published"] = {
        "revid": 91,
        "sha256": hashlib.sha256(published.encode("utf-8")).hexdigest(),
    }
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")

    for live, revid in ((published + "\n漂移。\n", 91), (published, 92)):
        wiki = FakeWiki(monkeypatch, live, revid)
        with pytest.raises(SystemExit, match="发布后.*漂移"):
            lt.cmd_republish(SLUG)
        assert not wiki.saved


def test_republish_legacy_wip_fails_closed_with_recovery(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n修正文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch)
    with pytest.raises(SystemExit) as exc:
        lt.cmd_republish(SLUG)
    assert "发布元数据" in str(exc.value)
    assert "done" in str(exc.value) and "prepare" in str(exc.value)
    assert "requeue" in str(exc.value)
    assert not wiki.saved


@pytest.mark.parametrize(
    "empty_page",
    [
        (
            "{{Init}}\n[[Category:机翻待校对]]\n"
            "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->\n"
        ),
        (
            "{{Init}}\n[[en:Test]]\n[[Category:机翻待校对]]\n"
            "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->\n"
        ),
    ],
)
def test_done_rejects_empty_body_and_preserves_work(tmp_path, monkeypatch, empty_page):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.conv.txt").write_text("新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, empty_page, revid=101)
    with pytest.raises(SystemExit, match="正文为空"):
        lt.cmd_done(SLUG)
    assert list(work.iterdir())
    assert wiki.revid == 101


@pytest.mark.parametrize(
    "content",
    [
        "",
        " \n\t\n",
        "{{Init}}\n",
        "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->\n",
        "{{Init}}\n[[Category:机翻待校对]]\n[[en:Test]]\n",
        "{{Init}}\n[[en:Test]]\n[[Category:机翻待校对]]\n",
        "{{Init}}\n<!-- 这里只有注释，不算正文，长度足够长也不能通过 -->\n",
        "{{Init}}\n<nowiki>仅 nowiki 示例</nowiki>\n",
    ],
)
def test_publish_blank_draft_aborts_before_wiki(tmp_path, monkeypatch, content):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text(content, encoding="utf-8")
    monkeypatch.setattr(
        lt,
        "get_page",
        lambda *args: pytest.fail("空白成稿不应查询 wiki"),
    )
    with pytest.raises(SystemExit, match="空白成稿"):
        lt.cmd_publish(SLUG)


def test_publish_missing_new_file_aborts(tmp_path, monkeypatch):
    make_work(tmp_path, monkeypatch)
    with pytest.raises(SystemExit, match="new.txt"):
        lt.cmd_publish(SLUG)


def test_publish_baseline_mismatch_aborts(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("新文。\n", encoding="utf-8")
    stub_live(monkeypatch, "{{Init}}\n\n被别人改过的文。\n")
    with pytest.raises(SystemExit, match="基线不一致"):
        lt.cmd_publish(SLUG)


def test_publish_missing_page_aborts(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("新文。\n", encoding="utf-8")
    monkeypatch.setattr(
        lt, "api", lambda *a, **k: {"query": {"pages": [{"missing": True}]}}
    )
    with pytest.raises(SystemExit, match="不存在"):
        lt.cmd_publish(SLUG)


# ------------------------------------------------------------ 发布/打标写后核验与 skip 门控


def test_publish_and_republish_pass_nocreate(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_publish(SLUG)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n修正。\n", encoding="utf-8")
    lt.cmd_republish(SLUG)
    assert [s["nocreate"] for s in wiki.saved] == [True, True]


def test_publish_post_save_overwrite_not_recorded_as_published(tmp_path, monkeypatch):
    """同账号并发未被服务端冲突拦截：独立回读发现线上不是本次提交则拒绝确认。"""
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)

    def concurrent_after_save():
        wiki.revid += 1
        wiki.content += "\n他人紧接的修改。\n"
        wiki.comment = "他人并发编辑"

    wiki.after_save = concurrent_after_save
    with pytest.raises(RuntimeError, match="回读"):
        lt.cmd_publish(SLUG)
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert "published" not in meta
    assert (work / f"{SLUG}.new.txt").exists()


def test_publish_pre_save_last_check_blocks_race(tmp_path, monkeypatch):
    """prepare 基线在 std_summary/login 期间被改：保存前最后核对必须拦下，不发 POST。"""
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)

    def drift_during_summary(tagged):
        wiki.revid = 91
        wiki.content += "\n登录前并发写入\n"
        return "统计"

    monkeypatch.setattr(lt, "backlog_stats", drift_during_summary)
    with pytest.raises(SystemExit, match="基线|复核"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved
    assert "新文" not in wiki.content


def test_done_rejects_comment_only_body(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.conv.txt").write_text("新文。\n", encoding="utf-8")
    live = (
        "{{Init}}\n<!-- 看似很长的正文注释但只是注释 -->\n"
        "[[Category:机翻待校对]]\n<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->\n"
    )
    wiki = FakeWiki(monkeypatch, live, revid=101)
    with pytest.raises(SystemExit, match="正文为空"):
        lt.cmd_done(SLUG)
    assert list(work.iterdir()) and wiki.revid == 101


def test_skip_happy_path_binds_baseline_and_cleans_only_after_readback(
    tmp_path, monkeypatch
):
    work = make_work(tmp_path, monkeypatch)
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_skip(SLUG, "en 无增量")
    assert len(wiki.saved) == 1
    saved = wiki.saved[0]
    assert saved["baserevid"] == 90 and saved["nocreate"] is True
    assert saved["summary"] == "LLM: revid 100 同步标记：en 无增量"
    assert "<!-- LLM: revid 100;" in wiki.content and "旧文。" in wiki.content
    assert not list(work.iterdir())


def test_skip_refuses_published_wip(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    meta_path = work / f"{SLUG}.meta.json"
    meta = dict(META, published={"revid": 91, "sha256": "0" * 64})
    meta_path.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)
    with pytest.raises(SystemExit, match="published|发布"):
        lt.cmd_skip(SLUG, "en 无增量")
    assert not wiki.saved and (work / f"{SLUG}.meta.json").exists()


def test_skip_refuses_post_prepare_drift(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    wiki = FakeWiki(
        monkeypatch, content="{{Init}}\n\n旧文。\n新加的英文段落。\n", revid=91
    )
    with pytest.raises(SystemExit, match="基线"):
        lt.cmd_skip(SLUG, "en 无增量")
    assert not wiki.saved and list(work.iterdir())


def test_skip_refuses_missing_page_without_recreating(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    wiki = FakeWiki(monkeypatch, revid=90)
    wiki.exists = False
    with pytest.raises(SystemExit, match="不存在|删除"):
        lt.cmd_skip(SLUG, "en 无增量")
    assert not wiki.saved and not wiki.exists and list(work.iterdir())


def test_skip_refuses_redirect_page(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    zh = "#REDIRECT [[角色:别的]]\n"
    (work / f"{SLUG}.zh.txt").write_text(zh, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=zh, revid=90)
    with pytest.raises(SystemExit, match="重定向"):
        lt.cmd_skip(SLUG, "en 无增量")
    assert not wiki.saved and list(work.iterdir())


def test_skip_keeps_wip_when_readback_fails(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    wiki = FakeWiki(monkeypatch, revid=90)

    def tamper():
        wiki.content = wiki.content.replace("旧文。", "被改掉的正文")

    wiki.after_save = tamper
    with pytest.raises((ValueError, SystemExit), match="回读"):
        lt.cmd_skip(SLUG, "en 无增量")
    assert (work / f"{SLUG}.meta.json").exists() and list(work.iterdir())


def test_stamp_page_requires_explicit_baseline(tmp_path, monkeypatch):
    wiki = FakeWiki(monkeypatch, revid=90)
    with pytest.raises(ValueError, match="基线"):
        lt.stamp_page(META["title"], 100, "无增量")
    assert not wiki.saved


def test_auto_skip_uses_decision_baseline_and_nocreate(tmp_path, monkeypatch):
    """auto-skip 传决策时的 zh 基线：决策后页面被改则不贴标也不出队丢内容。"""
    zh = "{{Init}}\n\n旧稿。\n[[en:Example]]\n"
    reads = {"n": 0}

    def get(base, title):
        if base == lt.EN_API:
            return None, None, None
        reads["n"] += 1
        if reads["n"] == 1:
            return zh, 90, "2026-01-01T00:00:00Z"
        # stamp_page 复核时发现已有人改动
        return zh + "并发新增英文\n", 91, "2026-01-02T00:00:00Z"

    saved = []
    monkeypatch.setattr(lt, "get_page", get)

    class P:
        def __init__(self, *a):
            self.text = ""
            self.latest_revision_id = None

        def save(self, **kw):
            saved.append(kw)

    monkeypatch.setitem(
        sys.modules,
        "pywikibot",
        SimpleNamespace(
            Site=lambda *a: SimpleNamespace(login=lambda: None, user=lambda: lt.BOT),
            Page=P,
        ),
    )
    monkeypatch.setattr(
        lt, "real_colds", lambda titles: {t: "2020-01-01" for t in titles}
    )
    item = {"title": META["title"], "cold": "2020-01-01"}
    lt.evaluate_candidate(item)
    assert not saved and "旧稿" in zh


def test_api_delegates_once_to_get_json_without_nested_retries(monkeypatch):
    calls = []

    def fake_get_json(get, url, params, **kw):
        calls.append((get, url, params, kw))
        return {"query": {"pages": []}}

    monkeypatch.setattr(lt, "get_json", fake_get_json, raising=False)
    monkeypatch.setattr(
        lt.time,
        "sleep",
        lambda s: (_ for _ in ()).throw(AssertionError(f"unexpected sleep {s}")),
    )
    out = lt.api(lt.ZH_API, titles="X")
    assert out == {"query": {"pages": []}} and len(calls) == 1
    assert calls[0][1] == lt.ZH_API and calls[0][2]["titles"] == "X"
    assert calls[0][2]["formatversion"] == "2"


def test_single_line_merged_infobox_skeleton_publishes_and_done_passes(
    tmp_path, monkeypatch
):
    old = "{{Infobox book| name = 中文书名| isbn_ko = 979-x}}\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    merged = lt.merge_structure(
        "{{Infobox book| name = Y| pages = 120}}\n正文段落，长度足够作为正文。",
        old,
    )
    (work / f"{SLUG}.conv.txt").write_text(merged, encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(merged, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90)
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    assert len(lt.find_infoboxes(wiki.content)) == 1
    assert "| name = 中文书名" in wiki.content and "| isbn_ko = 979-x" in wiki.content
    assert not list(work.iterdir())


# ------------------------------------------------------------ 重复 publish 与成稿重定向门控


def test_publish_refuses_published_wip_even_after_manual_revert_to_baseline(
    tmp_path, monkeypatch
):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1

    # 人工把线上回退成与 prepare 基线逐字相同的源码，但 revid 已是新修订
    wiki.content = "{{Init}}\n\n旧文。\n"
    wiki.revid = 95
    with pytest.raises(SystemExit, match="published|已发布"):
        lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1


@pytest.mark.parametrize("header", ["#REDIRECT [[角色:别的]]", "#重定向 [[角色:别的]]"])
def test_publish_redirect_draft_aborts_before_saving(tmp_path, monkeypatch, header):
    make_work(tmp_path, monkeypatch)
    (tmp_path / "work" / f"{SLUG}.new.txt").write_text(
        f"{header}\n\n补充说明文字。\n", encoding="utf-8"
    )
    wiki = FakeWiki(monkeypatch, revid=90)
    with pytest.raises(SystemExit, match="重定向"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved and wiki.revid == 90


def test_republish_redirect_draft_aborts_before_saving(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n\n新文。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_publish(SLUG)
    (work / f"{SLUG}.new.txt").write_text(
        "#REDIRECT [[角色:别的]]\n\n补充说明文字。\n", encoding="utf-8"
    )
    with pytest.raises(SystemExit, match="重定向"):
        lt.cmd_republish(SLUG)
    assert len(wiki.saved) == 1


def test_publish_commented_redirect_is_not_a_redirect(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.new.txt").write_text(
        "<!-- #REDIRECT [[角色:别的]] -->\n{{Init}}\n\n新文。\n", encoding="utf-8"
    )
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1


def test_republish_interrupted_before_meta_write_guides_requeue(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    draft = work / f"{SLUG}.new.txt"
    draft.write_text("{{Init}}\n\n第一稿。\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, revid=90)
    lt.cmd_publish(SLUG)

    draft.write_text("{{Init}}\n\n修正第二稿。\n", encoding="utf-8")
    real_save_json = lt.save_json
    crash = [True]

    def flaky_save_json(path, data, *a, **kw):
        if crash[0] and path.name == f"{SLUG}.meta.json":
            raise RuntimeError("进程在写 published 元数据前中断")
        return real_save_json(path, data, *a, **kw)

    monkeypatch.setattr(lt, "save_json", flaky_save_json)
    with pytest.raises(RuntimeError, match="中断"):
        lt.cmd_republish(SLUG)
    crash[0] = False
    assert wiki.revid == 92  # wiki 已写入第二次，但 meta.published 仍是 revid 91

    with pytest.raises(SystemExit) as exc:
        lt.cmd_republish(SLUG)
    assert "requeue" in str(exc.value)
    assert len(wiki.saved) == 2
