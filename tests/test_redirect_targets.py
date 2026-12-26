"""re0_redirect 真实 Page 解析与 save 的主空间目标判定测试（不触网）。"""

from unittest.mock import Mock

import pytest
from repo_loader import REPO_ROOT, load_module

import pywikibot as pwb
from pywikibot import config
from pywikibot.exceptions import PageCreatedConflictError
from pywikibot.scripts import wrapper
from pywikibot.site import BaseSite
from src.jobs.jobs import jobs
from src.jobs.run_job import build_cmd

SOURCE_TITLES = [
    "角色:A",
    "角色:Template:标准",
    "角色:Template :变体",
    "角色:User_:示例",
    "角色:File :图片.jpg",
    "设定:角色:艾米莉亚",  # 伪前缀作为词干一部分仍是主空间合法标题
    "角色:en :跨站空白",
    "冲突:冲突词",  # 模拟保存时并发已建（词干为 冲突词）
    "后续:后续词",  # 冲突后仍能继续（词干为 后续词）
]

CREATED_ALLOWED = {"A", "角色:艾米莉亚", "后续词"}
PREVIEW_ALLOWED = CREATED_ALLOWED | {"冲突词"}  # 并发冲突只在正式保存时出现


class InMemoryWiki(BaseSite):
    def __init__(self, lang="zh"):
        super().__init__(lang, "re0")
        self.edits = []
        self.login_calls = 0
        self.conflict_once = {"冲突词"}
        self._other = None

    def namespace(self, num, all_ns=False):
        return self.namespaces[num].canonical_name

    @property
    def siteinfo(self):
        return {
            "interwikimap": [
                {"prefix": "wikipedia", "local": False},
                {"prefix": "en", "local": False},
            ]
        }

    def interwiki(self, prefix):
        if prefix in ("en", "wikipedia"):
            if self._other is None:
                self._other = InMemoryWiki("en")
            return self._other
        raise KeyError(prefix)

    def local_interwiki(self, prefix):
        return False

    def allpages(self, *, start=None, namespace=0, **kwargs):
        # 生成器枚举带前缀源页；脚本全量主空间库存初始为空（含并发新建词干）
        if start is not None and namespace == 0:
            for title in sorted(SOURCE_TITLES):
                yield pwb.Page(self, title)

    def login(self, *args, **kwargs):
        self.login_calls += 1

    def user(self):
        return "IchiSanNi"

    def editpage(self, page, **kwargs):
        title = page.title(with_ns=True)
        assert kwargs.get("createonly") is True
        if title in self.conflict_once:
            self.conflict_once.discard(title)
            raise PageCreatedConflictError(page)
        self.edits.append(
            {
                "title": title,
                "ns": int(page.namespace()),
                "site": page.site,
                "text": page.text,
                "kwargs": kwargs,
            }
        )
        page._pageid = 1
        return True


@pytest.fixture
def rd_env(monkeypatch):
    site = InMemoryWiki("zh")
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(pwb, "Site", lambda *a, **kw: site)
    monkeypatch.setattr(pwb.bot, "writeToCommandLogFile", Mock())
    monkeypatch.setattr(pwb.bot, "init_handlers", Mock())
    monkeypatch.setattr(pwb, "showDiff", Mock())
    monkeypatch.setattr(pwb.Page, "botMayEdit", lambda page: True)
    monkeypatch.setattr(config, "family", "re0")
    monkeypatch.setattr(config, "mylang", "zh")
    monkeypatch.setattr(config, "usernames", {"re0": {"zh": "IchiSanNi"}})
    monkeypatch.setattr(config, "simulate", False)
    monkeypatch.setattr(config, "cosmetic_changes", False)
    infos, warnings = [], []
    monkeypatch.setattr(pwb, "info", lambda *a: infos.append(" ".join(map(str, a))))
    monkeypatch.setattr(
        pwb, "warning", lambda *a: warnings.append(" ".join(map(str, a)))
    )
    return site, infos, warnings


def _job_args(simulate):
    job = next(j for j in jobs if j.name == "redirect")
    assert job.cmd[:2] == ["re0_redirect", "-start:!"]
    script, *args = build_cmd(job.cmd, simulate)[2:]
    assert script == "re0_redirect"
    return args


def _run_wrapper(args):
    path = REPO_ROOT / "src" / "scripts" / "re0_redirect.py"
    wrapper.run_python_file(str(path), list(args))


def test_scheduled_report_uses_real_wrapper_and_only_full_job(rd_env, monkeypatch):
    from src import reports
    from src.jobs import report_job

    site, _, _ = rd_env
    save = Mock()
    monkeypatch.setattr(reports, "publish", save)
    report_job.main(["re0_redirect", *_job_args(False)])
    assert {e["title"] for e in site.edits} == CREATED_ALLOWED
    save.assert_called_once()
    assert save.call_args.args[:2] == (site, "User:IchiSanNi/redirect")
    assert "角色:en :跨站空白" in save.call_args.args[2]


@pytest.mark.parametrize("simulate", [False, True])
def test_r01_wrapper_real_page_and_save_only_creates_mainspace(rd_env, simulate):
    from pywikibot import maintenance

    site, infos, _warnings = rd_env
    args = _job_args(simulate)
    if simulate:
        args = [a for a in args if a != "-simulate"] + ["-s"]
    with maintenance.capture() as batch:
        _run_wrapper(args)
    assert batch.completed
    assert len(batch.events) == 5
    assert "角色:en :跨站空白" in str(batch.events)
    assert "冲突词" not in str(batch.events)

    if simulate:
        assert site.edits == []
        assert site.login_calls == 0
        preview = [m for m in infos if m.startswith("将创建 ")]
        targets = {m.removeprefix("将创建 ").split(" -> ", 1)[0] for m in preview}
        assert targets == PREVIEW_ALLOWED
    else:
        assert all(e["ns"] == 0 and e["site"] is site for e in site.edits)
        assert {e["title"] for e in site.edits} == CREATED_ALLOWED
        for e in site.edits:
            assert e["text"].startswith("#REDIRECT [[")
        assert site.login_calls == 1


def test_r01_direct_save_rejects_non_mainspace_source_and_target(rd_env):
    site, _infos, _warnings = rd_env
    rd = load_module("rd_target_unit", "src/scripts/re0_redirect.py")

    assert rd.save_new_redirect(site, "Template :直接源", "角色:A") is False
    assert rd.save_new_redirect(site, "干净词干", "Template :目标模板") is False
    assert rd.save_new_redirect(site, "干净词干", "en:Foreign") is False
    assert site.edits == []
    assert rd.save_new_redirect(site, "干净词干", "角色:艾米莉亚") is True
    assert [e["title"] for e in site.edits] == ["干净词干"]


def test_redirect_resolves_lazy_invalid_title_before_any_write(rd_env):
    site, _, _ = rd_env
    rd = load_module("rd_lazy", "src/scripts/re0_redirect.py")
    assert not rd.save_new_redirect(site, "错误[标题", "角色:A")
    assert not site.edits
