"""llm_translate 框架识别、写后父修订核对与中断/重排恢复回归测试（离线）。"""

import hashlib
import json
from pathlib import Path

import pytest
import test_llm_queue as q
from test_llm_publish import META, SLUG, FakeWiki, lt, make_work


def _sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ------------------------------------------------------------ 1. 有效页首连续框架识别


PURE_FRAME_DRAFTS = [
    "{{Init}}\n{{Tab/LN}}\n\n[[en:Test]]\n",
    "{{Init}}\n{{Template:Tab/LN}}\n\n[[en:Test]]\n",
    "{{Init}}\n{{模板:Tab/LN}}\n\n[[en:Test]]\n",
    "<!--注释-->\n{{Init}}\n\n[[en:Test]]\n",
    "{{Init}}{{To do}}\n\n[[en:Test]]\n",
    "{{Init}}\n{{Tab/LN}}<!--注释-->\n\n[[en:Test]]\n",
    (
        "<!--前注-->\n{{Template:Init}}<!--中-->{{模板:Tab/LN|x = 1}}<!--后-->\n\n"
        "[[Category:人工]]\n[[en:Test]]\n"
    ),
    "{{Init}}\n<!-- {{Quote|注释内不算正文}} -->\n<nowiki>{{Quote|nowiki}}</nowiki>\n",
]


@pytest.mark.parametrize("draft", PURE_FRAME_DRAFTS)
def test_pure_frame_drafts_rejected_before_wiki_write(tmp_path, monkeypatch, draft):
    old = "{{Init}}\n\n完整旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    assert not lt.has_meaningful_body(draft)
    with pytest.raises(SystemExit, match="空白成稿"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == [] and wiki.revid == 90
    assert (work / f"{SLUG}.meta.json").exists()


@pytest.mark.parametrize("draft", PURE_FRAME_DRAFTS[:7])
def test_done_also_rejects_pure_frame_revision(tmp_path, monkeypatch, draft):
    old = "{{Init}}\n{{Template:Tab/LN}}\n\n完整旧文。\n\n[[Category:人工]]\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("正文。", encoding="utf-8")
    live = lt.finalize_new_text(draft, 100, old).rstrip("\n")
    FakeWiki(monkeypatch, content=live, revid=91)
    with pytest.raises(SystemExit, match="正文为空"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()


@pytest.mark.parametrize(
    "body",
    [
        "{{Quote|内容}}",
        "{{Infobox character| name = 菜月·昴}}",
        "有内容。",
    ],
)
def test_direct_publish_and_done_preserved_with_content_or_prose(
    tmp_path, monkeypatch, body
):
    old = "{{Init}}\n{{Tab/LN}}\n\n完整旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text(body + "\n", encoding="utf-8")
    draft = f"{{{{Init}}}}\n{{{{Tab/LN}}}}\n\n{body}\n\n[[en:Test]]\n"
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1
    lt.cmd_done(SLUG)
    assert not list(work.iterdir())


def test_frame_split_normalizes_template_namespace_aliases():
    assert lt.is_zh_frame_template("{{Template:Init}}")
    assert lt.is_zh_frame_template("{{模板:Tab/LN}}")
    assert not lt.is_zh_frame_template("{{Quote|x}}")
    head, body, _ = lt.split_zh_frame(
        "<!--c-->\n{{Template:Init}}{{模板:To do|内容待补充}}\n{{Quote|正文}}\n[[en:X]]\n"
    )
    assert len(head) == 2 and body == "{{Quote|正文}}"


# ------------------------------------------------------------ 2. 写后父修订核对（同账号抑制冲突）


def _interleave_bot_edit(wiki, tag="{{Tab/LN}}"):
    wiki.parentid = wiki.revid
    wiki.revid += 1
    wiki.content = wiki.content.replace("{{Init}}", f"{{{{Init}}}}\n{tag}", 1)
    wiki.comment = "bot: tab-sync"


@pytest.mark.parametrize("mode", ["publish", "republish", "skip", "auto-skip"])
def test_parent_revision_mismatch_is_not_confirmed(tmp_path, monkeypatch, mode):
    old = "{{Init}}\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("新文。", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n新文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=False)
    if mode == "republish":
        lt.cmd_publish(SLUG)
        (work / f"{SLUG}.new.txt").write_text("{{Init}}\n修订文。", encoding="utf-8")
    wiki.before_save = lambda: _interleave_bot_edit(wiki)

    with pytest.raises((ValueError, RuntimeError, SystemExit), match="父修订|回读"):
        if mode == "publish":
            lt.cmd_publish(SLUG)
        elif mode == "republish":
            lt.cmd_republish(SLUG)
        elif mode == "skip":
            lt.cmd_skip(SLUG, "不需译")
        else:
            lt.evaluate_candidate({"title": META["title"], "cold": META["cold"]})

    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    if mode == "publish":
        assert "published" not in meta and "pending_publish" in meta
    elif mode == "republish":
        assert meta["published"]["revid"] == 91
    else:
        assert meta == META  # skip/auto-skip 未确认清场，WIP meta 原样保留


def test_auto_skip_missing_en_parent_mismatch_does_not_mark_synced(
    tmp_path, monkeypatch
):
    zh = "{{Init}}\n旧稿。\n"
    monkeypatch.setattr(lt, "get_page", lambda b, t: (zh, 90, "t"))
    wiki = FakeWiki(monkeypatch, content=zh, revid=90, strict_base=False)
    wiki.before_save = lambda: _interleave_bot_edit(wiki)
    item = {"title": META["title"], "cold": META["cold"]}
    with pytest.raises(lt.StampBaselineError, match="父修订|回读"):
        lt.evaluate_candidate(item)
    assert item["cold"] == META["cold"]


def test_stamp_page_normal_save_still_confirmed(tmp_path, monkeypatch):
    wiki = FakeWiki(
        monkeypatch, content="{{Init}}\n正文。\n", revid=90, strict_base=True
    )
    lt.stamp_page(META["title"], 100, "无增量", 90, wiki.content)
    assert len(wiki.saved) == 1 and "revid 100" in wiki.content


# ------------------------------------------------------------ 3. 首发/再发未决写入持久化与恢复


def _fail_meta_save(monkeypatch, exc):
    real = lt.save_json

    def flaky(path, data, *a, **kw):
        if Path(path).name == f"{SLUG}.meta.json":
            raise exc
        return real(path, data, *a, **kw)

    monkeypatch.setattr(lt, "save_json", flaky)


@pytest.mark.parametrize("interrupt_after_write", [True, False])
def test_first_publish_unrecorded_valid_draft_can_done_or_recover(
    tmp_path, monkeypatch, interrupt_after_write
):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("新文。", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(
        "{{Init}}\n\n新文。\n\n[[en:Test]]\n", encoding="utf-8"
    )
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with monkeypatch.context() as m:
        _fail_meta_save(m, OSError("模拟写后本地 published 提交中断"))
        with pytest.raises(OSError, match="中断"):
            lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1 and wiki.revid == 91
    on_disk = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert "published" not in on_disk and "pending_publish" in on_disk

    # 未决期间拒绝直接重投 publish
    with pytest.raises(SystemExit):
        lt.cmd_publish(SLUG)
    assert len(wiki.saved) == 1

    if interrupt_after_write:
        lt.resolve_wip()  # 核验最新管线稿通过 → 自动收尾清场
        assert not list(work.iterdir())
    else:
        lt.cmd_done(SLUG)  # 或人工直接 done 核实后清场
        assert not list(work.iterdir())


def test_first_publish_interrupted_then_normalize_does_not_discard(
    tmp_path, monkeypatch
):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    draft = "{{Init}}\n\n贝阿托莉丝。[[没有授权的目标]]\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    meta = dict(META, unresolved_links=["没有授权的目标"])
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    (work / f"{SLUG}.conv.txt").write_text("贝阿托莉丝。", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with monkeypatch.context() as m:
        _fail_meta_save(m, OSError("写后中断"))
        with pytest.raises(OSError):
            lt.cmd_publish(SLUG)
    published_text = wiki.content
    published_rev = wiki.revid

    # 同账号 fix:translation 随后归一（非管线摘要），历史含首发修订
    normalized = published_text.replace("贝阿托莉丝", "碧翠丝")
    rev91 = {
        "revid": published_rev,
        "parentid": 90,
        "user": lt.BOT,
        "comment": "LLM: revid 100（模型：test；统计）",
        "slots": {"main": {"content": published_text}},
    }
    rev92 = {
        "revid": published_rev + 1,
        "parentid": published_rev,
        "user": lt.BOT,
        "comment": "Bot: -贝阿托莉丝 +碧翠丝",
        "slots": {"main": {"content": normalized}},
    }
    wiki.history = [rev92, rev91]
    wiki.revid, wiki.parentid = rev92["revid"], rev92["parentid"]
    wiki.content, wiki.comment = normalized, rev92["comment"]

    lt.resolve_wip()
    assert "角色:测试" in lt._load_quarantine(), "不得因后续非管线摘要而当作未发布丢弃"
    assert (work / f"{SLUG}.meta.json").exists()
    assert (work / f"{SLUG}.new.txt").exists()
    meta = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert meta["published"]["revid"] == published_rev
    assert wiki.content == normalized and len(wiki.saved) == 1


@pytest.mark.parametrize("with_history", [False, True])
def test_first_publish_interrupted_bad_draft_isolated_not_discarded(
    tmp_path, monkeypatch, with_history
):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    draft = "{{Init}}\n\n贝阿托莉丝。[[没有授权的目标]]\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("贝阿托莉丝。", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    # 构造「线上已落账该违规发布稿但未记录 published」的现场，验证事后核验不误判未发布
    final_text = lt.finalize_new_text(draft, 100, old).rstrip("\n")
    meta = dict(
        META,
        pending_publish={"base_revid": 90, "sha256": _sha(final_text)},
    )
    lt.save_json(work / f"{SLUG}.meta.json", meta)
    wiki = FakeWiki(monkeypatch, content=final_text, revid=91, strict_base=True)
    wiki.parentid = 90
    wiki.saved.append({"baserevid": 90, "nocreate": True, "summary": wiki.comment})

    if with_history:
        # 模拟插入非管线后续编辑但本地 API 只返回最新一条：状态不明也须保留现场
        wiki.parentid = wiki.revid
        wiki.revid += 1
        wiki.comment = "Bot: -贝阿托莉丝 +碧翠丝"
        wiki.content = wiki.content.replace("贝阿托莉丝", "碧翠丝")

    lt.resolve_wip()
    assert META["title"] in lt._load_quarantine()
    assert (work / f"{SLUG}.meta.json").exists() and list(work.iterdir())
    assert len(wiki.saved) == 1


def test_republish_interrupted_no_repost_and_recovery(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("第一稿。", encoding="utf-8")
    draft = work / f"{SLUG}.new.txt"
    draft.write_text("{{Init}}\n\n第一稿。\n\n[[en:Test]]\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)

    draft.write_text("{{Init}}\n\n修正第二稿。\n\n[[en:Test]]\n", encoding="utf-8")
    with monkeypatch.context() as m:
        _fail_meta_save(m, RuntimeError("再发写后中断"))
        with pytest.raises(RuntimeError, match="再发写后中断"):
            lt.cmd_republish(SLUG)
    assert wiki.revid == 92 and len(wiki.saved) == 2
    on_disk = json.loads((work / f"{SLUG}.meta.json").read_text(encoding="utf-8"))
    assert on_disk["published"]["revid"] == 91 and "pending_publish" in on_disk

    with pytest.raises(SystemExit):
        lt.cmd_republish(SLUG)
    assert len(wiki.saved) == 2

    lt.resolve_wip()
    assert not list(work.iterdir()), "最新即已核实再发稿时恢复应自动核验收尾"


def test_pending_publish_not_landed_discards_safely(tmp_path, monkeypatch):
    # 未决记录已写、但 page.save 在提交前失败（线上仍是基线）→ 可安全丢弃旧备料
    old = "{{Init}}\n\n旧文。\n"
    work = make_work(tmp_path, monkeypatch, old)
    meta_path = work / f"{SLUG}.meta.json"
    meta = dict(
        META, pending_publish={"base_revid": 90, "sha256": _sha("{{Init}}\n新文。")}
    )
    lt.save_json(meta_path, meta)
    stub_page = FakeWiki(monkeypatch, content=old, revid=90)
    stub_page.comment = "LLM: revid 100（模型：test）"
    lt.resolve_wip()
    assert not list(work.iterdir())


def test_republish_pending_not_landed_keeps_prior_published_and_finishes(
    tmp_path, monkeypatch
):
    from pywikibot.exceptions import EditConflictError

    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("第一稿。", encoding="utf-8")
    draft = work / f"{SLUG}.new.txt"
    draft.write_text("{{Init}}\n\n第一稿。\n\n[[en:Test]]\n", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)
    first_published_rev = wiki.revid

    # 再发在 page.save 明确拒绝前失败：pending 已落盘，但线上仍是第一稿
    draft.write_text("{{Init}}\n\n第二稿未发出。\n\n[[en:Test]]\n", encoding="utf-8")

    def reject_save():
        raise EditConflictError(0)

    wiki.before_save = reject_save
    with pytest.raises(EditConflictError):
        lt.cmd_republish(SLUG)
    assert wiki.revid == first_published_rev and "第一稿" in wiki.content

    lt.resolve_wip()
    assert not list(work.iterdir()), (
        "再发未落账且线上仍是已确认首稿时应核验收尾而非丢弃"
    )


def test_publish_keeps_post_done_whitelist_for_nonempty_draft(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("正文。", encoding="utf-8")
    draft = "{{Init}}\n\n正文含 [[未获准内链]] 和 {{未获准模板}}。\n\n[[en:Test]]\n"
    (work / f"{SLUG}.new.txt").write_text(draft, encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    with pytest.raises(SystemExit, match="内链|模板"):
        lt.cmd_publish(SLUG)
    assert wiki.saved == []  # 保存前同套白名单已拦下

    # 线上已存在该违规发布稿时，done 仍独立回读拒绝并保留 WIP（不依赖前置拦截）
    live_bad = lt.finalize_new_text(draft, 100, old).rstrip("\n")
    wiki.content = live_bad
    wiki.revid = 91
    wiki.parentid = 90
    with pytest.raises(SystemExit, match="内链|模板"):
        lt.cmd_done(SLUG)
    assert (work / f"{SLUG}.meta.json").exists()
    assert not wiki.saved


# ------------------------------------------------------------ 4. 清理/备料隔离旧稿与重排歧义、延期


def test_done_cleanup_interruption_keeps_meta_and_is_retryable(tmp_path, monkeypatch):
    old = "{{Init}}\n\n旧文。\n\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.conv.txt").write_text("新文。", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text(
        "{{Init}}\n\n新文。\n\n[[en:Test]]\n", encoding="utf-8"
    )
    FakeWiki(monkeypatch, content=old, revid=90, strict_base=True)
    lt.cmd_publish(SLUG)

    newpath = work / f"{SLUG}.new.txt"
    orig_unlink = Path.unlink
    with monkeypatch.context() as m:

        def unlink(p, *a, **kw):
            if p == newpath:
                raise PermissionError("文件占用")
            return orig_unlink(p, *a, **kw)

        m.setattr(Path, "unlink", unlink)
        with pytest.raises(PermissionError):
            lt.cmd_done(SLUG)

    assert (work / f"{SLUG}.meta.json").exists() and newpath.exists()
    lt.cmd_done(SLUG)  # 解除占用后原入口重试成功
    assert not list(work.iterdir())


def test_prepare_removes_orphan_new_draft_from_interrupted_cleanup(
    tmp_path, monkeypatch
):
    old = "{{Init}}\n旧文。\n[[en:Test]]\n"
    work = make_work(tmp_path, monkeypatch, old)
    (work / f"{SLUG}.meta.json").unlink()  # 模拟旧版清场先删 meta、残留 .new.txt
    orphan = work / f"{SLUG}.new.txt"
    orphan.write_text("{{Init}}\n百版成稿。\n[[en:Test]]\n", encoding="utf-8")
    monkeypatch.setattr(lt, "resolve_links", lambda b: ({}, []))
    monkeypatch.setattr(lt, "convert_en_body", lambda *a: "新版新的正文。")
    monkeypatch.setattr(lt, "known_nouns", lambda *a: [])
    monkeypatch.setattr(lt, "noun_clues", lambda *a: [])

    lt.write_work_files(
        (META["cold"], META["title"], old, 100, "Test", 101, "This is new body.")
    )
    assert not orphan.exists(), "备料不得继承上一批孤立 .new.txt"
    (work / f"{SLUG}.conv.txt").write_text("新版新的正文。", encoding="utf-8")
    wiki = FakeWiki(monkeypatch, content=old, revid=100, strict_base=True)
    with pytest.raises(SystemExit, match="new.txt"):
        lt.cmd_publish(SLUG)
    assert not wiki.saved

    (work / f"{SLUG}.new.txt").write_text(
        "{{Init}}\n本批新稿正文。\n[[en:Test]]\n", encoding="utf-8"
    )
    (work / f"{SLUG}.conv.txt").write_text("本批新稿正文。", encoding="utf-8")
    lt.cmd_publish(SLUG)
    lt.cmd_done(SLUG)
    assert "本批新稿正文" in wiki.content and "百版成稿" not in wiki.content


def test_requeue_rejects_ambiguous_slug_but_accepts_exact_title(
    tmp_path, monkeypatch, capsys
):
    _, work, _ = q._real_candidate_env(
        tmp_path,
        monkeypatch,
        {"A B": q._healthy_zh("B")},
        {"B": q._healthy_en()},
        [{"title": "A B", "cold": "2020-01-01"}],
    )
    L = q.lt
    L.save_json(work / "A_B.meta.json", {"title": "A:B"})
    L._quarantine_add("A:B", "待核", "wip")
    L.cmd_prepare()
    out = capsys.readouterr().out
    line = next(s for s in out.splitlines() if "备料失败已隔离" in s)
    rec_arg = line.split("requeue ")[-1]

    with pytest.raises(SystemExit) as exc:
        L.cmd_requeue("A_B")
    assert "A:B" in str(exc.value) and "A B" in str(exc.value)
    assert "requeue" in str(exc.value)
    assert L.load_json(work / "A_B.meta.json", {}) == {"title": "A:B"}
    assert "A:B" in L._load_quarantine() and "A B" in L._load_quarantine()
    assert not L._load_requeue()

    # 由提示解析出的参数必须能准确操作 A B（不误动 A:B）
    L.cmd_requeue(rec_arg)
    assert L._load_requeue() == {"A B": L._load_requeue()["A B"]}
    assert "A B" not in L._load_quarantine()
    assert "A:B" in L._load_quarantine()
    assert L.load_json(work / "A_B.meta.json", {}) == {"title": "A:B"}

    L.cmd_requeue("A:B")  # 含冒号准确标题也可直接重排
    assert set(L._load_requeue()) == {"A B", "A:B"}


@pytest.mark.parametrize("member", [True, False])
def test_forced_requeue_outside_queue_reports_deferred_without_expanding_scope(
    tmp_path, monkeypatch, capsys, member
):
    L = q.lt
    _, work, reads = q._real_candidate_env(
        tmp_path,
        monkeypatch,
        {"A": q._healthy_zh("X"), "B": "#REDIRECT [[Y]]"},
        {"X": q._healthy_en()},
        [{"title": "A", "cold": "2021-10-01"}],
    )
    L._quarantine_add("A", "isolate", "test")
    L.cmd_requeue("A")
    capsys.readouterr()
    monkeypatch.setattr(L, "category_members", lambda: {"A", "B"} if member else {"B"})
    monkeypatch.setattr(
        L,
        "_latest_human_revisions",
        lambda members: ({t: "2026-10-01" for t in members}, len(members)),
    )
    monkeypatch.setattr(L, "scan_markers", lambda titles: {})
    L.cmd_refresh()
    L.cmd_prepare()
    out = capsys.readouterr().out
    if member:
        assert L._load_requeue() == {}
        assert (work / "A.meta.json").exists()
    else:
        assert "A" in L._load_requeue(), "延期项不得被消费丢弃"
        assert not (work / "A.meta.json").exists()
        assert not any(t == "A" for b, t in reads if b == L.ZH_API)
        assert ("延期" in out or "暂停" in out) and "A" in out


@pytest.mark.parametrize("reason", ["parent", "content", "summary", "author"])
def test_unconfirmed_publication_cannot_bypass_readback_after_restart(
    tmp_path, monkeypatch, reason
):
    work = make_work(tmp_path, monkeypatch)
    (work / f"{SLUG}.conv.txt").write_text("正文", encoding="utf-8")
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n正文", encoding="utf-8")
    wiki = FakeWiki(monkeypatch)
    with monkeypatch.context() as m:
        _fail_meta_save(m, OSError("中断"))
        with pytest.raises(OSError):
            lt.cmd_publish(SLUG)
    rev = wiki.api(lt.ZH_API, prop="revisions")["query"]["pages"][0]["revisions"][0]
    if reason == "parent":
        rev.update(revid=92, parentid=91)
    elif reason == "content":
        rev["slots"]["main"]["content"] = wiki.content.replace("正文", "并非本稿")
    elif reason == "summary":
        rev["comment"] = "Bot: unrelated edit"
    else:
        rev["user"] = "Another editor"
    wiki.history = [rev]
    with pytest.raises(SystemExit):
        lt.cmd_done(SLUG)
    lt.resolve_wip()
    meta = lt.load_json(work / f"{SLUG}.meta.json", {})
    assert "published" not in meta and "pending_publish" in meta
    assert META["title"] in lt._load_quarantine()
    assert len(wiki.saved) == 1


def test_republish_unconfirmed_keeps_pending_even_if_last_read_is_stale(
    tmp_path, monkeypatch
):
    work = make_work(tmp_path, monkeypatch)
    draft = work / f"{SLUG}.new.txt"
    draft.write_text("{{Init}}\n正文", encoding="utf-8")
    wiki = FakeWiki(monkeypatch)
    lt.cmd_publish(SLUG)
    draft.write_text("{{Init}}\n修正稿", encoding="utf-8")
    wiki.before_save = lambda: pytest.fail("unexpected retry")
    path = work / f"{SLUG}.meta.json"
    meta = lt.load_json(path, {})
    meta["pending_publish"] = {"base_revid": wiki.revid, "sha256": _sha("未决稿")}
    lt.save_json(path, meta)
    with pytest.raises(SystemExit, match="requeue"):
        lt.cmd_republish(SLUG)
    assert lt.load_json(path, {}) == meta


def test_forced_requeue_outside_nonempty_queue_reports_delay(
    tmp_path, monkeypatch, capsys
):
    _, work, _ = q._real_candidate_env(
        tmp_path,
        monkeypatch,
        {"B": q._healthy_zh("X")},
        {"X": q._healthy_en()},
        [{"title": "B", "cold": "2021-10-01"}],
    )
    q.lt._quarantine_add("A", "待核", "test")
    q.lt.cmd_requeue("A")
    capsys.readouterr()
    q.lt.cmd_prepare()
    assert (work / "B.meta.json").exists() and "A" in q.lt._load_requeue()
    assert "强制重备延期" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["done", "skip"])
def test_cleanup_can_resume_when_only_meta_remains(tmp_path, monkeypatch, command):
    work = make_work(tmp_path, monkeypatch)
    path = work / f"{SLUG}.meta.json"
    (work / f"{SLUG}.new.txt").write_text("{{Init}}\n正文", encoding="utf-8")
    (work / f"{SLUG}.conv.txt").write_text("正文", encoding="utf-8")
    wiki = FakeWiki(monkeypatch)
    if command == "done":
        lt.cmd_publish(SLUG)

    def finish():
        if command == "done":
            lt.cmd_done(SLUG)
        else:
            lt.cmd_skip(SLUG, "不需译")

    unlink = Path.unlink

    def locked(p, *args, **kwargs):
        if p == path:
            raise PermissionError("occupied")
        return unlink(p, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", locked)
        with pytest.raises(PermissionError):
            finish()
    assert list(work.iterdir()) == [path]
    finish()
    assert not list(work.iterdir()) and len(wiki.saved) == 1


def test_failed_skip_parent_check_is_not_lost_on_resume(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    wiki = FakeWiki(monkeypatch)
    wiki.before_save = lambda: _interleave_bot_edit(wiki)
    with pytest.raises(SystemExit, match="父修订"):
        lt.cmd_skip(SLUG, "不需译")
    lt.resolve_wip()
    assert (work / f"{SLUG}.meta.json").exists()
    assert META["title"] in lt._load_quarantine()
