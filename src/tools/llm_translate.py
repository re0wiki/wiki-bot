"""LLM 翻译管线的机械部分：选页、备料、核验、打标记。

设计文档：docs/llm-translation.md。翻译本身由 agent 完成，不在本脚本内。

用法（仓库根目录）：
    uv run python src/tools/llm_translate.py refresh   # 重建选页队列（约 5 分钟，低频）
    uv run python src/tools/llm_translate.py daily     # 到期全量刷新，再备料（可能打标）
    uv run python src/tools/llm_translate.py prepare   # 取队首备料
    uv run python src/tools/llm_translate.py model     # 只读核对执行会话的模型
    uv run python src/tools/llm_translate.py publish <slug>  # 基线比对+打标+保存 agent 新源码
    uv run python src/tools/llm_translate.py republish <slug>  # 在上次发布稿上受控修正
    uv run python src/tools/llm_translate.py done <slug> [理由]  # 核验 wiki 编辑
    uv run python src/tools/llm_translate.py skip <slug> [理由]  # 无需内容编辑（打标记）
    uv run python src/tools/llm_translate.py requeue <slug|标题>  # 归档 WIP、清隔离并强制绕过旧标记重备

同步状态的唯一载体是条目源码末尾的 HTML 注释标记：
    <!-- LLM: revid <en_revid>; <ISO 时间> -->   （已同步到 en 该版本）
revid 为 - 表示无 en 源（zh 源码无 en 链接，或 en 页不存在）。
编辑（done）与跳过（skip/auto-skip）统一以标记落账——不怕本地状态丢失，格式变更
只是普通编辑。本脚本对 wiki 的内容写入统一走 publish/republish；
skip/auto-skip 只做机械打标记。

运行期数据全部在 .cache/llm_translate/（gitignored，跨运行状态——非 scratch）。
"""

import argparse
import hashlib
import html
import json
import os
import shlex
import sqlite3
import sys
import time
from contextlib import closing
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path

import regex as re
import requests
import wikitextparser

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pywikibot.exceptions import EditConflictError, NoCreateError
from pywikibot.site import Namespace, NamespacesDict
from src import atomic_json, wiki_http, wiki_text
from src.wiki_write import wiki_write_lock

write_json = atomic_json.write_json
get_json = wiki_http.get_json
active_text = wiki_text.active_text
en_title = wiki_text.en_title

DATA = ROOT / ".cache" / "llm_translate"
WORK = DATA / "work"
QUEUE = DATA / "queue.json"
REFRESH_AFTER = 7 * 86400
# agent 规则的唯一事实源在 docs/llm-translation.md（cron prompt 不复制），
# prepare 抽取该小节原样注入 stdout
RULES_DOC = ROOT / "docs" / "llm-translation.md"
RULES_HEADING = "## agent 规则"

ZH_API = "https://rezero.fandom.com/zh/api.php"
EN_API = "https://rezero.fandom.com/api.php"
BOT = "IchiSanNi"
CATEGORY = "Category:待修撰"
# 管线处理过的条目必挂的分类（人类校对后手动摘除；再次处理会重新挂上）
PROOFREAD_CAT = "Category:机翻待校对"
# 管线身份与模型无关。兼容已发布的摘要，不把普通 bot 摘要里的片段当作署名。
SUMMARY_PREFIX = "LLM: revid "
PIPELINE_SUMMARY = re.compile(
    rf"^(?:{re.escape(SUMMARY_PREFIX)}|(?:LLM\(K3(?:\.1 Pro)?\)|K3(?:翻译)?): revid )"
    r"(\d+|-)(?=$|（| )( 同步标记：)?"
)

S = requests.Session()

# en 源码行首/行尾的机械剥离
# 单行模板须容忍嵌套花括号（如 {{To do|…（{{#invoke:interwiki|get_en}}）…}}），
# 用 [^{}]* 会把这类行漏判为非模板——页首剥离会静默丢弃它们
TEMPLATE_LINE = re.compile(r"^\{\{.*\}\}\s*$")
LANGLINK_LINE = re.compile(r"^\[\[(?!category:)[a-z][a-z-]*:[^\]]*\]\]\s*$")
# 重定向页源码行（#REDIRECT / #重定向 / #重新導向）——不入管线、不打标记
REDIRECT_LINE = re.compile(r"^\s*#(REDIRECT|重定向|重新導向)\b", re.IGNORECASE)
# 内链 / 模板提取（校验用）
WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
TEMPLATE_NAME = re.compile(r"\{\{([^{}|]+)")
EN_LINK = re.compile(r"\[\[en:([^\]|]+)")
# 同步状态标记（条目源码末尾的 HTML 注释，唯一状态载体）：
# <!-- LLM: revid <N|->; <ISO 时间> -->（已同步到 en 版本 N；- 表示无 en 源）
# K3 为旧格式标记，仍识别，下次处理时原位换新
MARKER_RE = re.compile(r"<!--\s*(?:LLM|K3): revid (\d+|-); (\S+) -->")
# 运行期单页隔离与一次性重排状态（均位于 WORK 内，空时删文件不残留）
QUARANTINE_FILE = "_quarantine.json"
REQUEUE_FILE = "_requeue.json"
ARCHIVE_DIR = "archive"


class CandidatePageError(ValueError):
    """单页内容/数据结构异常：prepare walk 隔离该页后继续；不用于网络/配置故障。"""


class CategoryLayoutError(CandidatePageError):
    """分类声明无法作为独立源码行安全拆分。"""


class StampBaselineError(ValueError):
    """打标显式基线或写后独立回读不满足预期。"""


class PostSaveVerifyError(StampBaselineError, RuntimeError):
    """写后独立回读或父修订不符（写入已发出但结果未被确认）。"""


def is_redirect_text(text):
    """按有效源码判断重定向（注释/nowiki 内的 #REDIRECT 不算）。"""
    return bool(REDIRECT_LINE.match(active_text(text)))


def api(base, **params):
    """只读 MediaWiki API：节流、UA、HTTP/MW 错误与有限重试统一由 get_json 承担。"""
    full = {"action": "query", "format": "json", "formatversion": "2", **params}
    return get_json(S.get, base, full)


def get_page(base, title, redirects=None):
    """返回 (content, revid, timestamp)；明确 missing 返回 (None, None, None)。

    仅 en 源默认跟随重定向（redirects='1'）取最终目标正文与 revid，zh 默认不跟随。
    invalid/跨站标题或缺修订正文抛 CandidatePageError，绝不当作「无 en 源」打标。
    """
    if redirects is None:
        redirects = base == EN_API
    params = {
        "prop": "revisions",
        "titles": title,
        "rvprop": "ids|timestamp|content",
        "rvslots": "main",
    }
    if redirects:
        params["redirects"] = "1"
    r = api(base, **params)
    pages = r.get("query", {}).get("pages") or []
    if not pages:
        raise CandidatePageError(f"页面查询未返回记录：{title}")
    p = pages[0]
    if "missing" in p:
        return None, None, None
    if "invalid" in p or "interwiki" in p:
        reason = p.get("invalidreason", "")
        raise CandidatePageError(f"无效或跨站标题：{title}（{reason}）")
    revs = p.get("revisions") or []
    content = revs[0].get("slots", {}).get("main", {}).get("content") if revs else None
    revid = revs[0].get("revid") if revs else None
    if not isinstance(content, str) or not isinstance(revid, int):
        raise CandidatePageError(f"页面缺少修订正文或 revid：{title}")
    return content, revid, revs[0].get("timestamp")


def slugify(title):
    return re.sub(r"[^\w-]+", "_", title).strip("_")


def load_json(path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def save_json(path, data):
    write_json(path, data, indent=1)


def now_iso():
    return datetime.now(UTC).isoformat(timespec="seconds")


# ---------------------------------------------------------------- refresh


def category_members():
    members, cont = [], {}
    while True:
        r = api(
            ZH_API,
            list="categorymembers",
            cmtitle=CATEGORY,
            cmnamespace="0",
            cmlimit="500",
            **cont,
        )
        members += [m["title"] for m in r["query"]["categorymembers"]]
        if "continue" not in r:
            return members
        cont = r["continue"]


def scan_markers(titles):
    """批量抓 zh 源码解析同步标记 → {title: 标记时间}（20/批防响应过大）。"""
    out = {}
    for i in range(0, len(titles), 20):
        r = api(
            ZH_API,
            prop="revisions",
            titles="|".join(titles[i : i + 20]),
            rvprop="content",
            rvslots="main",
        )
        for p in r["query"]["pages"]:
            if "missing" in p:
                continue
            m = MARKER_RE.search(p["revisions"][0]["slots"]["main"]["content"])
            if m:
                out[p["title"]] = m.group(2)
    return out


def creation_ts(title):
    """创建时间（无人类编辑的 bot 搬运页的冷度）。

    页面不存在（刚被删除，categorymembers 副本/派生表滞后仍列入成员）时
    返回 None，由调用方决定取舍。
    """
    r = api(
        ZH_API,
        prop="revisions",
        titles=title,
        rvdir="newer",
        rvlimit="1",
        rvprop="ids|timestamp|user",
    )
    revs = r["query"]["pages"][0].get("revisions")
    if not revs:
        return None
    rev = revs[0]
    assert rev.get("user") == BOT, f"{title} 无人类编辑但创建者是 {rev.get('user')}"
    return rev["timestamp"]


def _latest_human_revisions(members):
    """全站主空间人类修订流：每页最近一次非 bot 编辑。"""
    latest, cont, n = {}, {}, 0
    while True:
        r = api(
            ZH_API,
            list="allrevisions",
            arvnamespace="0",
            arvexcludeuser=BOT,
            arvprop="ids|timestamp",
            arvlimit="500",
            **cont,
        )
        for p in r["query"]["allrevisions"]:
            for rv in p.get("revisions", []):
                n += 1
                if p["title"] in members and p["title"] not in latest:
                    latest[p["title"]] = rv["timestamp"]
        if "continue" not in r:
            break
        cont = r["continue"]
    return latest, n


def _build_refresh_queue(members, latest):
    # 无人类编辑记录 = bot 搬运页，取创建时间
    queue = []
    for t in members:
        if t in latest:
            queue.append({"title": t, "cold": latest[t]})
    orphans = [t for t in members if t not in latest]
    for i, t in enumerate(orphans):
        ts = creation_ts(t)
        if ts is None:
            # 成员表混入刚删除的页：不入队，下轮 refresh 成员表自愈后消失
            print(f"skip: {t}（页面不存在，不入队）")
            continue
        queue.append({"title": t, "cold": ts})
        if (i + 1) % 50 == 0:
            print(f"orphans: {i + 1}/{len(orphans)}")
    return queue


def _redate_marked_queue(queue):
    # 已打标页的标记时间参与冷度取 max：打标（编辑或 skip）意味着「截至该时间
    # zh 与 en 已确认同步」，视为热页排队尾，避免反复追踪 en 微小更新而挤占
    # 从未翻过的远古条目
    markers = scan_markers([q["title"] for q in queue])
    for q in queue:
        if q["title"] in markers:
            q["cold"] = max(q["cold"], markers[q["title"]])
    if markers:
        print(f"marked pages re-dated: {len(markers)}")


def load_queue():
    """返回队列与上次成功全量刷新时间；旧的纯列表无可靠时间，须尝试刷新。"""
    data = load_json(QUEUE, None)
    if data is None:
        return None, None
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list) or not all(
        isinstance(q, dict)
        and isinstance(q.get("title"), str)
        and isinstance(q.get("cold"), str)
        for q in items
    ):
        raise ValueError("queue.json 格式错误")
    last = data.get("refreshed_at") if isinstance(data, dict) else None
    return items, last if isinstance(last, (int, float)) else None


def cmd_refresh():
    members = category_members()
    print(f"members: {len(members)}")

    latest, n = _latest_human_revisions(members)
    print(f"human revs scanned: {n}, pages with human edit: {len(latest)}")

    queue = _build_refresh_queue(members, latest)
    if not queue:
        raise RuntimeError("全量刷新未取得有效成员，拒绝覆盖旧队列")
    _redate_marked_queue(queue)
    queue.sort(key=lambda q: q["cold"])
    save_json(QUEUE, {"items": queue, "refreshed_at": time.time()})
    print(
        f"queue saved: {len(queue)} pages, coldest {queue[0]['cold'][:10]} {queue[0]['title']}"
    )


def cmd_daily():
    """只按全量刷新时间调度；可降级的仅是 refresh，不吞掉 prepare 的失败。"""
    try:
        old, last = load_queue()
    except ValueError:
        old, last = None, None
    if last is None or not 0 <= time.time() - last < REFRESH_AFTER:
        try:
            cmd_refresh()
        except Exception as exc:
            if old is None:
                raise
            print(f"refresh 失败，沿用旧队列，下次重试：{exc}")
    cmd_prepare()


# ---------------------------------------------------------------- prepare


EN_FRAME_TEMPLATES = frozenset({"construction", "parent tab", "references"})


def _top_template_spans(text):
    """按有效源码返回顶层 {{...}} 的 (start, end) 区间（注释/nowiki 内不算）。"""
    masked = active_text(text)
    spans, depth, start, i = [], 0, 0, 0
    while i < len(masked) - 1:
        two = masked[i : i + 2]
        if two == "{{":
            if depth == 0:
                start = i
            depth += 1
            i += 2
        elif two == "}}":
            if depth:
                depth -= 1
                if depth == 0:
                    spans.append((start, i + 2))
            i += 2
        else:
            i += 1
    return spans


def _template_span_name(span_text):
    m = re.match(r"\{\{\s*([^|{}]+)", span_text)
    return m.group(1).strip() if m else None


def template_line_name(line):
    """行首/尾单行模板名；一行含多个并列模板时不视为单个框架模板。"""
    s = line.strip()
    if not TEMPLATE_LINE.match(s):
        return None
    spans = _top_template_spans(s)
    if len(spans) != 1 or spans[0] != (0, len(s)):
        return None
    return _template_span_name(s)


def is_en_frame_name(name):
    name = re.sub(r"(?i)^Template:\s*", "", name.strip()).casefold()
    return name in EN_FRAME_TEMPLATES or "navbox" in name or "navigation" in name


def is_en_frame_template(line):
    """en 页首/页尾框架模板；内容模板（Quote、Infobox 等）不在剥离范围内。"""
    name = template_line_name(line)
    return name is not None and is_en_frame_name(name)


def is_zh_frame_template(line):
    """zh 真正的页首框架（Init/To do/Tab 系）；Quote/Infobox 等属于正文。"""
    name = template_line_name(line)
    return name is not None and is_zh_frame_name(name)


def is_zh_frame_name(name):
    name = re.sub(r"(?i)^(?:Template|模板)\s*:\s*", "", name.strip()).strip().casefold()
    return name in {"init", "to do", "tab"} or name.startswith("tab/")


def _is_blank_line(line):
    return not line.strip()


def _drop_leading_lines(lines, predicate):
    while lines and predicate(lines[0]):
        lines.pop(0)


def _drop_trailing_lines(lines, predicate):
    while lines and predicate(lines[-1]):
        lines.pop()


def split_categories(text: str) -> tuple[str, list[tuple[str, str]]]:
    """分离独占一行的归类声明，保留原行与排序键；不激活注释、nowiki 或条件分类。"""
    body, categories = [], []
    pos = 0
    masked = active_text(text)
    for link in wikitextparser.parse(text).wikilinks:
        target = re.sub(r"<!--.*?-->", "", link.target, flags=re.DOTALL)
        ns, sep, name = target.partition(":")
        if not sep or ns.strip().casefold() not in {"category", "分类", "分類"}:
            continue  # [[:Category:X]] 是普通内链
        start, end = link.span
        if masked[start : start + 2] != "[[" or masked[end - 2 : end] != "]]":
            continue  # 链接开闭括号位于注释/nowiki 等失效区间才不激活；内部注释不影响归类
        line_end = text.find("\n", end)
        if line_end == -1:
            line_end = len(text)
        if (
            (start and text[start - 1] != "\n")
            or text[end:line_end].strip()
            or "\n" in link.string
            or link.ancestors()
        ):
            raise CategoryLayoutError("分类不是独立源码行，无法安全拆分，保留现场核对")
        body.append(text[pos:start])
        categories.append((name.strip(), text[start:line_end]))
        pos = line_end + 1
    return "".join([*body, text[pos:]]), categories


def _strip_trailing_frame_line(ln):
    """对只含模板的行剥除框架模板，返回 (新行或 None, 是否有剥除)。"""
    stripped = ln.strip()
    spans = _top_template_spans(stripped)
    if not spans:
        return ln, False
    gaps, pos = [], 0
    for a, b in spans:
        gaps.append(stripped[pos:a])
        pos = b
    gaps.append(stripped[pos:])
    if any(g.strip() for g in gaps):
        return ln, False  # 行内还有模板外文字，不按纯框架行处理
    kept = []
    removed = False
    for a, b in spans:
        span_text = stripped[a:b]
        name = _template_span_name(span_text)
        if name and is_en_frame_name(name):
            removed = True
        else:
            kept.append(span_text)
    return ("".join(kept) if kept else None), removed


def split_en_body(en_text):
    """剥离 en 分类行、框架模板与页尾语言链接/导航区，返回正文。

    框架模板按实际模板调用边界剥离：{{Parent Tab}}{{Quote|…}} 只去 Parent Tab，
    同行的 Quote/Infobox 等内容模板绝不随行丢弃。
    """
    s, _ = split_categories(en_text)
    while True:
        s = s.lstrip()
        if not s.startswith("{{"):
            break
        spans = _top_template_spans(s)
        if not spans or spans[0][0] != 0:
            break
        a, b = spans[0]
        name = _template_span_name(s[a:b])
        if not name or not is_en_frame_name(name):
            break
        s = s[b:]
    lines = s.splitlines()
    while True:
        while lines and _is_blank_line(lines[-1]):
            lines.pop()
        if not lines:
            break
        ln = lines[-1]
        if LANGLINK_LINE.match(ln) or re.fullmatch(
            r"==\s*Navigation\s*==", ln.strip(), re.IGNORECASE
        ):
            lines.pop()
            continue
        new_ln, removed = _strip_trailing_frame_line(ln)
        if not removed:
            break
        if new_ln is None:
            lines.pop()
        else:
            lines[-1] = new_ln
    out = "\n".join(lines).strip()
    return out + "\n" if out else ""


def split_zh_frame(zh_text):
    """拆 zh 现文为 (连续页首框架模板列表, 正文, 页尾语言链接块)；内容模板归入正文。

    在有效源码（active_text 遮罩注释/nowiki 等失效块、坐标不变）上连续识别
    Init/To do/Tab 系模板：统一 Template:/模板: 前缀，允许注释穿插与同行多模板；
    Quote/Infobox 等内容模板一律归入正文。
    """
    masked = active_text(zh_text)
    head, i = [], 0
    for a, b in _top_template_spans(masked):
        if a < i:
            continue
        if masked[i:a].strip():
            break  # 框架之间出现模板外有效文字，连续页首框架结束
        name = _template_span_name(masked[a:b])
        if not name or not is_zh_frame_name(name):
            break
        head.append(zh_text[a:b])
        i = b
    lines = zh_text[i:].splitlines()
    tail = []
    j = len(lines)
    while j > 0 and (LANGLINK_LINE.match(lines[j - 1]) or not lines[j - 1].strip()):
        if LANGLINK_LINE.match(lines[j - 1]):
            tail.insert(0, lines[j - 1])
        j -= 1
    return head, "\n".join(lines[:j]).strip(), tail


LANGLINK_ANY_LINE = re.compile(r"(?m)^\[\[[a-z][a-z-]*:[^\]\n]*\]\][ \t]*\n?")


def has_meaningful_body(text):
    """去标记/分类/语言链接/页首框架并遮蔽注释与 nowiki 等失效块后仍有内容。

    Quote、Infobox 等内容模板算正文；纯 HTML 注释或 nowiki 示例不算正文。
    """
    stripped = MARKER_RE.sub("", text)
    stripped, _ = split_categories(stripped)
    stripped = LANGLINK_ANY_LINE.sub("", stripped)
    _, body, _ = split_zh_frame(stripped)
    return bool(active_text(body).strip())


def _resolvable_link_targets(body):
    return {
        t
        for t in _link_targets(body)
        if not re.match(r"(?i)(Category|File|Image):", t)
        and not re.match(r"[a-z][a-z-]*:", t)
    }


def _wikilink_parts(text):
    """活动源码中的全部 [[...]]（含嵌套内外层）。

    返回 (target_start, target_end, has_pipe, target, nested_in_target)：
    target_start/target_end 是目标文字在原文中的坐标，不截断到内层 ]]
    也不把显示文字（或图注）里的内链吞进外层目标。
    """
    masked = active_text(text)
    stack, spans, i = [], [], 0
    while i < len(masked) - 1:
        two = masked[i : i + 2]
        if two == "[[":
            stack.append(i)
            i += 2
        elif two == "]]" and stack:
            spans.append((stack.pop(), i + 2))
            i += 2
        else:
            i += 1
    parts = []
    for start, end in sorted(spans):
        body_end = end - 2
        j, depth, pipe_at, nested_in_target = start + 2, 0, None, False
        while j < body_end:
            two = masked[j : j + 2]
            if two == "[[":
                if depth == 0 and pipe_at is None:
                    nested_in_target = True
                depth += 1
                j += 2
                continue
            if two == "]]" and depth:
                depth -= 1
                j += 2
                continue
            if masked[j] == "|" and depth == 0:
                pipe_at = j
                break
            j += 1
        t_end = pipe_at if pipe_at is not None else body_end
        parts.append(
            (
                start + 2,
                t_end,
                pipe_at is not None,
                masked[start + 2 : t_end].strip(),
                nested_in_target,
            )
        )
    return parts


def _link_targets(text):
    return {t for _, _, _, t, _ in _wikilink_parts(text) if t}


def _resolve_link_batch(batch, base_final):
    r = api(ZH_API, prop="info", titles="|".join(batch), redirects="1")
    pages = r["query"]["pages"]
    resolved = {p.get("title") for p in pages if "missing" not in p}
    # redirects=1 后 pages 里是最终目标标题；normalized 与 redirects 都是 from→to
    norm = {n["from"]: n["to"] for n in r["query"].get("normalized", [])}
    reds = {rd["from"]: rd["to"] for rd in r["query"].get("redirects", [])}
    for b in batch:
        final = norm.get(b, b)
        seen = set()
        while final in reds and final not in seen:
            seen.add(final)
            final = reds[final]
        if final in seen:
            continue  # 重定向成环不是可解析目标，即使 API 仍返回环内页面壳
        if final in resolved:
            base_final[b] = final


def _resolve_link_bases(bases):
    base_final = {}  # 裸标题 → zh 最终目标
    for i in range(0, len(bases), 50):
        _resolve_link_batch(bases[i : i + 50], base_final)
    return base_final


def resolve_links(body):
    """en 内链目标 → zh 最终目标（zh 同名页跟随重定向）。返回 (mapping, unresolved)。

    # 锚点对 API 是非法标题字符（查询会静默落空），按裸标题查询，
    命中后把锚点接回最终目标。
    """
    targets = _resolvable_link_targets(body)
    mapping, unresolved = {}, []
    bases = sorted({t.split("#", 1)[0] for t in targets})
    base_final = _resolve_link_bases(bases)
    for t in sorted(targets):
        base, sep, anchor = t.partition("#")
        if base in base_final:
            mapping[t] = base_final[base] + (sep + anchor if sep else "")
        else:
            unresolved.append(t)
    return mapping, sorted(set(unresolved))


# ---------------------------------------------------------------- en→zh 机械转换
# 本地复刻 replace.py 的应用路径（re.compile + nocase + replaceExcept 例外），
# 让 fix 表规则与 jobs 模板名映射离线作用于 en 源码——LLM 只翻 prose，
# 结构转换不靠 LLM 注意力。划分标准见 AGENTS.md「新增自动化」节。

_UF = None  # user-fixes.py 模块（lazy）
_SITE = None  # 离线 zh BaseSite（lazy，仅供本地 cosmetic 与 interwiki 例外正则）


def _uf():
    global _UF
    if _UF is None:
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "user_fixes", ROOT / "user-fixes.py"
        )
        assert spec and spec.loader
        _UF = importlib.util.module_from_spec(spec)
        _UF.__dict__["fixes"] = {}  # 正常由 pwb/pywikibot/fixes.py exec 时注入
        spec.loader.exec_module(_UF)
    return _UF


def _zh_site():
    """无网 zh BaseSite：注入本地命名空间与基础 siteinfo 元数据，不构造 APISite、不登录。

    CosmeticChangesToolkit 与 replace.py 例外正则只用本地 namespace 名称、语言代码、
    linktrail/magicwords 与 articlepath；interwiki 相关判断只按本地前缀表解析。
    family.interface 指向同一离线类，故 textlib.getLanguageLinks 经 pywikibot.Site
    取同族其他语言站点时同样命中离线实例（走 pywikibot 原生缓存，不改全局配置），
    绝不构造 APISite（避免 Link.parse_site / isInterwikiLink / userinfo 触发跨站请求）。
    """
    global _SITE
    if _SITE is None:
        from pywikibot import family as family_mod
        from pywikibot.site import BaseSite

        class _OfflineZhSite(BaseSite):
            @property
            def siteinfo(self):
                path = self.family.scriptpath(self.code) + "/wiki/$1"
                return {
                    "case": "first-letter",
                    "articlepath": path,
                    "linktrail": "/^()(.*)$/sD",
                }

            @property
            def articlepath(self):
                return self.family.scriptpath(self.code) + "/wiki/{}"

            def linktrail(self):
                return ""

            def getmagicwords(self, word):
                return [word]

            def has_extension(self, name):
                return False

            def namespace(self, index):
                return self.namespaces[index][0]

            def logged_in(self):
                return False

            def interwiki(self, prefix):
                raise KeyError(prefix)

            def local_interwiki(self, prefix):
                return False

            def isInterwikiLink(self, text):
                t = text.lstrip(":").lstrip()
                if ":" not in t:
                    return False
                prefix = t.split(":", 1)[0].strip().lower()
                return (
                    prefix not in _uf().PSEUDO_PREFIXES
                    and self.namespaces.lookup_name(prefix) is None
                )

        base_fam = family_mod.Family.load("re0")

        class _OfflineFamily(type(base_fam)):
            def interface(self, code):
                return _OfflineZhSite

        # Family.__new__ 会把子类实例重定向到父类单例；直接 object.__new__ 分配独立实例，
        # 不覆盖 mod.Family.instance，也不写 Family._families 全局注册表。
        offline_fam = object.__new__(_OfflineFamily)
        _SITE = _OfflineZhSite("zh", offline_fam)
    return _SITE


def apply_fix(text, fix):
    """复刻 replace.py：regex/nocase 编译 + inside-tags/inside 例外，逐条应用。"""
    from pywikibot import textlib

    use_regex = fix.get("regex")
    flags = re.IGNORECASE if fix.get("nocase") else 0
    exc_cfg = fix.get("exceptions", {})
    # 同 replace.py precompile_exceptions + _get_text_exceptions：inside 字符串按 flags 编译，
    # 非 regex 时先转义；拷贝新列表，不改写调用方 fix 字典。
    exceptions = list(exc_cfg.get("inside-tags", []))
    for pat in exc_cfg.get("inside", []):
        if isinstance(pat, str):
            pat = re.compile(pat if use_regex else re.escape(pat), flags)
        exceptions.append(pat)
    for old, new in fix["replacements"]:
        pattern = re.compile(old if use_regex else re.escape(old), flags)
        text = textlib.replaceExcept(text, pattern, new, exceptions, site=_zh_site())
    return text


def convert_template_names(text):
    """en 模板名 → zh 模板名（jobs.jobs._template_replacements 为唯一事实源）。"""
    from src.jobs.jobs import _template_replacements

    for old, new in _template_replacements:
        text = re.sub(rf"\{{\{{\s*{re.escape(old)}(?=\s*[|}}])", "{{" + new, text)
    return text


_TITLE_NAMESPACES = NamespacesDict(Namespace.builtin_namespaces())


def _site_title_key(title):
    """按离线站点的内置命名空间判断首字母，保留链接类型和原始锚点。"""
    base, marker, anchor = title.partition("#")
    bare = base.removeprefix(":")
    prefix, sep, rest = bare.partition(":")
    ns = _TITLE_NAMESPACES.lookup_name(prefix) if prefix and sep else None
    # 「角色:」和「Re:」均属主空间标题的一部分，冒号后不是标题首字母。
    name = wiki_text.normalize(rest if ns is not None else bare)
    return base.startswith(":"), ns.id if ns is not None else 0, name, marker + anchor


def convert_links(text, mapping):
    """en 内链目标 → zh 最终目标（resolve_links 的映射）；显示文字留给 agent 翻译。

    站点标题身份查找（空格/下划线归一、首字母大小写等价，命名空间与锚点各自保持）：
    前置 cosmetic 的 cleanUpLinks 会把 [[Meteor|meteor]] 折叠成 [[meteor]]、把
    [[Test_Page|Caption]] 写成 [[Test Page|Caption]]，而映射键是 en 原标题拼写，
    按站点标题身份回查映射；有映射一律转换到终态。
    只替换各层链接自己的目标区间，图注/显示文字里的内链同样遍历且不被截断。
    """
    by_key = {}
    for k, v in mapping.items():
        by_key.setdefault(_site_title_key(k), v)

    def lookup(target):
        if not target:
            return None
        if target in mapping:
            return mapping[target]
        return by_key.get(_site_title_key(target))

    edits = []
    for t_start, t_end, has_pipe, target, nested_in_target in _wikilink_parts(text):
        if not target or nested_in_target:
            continue
        hit = lookup(target)
        if hit is not None:
            edits.append((t_start, t_end, hit if has_pipe else f"{hit}|{target}"))
    for a, b, repl in sorted(edits, reverse=True):
        text = text[:a] + repl + text[b:]
    return text


CJK = re.compile(r"[一-鿿]")
# 合并时永不从 zh 现文带回的参数（fix:para 的删除对象，防复活）
MERGE_DROP = {"previous", "next"}


def find_infoboxes(text):
    """括号平衡提取全部 {{Infobox ...}} 块 → [(start, end, name)]。"""
    out = []
    for m in re.finditer(r"\{\{\s*(Infobox [^{}|]*?)\s*(?=[|}\n])", text):
        depth, i = 0, m.start()
        while i < len(text) - 1:
            two = text[i : i + 2]
            if two == "{{":
                depth += 1
                i += 2
            elif two == "}}":
                depth -= 1
                i += 2
                if depth == 0:
                    out.append((m.start(), i, m.group(1).strip()))
                    break
            else:
                i += 1
    return out


def _top_pipe_nesting_step(text, i, curly, square):
    """消费一个嵌套 token；非嵌套 token 返回 None。"""
    two = text[i : i + 2]
    if two == "{{":
        return curly + 1, square, i + 2
    if two == "}}" and curly > 1:
        return curly - 1, square, i + 2
    if two == "[[":
        return curly, square + 1, i + 2
    if two == "]]" and square:
        return curly, square - 1, i + 2
    return None


def split_top_pipes(text, curly):
    """按顶层 | 切分（{{ 深度 1、[[]] 深度 0 处），每片以 | 起（首片除外）。

    curly 为行首的 {{ 嵌套深度：头行（含 {{ 前缀）传 0，模板内部文本传 1。
    模板自身的收尾 }} 不在此处理（curly 只增到 2 才减，深度 1 的 }} 原样跳过）。
    """
    square = 0
    cuts = []
    i = 0
    while i < len(text):
        step = _top_pipe_nesting_step(text, i, curly, square)
        if step is not None:
            curly, square, i = step
            continue
        if text[i] == "|" and curly == 1 and square == 0:
            cuts.append(i)
        i += 1
    bounds = [0, *cuts, len(text)]
    return [text[a:b] for a, b in pairwise(bounds)]


def split_head(line):
    """切头行：{{Infobox X | a = 1 | b = 2 → ("{{Infobox X", ["| a = 1", "| b = 2"])。"""
    parts = split_top_pipes(line, 0)
    return parts[0].rstrip(), [p.rstrip() for p in parts[1:] if p.strip()]


def _tail_nesting_step(line, i, curly, square):
    """消费尾行嵌套 token；closed 表示遇到模板自身的顶层收尾。"""
    two = line[i : i + 2]
    if two == "{{":
        return curly + 1, square, i + 2, False
    if two == "}}" and square == 0:
        curly -= 1
        if curly == 0:
            return curly, square, i, True
        return curly, square, i + 2, False
    if two == "[[":
        return curly, square + 1, i + 2, False
    if two == "]]" and square:
        return curly, square - 1, i + 2, False
    return None


def split_tail(line):
    """切尾行：| a = 1 }} → (["| a = 1"], "}}")；无顶层模板收尾返回 ([], line)。"""
    curly, square = 1, 0
    i = 0
    while i < len(line) - 1:
        step = _tail_nesting_step(line, i, curly, square)
        if step is None:
            i += 1
            continue
        curly, square, i, closed = step
        if closed:
            before = line[:i].rstrip()
            params = (
                [p.rstrip() for p in split_top_pipes(before, 1) if p.strip()]
                if before
                else []
            )
            return params, line[i:]
    return [], line


_INFOBOX_TAG_RE = re.compile(r"<(/?)(gallery|tabber)\b[^>]*>", re.I)
_PARAM_NAME_RE = re.compile(r"^\|[ \t]*([^=|\n]+?)[ \t]*=")


def _infobox_top_pipes(block, close_pos):
    """信息框内部顶层 | 的位置：跳过嵌套 {{}}、[[]]、注释与 <gallery>/<tabber>。"""
    masked = active_text(block)
    pipes, curly, square, tag_depth = [], 0, 0, 0
    i = 0
    while i < close_pos:
        two = masked[i : i + 2]
        if two == "{{":
            curly += 1
            i += 2
            continue
        if two == "}}":
            if curly:
                curly -= 1
            i += 2
            continue
        if two == "[[":
            square += 1
            i += 2
            continue
        if two == "]]":
            if square:
                square -= 1
            i += 2
            continue
        if masked[i] == "<":
            tm = _INFOBOX_TAG_RE.match(masked, i)
            if tm:
                closing = bool(tm.group(1))
                self_close = tm.group(0).rstrip().endswith("/>")
                if closing:
                    tag_depth = max(0, tag_depth - 1)
                elif not self_close:
                    tag_depth += 1
                i = tm.end()
                continue
        if masked[i] == "|" and curly == 1 and square == 0 and tag_depth == 0:
            pipes.append(i)
        i += 1
    return pipes


def parse_params(block):
    """信息框块 → (头行, [(参数名小写, 原始行列表)], 尾行)；值可多行或含嵌套模板。

    单行与多行统一按顶层 | 与模板收尾 }} 切分（头/尾行内联参数一并解析），
    嵌套 {{…|…}}、[[…|…]]、<gallery> 内的 | 以及续行文本都留在所属参数值内。
    """
    end = block.rstrip()
    if not end.startswith("{{") or not end.endswith("}}"):
        return block.strip(), [], "}}"
    close_pos = len(end) - 2
    pipes = _infobox_top_pipes(end, close_pos)
    head_end = pipes[0] if pipes else close_pos
    head = end[:head_end].strip()
    tail = end[close_pos:]
    params = []
    for idx, p in enumerate(pipes):
        stop = pipes[idx + 1] if idx + 1 < len(pipes) else close_pos
        chunk = end[p:stop].strip("\r\n")
        if not chunk.strip() or chunk.strip() == "|":
            continue
        pm = _PARAM_NAME_RE.match(chunk)
        if pm:
            params.append((pm.group(1).strip().lower(), chunk.split("\n")))
        elif params:
            params[-1][1].extend(chunk.split("\n"))
    return head, params, tail


def param_value(lines):
    return "\n".join([lines[0].split("=", 1)[1], *lines[1:]]).strip()


def _droppable_infobox_param(name, is_character):
    return name in MERGE_DROP or (is_character and name == "name_ja_romaji")


def _merge_converted_params(c_params, z_map, z_image_split, is_character):
    out = []
    for name, lines in c_params:
        if _droppable_infobox_param(name, is_character) or (
            name == "image" and z_image_split
        ):
            continue
        z_lines = z_map.get(name)
        if z_lines and CJK.search(param_value(z_lines)):
            out.extend(z_lines)  # zh 已策展，保留
        else:
            out.extend(lines)
    return out


def _append_zh_only_params(out, c_params, z_params, is_character):
    c_names = {name for name, _ in c_params}
    for name, lines in z_params:
        if name not in c_names and not _droppable_infobox_param(name, is_character):
            out.extend(lines)  # zh 独有字段（isbn_ko/painter/voice_zh_* 等）


def merge_infobox(conv_block, zh_block):
    """信息框字段级合并：en 转换骨架为基，zh 策展内容保留。

    - zh 同名参数值含中文（已策展）→ 保留 zh 行；英文残留/空值 → 用 en 转换值；
    - zh 独有参数行 → 块尾保留；
    - image 守卫：zh 有 image_a/n/g/c 分媒介图库时丢弃 en 的单 image 参数；
    - MERGE_DROP 与 character 的 name_ja_romaji 不参与合并（fix:para 删除对象）。
    """
    c_head, c_params, c_tail = parse_params(conv_block)
    _, z_params, _ = parse_params(zh_block)
    z_map = dict(z_params)
    is_character = "infobox character" in c_head.lower()
    z_image_split = any(
        z_map.get(n) and param_value(z_map[n])
        for n in ("image_a", "image_n", "image_g", "image_c")
    )

    out = _merge_converted_params(c_params, z_map, z_image_split, is_character)
    _append_zh_only_params(out, c_params, z_params, is_character)
    return "\n".join([c_head, *out, c_tail])


def merge_structure(conv, zh_text):
    """conv 骨架与 zh 现文的信息框字段级合并；zh 独有的信息框整块保留在骨架顶部。"""
    z_left = {name.lower(): (s, e) for s, e, name in find_infoboxes(zh_text)}
    for s, e, name in sorted(find_infoboxes(conv), reverse=True):
        z = z_left.pop(name.lower(), None)
        if z is not None:
            conv = conv[:s] + merge_infobox(conv[s:e], zh_text[z[0] : z[1]]) + conv[e:]
    if z_left:
        # en 无对应的信息框（zh 原创结构）整块前置保留
        conv = "\n".join(zh_text[s:e] for s, e in z_left.values()) + "\n" + conv
    return conv


def cosmetic(text, title):
    """cosmetic_changes 的本地复用：与循环任务同套件同语义（标题空格/列表空格/
    空段清理等），替代自造正则。toolkit 需 Page 对象（取 site/title/namespace，
    惰性构造不拉取内容）；title 须为真实页名（cleanUpLinks 的自链接判定用）。"""
    import pywikibot
    from pywikibot.cosmetic_changes import CANCEL, CosmeticChangesToolkit

    page = pywikibot.Page(_zh_site(), title)
    out = CosmeticChangesToolkit(page, ignore=CANCEL.METHOD).change(text)
    return out or text  # 无变化时返回 False


CONVERT_FIXES = ("para", "heading", "date", "misc", "anti-ve")


def convert_en_body(body, zh_text, mapping, title):
    """en 正文 → zh 半成品骨架：模板名/参数/标题/日期/格式归一 + 内链目标替换
    + 与 zh 现文的信息框字段级合并。译名归一不在此处——主循环的 fix:translation
    对最终成稿机械兜底。"""
    conv = convert_template_names(body)
    conv = cosmetic(conv, title)  # 标题空格归一由 cleanUpSectionHeaders 承担
    fixes = _uf().user_fixes
    for name in CONVERT_FIXES:
        conv = apply_fix(conv, fixes[name])
    # History 章节名按页面类型分派：user-fixes 的 heading_char/heading_term
    # 在 wiki 侧由 -cat 限定作用域（分类由 Init 按前缀打），此处按 zh 标题前缀离线复刻
    if title.startswith("角色:"):
        conv = apply_fix(conv, fixes["heading_char"])
    elif title.startswith("术语:"):
        conv = apply_fix(conv, fixes["heading_term"])
    conv = convert_links(conv, mapping)
    return merge_structure(conv, zh_text)


def add_marker(text, marker):
    """在正文末尾（语言链接块之前）放置唯一同步标记；清除旧标记并去重。"""
    lines = MARKER_RE.sub("", text).splitlines()
    i = len(lines)
    while i > 0 and (LANGLINK_LINE.match(lines[i - 1]) or not lines[i - 1].strip()):
        i -= 1
    body = lines[:i]
    while body and not body[-1].strip():
        body.pop()
    tail = [line for line in lines[i:] if line.strip()]
    return "\n".join(body + [marker] + ([""] if tail else []) + tail) + "\n"


def _check_stamp_baseline(title, base_revid, base_text):
    live, live_revid, _ = get_page(ZH_API, title)
    if live is None or live_revid is None:
        raise StampBaselineError(f"{title} 页面不存在或已删除，拒绝打标或重建空标记页")
    if is_redirect_text(live):
        raise StampBaselineError(f"{title} 是重定向页，不打同步标记")
    if live_revid != base_revid or (
        base_text is not None and live.rstrip("\n") != base_text.rstrip("\n")
    ):
        raise StampBaselineError(
            f"{title} zh 基线已变化（期望 revid {base_revid}，当前 {live_revid}），"
            "拒绝按旧判断打同步标记"
        )
    return live


def _readback_revision(title):
    """独立读取 zh 最新修订 (content, revid, parentid)；缺失返回 (None, None, None)。

    MediaWiki 的 rvprop=ids 同时返回 revid 与 parentid；一次请求取回保证同源快照。
    """
    r = api(
        ZH_API,
        prop="revisions",
        titles=title,
        rvprop="ids|timestamp|content",
        rvslots="main",
        rvlimit="1",
    )
    pages = r.get("query", {}).get("pages") or []
    if not pages or "missing" in pages[0]:
        return None, None, None
    revs = pages[0].get("revisions") or []
    if not revs:
        return None, None, None
    rev = revs[0]
    content = (rev.get("slots") or {}).get("main", {}).get("content")
    return content, rev.get("revid"), rev.get("parentid")


@wiki_write_lock()
def stamp_page(title, revid, reason, base_revid=None, base_text=None, timestamp=None):
    """机械打同步标记（skip/auto-skip 的 wiki 写入；内容编辑走 publish/republish）。

    必须传入决策时的显式 zh 基线 base_revid（及可选 base_text）：页面须存在且非重定向，
    登录后保存前再复核基线未变，以 baserevid + nocreate=True 保存，并经独立回读核对
    正文、唯一标记与修订号一致后才返回；任一步失败都不确认。
    """
    import pywikibot

    if not isinstance(base_revid, int):
        raise StampBaselineError(
            "打标必须显式传入决策时的 zh 基线 revid，拒绝仅凭标题打标"
        )
    _check_stamp_baseline(title, base_revid, base_text)
    site = pywikibot.Site("zh", "re0")
    site.login()
    if site.user() != BOT:
        raise RuntimeError("打标账号不符")
    live = _check_stamp_baseline(title, base_revid, base_text)
    summary, final_text = _stamp_payload(revid, reason, live, timestamp or now_iso())
    page = pywikibot.Page(site, title)
    page.text = final_text
    # 标记改动读者不可见，但属低频单页编辑，与管线一致不带 bot flag
    page.save(
        summary=summary, bot=False, minor=False, baserevid=base_revid, nocreate=True
    )
    after, after_revid, after_parent = _readback_revision(title)
    markers = MARKER_RE.findall(after or "")
    if (
        after is None
        or is_redirect_text(after)
        or after.rstrip("\n") != final_text
        or len(markers) != 1
        or markers[0][0] != str(revid)
        or (
            page.latest_revision_id is not None
            and after_revid != page.latest_revision_id
        )
        or (
            after_revid != base_revid
            and (not isinstance(after_parent, int) or after_parent != base_revid)
        )
    ):
        raise PostSaveVerifyError(
            f"{title} 打标后独立回读或父修订不一致（期望父修订 {base_revid}，"
            f"实际 {after_parent}），拒绝确认并保留现场"
        )


def real_colds(titles):
    """逐页计算实际冷度（每页最近一次非 IchiSanNi 编辑的时间），与 refresh 同规则。

    rvexcludeuser 由 API 侧精确排除 bot（连编多少次都不失真）；
    无人类编辑的搬运页取创建时间。
    （rvexcludeuser 仅限单页查询，故逐页请求——调用点本就每候选一次。）
    """
    out = {}
    for t in titles:
        r = api(
            ZH_API,
            prop="revisions",
            titles=t,
            rvprop="ids|timestamp|user",
            rvexcludeuser=BOT,
            rvlimit="1",
        )
        revs = r["query"]["pages"][0].get("revisions", [])
        out[t] = revs[0]["timestamp"] if revs else creation_ts(t)
    return out


def _auto_skip_missing_en(
    title, en_title, marker_revid, zh_revid, zh_text, item, marker_time=None
) -> bool:
    """无源自动打标是否完成（完成才消费一次性强制 requeue；基线竞争暂缓返回 False）。"""
    # 无 en 源（zh 源码无 en 链接，或 en 页不存在）：revid 视为 -。
    # 复活统一走 revid 不一致——zh 原创页后来加了 en 链接、
    # 悬空链接的 en 页被创建，都是实际 revid 与标记的 - 不等
    if marker_revid == "-":
        if marker_time:
            item["cold"] = max(item["cold"], marker_time)
        return True
    reason = "en 页不存在" if en_title else "无 en 链接（zh 原创）"
    try:
        stamp_page(title, "-", reason, zh_revid, zh_text)
    except PostSaveVerifyError:
        raise  # 写后未确认（可能已落账或覆盖并发编辑）：响亮报错，不按暂缓吞掉
    except (EditConflictError, NoCreateError) as exc:
        # 站点明确拒绝（版本冲突/创建受限的删除拒绝）：已知未写入，暂缓本轮
        print(f"auto-skip 暂缓: {title}（提交被拒：{exc}）")
        return False
    except StampBaselineError as exc:
        print(f"auto-skip 暂缓: {title}（{exc}）")
        return False
    item["cold"] = max(item["cold"], now_iso())
    print(f"auto-skip: {title}（{reason}）")
    return True


def _has_substantial_body(body):
    lines = (line.strip() for line in active_text(body).splitlines())
    return any(len(line) > 20 and not line.startswith("=") for line in lines)


def _stamp_payload(revid, reason, base_text, ts):
    """打标提交的 (编辑摘要, 定稿正文)；skip 持久化打标意图与 stamp_page 共用。"""
    summary = f"{SUMMARY_PREFIX}{revid} 同步标记：{reason}"
    final_text = add_marker(base_text, f"<!-- LLM: revid {revid}; {ts} -->").rstrip(
        "\n"
    )
    return summary, final_text


def _candidate_en_source(zh_text):
    # contract en_title：只看有效源码中的 [[en:…]]（排除注释/nowiki 与 [[:en:]]），剥 # 锚点与管道
    t = en_title(zh_text)
    en_text = en_revid = None
    if t:
        en_text, en_revid, _ = get_page(
            EN_API, t
        )  # en 源默认 redirects='1' 取最终目标 revid
    return t, en_text, en_revid


def evaluate_candidate(item):
    """评估单个队列项：返回候选元组 / None（auto-skip/已同步）/ "drop"（剔出队列）。

    可能懒修复 item["cold"]。单页数据结构问题抛 CandidatePageError 供上层隔离。"""
    title = item["title"]
    zh_text, zh_revid, _ = get_page(ZH_API, title)
    if zh_text is None:
        return "drop"  # 已删除页出队（周刷自愈），不打标也不重建
    if is_redirect_text(zh_text):
        # 重定向页不是条目，不入管线——标记只落在正式条目页
        print(f"drop: {title}（重定向页，出队）")
        return "drop"
    marker = MARKER_RE.search(zh_text)
    mrev = marker.group(1) if marker else None
    en_t, en_text, en_revid = _candidate_en_source(zh_text)
    if en_text is None:
        if _auto_skip_missing_en(
            title,
            en_t,
            mrev,
            zh_revid,
            zh_text,
            item,
            marker.group(2) if marker else None,
        ):
            _requeue_remove(title)
        return None
    if is_redirect_text(en_text):
        raise CandidatePageError(f"en 源跟随重定向后仍是重定向：{en_t}")
    forced = title in _load_requeue()
    if not forced and marker is not None and mrev == str(en_revid):
        item["cold"] = max(item["cold"], marker.group(2))  # 懒修复：标记时间参与取 max
        return None  # 已同步且 en 未变化；revid 变化即自然落入处理（追更复活）
    body = split_en_body(en_text)
    if not _has_substantial_body(body):
        try:
            stamp_page(
                title, en_revid, "en 无实质内容（仅标题骨架）", zh_revid, zh_text
            )
        except PostSaveVerifyError:
            raise
        except (EditConflictError, NoCreateError) as exc:
            print(f"auto-skip 暂缓: {title}（提交被拒：{exc}）")
            return None
        except StampBaselineError as exc:
            print(f"auto-skip 暂缓: {title}（{exc}）")
            return None
        item["cold"] = max(item["cold"], now_iso())
        print(f"auto-skip: {title}（en 仅标题骨架）")
        _requeue_remove(title)
        return None
    item["cold"] = real_colds([title])[title] or item["cold"]
    return (item["cold"], title, zh_text, zh_revid, en_t, en_revid, body)


def _known_noun_hits(body):
    import translations

    hits = []
    for e in translations.ENTRIES:
        if not e.en or len(e.en) < 3:
            continue
        # 模板条目（{{Seirei}} 等字词转换模板）的 en 是普通名词，en 正文大小写不定
        # （实测小写居多），大小写不敏感匹配；专名保持精确匹配（防 Felt/felt 类误判）。
        flags = re.IGNORECASE if "{{" in e.std else 0
        if not re.search(rf"\b{re.escape(e.en)}\b", body, flags):
            continue
        hits.append((e.en, e.std))
    hits.sort(key=lambda h: (-len(h[0]), h[0].casefold(), h[0], h[1]))
    return hits


def _filter_known_noun_hits(hits, conv):
    kept = []
    surfaces = []  # 全部胜出面（含被内链跳过的），用于子面抑制
    displays = re.findall(r"\[\[[^]|]*\|([^]]*)\]\]", conv)  # 骨架内链的显示文字
    for en, name in hits:  # 长面优先：Rachins Hoffman 命中后跳过其子面 Rachins
        if any(en in s for s in surfaces):
            continue
        surfaces.append(en)
        if any(en in d for d in displays):
            continue  # en 面出现在内链显示文字中：该词已被链接覆盖，目标名 agent 可见
        kept.append((en, name))
    return kept


def known_nouns(body, conv):
    """en 正文中出现的已裁决专名（译名表 en 字段词边界匹配）→ 对照行。

    专名大小写敏感精确匹配；模板条目（std 含 `{{`，如 {{Seirei}}）的 en 是普通
    名词，en 正文大小写不定，大小写不敏感。复数/变形不展开，一页一次命中即注入，
    漏网形态由主循环 fix:translation 的 {{Seirei or Elf}} 类占位兜底。

    窄注入：只覆盖骨架内链未覆盖的词——标准名已是 conv 内链目标（[[名| 或
    [[名]]）的条目跳过，其译名 agent 从骨架直接可见，不重复注入。
    """
    hits = _known_noun_hits(body)
    kept = _filter_known_noun_hits(hits, conv)
    return sorted(f"{en} = {name}" for en, name in kept)


# ------------------------------------------------------ 未登记专名候选（prepare 注入线索）

# 大写开头词序列（允许 of/the/van 类小写连接词与 J. 类首字母缩写），
# 再减去译名表 en（整串命中或组成词全部已登记）与纯虚词——剩下的才是需要
# agent 裁决的表外专名。
# 句点仅许挂在单字母后（J.），普通词的句尾标点不进候选。
_NAME_TOKEN = r"(?:[A-Z]\.|[A-Z][A-Za-z'·-]+)"
_NAME_CONN = ("of", "the", "van", "von", "de", "der", "di", "del", "la")
_NAME_SEQ = re.compile(rf"{_NAME_TOKEN}(?: (?:{_NAME_TOKEN}|{'|'.join(_NAME_CONN)}))*")
# 句首常见虚词（小写形态）：候选的全部实词都在此列即丢弃。
# 第二段是 wiki 条目通用英文标题词与句首副词/代词（== Family == 类未归一标题、
# "Likewise" 类句首副词不应成为专名候选）。
_NAME_STOP_WORDS = """
the a an in on at as of to for with without within into onto upon from by over under
after afterward afterwards before following during however but this that these those
it its he his she her they their them we our you your i my
when while where which who whom what whose why how
because though although if then than so yet still also just only even not no yes
and or nor later earlier soon meanwhile eventually finally currently originally
initially nowadays sometimes often usually always never shortly immediately suddenly
thankfully unfortunately luckily apparently presumably actually really despite
according instead furthermore moreover nevertheless nonetheless subsequently
previously once again much more most less least many few several both neither either
each every any all some none now here there like unlike very quite rather almost
nearly already ever since until till towards toward against among between through
across around about above below behind beyond
family appearance personality history synopsis relationships relationship abilities
equipment trivia references gallery background plot development legacy etymology
powers skills weaknesses strengths quotes notes introduction overview biography
likewise similarly typically notably especially particularly generally normally
frequently occasionally rarely perhaps maybe certainly surely indeed overall anyway
regardless otherwise therefore thus hence consequently additionally supposedly
admittedly obviously clearly naturally hopefully sadly strangely interestingly
surprisingly unsurprisingly officially technically formally formerly lately recently
ultimately directly indirectly simply merely purely exactly precisely basically
literally truly probably possibly likely unlikely others other another next former
latter someone anyone everyone somebody anybody everybody something anything
everything nothing nobody nowhere somewhere anywhere everywhere
"""
_NAME_STOP = frozenset(_NAME_STOP_WORDS.split())


def _translations_en():
    """译名表全部 en 面（小写集），候选去重用。"""
    import translations

    return {e.en.lower() for e in translations.ENTRIES if e.en}


def _noun_candidate_parts(surface):
    parts = re.sub(r"(?:'s|')$", "", surface).split()
    while parts and parts[0].lower().rstrip(".") in _NAME_STOP:
        parts.pop(0)
    while parts and parts[-1] in _NAME_CONN:
        parts.pop()
    cand = " ".join(parts)
    core = cand.removeprefix("House ")
    words = [w for w in core.split() if w not in _NAME_CONN]
    return cand, core, words


def _is_unregistered_noun(cand, core, words, registered):
    alpha = sum(c.isascii() and c.isalpha() for c in core)
    if alpha < 4 or all(w.lower().rstrip(".") in _NAME_STOP for w in words):
        return False
    if cand.lower() in registered or core.lower() in registered:
        return False
    return not (
        words and all(re.sub(r"(?:'s|')$", "", w).lower() in registered for w in words)
    )


def noun_candidates(body):
    """en 正文中的未登记专名候选，升序列表。

    清洗：去所有格（'s）、剥句首虚词与句尾连接词（"As Flugel"→"Flugel"、
    "Alec of"→"Alec"）、House 前缀参与查重（House Remendis 按 Remendis
    已登记丢弃）、组成词全部已登记丢弃（Meili Portroute 按 Meili + Portroute
    已登记丢弃——姓与名分开登记，全名不构成新专名）、纯虚词序列丢弃、
    字母不足 4 个丢弃（J. K. 类孤立首字母）。
    """
    registered = _translations_en()
    cands = set()
    for m in _NAME_SEQ.finditer(body):
        cand, core, words = _noun_candidate_parts(m.group(0))
        if _is_unregistered_noun(cand, core, words, registered):
            cands.add(cand)
    return sorted(cands)


def _candidate_targets(cands, conv, mapping):
    """候选 → zh 目标页：骨架内链显示文字或 en 链目标命中（去 # 锚点）。"""
    disp2target = {d: t for t, d in re.findall(r"\[\[([^]|]+)\|([^]]*)\]\]", conv)}
    out = {}
    for c in cands:
        if c in disp2target:
            out[c] = disp2target[c].split("#", 1)[0]
        elif c in mapping:
            out[c] = mapping[c].split("#", 1)[0]
    return out


def _candidate_name_ja(targets):
    name_ja = {}  # zh 目标页批量取信息框 name_ja（20/批防响应过大，同 scan_markers）
    for i in range(0, len(targets), 20):
        r = api(
            ZH_API,
            prop="revisions",
            titles="|".join(targets[i : i + 20]),
            rvprop="content",
            rvslots="main",
        )
        for p in r["query"]["pages"]:
            if "missing" in p:
                continue
            m = re.search(
                r"name_ja\s*=\s*([^\n|]+)",
                p["revisions"][0]["slots"]["main"]["content"],
            )
            if m:
                name_ja[p["title"]] = m.group(1).strip()
    return name_ja


def _noun_search_clue(candidate):
    r = api(ZH_API, list="search", srsearch=candidate, srlimit="1", srnamespace="0")
    hits = r["query"]["search"]
    if not hits:
        return f"{candidate} → zh 搜索无命中"
    snip = re.sub(r"<[^>]+>", "", hits[0]["snippet"])
    snip = html.unescape(re.sub(r"\s+", " ", snip)).strip()[:160]
    return f"{candidate} → zh 搜索命中 {hits[0]['title']}" + (
        f"：{snip}" if snip else ""
    )


def noun_clues(body, conv, mapping):
    """未登记专名候选的 wiki 线索行：zh 目标页 name_ja / zh 搜索命中摘要。

    供 prepare 注入——agent 登记条目所需的 ja 与 wiki 既有写法证据随备料给出，
    多数页面无需再为取证单独查 wiki。
    """
    cands = noun_candidates(body)
    if not cands:
        return []
    target_of = _candidate_targets(cands, conv, mapping)
    targets = sorted(set(target_of.values()))
    name_ja = _candidate_name_ja(targets)
    lines = []
    for c in cands:
        t = target_of.get(c)
        if t:
            ja = f"，name_ja: {name_ja[t]}" if t in name_ja else ""
            lines.append(f"{c} → zh 页 {t}{ja}")
            continue
        lines.append(_noun_search_clue(c))
    return lines


def agent_rules():
    """docs/llm-translation.md 的 agent 规则小节原文（prepare 注入用）。

    小节缺失/为空是配置错误，响亮失败——否则 agent 无规则可循。
    """
    lines = RULES_DOC.read_text(encoding="utf-8").splitlines()
    for i, line in enumerate(lines):
        if line.startswith(RULES_HEADING):
            body = []
            for rest in lines[i + 1 :]:
                if rest.startswith("## "):
                    break
                body.append(rest)
            section = "\n".join(body).strip()
            if not section:
                raise RuntimeError(f"{RULES_DOC} 的「{RULES_HEADING}」小节为空")
            return section
    raise RuntimeError(f"{RULES_DOC} 缺少「{RULES_HEADING}」小节")


def _load_quarantine():
    return load_json(WORK / QUARANTINE_FILE, {}) or {}


def _save_quarantine(data):
    path = WORK / QUARANTINE_FILE
    if data:
        save_json(path, data)
    elif path.exists():
        path.unlink()


def _quarantine_add(title, reason, stage):
    q = _load_quarantine()
    q[title] = {"reason": str(reason), "stage": stage, "at": now_iso()}
    _save_quarantine(q)


def _quarantine_remove(title):
    q = _load_quarantine()
    if title in q:
        del q[title]
        _save_quarantine(q)


def _load_requeue():
    return load_json(WORK / REQUEUE_FILE, {}) or {}


def _save_requeue(data):
    path = WORK / REQUEUE_FILE
    if data:
        save_json(path, data)
    elif path.exists():
        path.unlink()


def _requeue_remove(title):
    force = _load_requeue()
    if title in force:
        del force[title]
        _save_requeue(force)


def write_work_files(best):
    """备料先全部在内存算完再落盘（meta 最后写作为完整标志），失败不留半成品 WIP。"""
    cold, title, zh_text, zh_revid, en_title, en_revid, body = best
    slug = slugify(title)
    if not slug or (WORK / f"{slug}.meta.json").exists():
        raise CandidatePageError(f"工作文件名为空或与保留的 WIP 冲突：{title}")
    mapping, unresolved = resolve_links(body)
    zh_content, _ = split_categories(zh_text)
    conv = convert_en_body(body, zh_content, mapping, title)
    nouns = known_nouns(body, conv)
    # 仅 CandidatePageError 属单页隔离；HTTP 200 MediaWiki error、网络异常与代码断言直接传播
    clues = noun_clues(body, conv, mapping)
    meta = {
        "title": title,
        "en_title": en_title,
        "en_revid": en_revid,
        "zh_revid": zh_revid,
        "cold": cold,
        "link_map": mapping,
        "unresolved_links": unresolved,
    }

    WORK.mkdir(parents=True, exist_ok=True)
    # 活动 meta 已确认不存在（上方冲突检查）：此处同名 slug.* 均为旧清场中断遗留的
    # 孤立文件（尤其旧 .new.txt），备料前清掉，避免新批次未写稿就误发上一批成稿。
    for stale in WORK.glob(f"{slug}.*"):
        if stale.is_file():
            stale.unlink()
    (WORK / f"{slug}.body.en.txt").write_text(body, encoding="utf-8")
    (WORK / f"{slug}.zh.txt").write_text(zh_text, encoding="utf-8")
    (WORK / f"{slug}.conv.txt").write_text(conv, encoding="utf-8")
    nouns_file = WORK / f"{slug}.nouns.txt"
    if nouns:
        nouns_file.write_text("\n".join(nouns) + "\n", encoding="utf-8")
    elif nouns_file.exists():
        nouns_file.unlink()
    save_json(WORK / f"{slug}.meta.json", meta)
    print(f"prepared: {title} (cold {cold[:10]}, en revid {en_revid})")
    print(f"  slug: {slug}（publish/republish/done/skip 用此名）")
    print(
        f"  conv skeleton: {len(conv)} chars（en body {len(body)} chars, "
        f"links: {len(mapping)} resolved, {len(unresolved)} unresolved）"
    )
    if unresolved:
        print(f"  未解析内链（zh 无对应页，保留 en 原名）: {', '.join(unresolved)}")
    if nouns:
        print("  已裁决专名（译文须使用）：")
        for n in nouns:
            print(f"    {n}")
    if clues:
        print("  未登记专名候选（wiki 线索，裁决与登记见 agent 规则 7）：")
        for line in clues:
            print(f"    {line}")
    # 脚本不截短两份正文；实际可用上下文由调度器和执行模型决定。
    print("===== 骨架 =====")
    print(conv)
    print("===== zh 现文 =====")
    print(zh_text)
    print("===== agent 规则 =====")
    print(agent_rules())


def _wip_revision_page(meta):
    r = api(
        ZH_API,
        prop="revisions",
        titles=meta["title"],
        rvprop="ids|user|comment|content",
        rvslots="main",
        rvlimit=(
            "20" if meta.get("pending_publish") or meta.get("pending_stamp") else "1"
        ),
    )
    pages = r.get("query", {}).get("pages") or []
    if not pages:
        raise RuntimeError(f"wip 查询未返回页面：{meta['title']}")
    return pages[0]


def _match_pending_publish(meta, revs):
    """未决稿须同时匹配写入基线、账号、内容发布摘要、源版本和正文。"""
    pending = meta.get("pending_publish")
    if not isinstance(pending, dict) or not isinstance(pending.get("sha256"), str):
        return None
    base = pending.get("base_revid")
    if not isinstance(base, int):
        return None
    for r in revs:
        rid = r.get("revid")
        summary = PIPELINE_SUMMARY.match(r.get("comment", ""))
        if (
            not isinstance(rid, int)
            or rid <= base
            or r.get("parentid") != base
            or r.get("user") != BOT
            or not summary
            or summary[1] != str(meta["en_revid"])
            or summary[2]
        ):
            continue
        content = (r.get("slots") or {}).get("main", {}).get("content")
        if not isinstance(content, str):
            continue
        digest = hashlib.sha256(content.rstrip("\n").encode("utf-8")).hexdigest()
        if digest == pending["sha256"]:
            return r
    return None


def _verify_wip_edit(slug, meta, rev, *, stamp):
    """写入和记录 published 之间可能中断；有管线摘要的编辑都须核验。"""
    try:
        if stamp:
            if meta.get("published"):
                raise ValueError("已发布内容 WIP 线上最新却是纯打标编辑")
            _verified_revision_text(meta, rev, stamp=True)
            _check_legacy_stamp_binding(slug, meta, rev)
        else:
            verify_edit(slug, meta, rev)
    except (SystemExit, ValueError) as exc:
        if isinstance(exc, SystemExit) and exc.code in (None, 0):
            raise
        return "隔离", f"管线编辑核验未通过：{exc}"
    return "收尾", "核验通过"


def _check_legacy_stamp_binding(slug, meta, rev):
    """无 pending_stamp 的旧打标记录：同样核对父修订与基线加标记后的全文。"""
    base = meta["zh_revid"]
    if rev.get("parentid") != base or not isinstance(rev.get("parentid"), int):
        raise ValueError(f"打标父修订 {rev.get('parentid')} 不符（期望 {base}）")
    zh_file = WORK / f"{slug}.zh.txt"
    if not zh_file.exists():
        raise ValueError("缺少 zh 基线文件，无法核对旧打标全文")
    content = (rev.get("slots") or {}).get("main", {}).get("content")
    matches = list(MARKER_RE.finditer(content or ""))
    if len(matches) != 1 or not isinstance(content, str):
        raise ValueError("打标正文缺少唯一同步标记")
    zh_old = zh_file.read_text(encoding="utf-8")
    expected = add_marker(zh_old, matches[0].group(0)).rstrip("\n")
    if content.rstrip("\n") != expected:
        raise ValueError("打标正文与基线加预期标记不符")


def _match_pending_stamp(pending, r):
    """未决打标必须同时满足基线、父修订、账号、精确摘要、唯一标记与全文哈希。"""
    base = pending.get("base_revid")
    rid = r.get("revid")
    if (
        not isinstance(base, int)
        or not isinstance(pending.get("sha256"), str)
        or not isinstance(pending.get("summary"), str)
        or not isinstance(rid, int)
        or rid <= base
        or r.get("parentid") != base
        or r.get("user") != BOT
        or r.get("comment") != pending["summary"]
    ):
        return False
    content = (r.get("slots") or {}).get("main", {}).get("content")
    if not isinstance(content, str) or is_redirect_text(content):
        return False
    markers = MARKER_RE.findall(content)
    if len(markers) != 1 or markers[0][0] != str(pending.get("en_revid")):
        return False
    digest = hashlib.sha256(content.rstrip("\n").encode("utf-8")).hexdigest()
    return digest == pending["sha256"]


def _pending_stamp_action(meta, revs):
    """核对未决打标；只有最新修订精确等于本次打标稿才收尾。"""
    pending = meta["pending_stamp"]
    base = pending.get("base_revid")
    rev0 = revs[0]
    if isinstance(base, int) and rev0.get("revid") == base:
        return "丢弃", "待确认打标未落账（仍为基线修订），按最新状态重备"
    matched = next((r for r in revs if _match_pending_stamp(pending, r)), None)
    if matched is None:
        return (
            "隔离",
            "存在未确认打标写入记录，线上修订的父修订/正文/摘要与打标意图不符，保留现场",
        )
    if matched["revid"] == rev0.get("revid"):
        return "收尾", "未决打标核验通过"
    return (
        "隔离",
        (
            f"未决打标已确认落账（revid {matched['revid']}），但其后又有新修订"
            f"（最新 revid {rev0.get('revid')}），保留现场核对"
        ),
    )


def _pending_publish_action(slug, meta, revs):
    """核对未决写入；再发未落账时返回 None，继续核验已确认的上一稿。"""
    rev = revs[0]
    base = meta["pending_publish"].get("base_revid")
    if meta.get("published") and rev.get("revid") == meta["published"].get("revid"):
        meta.pop("pending_publish")
        save_json(WORK / f"{slug}.meta.json", meta)
        return None
    if rev.get("revid") == meta.get("zh_revid") or (
        isinstance(base, int) and rev.get("revid") == base
    ):
        return "丢弃", "待确认写入未落账（仍为基线修订），按最新状态重备"
    matched = _match_pending_publish(meta, revs)
    if matched is None:
        # 线上已偏离基线但近期修订未匹配未决稿：状态不明，不按最后一条摘要推断未发布。
        return (
            "隔离",
            "存在未确认发布写入记录，线上修订未能确认本稿（可能写后又有编辑），保留现场",
        )
    raw = matched["slots"]["main"]["content"]
    meta["published"] = {
        "revid": matched["revid"],
        "sha256": hashlib.sha256(raw.encode("utf-8")).hexdigest(),
    }
    meta.pop("pending_publish", None)
    save_json(WORK / f"{slug}.meta.json", meta)
    if matched["revid"] == rev["revid"]:
        return _verify_wip_edit(slug, meta, rev, stamp=False)
    return (
        "隔离",
        (
            f"未决发布稿已确认落账（revid {matched['revid']}），但其后又有新修订"
            f"（最新 revid {rev['revid']}），保留现场核对"
        ),
    )


def _wip_action(slug, meta, page):
    """未发布的旧备料可丢弃；已发布或有未决写入的稿件无法核对则保留现场。"""
    published = bool(meta.get("published"))
    pending = isinstance(meta.get("pending_publish"), dict)
    pending_stamp = isinstance(meta.get("pending_stamp"), dict)
    if "missing" in page:
        if published or pending or pending_stamp:
            return "隔离", "发布后页面已删除"
        return "丢弃", "页面已删除"
    revs = page.get("revisions")
    if not revs:
        raise RuntimeError(f"wip 页面缺修订记录：{meta['title']}")
    if pending_stamp:
        return _pending_stamp_action(meta, revs)
    if pending:
        action = _pending_publish_action(slug, meta, revs)
        if action is not None:
            return action
    rev = revs[0]
    if rev["revid"] == meta["zh_revid"] and not published:
        return "丢弃", "agent 未编辑成，按最新状态重备"
    if rev.get("user") != BOT:
        if published:
            return "隔离", f"发布后最新编辑来自其他账号（{rev.get('user')}）"
        return "丢弃", "prepare 后有人类编辑，重备基线自动吸收"
    summary = PIPELINE_SUMMARY.match(rev.get("comment", ""))
    if not summary:
        if published:
            return "隔离", "发布后另有同账号非管线编辑"
        return "丢弃", "非管线编辑，agent 未编辑成，重备"
    return _verify_wip_edit(slug, meta, rev, stamp=bool(summary.group(2)))


def _resolve_wip_page(slug, meta):
    if _resume_cleanup(slug, meta):
        return
    title = meta["title"]
    q = _load_quarantine()
    if title in q:
        print(
            f"wip 隔离中: {title}（{q[title].get('reason', '已隔离')}；"
            f"恢复/重排请运行 {_requeue_cmd(title)}）"
        )
        return
    action, reason = _wip_action(slug, meta, _wip_revision_page(meta))
    if action in ("收尾", "丢弃"):
        clean_work(slug)
        print(f"wip {action}: {title}（{reason}）")
        return
    # 单页隔离、保留现场，不阻塞其他 WIP 与选页。
    _quarantine_add(title, reason, "wip")
    print(
        f"wip 异常已隔离（保留现场，不影响其他页）: {title}（{reason}）。"
        "请先核对线上最新修订与本地现场：线上仍等于 meta.published 且通过核验时可运行 done 清场；"
        f"否则人工核对后运行 {_requeue_cmd(title)} "
        "归档并按最新 zh 重备（绕过旧标记）"
    )


def resolve_wip():
    """prepare 前置：收尾可核验 WIP；发布后异常 WIP 逐页隔离，不阻塞其他页。"""
    if not WORK.exists():
        return
    for wip_meta in sorted(WORK.glob("*.meta.json")):
        slug = wip_meta.name[: -len(".meta.json")]
        meta = load_json(wip_meta, None)
        if not isinstance(meta, dict) or "title" not in meta:
            raise ValueError(f"WIP meta 格式错误：{wip_meta}")
        _resolve_wip_page(slug, meta)


def _find_best_candidate(queue, exclude=frozenset()):
    best = None  # (real_cold, title, zh_text, zh_revid, en_title, en_revid, body)
    queue_dirty = False
    dropped = []
    quarantined = _load_quarantine()
    i = 0
    while i < len(queue):
        item = queue[i]
        title = item["title"]
        if title in exclude or title in quarantined:
            i += 1
            continue
        if best and item["cold"] >= best[0]:
            break
        i += 1
        old_cold = item["cold"]
        try:
            cand = evaluate_candidate(item)
        except CandidatePageError as exc:
            _quarantine_add(title, str(exc), "evaluate")
            quarantined[title] = {"reason": str(exc)}
            _requeue_remove(title)
            print(
                f"候选评估失败已隔离: {title}（{exc}）；不打同步标记、保留证据，"
                f"恢复/重排运行 {_requeue_cmd(title)}"
            )
            continue
        if cand == "drop":
            dropped.append(title)
            _requeue_remove(title)
            queue_dirty = True
            continue
        queue_dirty |= item["cold"] != old_cold
        if cand and (best is None or cand[0] < best[0]):
            best = cand
    return best, dropped, queue_dirty


def cmd_prepare():
    queue, last = load_queue()
    if queue is None:
        sys.exit("queue.json 不存在，先跑 refresh")
    agent_rules()  # 配置缺失属系统性错误，在任何选页副作用前响亮失败
    resolve_wip()
    queue_titles = {item["title"] for item in queue}
    if deferred := sorted(_load_requeue().keys() - queue_titles):
        print(
            "强制重备延期（已退出选页范围，保留请求待重新入队）：" + "、".join(deferred)
        )

    excluded = set(_load_quarantine())
    if WORK.exists():
        for p in WORK.glob("*.meta.json"):
            m = load_json(p, None) or {}
            if m.get("title"):
                excluded.add(m["title"])  # 未清场 WIP 不重复备料、不覆盖现场

    while True:
        best, dropped, queue_dirty = _find_best_candidate(queue, exclude=excluded)
        if dropped:
            dropped_set = set(dropped)
            queue = [q for q in queue if q["title"] not in dropped_set]
        if queue_dirty or dropped:
            queue.sort(key=lambda q: q["cold"])
            save_json(QUEUE, {"items": queue, "refreshed_at": last})
        if best is None:
            q = _load_quarantine()
            print("队列已空")
            if q:
                print(
                    f"另有 {len(q)} 页处于隔离状态（requeue <准确标题|slug> 解除隔离并重排）：{', '.join(sorted(q))}"
                )
            return
        try:
            write_work_files(best)
        except CandidatePageError as exc:
            title = best[1]
            _quarantine_add(title, str(exc), "prepare")
            _requeue_remove(title)
            excluded.add(title)
            print(
                f"备料失败已隔离: {title}（{exc}）；不打同步标记，继续评估后续候选。"
                f"恢复/重排运行 {_requeue_cmd(title)}"
            )
            continue
        # 评估过但未被选中的页仍须保留强制重备请求。
        _requeue_remove(best[1])
        return


def _requeue_candidates(quarantined):
    """合并活动 WIP、隔离记录和队列，避免一个 slug 匹配到不同标题。"""
    for path in sorted(WORK.glob("*.meta.json")):
        meta = load_json(path, None) or {}
        if title := meta.get("title"):
            yield title
    yield from quarantined
    items, _ = load_queue()
    for item in items or []:
        yield item["title"]


def _requeue_title(arg):
    quarantined = _load_quarantine()
    candidates = list(dict.fromkeys(_requeue_candidates(quarantined)))
    if arg in candidates:
        return arg
    if (
        len(arg) >= 2
        and arg[0] == arg[-1]
        and arg[0] in "'\""
        and arg[1:-1] in candidates
    ):
        return arg[1:-1]
    slug_matches = sorted({t for t in candidates if slugify(t) == arg})
    if len(slug_matches) == 1:
        return slug_matches[0]
    if len(slug_matches) > 1:
        cmds = "；".join(_requeue_cmd(t) for t in slug_matches)
        sys.exit(
            f"slug {arg} 有歧义，同时对应多个标题（{', '.join(slug_matches)}），拒绝猜测；"
            f"请改用准确页面标题执行：{cmds}"
        )
    sys.exit(f"找不到可重排的 WIP、隔离记录或队列项：{arg}（可传 slug 或准确页面标题）")


def _requeue_cmd(title):
    return f"uv run python src/tools/llm_translate.py requeue {shlex.quote(title)}"


def _archive_work(title):
    slug = slugify(title)
    if (
        not slug
        or load_json(WORK / f"{slug}.meta.json", {}).get("title", title) != title
    ):
        return 0  # slug 冲突时不能归档其他标题的工作文件
    files = sorted(
        (f for f in WORK.glob(f"{slug}.*") if f.is_file()),
        key=lambda f: f.name.endswith(".meta.json"),  # meta 最后移动，中断可重试
    )
    if not files:
        return 0
    archive = WORK / ARCHIVE_DIR
    archive.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    for idx, f in enumerate(files):
        suffix = f.name[len(slug) + 1 :]
        f.replace(archive / f"{slug}.{stamp}.{idx}.{suffix}")
    return len(files)


def cmd_requeue(arg):
    """本地恢复/重排（不写 wiki）：归档活动 WIP、清隔离，并登记下次 prepare 绕过旧标记。"""
    WORK.mkdir(parents=True, exist_ok=True)
    title = _requeue_title(arg)
    archived = _archive_work(title)
    _quarantine_remove(title)
    force = _load_requeue()
    force[title] = now_iso()
    _save_requeue(force)
    print(
        f"requeue: {title}（已归档 {archived} 个旧工作文件到 work/archive、解除隔离"
        "并登记一次性强制重备；在选页范围内时绕过旧同步标记，按最新 zh 基线重备）"
    )


# ---------------------------------------------------------------- done


def cold_dur(meta):
    """冷度时长字符串（摘要用，向其他编辑者说明自动处理该页的原因）。"""
    days = (datetime.now(UTC) - datetime.fromisoformat(meta["cold"])).days
    return f"{days / 365:.1f} 年" if days >= 365 else f"{max(days // 30, 1)} 个月"


def cat_pages(cat):
    """分类的 pages 数（categoryinfo 一次查询；分类不存在时 0）。"""
    r = api(ZH_API, prop="categoryinfo", titles=cat)
    return r["query"]["pages"][0].get("categoryinfo", {}).get("pages", 0)


def backlog_stats(tagged):
    """待修撰/机翻待校对积压统计（预测本次编辑后的值：编辑必挂机翻待校对，
    现文已挂则不变；待修撰与全站总数不受本编辑影响）。"""
    todo, proof = cat_pages(CATEGORY), cat_pages(PROOFREAD_CAT)
    proof += 0 if tagged else 1
    total = api(ZH_API, meta="siteinfo", siprop="statistics")["query"]["statistics"][
        "articles"
    ]
    return (
        f"待修撰 {todo} 条占全站 {todo / max(total, 1) * 100:.1f}%，"
        f"机翻待校对 {proof} 条占待修撰 {proof / max(todo, 1) * 100:.1f}%"
    )


def execution_model() -> str:
    """只认本次 Hermes 会话主循环的实际调用，不拿默认配置或辅助任务署名。"""
    home = os.environ.get("HERMES_HOME")
    session = os.environ.get("HERMES_SESSION_ID")
    if not home or not session:
        sys.exit("无法核对翻译模型：请在生成译文的 Hermes 会话内执行")
    uri = (Path(home) / "state.db").resolve().as_uri() + "?mode=ro"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            models = db.execute(
                "SELECT DISTINCT model FROM session_model_usage "
                "WHERE session_id=? AND task='' AND api_call_count>0",
                (session,),
            ).fetchall()
    except sqlite3.Error as exc:
        sys.exit(f"无法核对翻译模型：{exc}")
    if len(models) != 1:
        sys.exit("主会话模型缺失或不唯一，拒绝署名")
    model = models[0][0]
    if (
        not isinstance(model, str)
        or model == "unknown"
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:/+-]*", model)
    ):
        sys.exit("主会话模型标识无效，拒绝署名")
    return model


def std_summary(meta, tagged, model):
    """标准编辑摘要：稳定管线标识、执行模型和处理信息。

    tagged = zh 现文是否已挂机翻待校对分类（积压统计据此预测编辑后的值）。
    """
    return (
        f"{SUMMARY_PREFIX}{meta['en_revid']}"
        f"（模型：{model}；{cold_dur(meta)}无人类编辑，据 [[en:{meta['en_title']}]] 自动更新；"
        f"{backlog_stats(tagged)}）"
    )


def clean_work(slug):
    """核验或丢弃决定已完成；删除前先记清场阶段，中断后不再依赖剩余基线。"""
    path = WORK / f"{slug}.meta.json"
    meta = load_json(path, None)
    if meta and not meta.get("cleanup"):
        save_json(path, {**meta, "cleanup": True})
    for f in WORK.glob(f"{slug}.*"):
        if f != path and f.is_file():
            f.unlink(missing_ok=True)
    if meta:
        _quarantine_remove(meta["title"])
        path.unlink(missing_ok=True)


def _resume_cleanup(slug, meta):
    if not meta.get("cleanup"):
        return False
    clean_work(slug)
    print(f"wip 清场续完: {meta['title']}（未重复提交）")
    return True


def extract_templates(text):
    return {m.group(1).strip() for m in TEMPLATE_NAME.finditer(active_text(text))}


# 参数含这些精确子串（区分大小写与空格）的 To do 段才属允许清理的翻译标注；
# 文档「agent 规则」规则 2 逐字列出同一组子串，避免 agent 按宽文案删了却被 done 拒绝
TODO_FULFILLED = ("本页翻译结果不准确", "AI翻译", "由 K3 翻译自英文站，待校对润色")


def strip_todo(line):
    """页首 To do 清理：只移除含 TODO_FULFILLED 精确子串的「；」分段。

    复用顶层模板与参数分段，容忍 Template:/模板: 前缀、多行参数与尾随「；」；
    清空则还原裸 {{To do}}，其他段（包括其他 K3/AI 措辞）保留。
    """
    canon = _canon_todo_form(line, clean=True)
    return canon if canon is not None else line


def _todo_param_parts(text):
    """单个 To do 模板调用的参数值列表（不带前导 |）；非 To do 返回 None。"""
    s = text.strip()
    spans = _top_template_spans(s)
    if len(spans) != 1 or spans[0] != (0, len(s)):
        return None
    name = _template_span_name(s)
    if not name:
        return None
    bare = re.sub(r"(?i)^(?:Template|模板)\s*:\s*", "", name.strip()).strip()
    if bare.casefold() != "to do":
        return None
    parts = split_top_pipes(s, 0)
    if len(parts) == 1:
        return []
    inner = s[len(parts[0]) : len(s) - 2]
    return [piece[1:].strip() for piece in split_top_pipes(inner, 1)[1:]]


def _canon_todo_form(text, *, clean):
    """To do 的规范比较形态；clean=False 只归一布局与前缀，不替 agent 删段。"""
    params = _todo_param_parts(text)
    if params is None:
        return None
    out_params = []
    for val in params:
        segs = [
            seg.strip()
            for seg in val.split("；")
            if seg.strip() and (not clean or not any(k in seg for k in TODO_FULFILLED))
        ]
        if segs:
            out_params.append("；".join(segs))
    if not out_params:
        return "{{To do}}"
    return "{{To do|" + "|".join(out_params) + "}}"


def _canon_head_item(template_span):
    canon = _canon_todo_form(template_span, clean=False)
    return canon if canon is not None else template_span


def _verified_revision_text(meta, rev, *, stamp=False):
    if rev["revid"] == meta["zh_revid"]:
        sys.exit("zh 页自 prepare 以来无新编辑——先完成编辑再 done")
    if rev.get("user") != BOT:
        sys.exit(f"最新编辑非本账号（{rev.get('user')}）——人工编辑冲突，中止")
    want = str(meta["en_revid"])
    summary = PIPELINE_SUMMARY.match(rev.get("comment", ""))
    if not summary or summary[1] != want or bool(summary[2]) != stamp:
        sys.exit("管线摘要缺失、操作类型或 en 版本不匹配")
    markers = MARKER_RE.findall(rev["slots"]["main"]["content"])
    if len(markers) != 1 or markers[0][0] != want:
        sys.exit(
            f"同步标记缺失或不匹配（期望 <!-- LLM: revid {want}; ... -->，"
            f"实际 {[f'revid {m[0]}' for m in markers]!r}）——"
            "标记由 publish/republish 机械打（agent 不手写）："
            "首次发布用 publish，发布后修正用 republish，然后再 done"
        )
    return MARKER_RE.sub("", rev["slots"]["main"]["content"])


def _verify_frame_baselines(zh_old, new_text):
    zh_old, old_categories = split_categories(zh_old)
    new_text, new_categories = split_categories(new_text)
    old_head, old_body, old_tail = split_zh_frame(MARKER_RE.sub("", zh_old))
    new_head, new_body, new_tail = split_zh_frame(new_text)
    if not has_meaningful_body(new_text):
        sys.exit("正文为空：去除框架、分类与同步标记后没有可保留内容，拒绝 done")
    expected_head = [_canon_head_item(strip_todo(line)) for line in old_head]
    if [_canon_head_item(x) for x in new_head] != expected_head:
        sys.exit("页首模板块被改动（唯一允许的改动是按规则清理 To do 的翻译类标注）")
    if new_tail != old_tail:
        sys.exit("语言链接尾块被改动（目标、数量与顺序必须与 prepare 基线逐字一致）")
    if [line for _, line in new_categories] != publication_categories(old_categories):
        sys.exit("分类与 zh 基线不符（保留原行、排序键和顺序，机翻待校对恰一条）")
    return old_body, new_body


def _classify_link(target):
    if re.match(r"(?i)Category:", target):
        return "cat"
    if re.match(r"(?i)(File|Image):", target):
        return "file"
    if re.match(r"[a-z][a-z-]*:", target):
        return "lang"
    return "page"


def _links_of_kind(links, kind):
    return {t for t in links if _classify_link(t) == kind}


def _verify_link_baselines(old_body, new_body, conv, meta):
    old_links, conv_links = _link_targets(old_body), _link_targets(conv)
    allowed = {
        "cat": _links_of_kind(old_links, "cat") | {PROOFREAD_CAT},
        "file": _links_of_kind(old_links | conv_links, "file"),
        "lang": _links_of_kind(old_links, "lang"),
        "page": (
            _links_of_kind(old_links, "page")
            | set(meta["link_map"].values())
            | set(meta["unresolved_links"])
        ),
    }
    allowed_keys = {
        kind: {_site_title_key(u) for u in urls} for kind, urls in allowed.items()
    }
    new_links = _link_targets(new_body)
    bad = sorted(
        t
        for t in new_links
        if _site_title_key(t) not in allowed_keys[_classify_link(t)]
    )
    if bad:
        sys.exit("内链校验失败: " + ", ".join(bad))


def _verify_template_baselines(slug, old_body, new_body, conv):
    tpl_ok = extract_templates(conv) | extract_templates(old_body)
    # nouns.txt 注入的已裁决专名含模板值（Elf = {{Elf}} 类），译文按令使用
    # 不应被白名单拒绝（值里的 {{...}} 即合法新增模板）
    nouns_file = WORK / f"{slug}.nouns.txt"
    if nouns_file.exists():
        tpl_ok |= extract_templates(nouns_file.read_text(encoding="utf-8"))
    tpl_bad = extract_templates(new_body) - tpl_ok
    if tpl_bad:
        sys.exit(f"模板校验失败: 新增 {sorted(tpl_bad)}")


def _verify_content_baselines(slug, meta, zh_old, new_text, conv):
    """无需线上状态的正文/页首/分类/内链/模板校验；publish 保存前与 done 共用。"""
    old_body, new_body = _verify_frame_baselines(zh_old, new_text)
    _verify_link_baselines(old_body, new_body, conv, meta)
    _verify_template_baselines(slug, old_body, new_body, conv)


def verify_edit(slug, meta, rev=None):
    """done 的机械核验（cmd_done 与 prepare 的 wip 收尾共用）；不过即响亮退出。

    核验（均以 prepare 时的 zh 现文与 conv 骨架为基线）：
    - 最新编辑是本账号的管线内容发布，摘要和唯一标记都指向备料 en 版本；
    - 去除同步标记、分类与真正页首框架后仍有正文（Quote/Infobox 计为内容）；
    - 页首模板块除 To do 翻译类标注清理外逐行不变，语言链接尾块逐字不变；
    - 正文内链目标按站点标题身份（_site_title_key：空格/下划线与首字母大小写等价，
      命名空间与锚点独立）在 link_map 终态值、未解析名与 zh 已有目标（文件另含 conv 骨架
      出现的）白名单内核验；
    - 模板调用不超出 conv 骨架 ∪ zh 现文 ∪ nouns.txt 注入专名模板值的白名单；
    - 分类行与 zh 基线一致，机翻待校对恰一条（人类校对后手动摘除）。
    """
    if rev is None:
        p = _wip_revision_page(meta)
        if "missing" in p or not p.get("revisions"):
            sys.exit("done 核验失败：页面不存在或缺最新修订")
        rev = p["revisions"][0]
    if meta.get("pending_stamp"):
        sys.exit("存在未确认的打标写入记录，不能用 done 清场；请先运行 prepare 核对")
    if meta.get("pending_publish") and not _match_pending_publish(meta, [rev]):
        sys.exit("未决稿与修订、父修订或管线身份不符，拒绝清场，请核对后 requeue")
    raw_text = rev["slots"]["main"]["content"]
    published = meta.get("published")
    if (
        isinstance(published, dict)
        and isinstance(published.get("revid"), int)
        and (
            rev["revid"] != published["revid"]
            or hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            != published["sha256"]
        )
    ):
        sys.exit(
            "最新修订不是 meta 已确认的发布稿（revid 或正文哈希不符，发布后另有编辑或写后元数据未更新），"
            "拒绝 done 清场；请人工核对线上后处理，需要放弃当前现场重备时运行 requeue"
        )
    new_text = _verified_revision_text(meta, rev)
    try:
        zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
        conv = (WORK / f"{slug}.conv.txt").read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        sys.exit(
            f"缺少 WIP 基线文件（{Path(exc.filename).name}），无法核验；请核对后 requeue"
        )
    _verify_content_baselines(slug, meta, zh_old, new_text, conv)


def publication_categories(categories):
    """受管行留给 category 任务重算。这里仅补齐或去重机翻待校对。"""
    out = []
    tagged = False
    for name, line in categories:
        if f"Category:{name}" == PROOFREAD_CAT:
            if tagged:
                continue
            tagged = True
        out.append(line)
    if not tagged:
        out.append(f"[[{PROOFREAD_CAT}]]")
    return out


def finalize_new_text(new_text, en_revid, zh_old):
    """忽略成稿中的分类与标记；始终从 prepare 的 zh 基线重建分类段。"""
    stripped, _ = split_categories(MARKER_RE.sub("", new_text))
    _, categories = split_categories(zh_old)
    footer = "\n".join(publication_categories(categories))
    return add_marker(
        stripped, f"\n{footer}\n<!-- LLM: revid {en_revid}; {now_iso()} -->"
    )


def read_new_text(slug):
    new_file = WORK / f"{slug}.new.txt"
    if not new_file.exists():
        sys.exit(f"找不到 {new_file}——先把整页新源码写入该文件（不含同步标记）")
    new_text = new_file.read_text(encoding="utf-8")
    if not has_meaningful_body(new_text):
        sys.exit(f"空白成稿：{new_file} 去除框架、分类与标记后无正文，中止")
    return new_text


@wiki_write_lock()
def save_publication(slug, meta, new_text, base_revid, zh_old, live):
    """以 base_revid + nocreate 保存；保存前最后复核基线，独立回读一致后才写 published。

    摘要（含积压统计）与模型核对在最后一次基线复核之前算完，尽量缩短读后写窗口。
    同账号自我冲突可能被 MediaWiki 抑制，故不以 page.save 回执代替独立回读。
    """
    import pywikibot

    # 不提交文件尾换行，避免服务端去掉它后无法按提交原文逐字核对 republish。
    final_text = finalize_new_text(new_text, meta["en_revid"], zh_old).rstrip("\n")
    if is_redirect_text(final_text):
        sys.exit("最终成稿是重定向页（#REDIRECT），拒绝保存覆盖条目")
    # 保存前先跑与 done 同一套内容核验（定稿后文本，摘除标记再拆页首）；
    # done 仍独立回读线上最新修订再跑一次，不凭保存回执清场。
    conv_path = WORK / f"{slug}.conv.txt"
    if not conv_path.exists():
        sys.exit(f"缺少备料骨架 {conv_path.name}，无法核验成稿，拒绝保存")
    _verify_content_baselines(
        slug,
        meta,
        zh_old,
        MARKER_RE.sub("", final_text),
        conv_path.read_text(encoding="utf-8"),
    )
    model = execution_model()
    tagged = any(
        f"Category:{name}" == PROOFREAD_CAT for name, _ in split_categories(live)[1]
    )
    summary = std_summary(meta, tagged, model)
    site = pywikibot.Site("zh", "re0")
    site.login()
    if site.user() != BOT:
        raise RuntimeError("发布账号不符")
    live_now, live_now_revid, _ = get_page(ZH_API, meta["title"])
    if (
        live_now is None
        or is_redirect_text(live_now)
        or live_now_revid != base_revid
        or live_now.rstrip("\n") != live.rstrip("\n")
    ):
        sys.exit("保存前最后复核基线不一致（页面被改、删除或转为重定向），拒绝保存")
    # 保存前持久化待确认稿与基线：写后、记录 published 前中断时恢复可据此核对已写版本。
    # 预写用底层原子 write_json，最终确认仍经 save_json 落账。
    meta["pending_publish"] = {
        "base_revid": base_revid,
        "sha256": hashlib.sha256(final_text.encode("utf-8")).hexdigest(),
    }
    write_json(WORK / f"{slug}.meta.json", meta, indent=1)
    page = pywikibot.Page(site, meta["title"])
    page.text = final_text
    page.save(
        summary=summary,
        bot=False,
        minor=False,
        baserevid=base_revid,
        nocreate=True,
    )
    published_revid = page.latest_revision_id
    after, after_revid, after_parent = _readback_revision(meta["title"])
    markers = MARKER_RE.findall(after or "")
    if (
        published_revid is None
        or after is None
        or is_redirect_text(after)
        or after.rstrip("\n") != final_text
        or len(markers) != 1
        or markers[0][0] != str(meta["en_revid"])
        or after_revid != published_revid
        or (
            after_revid != base_revid
            and (not isinstance(after_parent, int) or after_parent != base_revid)
        )
    ):
        raise PostSaveVerifyError(
            f"发布后独立回读或父修订不一致（期望父修订 {base_revid}，实际 {after_parent}；"
            "可能有并发覆盖或写入未落账），拒绝记录 published，保留 WIP 现场供核对；"
            "请勿直接重跑发布，可运行 prepare 自动核对未决写入，或人工核对后运行 done / requeue"
        )
    meta["published"] = {
        "revid": published_revid,
        "sha256": hashlib.sha256(after.encode("utf-8")).hexdigest(),
    }
    meta.pop("pending_publish", None)
    save_json(WORK / f"{slug}.meta.json", meta)


def cmd_publish(slug):
    """首次发布：仅允许未发布过的 WIP，且 wiki 仍逐字等于 prepare 基线。"""
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json，先跑 prepare")
    if meta.get("cleanup"):
        sys.exit("上次清场中断，请运行 prepare 完成清理，不重复写入")
    if meta.get("published"):
        sys.exit(
            "该 WIP 已有 published 发布记录，禁止再次 publish（即使线上已人工回退到旧文）；"
            "线上仍等于已确认发布稿时用 done 核验、未漂移修正用 republish，"
            "已漂移时人工核对后运行 requeue 重排"
        )
    if meta.get("pending_publish"):
        sys.exit(
            "该 WIP 存在未确认的发布写入记录（上次保存后、记录 published 前中断或结果未确认），"
            "拒绝重投 publish；请运行 prepare 由 resolve_wip 核对恢复，线上仍为合规管线稿时"
            "可直接 done，或人工核对后运行 requeue 归档重排"
        )
    if meta.get("pending_stamp"):
        sys.exit(
            "该 WIP 存在未确认的打标写入记录，拒绝 publish；请先运行 prepare 核对恢复"
        )
    new_text = read_new_text(slug)
    live, live_revid, _ = get_page(ZH_API, meta["title"])
    zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
    if live is None:
        sys.exit(f"{meta['title']} 页面不存在（prepare 后被删除？），中止")
    if is_redirect_text(live):
        sys.exit(f"{meta['title']} 已成为重定向页，拒绝 publish 覆盖")
    if live.rstrip("\n") != zh_old.rstrip("\n"):
        sys.exit(
            "基线不一致：wiki 最新源码与 prepare 时 zh 现文不符——"
            "中止本轮（下 tick prepare 以最新状态自动重备吸收）"
        )
    save_publication(slug, meta, new_text, live_revid, zh_old, live)
    print(f"published: {meta['title']}（en revid {meta['en_revid']}，待 done 核验）")


def cmd_republish(slug):
    """受控修正：仅允许 wiki 仍等于 meta 记录的上次发布稿。"""
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json，先跑 prepare")
    if meta.get("cleanup"):
        sys.exit("上次清场中断，请运行 prepare 完成清理，不重复写入")
    if meta.get("pending_publish"):
        sys.exit(
            "上次写入未确认，拒绝 republish 重投；先运行 prepare 核对或人工核对后运行 "
            f"{_requeue_cmd(meta['title'])}"
        )
    if meta.get("pending_stamp"):
        sys.exit("存在未确认的打标写入记录，拒绝 republish；请先运行 prepare 核对恢复")
    new_text = read_new_text(slug)
    published = meta.get("published")
    if (
        not isinstance(published, dict)
        or not isinstance(published.get("revid"), int)
        or not isinstance(published.get("sha256"), str)
    ):
        sys.exit(
            "缺少有效的上次发布元数据，拒绝 republish。旧 WIP 请先运行 "
            "`done <slug>`；核验失败时保留现场核对。若需放弃当前 WIP 并按最新 zh "
            "状态重备（同时绕过页面上的旧同步标记），运行 "
            f"`{_requeue_cmd(meta['title'])}` 归档后再运行 prepare。"
        )
    live, live_revid, _ = get_page(ZH_API, meta["title"])
    if live is None:
        sys.exit(f"{meta['title']} 页面不存在（发布后被删除？），中止")
    if is_redirect_text(live):
        sys.exit(f"{meta['title']} 已成为重定向页，拒绝 republish")
    live_sha256 = hashlib.sha256(live.encode("utf-8")).hexdigest()
    if live_revid != published["revid"] or live_sha256 != published["sha256"]:
        sys.exit(
            "发布后基线漂移：wiki 的 revid 或文本已不再等于上次发布稿（含写后元数据更新前中断或他人编辑），"
            "拒绝 republish 覆盖其他编辑；保留现场并人工核对 wiki 最新修订，"
            "若需放弃当前 WIP 按最新 zh 重备，运行 "
            f"`{_requeue_cmd(meta['title'])}` 归档并重排。"
        )
    zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
    save_publication(slug, meta, new_text, live_revid, zh_old, live)
    print(f"republished: {meta['title']}（基于 revid {live_revid}，待 done 核验）")


def cmd_done(slug):
    """一页处理完成：机械核验 agent 的 wiki 编辑（verify_edit），通过即清场。"""
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json，先跑 prepare")
    if _resume_cleanup(slug, meta):
        return
    verify_edit(slug, meta)
    clean_work(slug)
    print(f"done: {meta['title']}（en revid {meta['en_revid']}）")


def cmd_skip(slug, reason):
    """无需内容编辑（en 无增量等）：机械打上同步标记（revid = prepare 时的 en 版本）。

    与 done 统一以源码标记落账——skip 同样确认了「截至此时 zh 与 en 同步」。
    仅允许未发布 WIP 且线上仍等于 prepare 基线的现存非重定向页；stamp_page 完成
    baserevid/nocreate 保存与独立回读后才清场。
    """
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json")
    if _resume_cleanup(slug, meta):
        return
    if meta.get("published"):
        sys.exit(
            "该 WIP 已有 published 发布记录，禁止 skip 绕过发布后核验；请用 done/republish"
        )
    if meta.get("pending_publish"):
        sys.exit(
            "该 WIP 存在未确认的发布写入记录，拒绝 skip 盖标；请先由 prepare 核对或人工确认后 done/requeue"
        )
    if meta.get("pending_stamp"):
        sys.exit(
            "该 WIP 存在未确认的打标写入记录，拒绝重复 skip；请先运行 prepare 核对恢复"
        )
    zh_file = WORK / f"{slug}.zh.txt"
    if not zh_file.exists():
        sys.exit(f"缺少 prepare 基线 {zh_file}，拒绝 skip")
    zh_old = zh_file.read_text(encoding="utf-8")
    base_revid = meta.get("zh_revid")
    live, live_revid, _ = get_page(ZH_API, meta["title"])
    if live is None:
        sys.exit(f"{meta['title']} 页面不存在或已删除，拒绝 skip（不重建空标记页）")
    if is_redirect_text(live):
        sys.exit(f"{meta['title']} 是重定向页，拒绝 skip 打标")
    if live_revid != base_revid or live.rstrip("\n") != zh_old.rstrip("\n"):
        sys.exit(
            "基线不一致：zh 最新源码/revid 与 prepare 基线不符，拒绝按旧判断 skip（保留 WIP）"
        )
    # 提交前持久化打标意图（操作类型、基线、en 版本、目标摘要与目标全文哈希）：
    # 服务端已保存但回包丢失等未决场景由 resolve_wip 按同一判据核对，正确落账才清场。
    ts = now_iso()
    summary, final_text = _stamp_payload(meta["en_revid"], reason, zh_old, ts)
    meta_path = WORK / f"{slug}.meta.json"
    write_json(
        meta_path,
        {
            **meta,
            "pending_stamp": {
                "op": "stamp",
                "base_revid": base_revid,
                "en_revid": meta["en_revid"],
                "sha256": hashlib.sha256(final_text.encode("utf-8")).hexdigest(),
                "summary": summary,
            },
        },
        indent=1,
    )
    try:
        stamp_page(
            meta["title"],
            meta["en_revid"],
            reason,
            base_revid,
            zh_old,
            timestamp=ts,
        )
    except PostSaveVerifyError as exc:
        # 已知回读异常并已隔离，恢复原 meta 字段，避免残留意图阻塞人工后续处理
        write_json(meta_path, meta, indent=1)
        _quarantine_add(meta["title"], str(exc), "wip")
        sys.exit(str(exc))
    except (StampBaselineError, EditConflictError, NoCreateError) as exc:
        # 保存前基线变化或站点明确冲突/删除拒绝：确定未写入，恢复原 meta，保留 WIP 可重试
        write_json(meta_path, meta, indent=1)
        sys.exit(str(exc))
    clean_work(slug)
    print(f"skipped: {meta['title']}（{reason}，en revid {meta['en_revid']}）")


def cmd_status():
    queue, last = load_queue()
    wip = sorted(p.stem.rsplit(".", 2)[0] for p in WORK.glob("*.meta.json"))
    print(f"queue: {len(queue or [])}, wip: {wip}, refreshed_at: {last}")
    q = _load_quarantine()
    force = _load_requeue()
    if q or force:
        print(f"quarantined: {sorted(q)}, requeue_pending: {sorted(force)}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "cmd",
        choices=[
            "refresh",
            "daily",
            "prepare",
            "model",
            "publish",
            "republish",
            "done",
            "skip",
            "status",
            "requeue",
            "recover",
        ],
    )
    ap.add_argument("slug", nargs="?")
    ap.add_argument("reason", nargs="?")
    args = ap.parse_args()
    if args.cmd == "refresh":
        cmd_refresh()
    elif args.cmd == "daily":
        cmd_daily()
    elif args.cmd == "prepare":
        cmd_prepare()
    elif args.cmd == "model":
        print(execution_model())
    elif args.cmd == "status":
        cmd_status()
    else:
        if not args.slug:
            ap.error(f"{args.cmd} 需要 slug 参数")
        if args.cmd == "publish":
            cmd_publish(args.slug)
        elif args.cmd == "republish":
            cmd_republish(args.slug)
        elif args.cmd == "done":
            cmd_done(args.slug)
        elif args.cmd in ("requeue", "recover"):
            cmd_requeue(args.slug)
        else:
            cmd_skip(args.slug, args.reason or "en 无增量")
