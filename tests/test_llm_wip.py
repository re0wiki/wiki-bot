"""llm_translate 的 wip 自动收尾与 done 核验测试（离线，api/工作目录打桩）。"""

import json
from random import Random

import pytest
from repo_loader import load_module

lt = load_module("llm_translate", "src/tools/llm_translate.py")

META = {
    "title": "角色:测试",
    "en_title": "Test",
    "en_revid": 100,
    "zh_revid": 90,
    "cold": "2020-01-01T00:00:00+00:00",
    "link_map": {},
    "unresolved_links": [],
}
MARKER = "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->"


def test_known_nouns():
    """已裁决专名注入：词边界精确匹配、长面优先去歧、内链覆盖不重复注入。"""
    body = "Wilhelm van Astrea spoke with Rachins Hoffman about the Zergev Squadron."
    # 骨架内链形态是 [[zh 最终目标|en 显示文字]]，目标含伪命名空间且多为称呼/全名
    hits = lt.known_nouns(
        body, "[[角色:阿珍|Rachins Hoffman]] joined the Zergev Squadron."
    )
    assert "Zergev Squadron = 切格夫队" in hits  # 无链接的表外词注入
    assert not any("Rachins" in h for h in hits)  # 已被链接覆盖，不重复注入
    assert lt.known_nouns("Remastered footage, nothing else.", "") == []  # 词边界


def test_known_noun_hits_order_independent(monkeypatch):
    """全量英文面命中清单及其相对顺序不随条目排列变化。"""
    import translations

    entries = list(translations.ENTRIES)
    body = "\n".join(e.en for e in entries if e.en and len(e.en) >= 3)
    expected = lt._known_noun_hits(body)
    shuffled = entries.copy()
    Random(0).shuffle(shuffled)
    for permuted in [
        list(reversed(entries)),
        sorted(entries, key=lambda e: e.std),
        shuffled,
    ]:
        monkeypatch.setattr(translations, "ENTRIES", permuted)
        assert lt._known_noun_hits(body) == expected


def make_work(tmp_path, monkeypatch):
    """建假 work 目录（meta/zh/conv 三件）并把模块的 WORK 指过去。"""
    work = tmp_path / "work"
    work.mkdir()
    slug = "角色_测试"
    (work / f"{slug}.meta.json").write_text(
        json.dumps(META, ensure_ascii=False), encoding="utf-8"
    )
    (work / f"{slug}.zh.txt").write_text("{{Init}}\n\n旧文。\n", encoding="utf-8")
    (work / f"{slug}.conv.txt").write_text("新文。\n", encoding="utf-8")
    monkeypatch.setattr(lt, "WORK", work)
    return work


def stub_api(monkeypatch, rev):
    """打桩 api()：返回给定最新修订（rev=None 表示页面已删除）。"""
    page = {"missing": True} if rev is None else {"revisions": [rev]}
    monkeypatch.setattr(lt, "api", lambda *a, **k: {"query": {"pages": [page]}})


def make_rev(revid, user, content, comment="LLM(K3.1 Pro): revid 100（历史编辑）"):
    return {
        "revid": revid,
        "user": user,
        "comment": comment,
        "slots": {"main": {"content": content}},
    }


def test_resolve_wip_no_edit_discards(tmp_path, monkeypatch, capsys):
    """agent 未编辑成（revid 与 meta 一致）→ 丢弃备料。"""
    work = make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(90, lt.BOT, "旧文。"))
    lt.resolve_wip()
    assert not list(work.iterdir())
    assert "agent 未编辑成" in capsys.readouterr().out


def test_resolve_wip_human_edit_discards(tmp_path, monkeypatch, capsys):
    """prepare 后有人类编辑 → 丢弃备料（重备基线自动吸收）。"""
    work = make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(95, "Nekomeow151", "人类改动。"))
    lt.resolve_wip()
    assert not list(work.iterdir())
    assert "有人类编辑" in capsys.readouterr().out


def test_resolve_wip_missing_page_discards(tmp_path, monkeypatch, capsys):
    """页面已删除 → 丢弃备料。"""
    work = make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, None)
    lt.resolve_wip()
    assert not list(work.iterdir())
    assert "页面已删除" in capsys.readouterr().out


@pytest.mark.parametrize("summary", ["K3翻译", "K3", "LLM(K3)", "LLM(K3.1 Pro)", "LLM"])
@pytest.mark.parametrize("marker", ["", MARKER.replace("100;", "99;"), MARKER * 2])
def test_resolve_wip_bad_marker_refuses(tmp_path, monkeypatch, summary, marker):
    """管线摘要的编辑却标记缺失/不匹配：保留现场并隔离，不能阻塞队列。"""
    work = make_work(tmp_path, monkeypatch)
    stub_api(
        monkeypatch,
        make_rev(
            101,
            lt.BOT,
            f"版本异常。\n{marker}",
            comment=f"{summary}: revid 100（5.0 年无人类编辑）",
        ),
    )
    lt.resolve_wip()
    assert META["title"] in lt._load_quarantine()
    assert (work / "角色_测试.meta.json").exists()


def test_resolve_wip_incidental_loop_edit_discards(tmp_path, monkeypatch, capsys):
    """循环任务的偶发编辑（无标记、无 stamp 摘要）→ 视为未编辑成，丢弃重备。"""
    work = make_work(tmp_path, monkeypatch)
    stub_api(
        monkeypatch,
        make_rev(
            101,
            lt.BOT,
            "旧文（被 fix 任务顺改）。",
            comment="机器人：自动替换文本 (-a +b)",
        ),
    )
    lt.resolve_wip()
    assert not list(work.iterdir())
    assert "未编辑成" in capsys.readouterr().out


@pytest.mark.parametrize("summary", ["K3翻译", "K3", "LLM(K3)", "LLM(K3.1 Pro)", "LLM"])
def test_resolve_wip_done_crash_auto_verifies(tmp_path, monkeypatch, capsys, summary):
    """编辑完成但 done 未跑（标记匹配）→ 自动补跑核验，通过则清场。"""
    work = make_work(tmp_path, monkeypatch)
    new_text = f"{{{{Init}}}}\n\n新文。\n\n[[Category:机翻待校对]]\n{MARKER}\n"
    if summary.startswith("K3"):
        new_text = new_text.replace("<!-- LLM:", "<!-- K3:")
    stub_api(
        monkeypatch, make_rev(101, lt.BOT, new_text, f"{summary}: revid 100（更新）")
    )
    lt.resolve_wip()
    assert not list(work.iterdir())
    assert "核验通过" in capsys.readouterr().out


def test_std_summary(monkeypatch):
    """编辑摘要：en 源条目 + 预测编辑后的积压统计（未挂机翻待校对则 +1）。"""

    def fake_api(base, **params):
        if params.get("prop") == "categoryinfo":
            n = {lt.CATEGORY: 100, lt.PROOFREAD_CAT: 40}[params["titles"]]
            return {"query": {"pages": [{"categoryinfo": {"pages": n}}]}}
        if params.get("meta") == "siteinfo":
            return {"query": {"statistics": {"articles": 200}}}
        raise AssertionError(params)

    monkeypatch.setattr(lt, "api", fake_api)
    s = lt.std_summary(META, tagged=False, model="model-A")
    assert s.startswith("LLM: revid 100（模型：model-A；")
    assert "无人类编辑，据 [[en:Test]] 自动更新；" in s
    assert "待修撰 100 条占全站 50.0%，机翻待校对 41 条占待修撰 41.0%）" in s
    s = lt.std_summary(META, tagged=True, model="model-B")
    assert s.startswith("LLM: revid 100（模型：model-B；")
    assert "机翻待校对 40 条占待修撰 40.0%）" in s


# ------------------------------------------------------------ verify_edit

GOOD_NEW = f"{{{{Init}}}}\n\n新文。\n\n[[Category:机翻待校对]]\n{MARKER}\n"


@pytest.mark.parametrize("comment", ["机器人：替换 LLM: revid 100", "LLM: 格式化", ""])
def test_incidental_edit_with_marker_is_not_a_publication(
    tmp_path, monkeypatch, capsys, comment
):
    make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(102, lt.BOT, GOOD_NEW, comment))
    with pytest.raises(SystemExit, match="管线摘要"):
        lt.cmd_done("角色_测试")
    lt.resolve_wip()
    assert "未编辑成" in capsys.readouterr().out


def test_summary_source_conflict_preserves_wip(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(102, lt.BOT, GOOD_NEW, "LLM(K3): revid 101"))
    lt.resolve_wip()
    assert META["title"] in lt._load_quarantine()
    assert (work / "角色_测试.meta.json").exists()


def test_marker_only_edit_is_not_translation(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    stamp = "LLM: revid 100 同步标记：无增量"
    zh_old = (work / "角色_测试.zh.txt").read_text(encoding="utf-8")
    content = lt.add_marker(zh_old, MARKER).rstrip("\n")
    rev = make_rev(101, lt.BOT, content, stamp)
    rev["parentid"] = 90
    stub_api(monkeypatch, rev)
    with pytest.raises(SystemExit, match="管线摘要"):
        lt.cmd_done("角色_测试")
    lt.resolve_wip()
    assert not list(work.iterdir())


def test_verify_edit_pass(tmp_path, monkeypatch):
    """agent 的合规编辑通过核验。"""
    make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(101, lt.BOT, GOOD_NEW))
    lt.verify_edit("角色_测试", META)  # 不抛 SystemExit 即通过


def test_verify_edit_missing_category_fails(tmp_path, monkeypatch):
    """漏挂机翻待校对分类 → 响亮退出。"""
    make_work(tmp_path, monkeypatch)
    bad = GOOD_NEW.replace("[[Category:机翻待校对]]\n", "")
    stub_api(monkeypatch, make_rev(101, lt.BOT, bad))
    with pytest.raises(SystemExit, match="机翻待校对"):
        lt.verify_edit("角色_测试", META)


def test_verify_edit_no_edit_fails(tmp_path, monkeypatch):
    """zh 页自 prepare 以来无新编辑 → 响亮退出。"""
    make_work(tmp_path, monkeypatch)
    stub_api(monkeypatch, make_rev(90, lt.BOT, "旧文。"))
    with pytest.raises(SystemExit, match="无新编辑"):
        lt.verify_edit("角色_测试", META)


def test_verify_edit_head_change_fails(tmp_path, monkeypatch):
    """页首模板块被改动 → 响亮退出。"""
    make_work(tmp_path, monkeypatch)
    bad = GOOD_NEW.replace("{{Init}}", "{{Init}}\n{{To do}}")
    stub_api(monkeypatch, make_rev(101, lt.BOT, bad))
    with pytest.raises(SystemExit, match="页首"):
        lt.verify_edit("角色_测试", META)


@pytest.mark.parametrize(
    ("conv_template", "new_template"),
    [
        ("{{Quote|A quote}}", "{{Quote|一句引语}}"),
        (
            "{{Infobox character| name = Subaru}}",
            "{{Infobox character| name = 菜月·昴}}",
        ),
    ],
)
def test_verify_edit_allows_leading_content_templates(
    tmp_path, monkeypatch, conv_template, new_template
):
    """Quote/Infobox 位于页首也属正文，字段可翻译，不按框架改动拒绝。"""
    work = make_work(tmp_path, monkeypatch)
    slug = "角色_测试"
    (work / f"{slug}.conv.txt").write_text(
        f"{conv_template}\n新文。\n", encoding="utf-8"
    )
    new_text = GOOD_NEW.replace("新文。", f"{new_template}\n新文。")
    stub_api(monkeypatch, make_rev(101, lt.BOT, new_text))
    lt.verify_edit(slug, META)


def test_verify_edit_language_tail_change_fails(tmp_path, monkeypatch):
    """语言链接尾块独立于正文白名单逐字核验，删一条也不能通过。"""
    work = make_work(tmp_path, monkeypatch)
    slug = "角色_测试"
    (work / f"{slug}.zh.txt").write_text(
        "{{Init}}\n\n旧文。\n\n[[de:Test]]\n[[en:Test]]\n", encoding="utf-8"
    )
    new_text = GOOD_NEW + "\n[[en:Test]]\n"  # 删除 [[de:Test]]
    stub_api(monkeypatch, make_rev(101, lt.BOT, new_text))
    with pytest.raises(SystemExit, match="语言链接"):
        lt.verify_edit(slug, META)


def test_agent_rules_injectable():
    """agent 规则小节必须能从 docs/llm-translation.md 抽出（prepare 注入依赖它）。"""
    section = lt.agent_rules()
    assert "publish" in section and "translations.py" in section


def test_agent_rules_discover_candidates_before_name_counting():
    """普通查名也使用注入的取证步骤，不继承管线的自主登记权限。"""
    pipeline, heading, section = lt.agent_rules().partition("### 译名取证")
    assert heading
    assert "自行裁决并登记" in pipeline and "自行裁决并登记" not in section
    discovery = section.index("scripts/find_translation.py")
    counting = section.index("scripts/count_names.py")
    assert discovery < counting
    assert section.index("--direction ja:zh-CN") < section.index("--direction en:zh-CN")
    for language in ("ja", "en"):
        assert f"--direction {language}:zh-TW" in section
    for authority in ("official", "official-derived", "fan-translation"):
        assert f"--target-authority {authority}" in section
    command = section[discovery:].split("`", 1)[0]
    assert "--offline" not in command
    assert "logs/translation-runtime.json" not in section
    assert "核对授权" not in section and "--offline" in section
    assert "缓存缺失" in section and "先对账" in section
    assert all(term in section for term in ("拆词", "系列名", "副标题"))
    states = ("no-source-hit", "no-target", "target-not-missing")
    assert all(state in section for state in states)
    assert "官方简体中文版（天闻角川） > 官方繁体中文版（青文） > 民间中文版" in section
    assert "英文或中英混合名称" in section and "仅作对照" in section
    assert "按规则保留的英文名称不算英文残留" in pipeline
    assert "不替代计数与裁决" in section


# ------------------------------------------------------------ 发布后 WIP 隔离与恢复入口


def _write_meta(work, meta):
    (work / f"{lt.slugify(meta['title'])}.meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )


def test_deleted_published_wip_keeps_evidence(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    _write_meta(work, dict(META, published={"revid": 101, "sha256": "0" * 64}))
    stub_api(monkeypatch, None)
    lt.resolve_wip()
    assert (work / "角色_测试.meta.json").is_file()
    assert META["title"] in lt._load_quarantine()


def test_published_wip_nonpipeline_bot_edit_isolated_across_prepares(
    tmp_path, monkeypatch, capsys
):
    work = make_work(tmp_path, monkeypatch)
    slug = lt.slugify(META["title"])
    meta = dict(META, published={"revid": 101, "sha256": "0" * 64})
    _write_meta(work, meta)
    marker = "<!-- LLM: revid 100; 2026-01-01T00:00:00+00:00 -->"
    rev = make_rev(
        102,
        lt.BOT,
        f"{{{{Init}}}}\n新文。\n{marker}",
        comment="机器人：自动替换文本 (-a +b)",
    )
    stub_api(monkeypatch, rev)
    queue_path = tmp_path / "queue.json"
    monkeypatch.setattr(lt, "QUEUE", queue_path)
    lt.save_json(
        queue_path,
        {
            "items": [
                {"title": META["title"], "cold": "2019-01-01T00:00:00"},
                {"title": "角色:乙", "cold": "2020-01-01T00:00:00"},
            ],
            "refreshed_at": 1_800_000_000,
        },
    )
    # 另一干净候选可正常备料
    real_eval = lt.evaluate_candidate

    def evaluate(item):
        if item["title"] == META["title"]:
            return real_eval(item)
        return (
            "2020-01-01T00:00:00",
            "角色:乙",
            "{{Init}}\n旧\n",
            5,
            "B",
            50,
            "B prose long enough line",
        )

    monkeypatch.setattr(lt, "evaluate_candidate", evaluate)
    monkeypatch.setattr(lt, "get_page", lambda *a: ("{{Init}}\n旧乙\n", 5, "t"))
    monkeypatch.setattr(lt, "resolve_links", lambda body: ({}, []))
    monkeypatch.setattr(lt, "convert_en_body", lambda body, zh, mapping, title: body)
    monkeypatch.setattr(lt, "known_nouns", lambda body, conv: [])
    monkeypatch.setattr(lt, "noun_clues", lambda body, conv, mapping: [])

    for _round in (1, 2):
        lt.cmd_prepare()
        out = capsys.readouterr().out
        assert "requeue" in out
        assert (work / f"{slug}.meta.json").exists(), "异常发布 WIP 文件必须保留"
        assert (work / f"{slug}.zh.txt").read_text(
            encoding="utf-8"
        ) == "{{Init}}\n\n旧文。\n"
        assert (work / f"{lt.slugify('角色:乙')}.meta.json").exists(), (
            "其他候选须能继续备料"
        )
        lt.clean_work(lt.slugify("角色:乙"))  # 模拟另一页完成离开 work
    quarantine = json.loads((work / "_quarantine.json").read_text(encoding="utf-8"))
    assert META["title"] in quarantine


def test_published_wip_failed_verify_isolated(tmp_path, monkeypatch, capsys):
    work = make_work(tmp_path, monkeypatch)
    _write_meta(work, dict(META, published={"revid": 101, "sha256": "0" * 64}))
    bad = GOOD_NEW.replace("{{Init}}", "{{Init}}\n{{To do}}")
    stub_api(monkeypatch, make_rev(101, lt.BOT, bad, "LLM: revid 100（模型：m；更新）"))
    lt.resolve_wip()
    assert list(work.iterdir()), "核验失败不得清场"
    quarantine = json.loads((work / "_quarantine.json").read_text(encoding="utf-8"))
    assert META["title"] in quarantine
    assert "requeue" in capsys.readouterr().out


def test_resolve_wip_systemic_api_error_propagates(tmp_path, monkeypatch):
    make_work(tmp_path, monkeypatch)
    monkeypatch.setattr(
        lt, "api", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("HTTP 503"))
    )
    with pytest.raises(RuntimeError, match="HTTP 503"):
        lt.resolve_wip()


def test_done_refuses_revision_newer_than_confirmed_publish(tmp_path, monkeypatch):
    work = make_work(tmp_path, monkeypatch)
    (work / "角色_测试.conv.txt").write_text("新文。\n", encoding="utf-8")
    meta = dict(META, published={"revid": 101, "sha256": "0" * 64})
    _write_meta(work, meta)
    stub_api(
        monkeypatch, make_rev(105, lt.BOT, GOOD_NEW, "LLM: revid 100（模型：m；更新）")
    )
    with pytest.raises(SystemExit, match="发布|最新修订"):
        lt.cmd_done(lt.slugify(META["title"]))
    assert list(work.iterdir())


def test_todo_rule_text_matches_strip_todo_and_verify(tmp_path, monkeypatch):
    section = lt.agent_rules()
    for key in lt.TODO_FULFILLED:
        assert key in section, f"规则 2 未逐字列出代码判定子串 {key!r}"

    work = make_work(tmp_path, monkeypatch)
    slug = "角色_测试"
    for key in lt.TODO_FULFILLED:
        todo = f"{{{{To do|{key}，待校对；内容待补充}}}}"
        cleaned = lt.strip_todo(todo)
        assert cleaned == "{{To do|内容待补充}}", (key, cleaned)
        (work / f"{slug}.zh.txt").write_text(
            f"{{{{Init}}}}\n{todo}\n\n旧文。\n", encoding="utf-8"
        )
        live = f"{{{{Init}}}}\n{cleaned}\n\n新文。\n[[Category:机翻待校对]]\n{MARKER}\n"
        stub_api(monkeypatch, make_rev(101, lt.BOT, live, "LLM: revid 100（模型：m）"))
        lt.verify_edit(slug, META)

    # 非白名单的 K3/AI 提法不清理，文档亦不得宣称可清理
    assert lt.strip_todo("{{To do|K3 翻译待润色}}") == "{{To do|K3 翻译待润色}}"
    assert lt.strip_todo("{{To do|AI 翻译待校对}}") == "{{To do|AI 翻译待校对}}"
    assert "K3 翻译" in section and "AI 翻译" in section


@pytest.mark.parametrize("missing_name", [".zh.txt", ".conv.txt"])
def test_resolve_wip_missing_baseline_files_isolates_only_that_page(
    tmp_path, monkeypatch, missing_name
):
    work = make_work(tmp_path, monkeypatch)
    slug = lt.slugify(META["title"])
    (work / f"{slug}{missing_name}").unlink()

    other_title = "角色:乙"
    other_slug = lt.slugify(other_title)
    (work / f"{other_slug}.meta.json").write_text(
        json.dumps(dict(META, title=other_title), ensure_ascii=False),
        encoding="utf-8",
    )
    (work / f"{other_slug}.zh.txt").write_text("旧乙。", encoding="utf-8")
    (work / f"{other_slug}.conv.txt").write_text("新乙。", encoding="utf-8")

    rev_a = make_rev(101, lt.BOT, GOOD_NEW, comment="LLM: revid 100（模型：m；更新）")
    rev_b = make_rev(90, lt.BOT, "旧乙。", comment="无关修订")

    def fake_api(base, **params):
        rev = rev_a if params["titles"] == META["title"] else rev_b
        return {"query": {"pages": [{"revisions": [rev]}]}}

    monkeypatch.setattr(lt, "api", fake_api)
    with pytest.raises(SystemExit, match="缺少 WIP 基线文件"):
        lt.cmd_done(slug)
    lt.resolve_wip()

    assert META["title"] in lt._load_quarantine()
    assert (work / f"{slug}.meta.json").exists()
    assert not (work / f"{other_slug}.meta.json").exists(), "后续 WIP 仍须正常收尾"
    assert other_title not in lt._load_quarantine()


def test_resolve_wip_drifted_published_hint_guides_requeue(
    tmp_path, monkeypatch, capsys
):
    work = make_work(tmp_path, monkeypatch)
    meta = dict(META, published={"revid": 101, "sha256": "0" * 64})
    _write_meta(work, meta)
    stub_api(
        monkeypatch,
        make_rev(102, lt.BOT, GOOD_NEW, comment="LLM: revid 100（模型：m；更新）"),
    )
    lt.resolve_wip()
    out = capsys.readouterr().out
    assert META["title"] in lt._load_quarantine()
    assert "requeue" in out
    # 线上已偏离 meta.published 时 republish 必拒，提示不得引导直接重发
    assert "republish" not in out


def test_read_failure_outside_wip_must_not_quarantine(tmp_path, monkeypatch):
    make_work(tmp_path, monkeypatch)

    def unavailable(*args, **kwargs):
        raise FileNotFoundError("client configuration missing")

    monkeypatch.setattr(lt, "api", unavailable)
    with pytest.raises(FileNotFoundError, match="client configuration"):
        lt.resolve_wip()
    assert not lt._load_quarantine()
