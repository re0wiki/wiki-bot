"""按页内 en 链接同步图库，使用 pwb 页面生成器指定范围。

只处理主空间（ns0）非重定向页（分类成员中的文件/模板/分类页与重定向跳过；
普通 ns0 由生成器分类范围与源码 en 链接准入，不要求固定 /图库 后缀）。
从 en 导入的图库图注在比较前用真实 fix:translation 与 fix:misc 规则回放归一
（并按下游顺序回放 HTML、isbn、specialpages 与重定向链接解析，不改变图库行结构）。
同步成功的 /图库 清除搬运页首的空白待办，保留带说明的人工待办与待整理分类。
"""

import sys
from functools import lru_cache
from pathlib import Path
from typing import NamedTuple

import regex as re

import pywikibot as pwb
from pywikibot import config, maintenance
from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit
from pywikibot.exceptions import EditConflictError
from pywikibot.pagegenerators import GeneratorFactory

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.media_protection import gallery_markup
from src.reports import BLOCKED, add, link
from src.scripts.re0_fixing_redirects import load_redirect_context, rewrite_links
from src.tools.audit_translation_log import _build_replay
from src.wiki_cli import script_args, zh_site
from src.wiki_read import page_text, query_pages
from src.wiki_text import active_text, en_title

# 先完整配对再判断大小写，避免混写的闭标签让匹配吞进下一块。
GALLERY_REGEX = re.compile(
    r"<(gallery)\b(?:\s[^>]*)?(?<!/)>.*?</(gallery)\s*>", re.DOTALL | re.IGNORECASE
)
# 只匹配字面 <tabber> 块（内层嵌套走 {{#tag:tabber}} 解析函数，不会误截）。
TABBER_REGEX = re.compile(r"<tabber>.*?</tabber>", re.DOTALL)


def find_en_title(text: str) -> str | None:
    """从源码解析 [[en:...]] 语言链接（纯函数，可离线测试）。

    不用 iterlanglinks——langlinks 是 Fandom 派生表，2026-08-08 观测过返回
    源码史上不存在的值与漏报（AGENTS.md 坑节）；源码才是权威。「摘链退出
    同步」语义不变：源码无活跃 en 链接（注释/nowiki 内不算）即返回 None。
    """
    return en_title(text)


class MergeResult(NamedTuple):
    text: str | None  # None = 本页无法处理（message 为原因）
    is_tabber: bool  # 是否走了 tabber 整段同步
    message: str  # 失败原因或过程信息


def _gallery_spans(text: str) -> list[tuple[int, int]]:
    """按原文顺序只同步全小写的 <gallery>；<Gallery> 是本地保留块。"""
    outer, nested = gallery_markup(text)
    return sorted(
        (offset + m.start(), offset + m.end())
        for offset, body in [(0, outer), *nested]
        for m in GALLERY_REGEX.finditer(body)
        if m[1] == m[2] == "gallery"
    )


def merge_galleries(zh_raw_text: str, en_raw_text: str) -> MergeResult:
    """把 zh 页面的 <gallery> 块按位置替换为 en 对应块（纯函数，可离线测试）。

    画廊区域外的 zh 源码（含 {{注释列表}} 等模板）逐字保留、不重排；
    画廊内的 zh 模板随旧画廊一并被替换，en 画廊内的模板（如 {{Ruby}}）保留。
    两侧画廊数量不一致时，用 TABBER_REGEX 把 zh 的 tabber 块整块替换为 en 的
    （只动 tabber 块，zh 页首模板与页尾链接/分类原样保留），再复核数量；
    仍不一致、块数不为 1 或整段替换会覆盖受保护的 zh 图库则返回 text=None。
    """
    zh_gal_spans = _gallery_spans(zh_raw_text)
    en_gal_spans = _gallery_spans(en_raw_text)
    en_galleries = [en_raw_text[s:e] for s, e in en_gal_spans]

    if len(en_galleries) != len(zh_gal_spans):
        en_tab_spans = [
            m.span() for m in TABBER_REGEX.finditer(gallery_markup(en_raw_text)[0])
        ]
        zh_tab_spans = [
            m.span() for m in TABBER_REGEX.finditer(gallery_markup(zh_raw_text)[0])
        ]
        if len(en_tab_spans) != 1 or len(zh_tab_spans) != 1:
            return MergeResult(
                None,
                False,
                f"分栏结构不支持整体替换：英文站 {len(en_tab_spans)} 个 tabber，"
                f"中文站 {len(zh_tab_spans)} 个",
            )

        en_ts, en_te = en_tab_spans[0]
        ts, te = zh_tab_spans[0]
        # 整段回退不能绕过逐块同步的保护范围，尤其是中文站额外的 <Gallery>。
        if any(
            m.span() not in zh_gal_spans
            for m in GALLERY_REGEX.finditer(active_text(zh_raw_text), ts, te)
        ):
            return MergeResult(None, False, "整体替换将覆盖本地保留图库")
        zh_text = zh_raw_text[:ts] + en_raw_text[en_ts:en_te] + zh_raw_text[te:]
        zh_now = len(_gallery_spans(zh_text))
        if zh_now != len(en_galleries):
            return MergeResult(
                None,
                True,
                f"整体替换后图库数仍不一致：英文站 {len(en_galleries)} 个，中文站 {zh_now} 个",
            )
        return MergeResult(zh_text, True, "")

    out = []
    cur = 0
    for (s, e), new_gal in zip(zh_gal_spans, en_galleries):
        out.append(zh_raw_text[cur:s])
        out.append(new_gal)
        cur = e
    out.append(zh_raw_text[cur:])
    return MergeResult("".join(out), False, "")


@lru_cache(maxsize=1)
def _caption_rules():
    # 顺序与 jobs.py 中作用于图注的规则顺序一致（fixing-redirects 单独前置）。
    return (
        _build_replay(name="HTML"),
        _build_replay(),
        _build_replay(name="isbn"),
        _build_replay(name="specialpages"),
        _build_replay(name="misc"),
    )


def normalize_gallery_captions(text: str, *, site=None, redirect_context=None) -> str:
    """按整页上下文回放下游图注规则，只取回放后的图库块。as-is 可跨越图库边界。"""
    original = _gallery_spans(text)
    if not original:
        return text
    html, translation, isbn, specialpages, misc = _caption_rules()
    normalized = text
    if redirect_context is not None and redirect_context[0]:
        if site is None:
            raise ValueError("重定向图注归一需要 site")
        rmap, skip_prefixes = redirect_context
        normalized = rewrite_links(normalized, rmap, site, skip_prefixes)[0]
    for rule in (html, translation, isbn, specialpages, misc):
        normalized = rule(normalized)
    if normalized == text:
        return text
    after = _gallery_spans(normalized)
    out, cur = [], 0
    for (s, e), (ns, ne) in zip(original, after, strict=True):
        out.append(text[cur:s])
        out.append(normalized[ns:ne])
        cur = e
    out.append(text[cur:])
    return "".join(out)


class GalleryBot(pwb.bot.SingleSiteBot, pwb.bot.ExistingPageBot):
    """Replace zh galleries with en galleries."""

    def treat_page(self) -> None:
        if self.current_page.isRedirectPage() or self.current_page.namespace() != 0:
            return pwb.logging.info(
                "Skip redirect or non-mainspace %s.", self.current_page.title()
            )
        zh_raw_text = self.current_page.text
        revid = self.current_page.latest_revision.revid

        # Get en text（redirects=1 解析 en 重定向到终态，不用派生 langlinks）。
        en_title_str = find_en_title(zh_raw_text)
        if not en_title_str:
            return pwb.logging.info("No en page for %s.", self.current_page.title())
        pages = query_pages(
            pwb.Site("en", "re0"),
            [en_title_str],
            prop="revisions",
            rvprop="ids|content",
            rvslots="main",
            redirects="1",
        )
        pair = f"{link(self.current_page.title())} ← {link(en_title_str, 'en')}"
        en_page = pages[en_title_str]
        if "missing" in en_page:
            add(f"{pair}：英文来源缺失")
            return pwb.logging.warning(
                "en page %s linked from %s is missing.",
                en_title_str,
                self.current_page.title(),
            )
        en_raw_text = page_text(en_page)

        result = merge_galleries(zh_raw_text, en_raw_text)
        if result.text is None:
            add(f"{pair}：{result.message}")
            return pwb.logging.error(
                "%s: %s", self.current_page.title(), result.message
            )
        if result.is_tabber:
            pwb.logging.info(
                "Gallery count mismatch for %s; synced whole tabber section.",
                self.current_page.title(),
            )

        # Cosmetic changes（与专职 cosmetic -ignore:method 对齐，单个坏 ISBN 不中断本页）。
        zh_text = CosmeticChangesToolkit(
            self.current_page, ignore=CANCEL.METHOD
        ).change(result.text)
        if isinstance(zh_text, bool):
            add(f"{pair}：图库格式整理失败", BLOCKED)
            return pwb.logging.error(
                "Cosmetic failed for %s.", self.current_page.title()
            )
        # 图注规范化放在 cosmetic 之后，与下游整理任务共用规则与重定向解析结果，
        # 使同步图库的首轮输出即为后续任务不再改写的最终写法。
        ctx = getattr(self, "_gallery_redirect_context", None)
        if ctx is None and "[[" in zh_text and GALLERY_REGEX.search(zh_text):
            ctx = load_redirect_context(self.current_page.site)
            self._gallery_redirect_context = ctx
        zh_text = normalize_gallery_captions(
            zh_text, site=self.current_page.site, redirect_context=ctx
        )
        if (
            self.current_page.title().endswith("/图库")
            and zh_text.startswith("{{Init}}\n{{To do}}\n")
            and _gallery_spans(zh_text)
        ):
            zh_text = zh_text.replace("{{To do}}\n", "", 1)

        # Check if text changed.
        if zh_text == zh_raw_text:
            return pwb.logging.info("No change for %s.", self.current_page.title())

        summary = f"Sync {'tabber' if result.is_tabber else 'galleries'} with [[en:{en_title_str}]]."
        if config.simulate:
            return pwb.logging.info("将同步图库 %s", self.current_page.title())

        self.current_page.text = zh_text
        try:
            self.current_page.save(
                summary=summary, bot=True, baserevid=revid, nocreate=True
            )
        except EditConflictError:
            add(f"{pair}：编辑冲突，保留线上版本", BLOCKED)
            pwb.logging.warning(
                "Edit conflict on %s; skipped without overwriting.",
                self.current_page.title(),
            )
        return None


def main() -> None:
    factory = GeneratorFactory()
    always = script_args(factory)
    bot = GalleryBot(
        site=zh_site(),
        generator=factory.getCombinedGenerator(preload=True),
        always=always,
    )
    bot.run()
    if bot.generator_completed and bot.counter["read"]:
        maintenance.complete()


if __name__ == "__main__":
    main()
