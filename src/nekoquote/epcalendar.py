"""拉 en 站 51-90 集首播日期 → ep_calendar.json。"""

import argparse
import json
import re
from datetime import datetime

import wikitextparser as wtp

import pywikibot
from src.wiki_text import active_text

from . import DATA
from .state import state_lock, write_json

DATE_FMT = "%B %d, %Y"
UNANNOUNCED_RE = re.compile(r"(?i)^(?:TBA|TBD|To be announced|To be determined)\.?$")


def main() -> None:
    argparse.ArgumentParser(description=__doc__).parse_args()
    with state_lock(DATA):
        _refresh()


def _parse_air_date(text: str) -> tuple[str, str | None, str]:
    """区分已公布日期、未公布/占位与解析失败；返回 (kind, date, raw)。"""
    values = [
        arg.value.strip()
        for tpl in wtp.parse(active_text(text)).templates
        for arg in tpl.arguments
        if arg.name.strip().casefold() == "air date"
    ]
    if len(values) > 1:
        return "unparsed", None, "多个 Air Date 字段"
    raw = values[0] if values else ""
    if not raw or UNANNOUNCED_RE.fullmatch(raw):
        return "unannounced", None, raw
    # Broadcast 日期优先（正式播出）；否则取第一个日期
    bm = re.search(r"(\w+ \d{1,2}, \d{4})\s*\(Broadcast\)", raw)
    fm = re.search(r"(\w+ \d{1,2}, \d{4})", raw)
    candidate = bm.group(1) if bm else (fm.group(1) if fm else None)
    if candidate is not None:
        try:
            datetime.strptime(candidate, DATE_FMT)
        except ValueError:
            candidate = None
    if candidate is None:
        return "unparsed", None, raw
    return "date", candidate, raw


def _load_old_calendar(path) -> dict[int, str | None]:
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise TypeError("既有 ep_calendar.json 顶层不是对象，保留原文件待核")
    old: dict[int, str | None] = {}
    for k, v in data.items():
        if not isinstance(k, str) or not k.isdigit():
            raise ValueError(f"ep_calendar.json 键异常 {k!r}，保留原文件待核")
        if v is not None and not isinstance(v, str):
            raise TypeError(f"ep_calendar.json 值类型异常 {k!r}={v!r}，保留待核")
        old[int(k)] = v
    return old


def _refresh():
    site = pywikibot.Site("en", "re0")
    cal_path = DATA / "ep_calendar.json"
    old_cal = _load_old_calendar(cal_path)
    # 以旧表为底，扫描未覆盖到的集数也不丢旧键；消失项统一在写盘前拦截。
    cal: dict[int, str | None] = dict(old_cal)
    problems: list[str] = []

    for n in range(51, 91):
        p = pywikibot.Page(site, f"Episode {n}")
        old_date = old_cal.get(n)
        if not p.exists():
            print(f"第{n}集: 不存在（到顶）")
            if old_date:
                problems.append(f"第{n}集: 页面消失，原日期 {old_date} 未确认")
                cal[n] = old_date
            elif n not in cal:
                cal[n] = None
            break
        kind, date, raw = _parse_air_date(p.text)
        if kind == "date" and date is not None:
            cal[n] = date
            print(f"第{n}集: {date}")
        elif kind == "unannounced":
            if old_date:
                problems.append(
                    f"第{n}集: 原日期 {old_date} 变为未公布/空值（raw={raw!r}）"
                )
                cal[n] = old_date
            else:
                cal[n] = None
                print(f"第{n}集: 未公布（None）")
        else:
            problems.append(
                f"第{n}集: Air Date 解析失败，旧日期 {old_date!r}，原始文本 {raw!r}"
            )
            cal[n] = old_date if n in old_cal else None
            print(f"第{n}集: 解析失败，暂留原值（raw={raw!r}）")

    if problems:
        for line in problems:
            print("差异待核: " + line)
        raise ValueError(
            "既有播出日期消失或局部解析失败，未覆盖旧日历，差异如下：\n"
            + "\n".join(problems)
        )
    if not any(cal.values()):
        raise ValueError("未取得任何播出日，保留原日历")
    write_json(cal_path, cal, indent=1)


if __name__ == "__main__":
    main()
