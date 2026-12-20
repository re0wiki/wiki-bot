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

from src.atomic_json import write_json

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
REDIRECT_LINE = re.compile(r"^\s*#(REDIRECT|重定向|重新導向)", re.IGNORECASE)
# 内链 / 模板提取（校验用）
WIKILINK = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]*)?\]\]")
TEMPLATE_NAME = re.compile(r"\{\{([^{}|]+)")
EN_LINK = re.compile(r"\[\[en:([^\]|]+)")
# 同步状态标记（条目源码末尾的 HTML 注释，唯一状态载体）：
# <!-- LLM: revid <N|->; <ISO 时间> -->（已同步到 en 版本 N；- 表示无 en 源）
# K3 为旧格式标记，仍识别，下次处理时原位换新
MARKER_RE = re.compile(r"<!--\s*(?:LLM|K3): revid (\d+|-); (\S+) -->")


def api(base, **params):
    params.update({"action": "query", "format": "json", "formatversion": "2"})
    for attempt in range(3):
        try:
            r = S.get(base, params=params, timeout=60).json()
            if "error" in r:
                raise RuntimeError(r["error"].get("info", r["error"]))
            time.sleep(0.2)  # Cloudflare 礼貌间隔
            return r
        except Exception as e:
            if attempt == 2:
                raise
            print(f"retry ({e})", file=sys.stderr)
            time.sleep(2)
    raise AssertionError


def get_page(base, title):
    """返回 (content, revid, timestamp)；页面不存在返回 (None, None, None)。"""
    r = api(
        base,
        prop="revisions",
        titles=title,
        rvprop="ids|timestamp|content",
        rvslots="main",
    )
    p = r["query"]["pages"][0]
    if "missing" in p:
        return None, None, None
    rev = p["revisions"][0]
    return rev["slots"]["main"]["content"], rev["revid"], rev["timestamp"]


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


def template_line_name(line):
    if not TEMPLATE_LINE.match(line):
        return None
    m = re.match(r"\{\{\s*([^{}|]+)", line)
    return m.group(1).strip() if m else None


def is_en_frame_template(line):
    """en 页首/页尾框架模板；内容模板（Quote、Infobox 等）不在剥离范围内。"""
    name = template_line_name(line)
    if name is None:
        return False
    name = name.casefold()
    return name in EN_FRAME_TEMPLATES or "navbox" in name or "navigation" in name


def is_zh_frame_template(line):
    """zh 真正的页首框架（Init/To do/Tab 系）；Quote/Infobox 等属于正文。"""
    name = template_line_name(line)
    if name is None:
        return False
    name = name.casefold()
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
    for link in wikitextparser.parse(text).wikilinks:
        ns, sep, name = link.target.partition(":")
        if not sep or ns.strip().casefold() not in {"category", "分类", "分類"}:
            continue  # [[:Category:X]] 是普通内链
        start, end = link.span
        line_end = text.find("\n", end)
        if line_end == -1:
            line_end = len(text)
        if (
            (start and text[start - 1] != "\n")
            or text[end:line_end].strip()
            or "\n" in link.string
            or link.ancestors()
        ):
            sys.exit("分类不是独立源码行，无法安全拆分，保留现场核对")
        body.append(text[pos:start])
        categories.append((name.strip(), text[start:line_end]))
        pos = line_end + 1
    return "".join([*body, text[pos:]]), categories


def _is_en_tail_line(line):
    return LANGLINK_LINE.match(line) or _is_blank_line(line)


def _is_en_frame_or_blank(line):
    return is_en_frame_template(line) or _is_blank_line(line)


def _strip_navigation_heading(lines):
    if lines and re.fullmatch(r"==\s*Navigation\s*==", lines[-1], re.IGNORECASE):
        lines.pop()
        _drop_trailing_lines(lines, _is_blank_line)


def split_en_body(en_text):
    """剥离 en 分类行、框架模板与页尾语言链接/导航区，返回正文。"""
    body, _ = split_categories(en_text)
    lines = body.splitlines()
    _drop_leading_lines(lines, _is_en_frame_or_blank)
    _drop_trailing_lines(lines, _is_en_tail_line)
    # 页尾导航区（==Navigation== + navbox 群）：navbox 全在 template-remove 清单，
    # zh 的系列导航由 Tab/* 承担，不带入
    _drop_trailing_lines(lines, _is_en_frame_or_blank)
    _strip_navigation_heading(lines)
    return "\n".join(lines).strip() + "\n"


def split_zh_frame(zh_text):
    """拆 zh 现文为 (真正页首框架, 正文, 页尾语言链接块)；内容模板归入正文。"""
    lines = zh_text.splitlines()
    head, i = [], 0
    while i < len(lines) and (is_zh_frame_template(lines[i]) or not lines[i].strip()):
        if is_zh_frame_template(lines[i]):
            head.append(lines[i])
        i += 1
    tail = []
    j = len(lines)
    while j > i and (LANGLINK_LINE.match(lines[j - 1]) or not lines[j - 1].strip()):
        if LANGLINK_LINE.match(lines[j - 1]):
            tail.insert(0, lines[j - 1])
        j -= 1
    return head, "\n".join(lines[i:j]).strip(), tail


LANGLINK_ANY_LINE = re.compile(r"(?m)^\[\[[a-z][a-z-]*:[^\]\n]*\]\][ \t]*\n?")


def has_meaningful_body(text):
    """全文去同步标记、分类、语言链接和真正页首框架后，是否仍有正文内容。"""
    stripped = MARKER_RE.sub("", text)
    stripped, _ = split_categories(stripped)
    stripped = LANGLINK_ANY_LINE.sub("", stripped)
    _, body, _ = split_zh_frame(stripped)
    return bool(body.strip())


def _resolvable_link_targets(body):
    return {
        m.group(1).strip()
        for m in WIKILINK.finditer(body)
        if not re.match(r"(?i)(Category|File|Image):", m.group(1))
        and not re.match(r"[a-z][a-z-]*:", m.group(1))
    }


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
_SITE = None  # zh site 对象（lazy，仅供 interwiki 例外正则取 family 语言列表）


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
    global _SITE
    if _SITE is None:
        import pywikibot

        _SITE = pywikibot.Site("zh", "re0")  # 惰性构造，不触网
    return _SITE


def apply_fix(text, fix):
    """复刻 replace.py：regex/nocase 编译 + inside-tags 例外，逐条应用。"""
    from pywikibot import textlib

    exceptions = fix.get("exceptions", {}).get("inside-tags", [])
    flags = re.IGNORECASE if fix.get("nocase") else 0
    for old, new in fix["replacements"]:
        pattern = re.compile(old if fix.get("regex") else re.escape(old), flags)
        text = textlib.replaceExcept(text, pattern, new, exceptions, site=_zh_site())
    return text


def convert_template_names(text):
    """en 模板名 → zh 模板名（jobs.jobs._template_replacements 为唯一事实源）。"""
    from src.jobs.jobs import _template_replacements

    for old, new in _template_replacements:
        text = re.sub(rf"\{{\{{\s*{re.escape(old)}(?=\s*[|}}])", "{{" + new, text)
    return text


def convert_links(text, mapping):
    """en 内链目标 → zh 最终目标（resolve_links 的映射）；显示文字留给 agent 翻译。

    首字母大小写回退：前置 cosmetic 的 cleanUpLinks 会把 [[Meteor|meteor]]
    折叠成 [[meteor]]（MediaWiki 首字母大小写等价、管道冗余），而映射键是
    en 原标题的大小写，直接查找会漏。
    """

    def repl(m):
        target, pipe = m.group(1).strip(), m.group(2)
        hit = mapping.get(target)
        if hit is None and target:
            for variant in (
                target[0].upper() + target[1:],
                target[0].lower() + target[1:],
            ):
                hit = mapping.get(variant)
                if hit is not None:
                    break
        if hit is not None:
            return f"[[{hit}{pipe or '|' + target}]]"
        return m.group(0)

    return re.sub(r"\[\[([^\]|]+)(\|[^\]]*)?\]\]", repl, text)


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


def parse_params(block):
    """信息框块 → (头行, [(参数名小写, 原始行列表)], 尾行)；值可多行（gallery 等）。

    粘在头/尾行的内联参数（{{Infobox X | name = ...、| modes = }}）按顶层
    | / }} 切开一并解析——zh 策展字段写在这种位置时也能被合并保留。
    """
    lines = block.split("\n")
    if len(lines) == 1:
        return lines[0], [], lines[0]
    head, head_params = split_head(lines[0])
    tail_params, tail = split_tail(lines[-1])
    params = []
    for line in [*head_params, *lines[1:-1], *tail_params]:
        pm = re.match(r"^\|[ \t]*([A-Za-z_][\w -]*?)[ \t]*=", line)
        if pm:
            params.append((pm.group(1).lower(), [line]))
        elif params:
            params[-1][1].append(line)  # 续行（含空行）归前一参数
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
    """在正文末尾（语言链接块之前）放置同步标记；已有标记则原位替换。"""
    if MARKER_RE.search(text):
        return MARKER_RE.sub(marker, text)
    lines = text.splitlines()
    i = len(lines)
    while i > 0 and (LANGLINK_LINE.match(lines[i - 1]) or not lines[i - 1].strip()):
        i -= 1
    body = lines[:i]
    while body and not body[-1].strip():
        body.pop()
    tail = [line for line in lines[i:] if line.strip()]
    return "\n".join(body + [marker] + ([""] if tail else []) + tail) + "\n"


def stamp_page(title, revid, reason):
    """机械打同步标记（skip/auto-skip 的 wiki 写入；内容编辑走 cmd_publish）。"""
    import pywikibot

    site = pywikibot.Site("zh", "re0")
    site.login()
    assert site.user() == BOT
    page = pywikibot.Page(site, title)
    text = page.text
    assert not REDIRECT_LINE.match(text), f"{title} 是重定向页，不打同步标记"
    page.text = add_marker(text, f"<!-- LLM: revid {revid}; {now_iso()} -->")
    # 标记改动读者不可见，但属低频单页编辑，与管线一致不带 bot flag
    page.save(
        summary=f"{SUMMARY_PREFIX}{revid} 同步标记：{reason}", bot=False, minor=False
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


def _auto_skip_missing_en(title, en_title, marker_revid):
    # 无 en 源（zh 源码无 en 链接，或 en 页不存在）：revid 视为 -。
    # 复活统一走 revid 不一致——zh 原创页后来加了 en 链接、
    # 悬空链接的 en 页被创建，都是实际 revid 与标记的 - 不等
    if marker_revid == "-":
        return
    reason = "en 页不存在" if en_title else "无 en 链接（zh 原创）"
    stamp_page(title, "-", reason)
    print(f"auto-skip: {title}（{reason}）")
    return


def _has_substantial_body(body):
    return any(
        len(line) > 20 and not line.startswith("=") for line in body.splitlines()
    )


def _candidate_en_source(zh_text):
    m = EN_LINK.search(zh_text)
    en_title = m.group(1).strip() if m else None
    en_text = en_revid = None
    if en_title:
        en_text, en_revid, _ = get_page(EN_API, en_title)
    return en_title, en_text, en_revid


def evaluate_candidate(item):
    """评估单个队列项：返回候选元组 / None（auto-skip/已同步）/ "drop"（剔出队列）。

    可能懒修复 item["cold"]。"""
    title = item["title"]
    zh_text, zh_revid, _ = get_page(ZH_API, title)
    if zh_text is None:
        return None
    if REDIRECT_LINE.match(zh_text):
        # 重定向页不是条目，不入管线——标记只落在正式条目页
        print(f"drop: {title}（重定向页，出队）")
        return "drop"
    marker = MARKER_RE.search(zh_text)
    mrev = marker.group(1) if marker else None
    en_title, en_text, en_revid = _candidate_en_source(zh_text)
    if en_text is None:
        return _auto_skip_missing_en(title, en_title, mrev)
    if marker is not None and mrev == str(en_revid):
        item["cold"] = max(item["cold"], marker.group(2))  # 懒修复：标记时间参与取 max
        return None  # 已同步且 en 未变化；revid 变化即自然落入处理（追更复活）
    body = split_en_body(en_text)
    if not _has_substantial_body(body):
        stamp_page(title, en_revid, "en 无实质内容（仅标题骨架）")
        print(f"auto-skip: {title}（en 仅标题骨架）")
        return None
    item["cold"] = real_colds([title])[title] or item["cold"]
    return (item["cold"], title, zh_text, zh_revid, en_title, en_revid, body)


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


def write_work_files(best):
    """把队首候选的备料写进 work 目录（en 正文 / zh 现文 / conv 骨架 / meta），并打印摘要。"""
    cold, title, zh_text, zh_revid, en_title, en_revid, body = best
    mapping, unresolved = resolve_links(body)
    zh_content, _ = split_categories(zh_text)
    conv = convert_en_body(body, zh_content, mapping, title)
    head, zh_body, tail = split_zh_frame(MARKER_RE.sub("", zh_content))

    slug = slugify(title)
    WORK.mkdir(parents=True, exist_ok=True)
    (WORK / f"{slug}.body.en.txt").write_text(body, encoding="utf-8")
    (WORK / f"{slug}.zh.txt").write_text(zh_text, encoding="utf-8")
    (WORK / f"{slug}.conv.txt").write_text(conv, encoding="utf-8")
    nouns = known_nouns(body, conv)
    if nouns:
        (WORK / f"{slug}.nouns.txt").write_text(
            "\n".join(nouns) + "\n", encoding="utf-8"
        )
    save_json(
        WORK / f"{slug}.meta.json",
        {
            "title": title,
            "en_title": en_title,
            "en_revid": en_revid,
            "zh_revid": zh_revid,
            "cold": cold,
            "head": head,
            "tail": tail,
            "zh_body_len": len(zh_body),
            "link_map": mapping,
            "unresolved_links": unresolved,
        },
    )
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
    clues = noun_clues(body, conv, mapping)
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
        rvlimit="1",
    )
    return r["query"]["pages"][0]


def _resolve_wip_page(slug, meta):
    p = _wip_revision_page(meta)
    if "missing" in p:
        clean_work(slug)
        print(f"wip 丢弃: {meta['title']}（页面已删除）")
        return
    rev = p["revisions"][0]
    summary = PIPELINE_SUMMARY.match(rev.get("comment", ""))
    if rev["revid"] == meta["zh_revid"]:
        clean_work(slug)
        print(f"wip 丢弃: {meta['title']}（agent 未编辑成，按最新状态重备）")
    elif rev.get("user") != BOT:
        clean_work(slug)
        print(f"wip 丢弃: {meta['title']}（prepare 后有人类编辑，重备基线自动吸收）")
    elif not summary:
        if meta.get("published"):
            sys.exit(f"wip 异常: {meta['title']} 发布后另有 bot 编辑，保留现场核对")
        clean_work(slug)
        print(f"wip 丢弃: {meta['title']}（非管线编辑，agent 未编辑成，重备）")
    else:
        try:
            if summary.group(2):  # skip 只打标记，不要求正文已挂机翻分类
                _verified_revision_text(meta, rev, stamp=True)
            else:
                verify_edit(slug, meta, rev)
        except SystemExit as exc:
            sys.exit(f"wip 异常: {meta['title']}（{exc}）——保留现场，人工排查")
        clean_work(slug)
        print(f"wip 收尾: {meta['title']}（核验通过）")


def resolve_wip():
    """prepare 前置：按同一份最新修订核对管线摘要、标记和成稿，失败保留现场。"""
    for wip_meta in sorted(WORK.glob("*.meta.json")):
        slug = wip_meta.stem.rsplit(".", 2)[0]
        meta = load_json(wip_meta, None)
        assert meta is not None
        _resolve_wip_page(slug, meta)


def _find_best_candidate(queue):
    best = None  # (real_cold, title, zh_text, zh_revid, en_title, en_revid, body)
    queue_dirty = False
    dropped = []
    i = 0
    while i < len(queue):
        item = queue[i]
        if best and item["cold"] >= best[0]:
            break
        i += 1
        old_cold = item["cold"]
        cand = evaluate_candidate(item)
        if cand == "drop":
            dropped.append(item["title"])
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
    resolve_wip()

    # walk：跳过已打标页；对未处理候选取实际冷度，陈旧冷度单调偏低（时间只往前走），
    # 故扫到「下一条陈旧冷度 ≥ 当前最优实际冷度」即可确定真队首；算出的实际冷度
    # 写回 queue.json 懒修复排序（每周全量 refresh 仍保留，处理分类新增等）
    best, dropped, queue_dirty = _find_best_candidate(queue)
    if dropped:
        queue = [q for q in queue if q["title"] not in dropped]
    if queue_dirty:
        queue.sort(key=lambda q: q["cold"])
        save_json(QUEUE, {"items": queue, "refreshed_at": last})
    if best is None:
        print("队列已空")
        return
    write_work_files(best)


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
    for f in WORK.glob(f"{slug}.*"):
        f.unlink()


def extract_templates(text):
    return {m.group(1).strip() for m in TEMPLATE_NAME.finditer(text)}


# 参数含这些子串的 To do 标注属翻译类（重翻/校对任务标注、K3 标注），
# 管线处理即完成、机翻标记由 Category:机翻待校对 承载 → 清理
TODO_FULFILLED = ("本页翻译结果不准确", "AI翻译", "由 K3 翻译自英文站，待校对润色")


def strip_todo(line):
    """页首 To do 清理：机翻标记由分类承载后，参数中的翻译类标注一律移除。

    按「；」分段丢弃翻译类标注段；清空则还原裸模板；
    其他参数（人工标注的无关任务）原样保留。
    """
    m = re.fullmatch(r"\{\{\s*To do\s*\|(.+)\}\}", line.strip())
    if not m:
        return line
    kept = [
        seg
        for seg in m.group(1).split("；")
        if not any(k in seg for k in TODO_FULFILLED)
    ]
    if kept == [m.group(1)]:
        return line
    if not kept:
        return "{{To do}}"
    return "{{To do|" + "；".join(kept) + "}}"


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
    if new_head != [strip_todo(line) for line in old_head]:
        sys.exit("页首模板块被改动（唯一允许的改动是按规则清理 To do 的翻译类标注）")
    if new_tail != old_tail:
        sys.exit("语言链接尾块被改动（目标、数量与顺序必须与 prepare 基线逐字一致）")
    if [line for _, line in new_categories] != publication_categories(old_categories):
        sys.exit("分类与 zh 基线不符（保留原行、排序键和顺序，机翻待校对恰一条）")
    return old_body, new_body


def _link_targets(text):
    return {m.group(1).strip() for m in WIKILINK.finditer(text)}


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
    new_links = _link_targets(new_body)
    bad = sorted(t for t in new_links if t not in allowed[_classify_link(t)])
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


def verify_edit(slug, meta, rev=None):
    """done 的机械核验（cmd_done 与 prepare 的 wip 收尾共用）；不过即响亮退出。

    核验（均以 prepare 时的 zh 现文与 conv 骨架为基线）：
    - 最新编辑是本账号的管线内容发布，摘要和唯一标记都指向备料 en 版本；
    - 去除同步标记、分类与真正页首框架后仍有正文（Quote/Infobox 计为内容）；
    - 页首模板块除 To do 翻译类标注清理外逐行不变，语言链接尾块逐字不变；
    - 正文内链目标（按 页面/文件/分类/语言链接 分类）与模板调用
      不超出 link_map ∪ 未解析名 ∪ conv 骨架 ∪ zh 现文的白名单
      （模板另含 nouns.txt 注入专名的模板值——Elf = {{Elf}} 类按令使用）；
    - 分类行与 zh 基线一致，机翻待校对恰一条（人类校对后手动摘除）。
    """
    if rev is None:
        rev = _wip_revision_page(meta)["revisions"][0]
    new_text = _verified_revision_text(meta, rev)
    zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
    conv = (WORK / f"{slug}.conv.txt").read_text(encoding="utf-8")
    old_body, new_body = _verify_frame_baselines(zh_old, new_text)
    _verify_link_baselines(old_body, new_body, conv, meta)
    _verify_template_baselines(slug, old_body, new_body, conv)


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


def save_publication(slug, meta, new_text, base_revid, zh_old, live):
    """以 base_revid 为服务端冲突基线保存，并记录实际修订与提交文本哈希。"""
    import pywikibot

    model = execution_model()
    # 不提交文件尾换行，避免服务端去掉它后无法按提交原文逐字核对 republish。
    final_text = finalize_new_text(new_text, meta["en_revid"], zh_old).rstrip("\n")
    tagged = any(
        f"Category:{name}" == PROOFREAD_CAT for name, _ in split_categories(live)[1]
    )
    site = pywikibot.Site("zh", "re0")
    site.login()
    assert site.user() == BOT, f"登录账号异常: {site.user()}"
    page = pywikibot.Page(site, meta["title"])
    page.text = final_text
    page.save(
        summary=std_summary(meta, tagged, model),
        bot=False,
        minor=False,
        baserevid=base_revid,
    )
    published_revid = page.latest_revision_id
    if published_revid is None:
        raise RuntimeError("发布保存成功但未获得实际 revid，拒绝推进发布状态")
    meta["published"] = {
        "revid": published_revid,
        "sha256": hashlib.sha256(final_text.encode("utf-8")).hexdigest(),
    }
    save_json(WORK / f"{slug}.meta.json", meta)


def cmd_publish(slug):
    """首次发布：仅允许 wiki 仍逐字等于 prepare 基线。"""
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json，先跑 prepare")
    new_text = read_new_text(slug)
    live, live_revid, _ = get_page(ZH_API, meta["title"])
    zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
    if live is None:
        sys.exit(f"{meta['title']} 页面不存在（prepare 后被删除？），中止")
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
    new_text = read_new_text(slug)
    published = meta.get("published")
    if (
        not isinstance(published, dict)
        or not isinstance(published.get("revid"), int)
        or not isinstance(published.get("sha256"), str)
    ):
        sys.exit(
            "缺少有效的上次发布元数据，拒绝 republish。旧 WIP 请先运行 "
            "`done <slug>`；核验失败时保留现场，人工核对已发布修订和分类后再决定"
            "是否备份并移出该 WIP 重新 prepare。"
        )
    live, live_revid, _ = get_page(ZH_API, meta["title"])
    if live is None:
        sys.exit(f"{meta['title']} 页面不存在（发布后被删除？），中止")
    live_sha256 = hashlib.sha256(live.encode("utf-8")).hexdigest()
    if live_revid != published["revid"] or live_sha256 != published["sha256"]:
        sys.exit(
            "发布后基线漂移：wiki 的 revid 或文本已不再等于上次发布稿，"
            "拒绝 republish 覆盖其他编辑；保留现场供核对。"
        )
    zh_old = (WORK / f"{slug}.zh.txt").read_text(encoding="utf-8")
    save_publication(slug, meta, new_text, live_revid, zh_old, live)
    print(f"republished: {meta['title']}（基于 revid {live_revid}，待 done 核验）")


def cmd_done(slug):
    """一页处理完成：机械核验 agent 的 wiki 编辑（verify_edit），通过即清场。"""
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json，先跑 prepare")
    verify_edit(slug, meta)
    clean_work(slug)
    print(f"done: {meta['title']}（en revid {meta['en_revid']}）")


def cmd_skip(slug, reason):
    """无需内容编辑（en 无增量等）：机械打上同步标记（revid = prepare 时的 en 版本）。

    与 done 统一以源码标记落账——skip 同样确认了「截至此时 zh 与 en 同步」。
    """
    meta = load_json(WORK / f"{slug}.meta.json", None)
    if meta is None:
        sys.exit(f"找不到 {slug}.meta.json")
    stamp_page(meta["title"], meta["en_revid"], reason)
    clean_work(slug)
    print(f"skipped: {meta['title']}（{reason}，en revid {meta['en_revid']}）")


def cmd_status():
    queue, last = load_queue()
    wip = sorted(p.stem.rsplit(".", 2)[0] for p in WORK.glob("*.meta.json"))
    print(f"queue: {len(queue or [])}, wip: {wip}, refreshed_at: {last}")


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
        else:
            cmd_skip(args.slug, args.reason or "en 无增量")
