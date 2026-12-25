"""离线核对 main.py 的 fix:translation 干跑、保存和复跑日志。"""

import argparse
import ast
import importlib.util
import json
import re
import sys
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path

from pywikibot import fixes, textlib
from pywikibot.site import BaseSite

# run_job 在子进程执行前后各记录一次 argv，失败时也会写 end。
LOG = r"(?m)^\d{4}-\d\d-\d\d [\d:,]+ - src\.jobs\.run_job - INFO - "
BOUNDARY = re.compile(LOG + r"={16}(start|end)={16}$")
COMMAND = re.compile(LOG + r"(\[.*\])$")
HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
KANA = re.compile(r"[぀-ヿｦ-ﾝ]")
KEEP_MARK = re.compile(r"<!--\s*/?as-is\s*-->")
LUA_JA_ASSIGN = re.compile(r"(?<![A-Za-z0-9_.])(?:jq|jt)[ \t]*=[ \t]*", re.IGNORECASE)
LUA_LONG_OPEN = re.compile(r"\[(=*)\[")


@dataclass
class Hunk:
    header: str
    span: int
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)
    new_span: int = 1
    start: int = 0
    new_start: int = 0


# 保留段头、行序和重复行。空列表表示明确读到的未变页。
type Pages = dict[str, list[Hunk]]


def translation_job(log: str, *, applied: bool) -> list[str]:
    parts = BOUNDARY.split(log)
    selected = []
    for i in range(1, len(parts), 4):
        if parts[i] != "start" or i + 2 >= len(parts) or parts[i + 2] != "end":
            raise ValueError("任务日志分界不完整")
        lines = parts[i + 1].strip("\n").split("\n")
        first, last = COMMAND.fullmatch(lines[0]), COMMAND.fullmatch(lines[-1])
        if not first or not last or first[1] != last[1]:
            raise ValueError("任务首尾命令不匹配")
        argv = ast.literal_eval(first[1])
        if not isinstance(argv, list) or not all(isinstance(s, str) for s in argv):
            raise ValueError("任务命令格式错误")
        if argv[2:3] == ["replace"] and "-fix:translation" in argv:
            mode = "-always" if applied else "-simulate"
            if argv[3:] != ["-automaticsummary", "-fix:translation", mode]:
                raise ValueError(f"需要独立的 fix:translation {mode} 任务")
            selected.append(lines[1:-1])
    if len(selected) != 1 or selected[0].count("Script terminated successfully.") != 1:
        raise ValueError("需要且只能有一个成功结束的译名任务")
    return selected[0]


class _LogParser:
    """逐行归集单个 fix:translation 任务的页面差异、保存回执与计数。"""

    def __init__(self, *, applied: bool) -> None:
        self.applied = applied
        self.pages: Pages = {}
        self.saves: Counter[str] = Counter()
        self.simulations = 0
        self.reads: list[int] = []
        self.writes: list[int] = []
        self.changed: set[str] = set()
        self.current: str | None = None

    def feed(self, line: str) -> None:
        if line.startswith(("@@", "- ", "+ ")):
            self._diff_line(line)
        elif not self._page_boundary(line):
            self._event_line(line)

    def _diff_line(self, line: str) -> None:
        current = self.current
        if current is None:
            raise ValueError("差异缺少所属页面")
        line = line.removesuffix(" ***")
        hunks = self.pages[current]
        if line.startswith("@@"):
            self._hunk_header(current, hunks, line)
        elif not hunks:
            raise ValueError(f"{current} 缺少差异段头")
        else:
            rows = hunks[-1].old if line.startswith("- ") else hunks[-1].new
            rows.append(line[2:])

    @staticmethod
    def _hunk_header(current: str, hunks: list[Hunk], line: str) -> None:
        m = HUNK.fullmatch(line)
        if not m:
            raise ValueError(f"{current} 差异段头格式错误：{line}")
        a_span = int(m[2]) if m[2] is not None else 1
        b_span = int(m[4]) if m[4] is not None else 1
        # difflib _format_range_unified 对 0 行段用前一行行号输出 start,0。
        i1 = int(m[1]) - (1 if a_span else 0)
        j1 = int(m[3]) - (1 if b_span else 0)
        if hunks:
            _LogParser._check_hunk_gap(current, hunks[-1], i1, j1, line)
        hunks.append(
            Hunk(
                line,
                a_span,
                new_span=b_span,
                start=i1,
                new_start=j1,
            )
        )

    @staticmethod
    def _check_hunk_gap(current: str, prev: Hunk, i1: int, j1: int, line: str) -> None:
        gap_old = i1 - (prev.start + prev.span)
        gap_new = j1 - (prev.new_start + prev.new_span)
        if gap_old < 1 or gap_new < 1:
            raise ValueError(
                f"{current} 差异段行号回退或重叠：交互多次预览证据不清，"
                f"不自动丢弃旧 hunk，请用非交互干跑日志核对：{line}"
            )
        # 两个 super hunk 之间必为非空等行块，old/new 间隔长度一致。
        if gap_old != gap_new:
            raise ValueError(f"{current} 差异段间隔范围不对应：{line}")

    def _page_boundary(self, line: str) -> bool:
        # 交互确认的提示符与下一页消息可能共用一行，不在正文或标题内部找标记。
        if m := re.search(r"""Working on (['"].*['"])$""", line):
            title = ast.literal_eval(m[1])  # pywikibot 用 repr 输出标题
            current = title
        elif m := re.search(r"No changes were necessary in \[\[zh:(.+)\]\]$", line):
            title = m[1]
            current = None
        else:
            return False
        if not isinstance(title, str) or not title or title in self.pages:
            raise ValueError(f"页面无效或重复：{title!r}")
        self.pages[title] = []
        self.current = current
        if current is not None:
            self.changed.add(title)
        return True

    def _event_line(self, line: str) -> None:
        # 非差异正文里的退出/中断标记：BaseBot.run 捕获后会照常打印
        # Script terminated successfully. 且退出码为 0，不能当作完整成功。
        # 差异行（- / + 开头）已在上方分支处理，正文里的同名字符串不受影响。
        if "KeyboardInterrupt" in line or re.search(r"User quit .* bot run", line):
            raise ValueError(f"任务中断或退出：{line}")
        if line.startswith("SIMULATION:"):
            if self.applied:
                raise ValueError(f"正式日志出现模拟写回标记：{line}")
            self.simulations += 1
        if m := re.fullmatch(r"Page \[\[(.+)\]\] saved", line):
            self.saves[m[1]] += 1
            self.current = None
        elif m := re.fullmatch(r"(\d+) (read|write) operations?", line):
            (self.reads if m[2] == "read" else self.writes).append(int(m[1]))

    def finish(self) -> Pages:
        if not self.pages or self.reads != [len(self.pages)]:
            raise ValueError(f"读取页数不符：{self.reads}，解析出 {len(self.pages)} 页")
        self._validate_hunks()
        self._validate_writes()
        return self.pages

    def _validate_hunks(self) -> None:
        for title in self.changed:
            if not self.pages[title]:
                raise ValueError(f"{title} 缺少差异")
            for hunk in self.pages[title]:
                # pwb 段内隐藏的 ndiff 等行在 old/new 两侧各占一行且不显示，
                # 故两侧隐藏行数必须相等；纯删/纯插 hunk 可只有一侧可见行。
                hidden_old = hunk.span - len(hunk.old)
                hidden_new = hunk.new_span - len(hunk.new)
                if (
                    hidden_old < 0
                    or hidden_old != hidden_new
                    or not (hunk.old or hunk.new)
                ):
                    raise ValueError(f"{title} 差异行与段头范围不符：{hunk.header}")

    def _validate_writes(self) -> None:
        total_saved = sum(self.saves.values())
        if self.applied:
            if self.saves != Counter(self.changed) or self.writes != (
                [len(self.changed)] if self.changed else []
            ):
                raise ValueError("保存回执、写入次数与应改页面不一致")
        elif (
            # -simulate 下 fork 仍会走 page.save：先打 SIMULATION: edit action blocked.
            # （去色后行尾带 ***），再打 Page [[...]] saved 并计入 write 计数。
            # 交互干跑未 -always，用户可只对部分页确认保存；拒绝无模拟标记的来源不明保存。
            not set(self.saves) <= self.changed
            or any(n != 1 for n in self.saves.values())
            or self.simulations != total_saved
            or self.writes != ([total_saved] if total_saved else [])
        ):
            raise ValueError("干跑保存回执、模拟写回标记或写入次数不一致")


def parse_log(log: str, *, applied: bool) -> Pages:
    parser = _LogParser(applied=applied)
    for line in translation_job(log, applied=applied):
        parser.feed(line)
    return parser.finish()


def _load_replace_module():
    # 按已加载 pywikibot 包的位置定位同树的 scripts/replace.py，不经 import pwb，
    # 避免 sys.path 上的 pwb/pwb.py 作为普通模块 pwb 遮蔽 pwb/ 命名空间包。
    if not fixes.__file__:
        raise ValueError("无法定位 pywikibot fixes 模块路径")
    path = Path(fixes.__file__).resolve().parent.parent / "scripts" / "replace.py"
    name = "_audit_translation_log_replace"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ValueError(f"无法加载 replace 规则构建器：{path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _protection_local(text: str) -> bool:
    """可见文本的保护标记成对闭合，不延伸到段外或不可见上下文。

    含未闭合的跨行 <!--as-is--> 或未在可见文本内闭合的 jt/jq 字段时，单行回放
    无法判断真实保护区间：既可能误拒合法日志，也可能把被保护词的改写当作规则
    允许而假通过。字段边界与闭合定界和 LUA_JA_FIELD_EXCEPTION 保持一致。
    """
    keep = textlib.get_regexes(["keep"])[0]
    spans = [m.span() for m in keep.finditer(text)]
    for mark in KEEP_MARK.finditer(text):
        if not any(s <= mark.start() and mark.end() <= e for s, e in spans):
            return False
    pos = 0
    while m := LUA_JA_ASSIGN.search(text, pos):
        i = pos = m.end()
        if i >= len(text):
            return True
        if text[i] in "'\"":
            quote, j, closed = text[i], i + 1, False
            while j < len(text):
                ch = text[j]
                if ch == "\\":
                    if j + 1 >= len(text):
                        break  # 行尾反斜杠后的换行/续行内容不可见
                    j += 2
                    continue
                if ch in "\r\n":
                    break
                if ch == quote:
                    closed, pos = True, j + 1
                    break
                j += 1
            if not closed:
                return False
        elif text[i] == "[":
            m_lb = LUA_LONG_OPEN.match(text, i)
            if m_lb is None:
                pos = i + 1
            else:
                closer = "]" + m_lb.group(1) + "]"
                end = text.find(closer, m_lb.end())
                if end < 0:
                    return False
                pos = end + len(closer)
    return True


def counted(replacement, counts):
    def record(match):
        value = (
            replacement(match) if callable(replacement) else match.expand(replacement)
        )
        if value != match.group():
            counts[value] += 1
        return value

    return record


def _build_replay(counts=None, *, name="translation"):
    # fixes 导入仓库根的 user-fixes.py；用不带 API 通信的 BaseSite 解析跨语言保护区。
    site = BaseSite("zh", "re0")
    builder = _load_replace_module()
    rules, _ = builder._build_fix_set(name, deepcopy(fixes.fixes[name]), None)
    for rule in rules:
        rule.compile(False, 0)
        if counts is not None:
            rule.new = counted(rule.new, counts)

    def apply_rules(text: str) -> str:
        result = text
        for rule in rules:
            result = textlib.replaceExcept(
                result,
                rule.old_regex,
                rule.new,
                rule.get_inside_exceptions(),
                site=site,
            )
        return result

    return apply_rules


def _aligned(h: Hunk) -> bool:
    """两侧行号一致、范围等长且没有被 ndiff 隐藏的行。"""
    return h.start == h.new_start and h.span == len(h.old) == h.new_span == len(h.new)


def _replay_page(title, hunks, old, new, apply_rules) -> int | None:
    """返回已核销行对数。跨段保护导致上下文不全时不运行规则，也不累计替换。"""
    aligned = all(_aligned(h) for h in hunks)
    if all(_protection_local(s) for s in (*old, *new)):
        # SequenceMatcher 可将重复行跨段对齐。规则幂等，隐藏的等行不贡献替换，
        # 可用整页可见行的多重集核对；无隐藏且范围对齐时还应核对顺序。
        mapped = [apply_rules(line) for line in old]
        match = mapped == new if aligned else Counter(mapped) == Counter(new)
        if not match or mapped == old:
            raise ValueError(f"{title} 现行规则不能解释日志差异")
        return min(len(old), len(new))

    # 跨行 as-is 必须在同一完整段内闭合。先检查整页，之后才能计数。
    if not aligned or not all(
        _protection_local("\n".join(lines)) for h in hunks for lines in (h.old, h.new)
    ):
        return None
    for h in hunks:
        if apply_rules("\n".join(h.old)) != "\n".join(h.new) or h.old == h.new:
            raise ValueError(f"{title} {h.header} 现行规则不能解释日志差异")
    return len(old)


def summarize(pages: Pages) -> dict:
    counts: Counter[str] = Counter()
    apply_rules = _build_replay(counts)
    kana = set()
    partial = []
    manual_review = []
    pairs = 0
    for title, hunks in pages.items():
        if not hunks:
            continue
        all_old = [source for hunk in hunks for source in hunk.old]
        all_new = [target for hunk in hunks for target in hunk.new]
        if any(KANA.search(source) for source in all_old):
            kana.add(title)
        for hunk in hunks:
            # pwb 的格式化 diff 不输出 ndiff 等行；不能从范围猜测替换数。
            if hunk.span != len(hunk.old):
                partial.append(f"{title} {hunk.header}")
        verified = _replay_page(title, hunks, all_old, all_new, apply_rules)
        if verified is None:
            manual_review.extend(f"{title} {h.header}" for h in hunks)
        else:
            pairs += verified
    return {
        "read_pages": len(pages),
        "changed_pages": sum(bool(lines) for lines in pages.values()),
        "line_pairs": pairs,
        "replacements": counts.total(),
        "by_target": counts,
        "kana_pages": sorted(kana),
        "partial_hunks": partial,
        "manual_review": manual_review,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dry_run", type=Path, help="译名干跑日志（UTF-8）")
    parser.add_argument("--applied", type=Path, help="正式执行日志")
    parser.add_argument(
        "--move",
        nargs=2,
        action="append",
        default=[],
        metavar=("OLD", "NEW"),
        help="已核实的标题移动，可重复",
    )
    parser.add_argument("--verify", type=Path, help="执行后同范围的干跑日志")
    args = parser.parse_args(argv)
    try:
        dry = parse_log(args.dry_run.read_text(encoding="utf-8-sig"), applied=False)
        report = summarize(dry)
        if report["manual_review"]:
            raise ValueError(
                "存在需人工复核的跨行保护或不可见上下文差异："
                + "；".join(report["manual_review"])
            )
        moves = dict(args.move)
        if len(moves) != len(args.move) or not moves.keys() <= dry.keys():
            raise ValueError("移动映射的源标题重复或未出现在干跑中")
        expected = {moves.get(title, title): lines for title, lines in dry.items()}
        if len(expected) != len(dry):
            raise ValueError("移动映射目标冲突")
        if args.applied:
            actual = parse_log(
                args.applied.read_text(encoding="utf-8-sig"), applied=True
            )
            if actual != expected:
                different = sorted(
                    t
                    for t in actual.keys() | expected.keys()
                    if actual.get(t) != expected.get(t)
                )
                raise ValueError(f"执行与干跑的页面或差异不一致：{different}")
            report["saved_pages"] = report["changed_pages"]
        if args.verify:
            after = parse_log(
                args.verify.read_text(encoding="utf-8-sig"), applied=False
            )
            if after.keys() != expected.keys():
                raise ValueError("复跑页面键集与预期范围不一致")
            if any(after.values()):
                raise ValueError("复跑仍有译名差异")
            report["remaining_pages"] = 0
    except (OSError, SyntaxError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
