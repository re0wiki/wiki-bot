"""离线核对 main.py 的 fix:translation 干跑、保存和复跑日志。"""

import argparse
import ast
import json
import re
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


@dataclass
class Hunk:
    header: str
    span: int
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)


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


def parse_log(log: str, *, applied: bool) -> Pages:
    pages: Pages = {}
    saves: Counter[str] = Counter()
    reads, writes = [], []
    changed = set()
    current = None
    for line in translation_job(log, applied=applied):
        if line.startswith(("@@", "- ", "+ ")):
            if current is None:
                raise ValueError("差异缺少所属页面")
            line = line.removesuffix(" ***")
            hunks = pages[current]
            if line.startswith("@@"):
                m = HUNK.fullmatch(line)
                if not m or (m[2] or "1") != (m[4] or "1"):
                    raise ValueError(f"{current} 不是等行替换：{line}")
                hunks.append(Hunk(line, int(m[2] or 1)))
            elif not hunks:
                raise ValueError(f"{current} 缺少差异段头")
            else:
                rows = hunks[-1].old if line.startswith("- ") else hunks[-1].new
                rows.append(line[2:])
            continue
        # 交互确认的提示符与下一页消息可能共用一行，不在正文或标题内部找标记。
        if m := re.search(r"""Working on (['"].*['"])$""", line):
            title = ast.literal_eval(m[1])  # pywikibot 用 repr 输出标题
            current = title
        elif m := re.search(r"No changes were necessary in \[\[zh:(.+)\]\]$", line):
            title = m[1]
            current = None
        else:
            if m := re.fullmatch(r"Page \[\[(.+)\]\] saved", line):
                saves[m[1]] += 1
                current = None
            elif m := re.fullmatch(r"(\d+) (read|write) operations?", line):
                (reads if m[2] == "read" else writes).append(int(m[1]))
            continue
        if not isinstance(title, str) or not title or title in pages:
            raise ValueError(f"页面无效或重复：{title!r}")
        pages[title] = []
        if current is not None:
            changed.add(title)

    if not pages or reads != [len(pages)]:
        raise ValueError(f"读取页数不符：{reads}，解析出 {len(pages)} 页")
    for title in changed:
        if not pages[title]:
            raise ValueError(f"{title} 缺少差异")
        for hunk in pages[title]:
            if (
                not hunk.old
                or len(hunk.old) != len(hunk.new)
                or len(hunk.old) > hunk.span
            ):
                raise ValueError(f"{title} 增删行不配对：{hunk.header}")
    expected = changed if applied else []
    if saves != Counter(expected) or writes != ([len(expected)] if expected else []):
        raise ValueError("保存回执、写入次数与应改页面不一致")
    return pages


def counted(replacement, counts):
    def record(match):
        value = (
            replacement(match) if callable(replacement) else match.expand(replacement)
        )
        if value != match.group():
            counts[value] += 1
        return value

    return record


def summarize(pages: Pages) -> dict:
    # fixes 导入仓库根的 user-fixes.py；用不带 API 通信的 BaseSite 解析跨语言保护区。
    from pwb.scripts.replace import _build_fix_set

    site = BaseSite("zh", "re0")
    rules, _ = _build_fix_set("translation", deepcopy(fixes.fixes["translation"]), None)
    counts: Counter[str] = Counter()
    for rule in rules:
        rule.compile(False, 0)
        rule.new = counted(rule.new, counts)
    kana = set()
    partial = []
    pairs = 0
    for title, hunks in pages.items():
        for hunk in hunks:
            # pwb 的格式化 diff 不输出 ndiff 等行；不能从范围猜测替换数。
            if hunk.span != len(hunk.old):
                partial.append(f"{title} {hunk.header}")
            for source, target in zip(hunk.old, hunk.new, strict=True):
                if KANA.search(source):
                    kana.add(title)
                result = source
                for rule in rules:
                    result = textlib.replaceExcept(
                        result,
                        rule.old_regex,
                        rule.new,
                        rule.get_inside_exceptions(),
                        site=site,
                    )
                if result != target or source == target:
                    raise ValueError(f"{title} {hunk.header} 现行规则不能解释日志差异")
                pairs += 1
    return {
        "read_pages": len(pages),
        "changed_pages": sum(bool(lines) for lines in pages.values()),
        "line_pairs": pairs,
        "replacements": counts.total(),
        "by_target": counts,
        "kana_pages": sorted(kana),
        "partial_hunks": partial,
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
            if after.keys() != expected.keys() or any(after.values()):
                raise ValueError("复跑范围变化或仍有译名差异")
            report["remaining_pages"] = 0
    except (OSError, SyntaxError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
