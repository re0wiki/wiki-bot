#!/usr/bin/env python3
"""最近改动巡查：只读 wiki，本地分别登记取数、逐组审查、报告投递。

无参数供 cron 取增量并重放未完成组。组号为组内首条 rcid，不跨批合并。
命令与恢复见 docs/recent-changes.md。脚本只生成报告，不发送消息。
"""

import argparse
import json
import os
import re
import sys
import time
from contextlib import contextmanager
from datetime import date
from html.parser import HTMLParser
from pathlib import Path
from uuid import uuid4

import requests

API = "https://rezero.fandom.com/zh/api.php"
REPO_ROOT = os.path.dirname(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
)  # src/tools/ 上三级才是仓库根
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from src.atomic_json import write_json
from src.wiki_http import get_json

STATE_FILE = os.path.join(REPO_ROOT, ".cache", "rc_watchdog.json")
RULES = Path(REPO_ROOT) / "docs" / "recent-changes.md"

EXCLUDE_USERS = {"IchiSanNi"}  # bot 账号

THROTTLE = 1.1  # 秒，API 调用间隔（Cloudflare 429 预防，见 docs/cloudflare-429.md）
MAX_GROUP_LINES = 200  # 单组 diff 行数上限，超出截断为头+尾
GROUP_HEAD, GROUP_TAIL = 160, 30
MAX_TOTAL_LINES = 2500  # diff 总行数预算，超出的组不拉取，列出 rev 范围由 LLM 补拉


def _get(params: dict, retries: int = 3) -> dict:
    return get_json(requests.get, API, params, interval=THROTTLE, retries=retries)


def fetch_new_changes(last_rcid: int) -> list[dict]:
    """从最新向水位线方向翻页拉取 recentchanges，碰到 rcid <= last_rcid 即停。

    不用时间窗口，纯水位线锚定：正确性与触发时间、触发间隔、停机时长完全解耦
    （漏触发多久都能补拉；手动触发、改间隔都无影响）。翻页保证两次运行之间
    改动超过单页 500 条（如 bot 全站任务）时不会漏掉中间的人类编辑。
    """
    out: list[dict] = []
    cont: dict = {}
    reached = False
    cursors = set()
    while True:
        data = _get(
            {
                "action": "query",
                "list": "recentchanges",
                "rcprop": "title|ids|sizes|flags|user|comment|timestamp|ns",
                "rctype": "edit|new",
                "rclimit": "500",
                "format": "json",
                "formatversion": "2",
                **cont,
            }
        )
        rc = data["query"]["recentchanges"]
        if not rc:
            break
        out.extend(rc)
        if min(c["rcid"] for c in rc) <= last_rcid:
            reached = True
            break  # 已到水位线，更旧的无需再看
        if "continue" not in data:
            break
        cont = data["continue"]
        token = tuple(sorted(cont.items()))
        if not token or token in cursors:
            raise RuntimeError("recentchanges 分页游标未推进")
        cursors.add(token)
    if not reached:
        oldest = min((c["rcid"] for c in out), default=None)
        raise RuntimeError(
            f"recentchanges 数据耗尽但未抵达旧水位线 {last_rcid}"
            f"（最旧取得 rcid={oldest}）；保持原状态，拒绝推进"
        )
    return out


def group_consecutive(pending: list[dict]) -> list[dict]:
    """同用户同页且 revid 连续的相邻编辑合并为一组（最早 old_revid→最晚 revid）。

    必须按相邻合并而不能按 (user,title) 全局合并：中间隔着他人编辑时
    （如 A 编辑 → B 编辑 → A 回退 B），全局合并会把他人改动藏进合并区间。
    下一条 old_revid 不等于当前 to_rev 时同样拆组，防止被过滤编辑夹在区间内。
    """
    groups: list[dict] = []
    for c in sorted(pending, key=lambda c: c["rcid"]):
        user = c.get("user", "?")
        if (
            groups
            and groups[-1]["user"] == user
            and groups[-1]["title"] == c["title"]
            and groups[-1]["to_rev"] == c["old_revid"]
        ):
            g = groups[-1]
            g["to_rev"] = c["revid"]
            g["rcids"].append(c["rcid"])
        else:
            groups.append(
                {
                    "user": user,
                    "title": c["title"],
                    "from_rev": c["old_revid"],
                    "to_rev": c["revid"],
                    "rcids": [c["rcid"]],
                    "is_new": c["type"] == "new" or c["old_revid"] == 0,
                }
            )
    return groups


class _DiffParser(HTMLParser):
    """按 class token 取完整的增删单元；缩进和空行均是 wiki 语法。"""

    def __init__(self):
        super().__init__()
        self.lines: list[tuple[str, str]] = []
        self.sign = ""
        self.parts: list[str] = []
        self.marks: list[str] = []

    def handle_starttag(self, tag, attrs):
        classes = set((dict(attrs).get("class") or "").split())
        added = "diff-addedline" in classes
        deleted = "diff-deletedline" in classes
        if added or deleted:
            if tag != "td" or self.sign or added == deleted:
                raise RuntimeError("compare 增删单元结构异常")
            self.sign = "+" if added else "-"
        elif tag == "td" and (
            self.sign
            or any(c.startswith(("diff-added", "diff-deleted")) for c in classes)
        ):
            raise RuntimeError("compare 含无法识别的增删单元")
        elif self.sign and tag in ("ins", "del"):
            self.marks.append(tag)
            self.parts.append("⟦" if tag == "ins" else "〔")

    def handle_data(self, data):
        if self.sign:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if not self.sign:
            return
        if tag in ("ins", "del"):
            if not self.marks or self.marks.pop() != tag:
                raise RuntimeError("compare 行内标记不配对")
            self.parts.append("⟧" if tag == "ins" else "〕")
        elif tag == "td":
            if self.marks:
                raise RuntimeError("compare 行内标记未闭合")
            self.lines.append((self.sign, "".join(self.parts)))
            self.parts.clear()
            self.sign = ""


def parse_diff(body: str) -> list[tuple[str, str]]:
    parser = _DiffParser()
    parser.feed(body)
    parser.close()
    if parser.sign or (body and not parser.lines):
        raise RuntimeError("compare 非空但未识别出完整增删单元，拒绝当作无差异")
    return parser.lines


def fetch_group_lines(g: dict) -> list[str]:
    """拉取并解析一组改动，返回带行首标记的文本行。"""
    if g["is_new"]:
        data = _get(
            {
                "action": "query",
                "prop": "revisions",
                "revids": g["to_rev"],
                "rvprop": "content",
                "rvslots": "main",
                "format": "json",
                "formatversion": "2",
            }
        )
        content = data["query"]["pages"][0]["revisions"][0]["slots"]["main"]["content"]
        return [f"+ {line}" for line in content.split("\n")]
    data = _get(
        {
            "action": "compare",
            "fromrev": g["from_rev"],
            "torev": g["to_rev"],
            "format": "json",
            "formatversion": "2",
        }
    )
    body = data["compare"]["body"]
    pairs = parse_diff(body)
    return [f"{k} {v}" for k, v in pairs]


def _load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE, encoding="utf-8") as f:
        state = json.load(f)
    if type(state.get("last_rcid")) is not int:
        raise TypeError("巡查水位缺失或损坏，拒绝重新播种")
    return state


@contextmanager
def _state_lock():
    """runpy 环境没有项目的 filelock；用随进程退出释放的系统锁，重叠时拒绝操作。"""
    path = Path(STATE_FILE).with_suffix(".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _seed_waterline() -> int:
    """首次运行只取当前最大 rcid 播种水位线，不输出历史改动。"""
    latest = _get(
        {
            "action": "query",
            "list": "recentchanges",
            "rcprop": "ids",
            "rctype": "edit|new",
            "rclimit": "1",
            "format": "json",
            "formatversion": "2",
        }
    )["query"]["recentchanges"]
    return max(c["rcid"] for c in latest)


def _pending_changes(changes: list[dict], last_rcid: int) -> list[dict]:
    return [
        c
        for c in changes
        if c["rcid"] > last_rcid
        and c.get("user") not in EXCLUDE_USERS
        and not c.get("bot")  # formatversion=2 下 "bot" 键恒存在，须判断值
        and c.get("ns") != 2  # User 空间（用户页/沙盒）不巡查
    ]


def _format_change(c: dict) -> str:
    delta = c.get("newlen", 0) - c.get("oldlen", 0)
    return "| ".join(
        [
            f"rcid={c['rcid']}",
            f"revid={c['revid']}",
            f"old_revid={c['old_revid']}",
            f"title={c['title']}",
            f"user={c.get('user', '?')}",
            f"time={c['timestamp']}",
            f"type={c['type']}",
            f"bytes={delta:+d}",
            f"comment={c.get('comment', '')!r}",
        ]
    )


def _new_changes_output(pending: list[dict]) -> list[str]:
    out = [f"NEW_CHANGES count={len(pending)} (含上轮未审，UTC 时间)"]
    out.extend(_format_change(c) for c in sorted(pending, key=lambda c: c["rcid"]))
    return out


def _group_header(g: dict) -> str:
    header = (
        f"### [{g['rcids'][0]}] {g['title']} | {g['user']} | "
        f"rev {g['from_rev']}→{g['to_rev']} (rcid {','.join(map(str, g['rcids']))})"
    )
    if g["is_new"]:
        header += " [新页面，以下为全文]"
    return header


def _truncate_group_lines(lines: list[str]) -> list[str]:
    if len(lines) <= MAX_GROUP_LINES:
        return lines
    omitted = len(lines) - GROUP_HEAD - GROUP_TAIL
    return (
        lines[:GROUP_HEAD]
        + [f"… [TRUNCATED 省略 {omitted} 行；须用 show 补拉] …"]
        + lines[-GROUP_TAIL:]
    )


def _merged_diffs_output(groups: list[dict]) -> list[str]:
    """更新本轮提供的完整性；取数失败时不提交任何变动。"""
    sections = [f"\nMERGED_DIFFS count={len(groups)} (同用户同页相邻连续编辑已合并)"]
    total = 0
    for g in groups:
        sections.append(_group_header(g))
        g["full"] = False
        if total >= MAX_TOTAL_LINES:
            sections.append("[超出输出预算，未拉取；须用 show 补拉]")
            continue
        lines = fetch_group_lines(g)
        g["full"] = len(lines) <= MAX_GROUP_LINES
        shown = _truncate_group_lines(lines) or ["(无文本差异)"]
        total += len(shown)
        sections.extend(shown)
    return sections


def _poll(state: dict) -> str:
    last = state.get("last_rcid")
    groups = state.setdefault("groups", {})
    if last is None:
        state["last_rcid"] = _seed_waterline()
    else:
        changes = fetch_new_changes(last)
        # 陈旧副本不能令水位倒退，否则会重开已审、甚至已投递的组。
        state["last_rcid"] = max(last, max(c["rcid"] for c in changes))
        fresh = {c["rcid"]: c for c in _pending_changes(changes, last)}
        for g in group_consecutive(list(fresh.values())):
            g["changes"] = [fresh[i] for i in g["rcids"]]
            g["review"] = "pending"
            groups[str(g["rcids"][0])] = g
    state["last_run"] = time.time()
    pending = [g for g in groups.values() if g["review"] == "pending"]
    reports = [g for g in groups.values() if _open_delivery(g)]
    if not pending and not reports:
        return 'NO_NEW_CHANGES\n{"wakeAgent": false}'
    out = _new_changes_output([c for g in pending for c in g["changes"]])
    out.extend(_merged_diffs_output(pending))
    if reports:
        out.append("PENDING_REPORTS (已审，不要重审)")
        out.extend(_status(g) for g in reports)
    rules = RULES.read_text(encoding="utf-8").strip()
    if not rules:
        raise RuntimeError("缺少巡查规则")
    return "\n".join([*out, rules])


def _open_delivery(g: dict) -> bool:
    return g.get("delivery") in {"ready", "unknown", "failed"}


def _status(g: dict) -> str:
    return json.dumps(
        {k: v for k, v in g.items() if k != "changes"}, ensure_ascii=False
    )


def _select(groups: dict, ids: list[str]) -> list[dict]:
    if not ids or len(set(ids)) != len(ids) or not set(ids) <= groups.keys():
        raise ValueError("组号为空、重复或不存在；先查 status")
    return [groups[i] for i in ids]


def _review(selected: list[dict], note: str | None) -> None:
    for g in selected:
        if g["review"] != "pending":
            raise ValueError("已审组不得重复确认")
        if not g["full"]:
            raise ValueError(f"请先用 show {g['rcids'][0]} 补拉并审完本组")
        g.pop("full")
        changes = g.pop("changes")
        if note is None:
            g.update(review="ok", delivery="none")
        else:
            if not note.strip():
                raise ValueError("问题说明不能为空")
            g.update(review="issue", note=note, delivery="ready")
            g["start"] = changes[0]["timestamp"]
            g["end"] = changes[-1]["timestamp"]
            if g["user"] == "NiSanIchi":
                g["delivery"] = "local"


def _begin_report(selected: list[dict]) -> str:
    """出具唯一报告，先持久化 unknown 再向调用者交付路径，未知结果不能重发。"""
    if any(g.get("delivery") not in {"ready", "failed"} for g in selected):
        raise ValueError("只能投递待发或已核实失败的组，未知结果须先核对")
    attempt = uuid4().hex
    path = Path(STATE_FILE).parent / "rc_reports" / f"{attempt}.md"
    path.parent.mkdir(exist_ok=True)
    n = sum(len(g["rcids"]) for g in selected)
    start, end = min(g["start"] for g in selected), max(g["end"] for g in selected)
    lines = [
        f"🤖 **IchiSanNi 自动巡查报告** · {date.today()}",
        f"**本报告涉及**：{n} 条改动，{start} 至 {end}",
        "**发现问题与需人工复核项**：",
    ]
    for g in sorted(selected, key=lambda item: item["user"]):
        lines.append(
            f"- {g['user']} · {g['title']} · rev {g['from_rev']}→{g['to_rev']}：{g['note']}"
        )
        g.update(delivery="unknown", attempt=attempt)
        g.pop("evidence", None)
    lines.append(f"—— 本报告由自动巡查生成，最终处理请以人工复核为准 · {attempt}")
    # 标题和用户名来自 wiki，不允许触发附件指令或群体提及。
    text = re.sub("MEDIA:", "MEDIA：", "\n".join(lines), flags=re.IGNORECASE)
    with path.open("x", encoding="utf-8") as f:
        f.write(text.replace("@", "＠"))
    return f"attempt={attempt} report={path}"


def _command(state: dict, args: list[str]) -> str:
    groups = state.get("groups", {})
    match args:
        case ["status", *ids]:
            if ids:
                selected = _select(groups, ids)
            else:
                selected = [
                    g
                    for g in groups.values()
                    if g["review"] == "pending" or _open_delivery(g)
                ]
            return "\n".join(map(_status, selected)) or "本地无未完成组记录"
        case ["show", group_id]:
            (g,) = _select(groups, [group_id])
            lines = fetch_group_lines(g) or ["(无文本差异)"]
            print("\n".join([_group_header(g), *lines]), flush=True)
            if g["review"] == "pending":
                g["full"] = True
            return f"完整输出 {len(lines)} 行，审查状态：{g['review']}"
        case ["ok", *ids]:
            selected = _select(groups, ids)
            _review(selected, None)
        case ["issue", group_id, note]:
            selected = _select(groups, [group_id])
            _review(selected, note)
        case ["begin", *ids]:
            return _begin_report(_select(groups, ids))
        case ["sent" | "failed" as result, attempt, evidence]:
            selected = [g for g in groups.values() if g.get("attempt") == attempt]
            if (
                not selected
                or not evidence.strip()
                or any(g["delivery"] != "unknown" for g in selected)
            ):
                raise ValueError("投递批号无效、已结算或缺少核对依据")
            for g in selected:
                g.update(delivery=result, evidence=evidence)
        case _:
            raise ValueError("参数错误，见 docs/recent-changes.md")
    return "\n".join(map(_status, selected))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "args", nargs="*", help="status / show / ok / issue / begin / sent / failed"
    )
    args = parser.parse_args(argv or []).args
    if args and args[0] == "status":
        print(_command(_load_state(), args))
        return 0
    with _state_lock():
        state = _load_state()
        output = _command(state, args) if args else _poll(state)
        write_json(Path(STATE_FILE), state)
    print(output)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Exception as e:  # noqa: BLE001 - watchdog 任何异常都必须非零退出让 cron 告警
        print(f"rc_watchdog ERROR: {e!r}", file=sys.stderr)
        sys.exit(1)
