"""系列导航 Tab 同步：新搬运页挂 Tab、Tab 模板补条目。

机械规则（不满足即转报告页 User:IchiSanNi/tab_sync，不猜）：
- 挂载：页面无 Tab 时，en prev/next 链上有 Tab 且 en 规范终态标题系列键
  （掩末位数字段；来源与邻居均先经 en 重定向归一，终态未确认不参与）一致的
  zh 邻居参与表决，集合全票一致才挂（空集 = 邻居也未整理，不参与表决），
  且候选模板链接集须含至少一个邻居页（同源校验）；插入页首 Init/To do 行块后。
- 补条目：锚定 en 链相邻页（即检查发起页自身）在模板中的条目行，next 插其后、
  previous 插其前。要求：来源与目标的 en 规范终态系列键一致（排除跨季/跨章
  边界及重定向跨系列；终态未确认不强插）、
  目标与锚同词干同词尾（拆分篇词尾归一后比较，目标本身不得是拆分篇）、序号
  方向与链一致、锚行全模板唯一、所在块无注释、块内有同词干数字显示条目佐证
  显示文本可推导。候选模板 = 本页所挂 Tab ∪ 两跳父页的 Tab，唯一命中才执行。
- 激活占位：Tab 模板可转置范围内整行注释包裹的占位条目（「暂未搬运」暂存写法），
  其目标经重定向归一后已是现存内容页 → 去注释并改指终态标题（显示文本保留）。
  <noinclude> 等不转置区内的链接与占位不算可见条目，也不在其中插入或激活。
- 自身条目兜底：已挂 Tab 但不在其可转置活链接集 → 以自身检查的链上邻居
  为锚、方向取反走补条目；锚定位机械不了进报告。覆盖挂载/既挂页条目无人补
  的情形（邻居检查被全量链接集的注释占位判为已覆盖、en 链缺环等）。

写入与复核约定：do_* 返回 None（或激活列表非空）仅表示目标确已在 wiki 上生效
（原本已满足，或本轮实际写入成功）；内部 _do_* 另返回是否实际写入，各 step 的
edits 只计真实保存的页/模板数（已满足计 0）。write=False 或 config.simulate 时
不写入，未写入候选一律保留在遗留项中（待激活占位单独标注「待激活」），不当作已修好。

审计逻辑复用 src/tools/series_nav_audit.py；规则与背景见
.agents/skills/series-nav-sync/SKILL.md。子页（如 小说:短篇集第14卷/梗概）
的 prev/next 由审计层从 en 主页面派生（目标加相同子页后缀），本脚本
无需特判——邻居即邻居子页，挂载/补条目规则同主页面。
"""

import re
import sys
from collections import defaultdict
from pathlib import Path

import pywikibot as pwb
from pywikibot import config

# pwb 运行时 sys.path 只有 pwb/ 与脚本目录，仓库根需手动插入（re0_nekoquote 同款）
ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.tools.series_nav_audit import (
    RE_PLACEHOLDER,
    RE_TAB_CALL,
    batch_query,
    brace_spans,
    check_splits,
    classify_checks,
    collect_checks,
    link_sets,
    load_tab_links,
    mask_non_transcluded,
    norm,
    placeholder_matches,
    redirect_map,
    scan_zh,
    self_entry_missing,
    tab_template_title,
    template_name,
    transcluded_text,
)
from src.wiki_cli import script_args, zh_site
from src.wiki_text import active_text

SUMMARY = "机器人：同步系列导航 Tab"
REPORT_PAGE = "User:IchiSanNi/tab_sync"
REPORT_SUMMARY = "机器人：更新系列导航同步报告"
# 编辑轮上限：链式收敛（挂 46 卷后 47 卷才有邻居可抄）需多轮，末轮只审不写
MAX_ROUNDS = 3

RE_INIT = re.compile(r"^\{\{Init(\|[^\n}]*)?\}\}[ \t]*$")
RE_TODO = re.compile(r"^\{\{To do(\|[^\n}]*)?\}\}[ \t]*$")
RE_LINK = re.compile(r"\[\[([^\]|#]+)")
RE_SERIAL = re.compile(r"^(.*\D)(\d+)(\D*)$")
# 条目行：|[[链接|显示]]（显示可缺省）
RE_ENTRY_LINE = re.compile(
    r"^(?P<ws>[ \t]*)\|\[\[(?P<link>[^\]|]+)(\|(?P<disp>[^\]|]*))?\]\][ \t]*$"
)
# 数字显示条目：|[[词干N词尾|N]]——相等用反向引用结构性保证
# （否则 漫画:第4章第14卷 会在 第4章 的 4 上错配）
RE_NUM_ENTRY = re.compile(
    r"^\|\[\[(?P<stem>[^\]|]*?)(?P<num>\d+)(?P<tail>[^\]|]*?)\|(?P=num)\]\][ \t]*$"
)
RE_TAB_OPEN = re.compile(r"^\s*\{\{\s*Tab\b")
RE_TAB_CLOSE = re.compile(r"^\s*\}\}")
# 自身条目兜底的方向取反：P.previous=Q ⇒ 从锚 Q 看 P 是 next
INVERT_DIRECTION = {"previous": "next", "next": "previous"}

# classify_checks 的未覆盖原因文案（同源文件内的字面量，改动需同步）
REASON_NO_TAB = "页面无 Tab"
REASON_NOT_IN_TAB = "目标不在 Tab 链接集（含两跳）"

# 拆分篇词尾（归一比较用；与 series_nav_audit.RE_SPLIT 同族）
_SPLIT_SUFFIXES = (
    "（前篇）",
    "前篇",
    "（中篇）",
    "中篇",
    "（后篇）",
    "（後篇）",
    "后篇",
    "後篇",
)


def _series_key(title: str) -> str:
    """系列键：仅掩末位数字段（条目序号），保留季/章号——跨季/跨章边界即不同键。

    全数字段掩码（骨架）会把 Season 2/3 抹成同形，丢失边界信息。
    """
    return re.sub(r"\d+(\D*)$", r"#\1", title)


def _final_series_key(final_title: str | None) -> str | None:
    """规范终态 en 标题的系列键；终态缺失/未确认返回 None（不放行写入）。"""
    return _series_key(final_title) if final_title else None


def _page_final_en(info: dict) -> str | None:
    """页面的 en 规范终态；collect_checks 已写 en_final 时以它为准（含 None）。"""
    if "en_final" in info:
        return info["en_final"] or None
    return info.get("en") or None


def _parse_serial(title: str) -> tuple[str, int, str] | None:
    """标题拆 (词干, 序号, 词尾)：序号取最后一个数字段；无数字返回 None。"""
    m = RE_SERIAL.match(title)
    if not m:
        return None
    return m.group(1), int(m.group(2)), m.group(3)


def _base_tail(tail: str) -> str:
    """词尾去拆分篇后缀（话前篇 → 话）。"""
    for s in _SPLIT_SUFFIXES:
        if tail.endswith(s):
            return tail[: -len(s)]
    return tail


def insert_tabs(source: str, tabs: list[str]) -> str | None:
    """页首 Init/To do 行块后插入 {{Tab/X}} 行；页首形态不认识返回 None。

    To do 与信息框粘连（{{To do}}{{#… 同一行）时不是独立行，锚到 Init 后。
    """
    lines = source.splitlines(keepends=True)
    masked_lines = active_text(source).splitlines(keepends=True)
    crlf = chr(13) + "\n"
    if not lines or not RE_INIT.match(masked_lines[0].rstrip(crlf)):
        return None
    pos = 1
    if pos < len(lines) and RE_TODO.match(masked_lines[pos].rstrip(crlf)):
        pos += 1
    nl = crlf if lines[pos - 1].endswith(crlf) else "\n"
    block = "".join(f"{{{{Tab/{t}}}}}{nl}" for t in tabs)
    return "".join(lines[:pos]) + block + "".join(lines[pos:])


def _check_serials(
    anchor: str, target: str, direction: str
) -> tuple[str, int, str] | None:
    """序号校验，通过返回 (锚词干, 目标序号, 目标词尾)。

    目标须与锚同系列（词干相同、词尾归一后相同）且自身非拆分篇；
    序号方向须与链一致（防 en 链回环/乱序误插）。
    """
    pa, pt = _parse_serial(anchor), _parse_serial(target)
    if not pa or not pt:
        return None
    astem, anum, atail = pa
    tstem, tnum, ttail = pt
    if tstem != astem or ttail != _base_tail(atail) or ttail != _base_tail(ttail):
        return None
    if direction == "next" and tnum <= anum or direction == "previous" and tnum >= anum:
        return None
    return astem, tnum, ttail


def _locate_direct_anchor(source: str, anchor: str):
    """唯一直接锚：返回 (bs, i_s, i_e, be, seg_start, seg_end, m)，否则 None。

    块边界按 {{ }} 栈配对（不受内层模板 }} 干扰），锚必须直接位于某个
    无注释、可转置的 {{Tab ...}} 块内（不在 {{Other}} 内层模板或 <noinclude> 等
    不可见区里、不跨已闭合块），且在可转置活跃条目行中全模板唯一。
    """
    masked = transcluded_text(source)
    a_norm = norm(anchor)
    all_count = 0
    for line in masked.splitlines():
        m = RE_ENTRY_LINE.match(line.rstrip(" \t}"))
        if m and norm(m["link"]) == a_norm:
            all_count += 1
    if all_count != 1:
        return None

    spans = brace_spans(masked)
    hits = []
    for span in spans:
        bs, i_s, i_e, be = span
        if template_name(masked, span).strip().lower() != "tab":
            continue
        if "<!--" in source[bs:be]:
            continue  # 所在块含注释（含内层 }} 之后的注释）一律不机械改
        nested = [(s, e) for (s, _, _, e) in spans if i_s <= s and e <= i_e and s != bs]
        pos = i_s
        for line in masked[i_s:i_e].splitlines(keepends=True):
            seg_start = pos
            body = line.rstrip(chr(13) + "\n")
            seg_end = seg_start + len(body)
            pos += len(line)
            m = RE_ENTRY_LINE.match(body)
            if not m or norm(m["link"]) != a_norm:
                continue
            if any(ns < seg_end and ne > seg_start for ns, ne in nested):
                continue  # 非直接锚：在内层模板里
            hits.append((bs, i_s, i_e, be, seg_start, seg_end, m))
    return hits[0] if len(hits) == 1 else None


def _has_num_proof(block_text: str, stem: str, tail: str) -> bool:
    """数字显示约定佐证：块内有同词干同词尾（归一）的数字显示条目，
    显示文本才可推导为序号（反例：OVA1|OVA1 类显示文本非序号）。
    """
    for line in block_text.splitlines():
        nm = RE_NUM_ENTRY.match(line)
        if nm and nm["stem"] == stem and _base_tail(nm["tail"]) == tail:
            return True
    return False


def _insert_entry_at(
    source: str, located, target: str, tnum: int, direction: str
) -> str | None:
    _, _, i_e, _, seg_start, seg_end, m = located
    ws = m["ws"]
    line_start = source.rfind("\n", 0, seg_start) + 1
    nl_idx = source.find("\n", seg_start)
    end_idx = nl_idx if nl_idx != -1 else len(source)
    is_crlf = nl_idx != -1 and source[nl_idx - 1 : nl_idx] == chr(13)
    tail_limit = nl_idx - 1 if is_crlf else end_idx
    line_end = nl_idx + 1 if nl_idx != -1 else len(source)
    nl = (chr(13) + "\n") if is_crlf else "\n"
    entry = f"{ws}|[[{target}|{tnum}]]"
    tail = source[seg_end:tail_limit]
    before = source[line_start:seg_start]

    if direction == "next":
        if not tail.strip(" \t") and seg_end <= i_e:
            if nl_idx != -1:
                return source[:line_end] + entry + nl + source[line_end:]
            return source[:tail_limit] + nl + entry + source[tail_limit:]
        if seg_end <= i_e < tail_limit and not source[seg_end:i_e].strip(" \t"):
            return source[:seg_end] + nl + entry + source[seg_end:]
        return None

    # previous：插到锚条目行之前（该行在锚前不能有其他内容）
    if before.strip(" \t") or seg_end > i_e:
        return None
    if not tail.strip(" \t") or (
        i_e < tail_limit and not source[seg_end:i_e].strip(" \t")
    ):
        return source[:line_start] + entry + nl + source[line_start:]
    return None


def insert_entry(source: str, anchor: str, target: str, direction: str) -> str | None:
    """锚定插入 target 条目到模板源码；无法唯一机械定位返回 None。

    规则见模块 docstring「补条目」条。direction 为 en 链方向（next/previous）。
    """
    serials = _check_serials(anchor, target, direction)
    if serials is None:
        return None
    if norm(target) in link_sets(source)[0]:
        return None  # 防重复插入（注释占位里已有目标也不重复加活条目）
    astem, tnum, ttail = serials
    located = _locate_direct_anchor(source, anchor)
    if located is None:
        return None
    _, i_s, i_e, _ = located[:4]
    if not _has_num_proof(transcluded_text(source)[i_s:i_e], astem, ttail):
        return None
    return _insert_entry_at(source, located, target, tnum, direction)


def _neighbor_tabsets(
    own_skel: str | None, checks: list[dict], pages: dict
) -> dict[str, frozenset]:
    """同系列键（按各自 en 规范终态）且有 Tab 的链上邻居及其 Tab 集合。"""
    tabsets = {}
    if not own_skel:
        return tabsets
    for c in checks:
        t = c["zh_target"]
        if t is None or not pages.get(t, {}).get("tabs"):
            continue
        if _final_series_key(_page_final_en(pages[t])) != own_skel:
            continue  # 跨季/跨章边界的邻居不投票
        tabsets[t] = frozenset(pages[t]["tabs"])
    return tabsets


def mount_candidates(
    zh_page: str, checks: list[dict], pages: dict, tab_links: dict
) -> tuple[list[str] | None, str | None]:
    """挂载候选：同系列键邻居 Tab 全票一致且链接集含邻居页，返回 (tab 列表, 原因)。"""
    own_skel = _final_series_key(_page_final_en(pages[zh_page]))
    tabsets = _neighbor_tabsets(own_skel, checks, pages)
    if not tabsets:
        return None, "en 链上无同系列键的有 Tab zh 邻居"
    distinct = set(tabsets.values())
    if len(distinct) > 1:
        detail = "；".join(f"{t} 挂 {'、'.join(sorted(s))}" for t, s in tabsets.items())
        return None, f"邻居 Tab 不一致（{detail}）"
    tabs = sorted(next(iter(distinct)))
    linkset = set().union(*(tab_links.get(t, set()) for t in tabs))
    if not any(t in linkset for t in tabsets):
        return None, f"候选模板 {'、'.join(tabs)} 的链接集不含任何邻居页"
    return tabs, None


def append_candidates(zh_page: str, pages: dict, tab_links: dict) -> list[str]:
    """补条目候选模板：本页所挂 Tab ∪ 两跳父页（本页 Tab 链接的带 Tab 页）所挂 Tab。"""
    cands = set(pages[zh_page]["tabs"])
    direct = set().union(*(tab_links.get(t, set()) for t in cands))
    for link in direct:
        info = pages.get(link)
        if info:
            cands |= info["tabs"]
    return sorted(cands)


def pick_template(
    srcs: dict[str, str], anchor: str, target: str, direction: str
) -> tuple[str | None, str | None]:
    """候选模板逐个试插，唯一命中返回 (模板名, None)，否则 (None, 原因)。"""
    hits = [
        t
        for t, src in srcs.items()
        if insert_entry(src, anchor, target, direction) is not None
    ]
    if len(hits) == 1:
        return hits[0], None
    if not hits:
        return None, "候选模板无唯一锚定位"
    return None, f"多个模板可插入: {'、'.join(hits)}"


def _can_write(write: bool) -> bool:
    """仅 write=True 且非 -simulate 模拟时才允许真实写入。"""
    return bool(write) and not getattr(config, "simulate", False)


def _save_verified(zh, page, title, text, *, summary=SUMMARY, create=False):
    """保存绑定读到的修订；只有报告页可新建，回读不符则停止本轮。"""
    options = (
        {"createonly": True}
        if create
        else {"baserevid": page.latest_revision.revid, "nocreate": True}
    )
    page.text = text
    page.save(summary=summary, bot=True, **options)
    got = pwb.Page(zh, title).text.replace("\r\n", "\n").rstrip("\n")
    if got != text.replace("\r\n", "\n").rstrip("\n"):
        raise RuntimeError(f"{title} 保存后独立回读不符，请核查")


def _do_mount(zh, title: str, tabs: list[str], write: bool) -> tuple[str | None, bool]:
    """返回 (遗留原因或 None, 是否实际写入)。原因 None 表示已满足或已写入。"""
    if not tabs:
        return "空 Tab 候选", False
    page = pwb.Page(zh, title)
    src = page.text  # 新鲜读取：扫描快照可能已被本轮写入改变
    if RE_TAB_CALL.search(active_text(src)):
        return None, False  # 活跃区已有 Tab（注释里的 {{Tab/…}} 不算）
    new = insert_tabs(src, tabs)
    if new is None:
        return "页首无独立 Init 行", False
    if not _can_write(write):
        return "挂载候选未写入（模拟/复核）", False
    pwb.info(f"{title}: 挂 {'、'.join(tabs)}")
    _save_verified(zh, page, title, new)
    return None, True


def do_mount(zh, title: str, tabs: list[str], write: bool) -> str | None:
    """给页面挂 Tab。返回 None 仅表示页面活跃区确有 Tab（原本已挂或已写入）。"""
    why, _ = _do_mount(zh, title, tabs, write)
    return why


def _do_append(
    zh, tab: str, anchor: str, target: str, direction: str, write: bool
) -> tuple[str | None, bool]:
    """返回 (遗留原因或 None, 是否实际写入)。原因 None 表示已在活链接集或已写入。"""
    full = tab_template_title(tab)
    page = pwb.Page(zh, full)
    src = page.text
    t_norm = norm(target)
    all_l, live_l = link_sets(src)
    rmap = redirect_map(zh, set(all_l) | {t_norm})
    resolved_all = {rmap.get(x, x) for x in all_l}
    resolved_live = {rmap.get(x, x) for x in live_l}
    t_final = rmap.get(t_norm, t_norm)
    if t_norm in resolved_live or t_final in resolved_live:
        return None, False  # 活链接集中已有目标（含重定向别名归终态），不重复插入
    if t_norm in resolved_all or t_final in resolved_all:
        return "目标已在注释占位等非活链接中，不重复插入、不视为已解决", False
    new = insert_entry(src, anchor, target, direction)
    if new is None:
        return "插入位无法唯一机械定位", False
    if not _can_write(write):
        return "补条目候选未写入（模拟/复核）", False
    pwb.info(f"{full}: +[[{target}]]")
    _save_verified(zh, page, full, new)
    return None, True


def do_append(
    zh, tab: str, anchor: str, target: str, direction: str, write: bool
) -> str | None:
    """给模板补条目。返回 None 仅表示 target 确已在模板活链接集（原本已在或已写入）。"""
    why, _ = _do_append(zh, tab, anchor, target, direction, write)
    return why


def _placeholder_matches(source: str) -> list[re.Match]:
    """有效整行占位注释匹配（noinclude、nowiki/pre 及 onlyinclude 体外不算）。"""
    return placeholder_matches(source)


def _plan_activation(
    source: str, live_targets: dict, redirects: dict | None = None
) -> tuple[str, list[str], list[str]]:
    """返回 (新源码, 激活的占位链接 norm 列表, 激活的终态标题列表)。

    目标终态已在活链接集（或已被同模板前序占位激活）的冗余占位保持注释不动，
    既不重复产出活条目，也不计入待激活。
    """
    masked = mask_non_transcluded(source, keep_comments=True)
    live_norms = link_sets(source)[1]
    aliases = redirects if redirects is not None else live_targets
    present = {aliases.get(link, link) for link in live_norms}
    cr = chr(13)
    out_lines, act_links, act_finals = [], [], []
    offset = 0
    for line in source.splitlines(keepends=True):
        mline = masked[offset : offset + len(line)]
        offset += len(line)
        m = RE_PLACEHOLDER.match(mline.rstrip(cr + "\n"))
        if m:
            link_n = norm(m["link"])
            final = live_targets.get(link_n)
            if final is not None and final not in present:
                c_start, c_end = m.start("entry") - 4, m.end("entry") + 3
                entry = (
                    f"|[[{final}|{m['disp']}]]"
                    if m["disp"] is not None
                    else f"|[[{final}]]"
                )
                # 只替换占位注释段（并去掉前注 <!--暂未搬运-->），保留同行的 includeonly 标签
                prefix = re.sub(r"<!--.*?-->", "", line[:c_start], flags=re.DOTALL)
                out_lines.append(prefix + entry + line[c_end:])
                present.add(final)
                act_links.append(link_n)
                act_finals.append(final)
                continue
        out_lines.append(line)
    return "".join(out_lines), act_links, act_finals


def activate_placeholders(source: str, live_targets: dict) -> tuple[str, list[str]]:
    """占位注释条目的目标已存在时激活为活条目（去注释、改指终态，显示文本保留）。

    live_targets: 占位链接（已 norm）-> 现存终态标题。返回 (新源码, 激活标题列表)。
    已有活条目或同终态重复占位只激活一次；不触碰禁用区示例、说明注释与目标不存在项。
    """
    new, _, activated = _plan_activation(source, live_targets)
    return new, activated


def activatable_targets(tab_src: dict, pages: dict, zh) -> dict:
    """目标已存在且激活非冗余的 {占位链接: 终态标题}（重定向归一后判定）。"""
    links = {
        norm(m["link"]) for src in tab_src.values() for m in _placeholder_matches(src)
    }
    if not links:
        return {}
    # 已有按钮的标题也可能是旧名，和占位一起归到终态后再按模板判重。
    aliases = {
        link
        for src in tab_src.values()
        for link in link_sets(src)[1]
        if link not in pages
    }
    resolved = redirect_map(zh, links | aliases)
    cands = {k: v for k, v in resolved.items() if k in links and v in pages}
    out = {}
    for src in tab_src.values():
        _, act_links, _ = _plan_activation(src, cands, resolved)
        for link in act_links:
            out[link] = cands[link]
    return out


def _activate_one(
    zh, tab: str, live_targets: dict, write: bool
) -> tuple[list[str], list[str]]:
    """返回 (实际已写入激活的终态标题, 仍未写入待激活的终态标题)。"""
    full = tab_template_title(tab)
    page = pwb.Page(zh, full)
    src = page.text
    if not any(norm(m["link"]) in live_targets for m in _placeholder_matches(src)):
        return [], []
    resolved = redirect_map(zh, link_sets(src)[1])
    new, _, found = _plan_activation(src, live_targets, resolved)
    if not found:
        return [], []
    if not _can_write(write):
        return [], found
    pwb.info(f"{full}: 激活占位 {'、'.join(found)}")
    _save_verified(zh, page, full, new)
    return found, []


def do_activate(zh, tab: str, live_targets: dict, write: bool) -> list[str]:
    """激活 Tab/<tab> 的占位条目。返回实际写入激活的终态标题（未写入返回空）。"""
    activated, _ = _activate_one(zh, tab, live_targets, write)
    return activated


def _activate_round(
    tab_src: dict, pages: dict, zh, write: bool
) -> tuple[int, set[str], list[str]]:
    live_targets = activatable_targets(tab_src, pages, zh)
    edits, resolved, pending_leftovers = 0, set(), []
    for full in sorted(tab_src):
        if not placeholder_matches(tab_src[full]):
            continue
        activated, still = _activate_one(zh, full, live_targets, write)
        if activated:
            edits += 1
            resolved.update(activated)
        for t in still:
            pending_leftovers.append(
                f"{full}：待激活占位目标 [[{t}]]（目标已存在但本轮未写入激活）"
            )
    return edits, resolved, pending_leftovers


def activate_step(tab_src: dict, pages: dict, zh, write: bool) -> tuple[int, set[str]]:
    """激活占位步。返回 (实际写入编辑数, 实际写入激活的终态标题集)。"""
    edits, resolved, _ = _activate_round(tab_src, pages, zh, write)
    return edits, resolved


def mount_step(mount_groups: dict, pages: dict, tab_links: dict, zh, write: bool):
    """挂载步。返回 (遗留报告项, 编辑数)。未写入候选进遗留，edits 不计未写项。"""
    leftovers: list[str] = []
    edits = 0
    for title, cs in sorted(mount_groups.items()):
        tabs, why = mount_candidates(title, cs, pages, tab_links)
        if tabs is None:
            leftovers.append(f"[[{title}]]：挂 Tab —— {why}")
            continue
        why, written = _do_mount(zh, title, tabs, write)
        if why is None:
            if written:
                edits += 1
        else:
            leftovers.append(f"[[{title}]]：挂 {'、'.join(tabs)} —— {why}")
    return leftovers, edits


def _target_already_live(zh, target: str, sources) -> bool:
    """sources（模板源码集）中是否已有 target 的活链接（重定向归一到终态）。"""
    t_norm = norm(target)
    live_sets = [link_sets(src)[1] for src in sources]
    links = set().union(*live_sets) if live_sets else set()
    rmap = redirect_map(zh, links | {t_norm}) if links else {}
    t_final = rmap.get(t_norm, t_norm)
    for ls in live_sets:
        live_final = {rmap.get(x, x) for x in ls}
        if t_norm in live_final or t_final in live_final:
            return True
    return False


def _append_entry(
    zh, c: dict, pages: dict, tab_links: dict, write: bool
) -> tuple[str | None, bool]:
    """返回 (完整遗留报告项或 None, 是否实际写入)。"""
    zh_page, target = c["zh_page"], c["zh_target"]
    label = f"[[{zh_page}]] → [[{target}]]：补条目 —— "
    src_final = (
        c["en_source_final"]
        if "en_source_final" in c
        else _page_final_en(pages[zh_page])
    )
    dst_final = c["en_target_final"] if "en_target_final" in c else c.get("en_target")
    src_key = _final_series_key(src_final)
    dst_key = _final_series_key(dst_final)
    if not src_key or not dst_key:
        return label + "en 规范终态未确认，不强插（需人工判定归属 Tab）", False
    if src_key != dst_key:
        return (
            label + "跨系列边界（en 终态标题系列键不一致），需人工判定归属 Tab",
            False,
        )
    cands = append_candidates(zh_page, pages, tab_links)
    if not cands:
        return label + "本页与父页均无 Tab", False
    contents, _, _ = batch_query(zh, {tab_template_title(t) for t in cands})
    srcs = {
        t: src
        for t in cands
        if (src := contents.get(norm(tab_template_title(t)))) is not None
    }
    tab, why = pick_template(srcs, zh_page, target, c["direction"])
    if tab is None:
        assert why is not None  # pick_template 未命中必带原因
        if _target_already_live(zh, target, srcs.values()):
            return None, False  # 同轮前序写入已把目标补入活链接集（勿因防重误判为遗留）
        return label + why, False
    why, written = _do_append(zh, tab, zh_page, target, c["direction"], write)
    if why is not None:
        pretty = tab_template_title(tab).removeprefix("Template:")
        return f"[[{zh_page}]] → [[{target}]]：补 {pretty} —— {why}", False
    return None, written


def append_entry(zh, c: dict, pages: dict, tab_links: dict, write: bool) -> str | None:
    """补单条检查目标条目。返回 None 仅表示目标已活链接在模板中，否则完整报告项。"""
    leftover, _ = _append_entry(zh, c, pages, tab_links, write)
    return leftover


def append_step(appends: list, pages: dict, tab_links: dict, zh, write: bool):
    """补条目步。返回 (遗留报告项, 编辑数, 已确认活链接的目标集)。"""
    leftovers: list[str] = []
    edits = 0
    resolved: set[str] = set()
    for c in appends:
        leftover, written = _append_entry(zh, c, pages, tab_links, write)
        if leftover is None:
            if written:
                edits += 1
            resolved.add(c["zh_target"])  # do_append None 保证目标已在活链接集
        else:
            leftovers.append(leftover)
    return leftovers, edits, resolved


def _append_self_entry(
    zh, p: str, anchors: list, zh_tabs: list, write: bool
) -> tuple[str | None, bool]:
    """返回 (遗留原因或 None, 是否实际写入)。"""
    if not anchors:
        return "无链上邻居可锚定", False
    contents, _, _ = batch_query(zh, {tab_template_title(t) for t in zh_tabs})
    srcs = {
        t: src
        for t in zh_tabs
        if (src := contents.get(norm(tab_template_title(t)))) is not None
    }
    reason = "候选模板无唯一锚定位"
    for anchor, direction in anchors:
        tab, why = pick_template(srcs, anchor, p, direction)
        if tab is None:
            assert why is not None  # pick_template 未命中必带原因
            reason = why
            continue
        why, written = _do_append(zh, tab, anchor, p, direction, write)
        if why is None:
            return None, written
        reason = why
    if _target_already_live(zh, p, srcs.values()):
        return None, False
    return reason, False


def append_self_entry(zh, p: str, anchors: list, zh_tabs: list, write: bool):
    """缺自身条目页以链上邻居为锚反向补条目。返回 None 仅表示已在活链接集。"""
    why, _ = _append_self_entry(zh, p, anchors, zh_tabs, write)
    return why


def self_entry_step(
    pages: dict, checks: list, tab_links_live: dict, resolved: set, zh, write: bool
):
    """自身条目兜底步：仅以真实活链接集判定缺失，未写入候选不跳过。

    resolved 形参仅为兼容原调用签名保留；跳过集只取确实在活链接集中的标题
    （本身就已不在 self_entry_missing 结果里），不用未写入候选充当已修好。
    """
    leftovers: list[str] = []
    edits = 0
    live_union = set().union(*tab_links_live.values()) if tab_links_live else set()
    skip = {x for x in resolved if x in live_union}
    for p in self_entry_missing(pages, tab_links_live, skip):
        own_skel = _final_series_key(_page_final_en(pages[p]))
        anchors = []
        if own_skel:
            for c in checks:
                if c["zh_page"] != p or not c["zh_target"]:
                    continue
                nt_info = pages.get(c["zh_target"]) or {}
                if _final_series_key(_page_final_en(nt_info)) != own_skel:
                    continue  # 跨季/跨系列或终态未确认的邻居不作反向锚
                anchors.append((c["zh_target"], INVERT_DIRECTION[c["direction"]]))
        why, written = _append_self_entry(
            zh, p, anchors, sorted(pages[p]["tabs"]), write
        )
        if why is None:
            if written:
                edits += 1
        else:
            leftovers.append(f"[[{p}]]：缺自身条目 —— {why}")
    return leftovers, edits


def process(
    uncovered: list,
    checks: list,
    pages: dict,
    tab_links: dict,
    tab_links_live: dict,
    tab_src: dict,
    zh,
    write: bool,
):
    """一轮的计划与执行：激活占位 → 挂载 → 补条目 → 自身条目兜底。

    返回 (遗留报告项, 实际写入编辑数)。未写入的候选（含待激活占位）均留在遗留项中。
    """
    mount_groups: dict[str, list] = defaultdict(list)
    appends = []
    for c, reason in uncovered:
        if reason == REASON_NO_TAB:
            mount_groups[c["zh_page"]].append(c)
        else:
            appends.append(c)

    edits, _, pending = _activate_round(tab_src, pages, zh, write)
    leftovers, n = mount_step(mount_groups, pages, tab_links, zh, write)
    edits += n
    items, n, _ = append_step(appends, pages, tab_links, zh, write)
    leftovers += items
    edits += n
    if _can_write(write) and edits:
        # 本轮已写入模板：重新取活链接集，按真实 wiki 状态核自身条目
        tab_links_live = load_tab_links(zh, pages)[1]
    items, n = self_entry_step(pages, checks, tab_links_live, set(), zh, write)
    edits += n
    return list(dict.fromkeys(pending + leftovers + items)), edits


def build_report(leftovers: list[str], mismatches: list) -> str:
    """报告页内容（确定性输出，无变更不触发编辑）。"""
    lines = [
        "本页由系列导航同步任务自动维护（有变更才编辑）。",
        "",
        (
            "机械可判定的挂载/补条目/占位激活按规则自动处理（同系列键邻居 Tab 全票"
            "一致才挂；锚定位唯一且显示文本可推导才补；占位注释目标已存在即激活）。"
            "以下为本轮后仍未完成项（含需人工项、待激活及未写入候选），规则见系列导航同步 SOP。"
        ),
        "",
        "== 未覆盖与未写入遗留 ==",
    ]
    lines += [f"* {item}" for item in sorted(set(leftovers))] or ["（无）"]
    lines.append("== 拆分对应失配 ==")
    if mismatches:
        for base, problems in mismatches:
            lines.append(f"* [[{base}]]")
            lines += [f"** {p}" for p in problems]
    else:
        lines.append("（无）")
    return "\n".join(lines) + "\n"


def main() -> None:
    script_args()
    zh = zh_site()
    en = pwb.Site("en", "re0")

    leftovers = []
    pages = en2zh = split_groups = None
    for round_no in range(1, MAX_ROUNDS + 2):
        simulate = bool(getattr(config, "simulate", False))
        write = round_no <= MAX_ROUNDS and not simulate
        pages, en2zh, split_groups = scan_zh(zh)
        checks = collect_checks(en, pages, en2zh)
        tab_links, tab_links_live, tab_src = load_tab_links(zh, pages)
        *_, uncovered = classify_checks(pages, checks, tab_links)
        self_missing = self_entry_missing(pages, tab_links_live)
        activatable = activatable_targets(tab_src, pages, zh)
        pwb.info(
            f"第 {round_no} 轮：未覆盖 {len(uncovered)} / 检查 {len(checks)}，"
            f"缺自身条目 {len(self_missing)}，占位可激活 {len(activatable)}"
            f"{'' if write else '（模拟/复核，只读不写入）'}"
        )
        if not uncovered and not self_missing and not activatable:
            leftovers = []
            break
        for c, reason in uncovered:
            pwb.info(
                f"  未覆盖 {c['zh_page']}: {c['direction']} "
                f"en:{c['en_target']} -> zh:{c['zh_target']}（{reason}）"
            )
        for t in self_missing:
            pwb.info(f"  缺自身条目 {t}")
        for link, final in activatable.items():
            pwb.info(f"  占位可激活 {link} -> {final}")
        leftovers, edits = process(
            uncovered,
            checks,
            pages,
            tab_links,
            tab_links_live,
            tab_src,
            zh,
            write,
        )
        pwb.info(f"第 {round_no} 轮：写入 {edits} 项，遗留 {len(leftovers)} 项")
        if simulate or not write or edits == 0:
            break

    mismatches, n_groups = check_splits(en, pages, split_groups)
    pwb.info(f"拆分对应检查：{n_groups} 组，失配 {len(mismatches)} 组")

    report = build_report(leftovers, mismatches)
    report_page = pwb.Page(zh, REPORT_PAGE)
    exists = report_page.exists()
    old = report_page.text if exists else ""
    # MediaWiki 服务端会剥掉页尾换行；归一 CRLF 并忽略末尾换行差异，避免反复保存
    canon_old = old.replace("\r\n", "\n").rstrip("\n")
    canon_report = report.replace("\r\n", "\n").rstrip("\n")
    if canon_old != canon_report:
        if getattr(config, "simulate", False):
            pwb.info(f"模拟模式：报告页 {REPORT_PAGE} 将更新（未写入）")
        else:
            _save_verified(
                zh,
                report_page,
                REPORT_PAGE,
                report,
                summary=REPORT_SUMMARY,
                create=not exists,
            )
            pwb.info(f"报告页 {REPORT_PAGE} 已更新")


if __name__ == "__main__":
    main()
