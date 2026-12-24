"""FxTwitter v2 时间线采集：长月原创（含 Note Tweet 长文）。"""

from collections.abc import Collection

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

API_ORIGIN = "https://api.fxtwitter.com"
TIMELINE_URL = f"{API_ORIGIN}/2/profile/nezumiironyanko/statuses"
AUTHOR = "nezumiironyanko"
# 抵达水位后继续复查旧空文的最大额外页数，避免已删除或深埋空文拖成全时间线扫描。
MAX_CHECK_PAGES = 5


def make_session() -> requests.Session:
    """公共实例的临时错误有界重试；耗尽后仍返回错误响应并响亮失败。"""
    session = requests.Session()
    session.headers.update({"User-Agent": "wiki-bot"})
    retries = Retry(
        total=5,
        backoff_factor=10,
        status_forcelist=(404, 429, 500, 502, 503, 504),
        allowed_methods=frozenset({"GET"}),
        raise_on_status=False,
    )
    session.mount(f"{API_ORIGIN}/", HTTPAdapter(max_retries=retries))
    return session


def _is_original(item: dict) -> bool:
    author = item.get("author") or {}
    if not isinstance(author, dict):
        return False
    return (
        item.get("type") == "status"
        and str(item.get("id", "")).isdigit()
        and author.get("screen_name", "").casefold() == AUTHOR
        and not item.get("reposted_by")
    )


def _pages(session):
    cursor = None
    seen_cursors = set()
    while True:
        params = {"count": 100, "with_replies": "1"}
        if cursor:
            params["cursor"] = cursor
        resp = session.get(TIMELINE_URL, params=params, timeout=60)
        if resp.status_code == 204:
            return
        resp.raise_for_status()
        data = resp.json()
        if data.get("code") != 200:
            raise RuntimeError(f"FxTwitter 返回错误 code={data.get('code')}")
        results = data.get("results") or []
        if not results:
            return
        yield results
        cursor_obj = data.get("cursor")
        cursor = cursor_obj.get("bottom") if isinstance(cursor_obj, dict) else None
        if not cursor:
            return
        if cursor in seen_cursors:
            raise RuntimeError("FxTwitter 分页游标重复")
        seen_cursors.add(cursor)


def _reached_boundary(item: dict, stop_id: str | None, stop_before: int | None) -> bool:
    return item["id"] == stop_id or (
        stop_before is not None and int(item["created_timestamp"]) < stop_before
    )


def _at_or_before_boundary(
    item: dict, stop_id: str | None, stop_before: int | None
) -> bool:
    return (
        stop_id is not None
        and int(item["id"]) <= int(stop_id)
        or stop_before is not None
        and int(item["created_timestamp"]) < stop_before
    )


def _collect_page(
    results: list[dict],
    quotes: dict[str, str],
    newest: str | None,
    stop_id: str | None,
    stop_before: int | None,
    check_ids: set[str],
    empty_ids: set[str] | None,
) -> tuple[str | None, bool, set[str]]:
    stopped = False
    seen_check: set[str] = set()
    for item in results:
        if not _is_original(item):
            continue
        tid = item["id"]
        if _reached_boundary(item, stop_id, stop_before):
            stopped = True
        text = (item.get("text") or "").strip()
        if tid in check_ids:
            seen_check.add(tid)
            if text:
                quotes.setdefault(tid, text)
        if _at_or_before_boundary(item, stop_id, stop_before):
            continue
        if not text:
            # 空文本身不推进水位；被其他有文推越过的 ID 交由调用者保留。
            if empty_ids is not None:
                empty_ids.add(tid)
            continue
        quotes.setdefault(tid, text)
        if newest is None or int(tid) > int(newest):
            newest = tid
    return newest, stopped, seen_check


def fetch_quotes(
    session,
    *,
    stop_id: str | None = None,
    stop_before: int | None = None,
    check_ids: Collection[str] | None = None,
    empty_ids: set[str] | None = None,
) -> tuple[dict[str, str], str | None]:
    """抓取时间线中的原创，返回 {推 id: 正文} 与见过的最新原创 id。

    有界扫描须抵达 stop_id / stop_before；边界页处理完才停止，未抵达则报错。
    check_ids 为水位下仍需复查的历史空文 id：补到正文也收入 quotes；抵达边界后
    最多再翻 MAX_CHECK_PAGES 页查找未再见到的 id，未找到不报错。empty_ids 传入
    集合时收集本次在边界以上遇到的空正文原创 id。
    """
    quotes: dict[str, str] = {}
    newest: str | None = None
    stopped = False
    check = {str(tid) for tid in check_ids or ()}
    seen_check: set[str] = set()
    extra_pages = 0
    for results in _pages(session):
        newest, stopped_page, seen_page = _collect_page(
            results, quotes, newest, stop_id, stop_before, check, empty_ids
        )
        stopped = stopped or stopped_page
        seen_check |= seen_page
        if stopped:
            if not check or check <= seen_check or extra_pages >= MAX_CHECK_PAGES:
                break
            extra_pages += 1
    if (stop_id is not None or stop_before is not None) and not stopped:
        raise RuntimeError("FxTwitter 时间线遍历结束，未抵达指定边界")
    return quotes, newest


def latest_original_id(session) -> str:
    """当前时间线最新原创 id；用于新基线播种，不收录其历史内容。"""
    newest: str | None = None
    for results in _pages(session):
        for item in results:
            if not _is_original(item):
                continue
            tid = item["id"]
            if newest is None or int(tid) > int(newest):
                newest = tid
    if newest is None:
        raise RuntimeError("FxTwitter 时间线未找到长月原创")
    return newest
