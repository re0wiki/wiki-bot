"""llm_translate 的 publish 子命令测试（离线，api/工作目录打桩，不触 wiki）。"""

import hashlib
import json
import sqlite3
import sys
from contextlib import closing
from types import SimpleNamespace

import pytest
from repo_loader import load_module

from pywikibot.exceptions import EditConflictError

lt = load_module("llm_translate", "src/tools/llm_translate.py")
category = load_module("re0_category", "src/scripts/re0_category.py")

META = {
    "title": "角色:测试",
    "en_title": "Test",
    "en_revid": 100,
    "zh_revid": 90,
    "cold": "2020-01-01T00:00:00+00:00",
    "head": ["{{Init}}"],
    "tail": [],
    "zh_body_len": 3,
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
        self.saved = []
        self.comment = "LLM: revid 100（模型：test；更新）"
        self.strict_base = strict_base
        self.trim_newline = trim_newline
        self.before_save = None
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
        return self.content, self.revid, "2026-01-01T00:00:00Z"

    def api(self, base, **params):
        assert params["prop"] == "revisions"
        rev = {
            "revid": self.revid,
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
                self.text = wiki.content
                self.latest_revision_id = None

            def save(self, **kwargs):
                wiki.saved.append(kwargs)
                if wiki.before_save:
                    wiki.before_save()
                if wiki.strict_base and kwargs.get("baserevid") != wiki.revid:
                    raise EditConflictError(0)
                wiki.revid += 1
                wiki.content = (
                    self.text.rstrip("\n") if wiki.trim_newline else self.text
                )
                wiki.comment = kwargs["summary"]
                self.latest_revision_id = wiki.revid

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
    lt.stamp_page(META["title"], 100, "无增量")
    assert wiki.comment == "LLM: revid 100 同步标记：无增量"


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
    wiki = FakeWiki(monkeypatch, old)
    lt.cmd_publish(SLUG)
    with pytest.raises(SystemExit, match="语言链接"):
        lt.cmd_done(SLUG)

    new_file.write_text("{{Init}}\n\n修正文。\n\n[[en:Test]]\n", encoding="utf-8")
    lt.cmd_republish(SLUG)
    assert wiki.saved[1]["baserevid"] == 91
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
    assert meta["tail"] == links.splitlines()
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
    with pytest.raises(SystemExit, match="分类"):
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
