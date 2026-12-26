"""F04 图库与常驻整理/重定向任务全链路三轮收敛回归（离线、真实任务参数）。

按 src/jobs/jobs.py 的调度顺序与 build_cmd 生成参数，跑真实 gallery、
replace(-fix:*)、re0_fixing_redirects、cosmetic_changes、noreferences 主入口；
站点、分类成员与 en 数据用替身，site.editpage 截获保存并更新内存修订。
"""

import contextlib
import io
import re
from collections import Counter
from unittest.mock import Mock

from repo_loader import load_module
from test_fork_redirect import Wiki, install_site

import pywikibot as pwb
from pywikibot import config
from pywikibot.site import BaseSite, Namespace
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd
from src.tools.audit_translation_log import _load_replace_module

EN_SOURCE = {
    "Plain": "普通.png|贝阿托莉丝",
    "Guard": "File:无扩展名贝阿托莉丝|上<br>下",
    "Html": "普通.png|上<br />下",
    "Bold": "普通.png|<b>说明</b>",
    "Linked": "普通.png|[[Old]]",
    "Direct": "普通.png|[[New|Old]]",
    "Control": "普通.png|<nowiki>[[Old]]</nowiki>",
    "Label": "普通.png|Anime=1",
    "Name": "Anime=1.png|说明",
    "Isbn": "ISBN Number 1234.png|说明",
    "Piped": "普通.png|[[Old|说明]]",
    "Both": "普通.png|<b>[[Old|贝阿托莉丝]]</b>",
    "Normal": "アル・テスト.png|“说明”",
    "NormalBR": "普通.png|上<br>下",
    "Keep": "普通.png|<!--as-is-->贝阿托莉丝<!--/as-is-->",
    "Title": "普通.png|[[Special:Recentchanges]]",
    "Inline": "普通.png|{{Note|See Navigation}}",
    "Link": "普通.png|[[File:贝阿托莉丝.png|thumb|图]]",
    "IsbnCap": "ISBN Number 1234.png|ISBN Number 5678",
    "Chain": "普通.png|[[Old2]]",
    "BrSelfClose": "普通.png|甲<br/>乙",
}

STEPS = [
    j.name
    for j in jobs
    if j.name in ("gallery", "fixing-redirects", "cosmetic", "noreferences")
    or j.cmd[0] == "replace"
]
CMDS = {j.name: build_cmd(j.cmd)[2:] for j in jobs if j.name in STEPS}


def _pic(line: str) -> str:
    return "<gallery>\n" + line + "\n</gallery>"


def _gallery_body(text: str) -> str:
    m = re.search(r"<gallery>(.*?)</gallery>", text, re.DOTALL | re.IGNORECASE)
    return m.group(1).strip() if m else ""


class _GallerySite(Wiki):
    """zh 站点替身：内存页表，editpage 写入账本并更新内存修订。"""

    maxlimit = 50

    def __init__(self, harness):
        super().__init__()
        self.harness = harness

    @staticmethod
    def _build_namespaces():
        return Namespace.builtin_namespaces() | {
            828: Namespace(828, "Module", case="first-letter")
        }

    def allpages(self, *, start="!", namespace=0, filterredir=None, **kw):
        for t, (_rev, txt) in list(self.pages.items()):
            pg = pwb.Page(self, t)
            if int(namespace) == int(pg.namespace()) and (
                filterredir is None
                or bool(self.redirect_regex.match(txt)) == bool(filterredir)
            ):
                yield pg

    def login(self):
        pass

    def editpage(self, page, **kw):
        name = page.title()
        assert page.site is self and page.site.code == "zh"
        old_rev, old_text = self.pages.get(name, (0, ""))
        new_text = page.text.rstrip("\n")
        if "baserevid" in kw:
            assert kw["baserevid"] == old_rev, (name, kw, old_rev)
        if kw.get("nocreate"):
            assert old_rev != 0
        if kw.get("createonly"):
            assert old_rev == 0
        harness = self.harness
        harness.ledger.append((harness.turn, harness.job, name, old_text, new_text))
        self.pages[name] = (old_rev + 1, new_text)
        return True

    def preloadpages(self, pages, **kw):
        return super().preloadpages(pages)

    def mediawiki_message(self, key):
        return ", "

    def linktrail(self):
        return ""

    def getmagicwords(self, word):
        return [word]

    def has_extension(self, name):
        return False

    def _interwiki_urls(self, only_article_suffixes=False):
        return []

    def interwiki(self, prefix):
        raise KeyError(prefix)

    def isInterwikiLink(self, text):
        return text.partition(":")[0].lower() in ("en", "de", "fr", "es")

    @property
    def siteinfo(self):
        return {
            "case": "first-letter",
            "articlepath": "/zh/wiki/$1",
            "linktrail": "/^()(.*)$/sD",
            "interwikimap": [{"prefix": "en"}],
        }

    def user(self):
        return "IchiSanNi"

    def logged_in(self):
        return True


class _Pipeline:
    def __init__(self, monkeypatch, zh_pages, en_sources, cat_members):
        self.turn = 0
        self.job = ""
        self.ledger: list[tuple[int, str, str, str, str]] = []
        self.en_sources = dict(en_sources)
        self.cat_members = list(cat_members)
        self.site = _GallerySite(self)
        self.site.pages = {k: (10, v) for k, v in zh_pages.items()}
        self.gallery = load_module("re0_gallery_pipe", "src/scripts/re0_gallery.py")
        self.fr = load_module("re0_fr_pipe", "src/scripts/re0_fixing_redirects.py")
        self.cos = load_module("cos_pipe", "pwb/scripts/cosmetic_changes.py")
        self.noref = load_module("noref_pipe", "pwb/scripts/noreferences.py")
        self.replace = _load_replace_module()
        self.en_site = BaseSite("en", "re0")
        self._patch_runtime(monkeypatch)

    def _patch_runtime(self, monkeypatch):
        install_site(self.site, monkeypatch)
        monkeypatch.setattr(pwb.Page, "has_permission", lambda pg: True)
        monkeypatch.setattr(pwb.Page, "isDisambig", lambda pg: False)
        monkeypatch.setattr(pwb, "log", Mock())
        monkeypatch.setattr(pwb.bot, "_stdout", Mock())
        monkeypatch.setattr(pwb.bot, "_log", Mock())
        monkeypatch.setattr(config, "cosmetic_changes", False)
        monkeypatch.setattr(config, "simulate", False)
        monkeypatch.setattr(pwb, "warning", Mock())
        monkeypatch.setattr(pwb, "error", Mock())
        monkeypatch.setattr(pwb, "output", Mock(), raising=False)
        monkeypatch.setattr(pwb, "info", lambda *a, **kw: None)
        monkeypatch.setattr(pwb, "Site", self._choose_site)

        def cat_articles(cat, *a, **kw):
            name = cat.title(with_ns=False)
            members = self.cat_members if name == "图库" else []
            return (pwb.Page(self.site, t) for t in members)

        monkeypatch.setattr(pwb.Category, "articles", cat_articles)
        monkeypatch.setattr(self.gallery, "query_pages", self._query_pages)

    def _choose_site(self, code="zh", fam="re0", *a, **kw):
        return self.en_site if code == "en" else self.site

    def _cat_articles(self, cat, *a, **kw):
        name = cat.title(with_ns=False)
        members = self.cat_members if name == "图库" else []
        return (pwb.Page(self.site, t) for t in members)

    def _query_pages(self, site, titles, **kwargs):
        assert site is self.en_site
        return {
            t: {
                "title": t,
                "ns": 0,
                "revisions": [
                    {
                        "revid": 10,
                        "slots": {"main": {"content": self.en_sources[t]}},
                    }
                ],
            }
            for t in titles
        }

    def run_turn(self):
        self.turn += 1
        sink = io.StringIO()
        with (
            contextlib.redirect_stdout(sink),
            contextlib.redirect_stderr(sink),
        ):
            for job_name in STEPS:
                self.job = job_name
                cm = CMDS[job_name]
                assert cm[-1] == "-always" and "-s" not in cm and "-simulate" not in cm
                pwb.argvu = list(cm)
                assert not config.simulate
                if job_name == "gallery":
                    self.gallery.main()
                elif job_name == "fixing-redirects":
                    self.fr.main()
                elif job_name == "cosmetic":
                    self.cos.main(*cm[1:])
                elif job_name == "noreferences":
                    self.noref.main(*cm[1:])
                elif cm[0] == "replace":
                    self.replace.main(*cm[1:])
                else:  # pragma: no cover - STEPS 已穷举
                    raise AssertionError(job_name)

    def saves_by(self, title, turn=None):
        return [
            (j, new)
            for t, j, name, _old, new in self.ledger
            if name == title and (turn is None or t == turn)
        ]

    def text(self, title):
        return self.site.pages[title][1]


def test_synced_gallery_converges_every_downstream_step_and_keeps_filenames(
    monkeypatch,
):
    zh = {
        key: f"{{{{Init}}}}\n{_pic('old.png|之前')}\n[[en:{key}]]" for key in EN_SOURCE
    }
    en = {key: _pic(line) for key, line in EN_SOURCE.items()}
    zh.update({"Old": "#REDIRECT [[New]]", "Old2": "#REDIRECT [[Old]]", "New": "终点"})
    pipe = _Pipeline(monkeypatch, zh, en, list(EN_SOURCE))

    for _ in range(3):
        pipe.run_turn()

    # 同步页第一轮仅 gallery 写一次，其后每个任务零写；第二、三轮全部零写。
    assert pipe.saves_by("Plain", 1) == [("gallery", pipe.text("Plain"))]
    for key in EN_SOURCE:
        r1 = pipe.saves_by(key, 1)
        assert len(r1) == 1 and r1[0][0] == "gallery", (key, r1)
        assert pipe.saves_by(key, 2) == [], (key, pipe.saves_by(key, 2))
        assert pipe.saves_by(key, 3) == [], (key, pipe.saves_by(key, 3))

    expected_gallery = {
        "Plain": "普通.png|碧翠丝",
        "Html": "普通.png|上<br>下",
        "Bold": "普通.png|'''说明'''",
        "Linked": "普通.png|[[New|Old]]",
        "Direct": "普通.png|[[New|Old]]",
        "Control": "普通.png|<nowiki>[[Old]]</nowiki>",
        "Label": "普通.png|Anime=1",
        "Name": "Anime=1.png|说明",
        "Isbn": "ISBN Number 1234.png|说明",
        "Piped": "普通.png|[[new|说明]]",
        "Both": "普通.png|'''[[new|碧翠丝]]'''",
        "Normal": "アル・テスト.png|「说明」",
        "NormalBR": "普通.png|上<br>下",
        "Keep": "普通.png|<!--as-is-->贝阿托莉丝<!--/as-is-->",
        "Title": "普通.png|[[Special:RecentChanges]]",
        "Link": "普通.png|[[File:贝阿托莉丝.png|thumb|图]]",
        "IsbnCap": "ISBN Number 1234.png|ISBN 5678",
        "Chain": "普通.png|[[New|Old2]]",
        "BrSelfClose": "普通.png|甲<br>乙",
    }
    for key, body in expected_gallery.items():
        assert _gallery_body(pipe.text(key)) == body, (key, pipe.text(key))

    # 文件名在所有轮次、所有步骤的载荷中均未被改写
    expected_files = {
        "Guard": "File:无扩展名贝阿托莉丝",
        "Name": "Anime=1.png",
        "Isbn": "ISBN Number 1234.png",
    }
    for key, fname in expected_files.items():
        for _t, _j, _name, _old, new in pipe.ledger:
            if _name == key:
                assert fname in new, (key, fname, new)


def test_nested_gallery_updates_preserve_local_images_and_converge(monkeypatch):
    local = "<Gallery>\n贝阿托莉丝.png\n</Gallery>"
    template = (
        "{{Init}}\n<tabber>动画=\n{{#tag:tabber|Season 1=\n"
        + _pic("old.png")
        + "\n{{!}}-{{!}}Season 2=\n"
        + _pic("B.png")
        + "\n}}\n</tabber>"
    )
    zh = template.replace("</tabber>", local + "\n</tabber>") + "\n\n[[en:Example]]"
    en = template.replace("动画=", "Anime=").replace(
        "old.png", "old.png\n贝阿托莉丝.png|贝阿托莉丝"
    )
    pipe = _Pipeline(monkeypatch, {"测试": zh}, {"Example": en}, ["测试"])
    pipe.run_turn()
    updated = zh.replace("old.png", "old.png\n贝阿托莉丝.png|碧翠丝")
    final = updated.replace("Season 1", "第一季").replace("Season 2", "第二季")
    assert pipe.saves_by("测试", 1) == [("gallery", updated), ("fix:gallery", final)]
    pipe.run_turn()
    assert pipe.saves_by("测试", 2) == []
    pipe.en_sources["Example"] = en.replace("B.png", "B.png\nNew.png")
    pipe.run_turn()
    assert pipe.saves_by("测试", 3) == [
        ("gallery", final.replace("B.png", "B.png\nNew.png"))
    ]


def test_prose_unlinked_and_outside_file_identity_keep_legitimate_fixes(
    monkeypatch,
):
    tabber = "<tabber>\nAnime=\n" + _pic("Anime=1.png|说明") + "\n</tabber>"
    zh = {
        "Mixed": (
            "{{Init}}\n<gallery>\nold.png\n</gallery>\n"
            "正文[[Old]] <b>说明</b> 贝阿托莉丝 July 2026 ・\n"
            "[[File:ISBN Number 1234.png|thumb|贝阿托莉丝]]\n"
            "{{Infobox book\n| image = ISBN Number 1234.png\n}}\n"
            "[[en:Mixed]]"
        ),
        "Outside": "正文[[Old]] <b>说明</b> 贝阿托莉丝",
        "Nolink": "{{Init}}\n" + _pic("普通.png|[[Old]]") + "\n",
        "Tabber": f"{{{{Init}}}}\n{tabber}\n[[en:Tabber]]",
        "Old": "#REDIRECT [[New]]",
        "New": "终点",
    }
    en = {
        "Mixed": _pic("普通.png|贝阿托莉丝"),
        "Tabber": _pic("Anime=1.png|说明"),
    }
    pipe = _Pipeline(monkeypatch, zh, en, ["Mixed", "Outside", "Nolink", "Tabber"])

    for _ in range(3):
        pipe.run_turn()

    # 摘链页：gallery 不碰；图库内重定向链接仍由 fixing-redirects 修正一次
    assert pipe.saves_by("Nolink") and all(
        j != "gallery" for j, _ in pipe.saves_by("Nolink")
    )
    assert pipe.saves_by("Nolink", 1) == [("fixing-redirects", pipe.text("Nolink"))]
    assert "普通.png|[[New|Old]]" in pipe.text("Nolink")
    assert pipe.saves_by("Nolink", 2) == []
    assert pipe.saves_by("Nolink", 3) == []

    # 无图库散文页：修正后静默，且第一轮确实做了合法修正
    assert Counter(j for j, _ in pipe.saves_by("Outside", 1)) == {
        "fixing-redirects": 1,
        "cosmetic": 1,
        "fix:translation": 1,
    }
    assert pipe.text("Outside") == "正文[[New|Old]] '''说明''' 碧翠丝"
    assert pipe.saves_by("Outside", 2) == []
    assert pipe.saves_by("Outside", 3) == []

    # 带同步图库的文章页：页外散文照改（不被整页跳过），图外文件名不漂移
    mixed_r1 = Counter(j for j, _ in pipe.saves_by("Mixed", 1))
    assert mixed_r1 == {
        "gallery": 1,
        "fix:date": 1,
        "fixing-redirects": 1,
        "fix:translation": 1,
        "fix:misc": 1,
    }, mixed_r1
    mixed = pipe.text("Mixed")
    assert "正文[[New|Old]] '''说明''' 碧翠丝 2026-07 ·" in mixed
    assert "[[File:ISBN Number 1234.png|thumb|碧翠丝]]" in mixed
    assert "| image = ISBN Number 1234.png" in mixed
    assert pipe.saves_by("Mixed", 2) == []
    assert pipe.saves_by("Mixed", 3) == []

    # 真实 tabber 标签由 fix:gallery 翻译一次，图库文件名与图注不受影响
    tab = pipe.text("Tabber")
    assert "\n动画=\n" in tab and "Anime=1.png|说明" in tab
    assert "Anime=" not in tab.replace("Anime=1.png", "")
    tab_r1 = Counter(j for j, _ in pipe.saves_by("Tabber", 1))
    assert tab_r1["fix:gallery"] == 1
    assert pipe.saves_by("Tabber", 2) == []
    assert pipe.saves_by("Tabber", 3) == []


def test_en_source_updates_and_unlink_still_converge(monkeypatch):
    key = "Update"
    en = {key: _pic("Old.png|贝阿托莉丝")}
    zh = {key: f"{_pic('old.png|旧')}\n[[en:{key}]]"}
    pipe = _Pipeline(monkeypatch, zh, en, [key])

    pipe.run_turn()
    assert [j for j, _ in pipe.saves_by(key, 1)] == ["gallery"]
    assert _gallery_body(pipe.text(key)) == "Old.png|碧翠丝"

    # en 改图注 + 加新图：下一轮 gallery 同步一次，后续任务零写，再复跑全零
    pipe.en_sources[key] = (
        "<gallery>\nOld.png|改后贝阿托莉丝\nNewFile.png|库鲁刚\n</gallery>"
    )
    pipe.run_turn()
    assert [j for j, _ in pipe.saves_by(key, 2)] == ["gallery"]
    assert _gallery_body(pipe.text(key)) == "Old.png|改后碧翠丝\nNewFile.png|库尔干"
    pipe.run_turn()
    assert pipe.saves_by(key, 3) == []

    # 摘掉 en 链接退出同步
    pipe.site.pages[key] = (
        pipe.site.pages[key][0],
        pipe.text(key).replace(f"[[en:{key}]]", ""),
    )
    pipe.en_sources[key] = _pic("BrandNew.png|贝阿托莉丝")
    pipe.run_turn()
    assert pipe.saves_by(key, 4) == []
    assert "BrandNew.png" not in pipe.text(key)
