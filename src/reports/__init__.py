"""中文站维护报告。每份完整快照只由一个任务负责，不在报告中暴露日志。"""

import re
from collections import defaultdict
from collections.abc import Callable
from html import escape

import pywikibot as pwb
from pywikibot import config, maintenance
from src.jobs.jobs import REPORT_PAGES as JOBS
from src.wiki_cli import BOT, check_zh_site

ROOT = f"User:{BOT}/"
# 多个独立扫描的结果以转置组合，不读改写其他任务的区块。
PAGES = {
    "errors": "任务失败",
    "transfer_sync": "搬运与页面对应",
    "move": "标题归一与归位",
    "interwiki": "跨语言链接",
    "gallery_sync": "图库同步",
    "image_sync": "图片与视频",
    "redirect": "重定向",
    "cat_sync": "分类同步",
    "tab_sync": "系列导航",
    "heading": "章节标题",
    "para": "信息框参数",
    "nekoquote": "鼠色猫语录",
    "cosmetic": "格式整理",
}
PARTS = {
    "transfer_sync/targets": "建页限制",
    "redirect/double": "多重重定向",
    "redirect/broken": "损坏重定向",
}
MANUAL = "需要人工处理"
BLOCKED = "同步受阻"
EXCLUDED = "按规则跳过"
TITLES = PAGES | PARTS | {"reports": "维护总览"}


def literal(value: str) -> str:
    """把非标题值（含非法标题）作为单行纯文本，不产生语法、签名或魔术字。"""
    return re.sub(
        r"[\[\]{}|~'_]",
        lambda m: f"&#{ord(m[0])};",
        escape(" ".join(value.split()), quote=False),
    )


def link(title: str, lang: str = "zh") -> str:
    if not title.strip() or re.search(r"[\[\]{}|<>\x00-\x1f]|~~~|''|__", title):
        return literal(title)
    if not re.fullmatch(r"[a-z0-9-]+", lang):
        raise ValueError("无效语言代码")
    prefix = "" if lang == "zh" else lang + ":"
    return f"[[:{prefix}{title}]]"


def include(slug: str) -> str:
    title = ROOT + slug
    return "{{#ifexist:" + title + "|{{" + title + "}}|尚无完整报告。}}"


def overview() -> str:
    lines = [
        "__NOEDITSECTION__",
        "这里汇总[[User:IchiSanNi/jobs|维护任务]]的失败记录和最近一次完整检查的结果。请在来源页处理问题，不要直接修改报告。",
        "",
        "各项独立刷新。任务失败后，未完成的检查仍显示上次完整结果。仅内容变化才编辑；本页不是实时运行监控。",
    ]
    for slug, name in PAGES.items():
        lines.extend(["", f"== [[{ROOT}{slug}|{name}]] ==", include(slug)])
    return "\n".join(lines) + "\n"


def render(slug: str, events) -> str:
    """已有任务的状态行、fork 的结构化事件在这里统一分级、去重、排序。"""
    from .events import format_issue

    groups = defaultdict(set)
    for event in events:
        section, line = format_issue(*event)
        groups[section].add(line)
    # MediaWiki 用空行分段；同一组的列表项之间只能用单换行。
    blocks = [
        f"<noinclude>本页由机器人自动维护。[[{ROOT}reports|查看维护总览]]</noinclude>"
    ]
    if slug == "transfer_sync":
        blocks.append(
            "多个中文页指向同一英文页时，机器人不代选搬运或重定向目标。请核对语言链接及是否需要合并。"
        )
    if slug == "cosmetic" and groups:
        blocks.append("只列未完成的整理步骤。超时项会在下轮重试，不一定需要修改正文。")
    if slug == "redirect":
        blocks.append("'''词干重定向'''")
    for group in (MANUAL, BLOCKED, EXCLUDED):
        if rows := groups.get(group):
            items = "\n".join(f"* {row}" for row in sorted(rows))
            blocks.append(f"'''{group}'''（{len(rows)}）\n{items}")
    if not groups:
        blocks.append("（无）")
    for part, name in PARTS.items():
        if part.startswith(slug + "/"):
            blocks.extend([f"'''[[{ROOT}{part}|{name}]]'''", include(part)])
    return "\n\n".join(blocks) + "\n"


def add(message: str, section: str = MANUAL) -> None:
    maintenance.issue("item", section, message)


def canonical(text: str) -> str:
    return text.replace("\r\n", "\n").rstrip("\n")


type ReportText = str | Callable[[str], str]


def publish(site, title: str, text: ReportText, summary: str) -> bool:
    """仅操作固定的 bot 子页。保存前绑定已有修订，保存后用新 Page 独立回读。"""
    if not title.startswith(ROOT) or title[len(ROOT) :] not in TITLES:
        raise ValueError(f"不是受管报告页：{title}")
    check_zh_site(site, login=False)
    page = pwb.Page(site, title)
    previous = page.text
    exists = page.exists()
    if not isinstance(text, str):
        text = text(previous)
    if exists and canonical(previous) == canonical(text):
        return False
    if config.simulate:
        pwb.info(f"模拟：报告页 {title} 将更新（未写入）")
        return False
    check_zh_site(site)
    options = (
        {"baserevid": page.latest_revision.revid, "nocreate": True}
        if exists
        else {"createonly": True}
    )
    page.text = text
    page.save(summary=summary, bot=True, apply_cosmetic_changes=False, **options)
    if canonical(pwb.Page(site, title).text) != canonical(text):
        raise RuntimeError(f"报告页回读不符：{title}")
    pwb.info(f"报告页 {title} 已更新")
    return True


def update(site, slug: str, text: ReportText) -> bool:
    return publish(site, ROOT + slug, text, f"机器人：更新{TITLES[slug]}报告")


def submit(job: str, batch: maintenance.Batch) -> None:
    if not batch.completed:
        raise SystemExit("未完成全量检查，保留上次报告")
    slug = JOBS[job]
    update(pwb.Site("zh", "re0"), slug, render(slug, batch.events))
