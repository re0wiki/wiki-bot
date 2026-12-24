"""不依赖 pywikibot 的只读 API 客户端；巡查环境仅有 Python 3.11 与 requests。"""

import time
from email.utils import parsedate_to_datetime

import requests

UA = "re0wiki-bot/1.0 (https://github.com/re0wiki/wiki-bot)"
_last_start = float("-inf")
_resume_after = 0.0


def _delay(value: str | None, fallback: int) -> float:
    if value:
        if value.strip().isdigit():
            return int(value)
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError, OverflowError):
            pass
    return fallback


def get_json(get, url, params, *, interval=0.25, retries=3) -> dict:
    """限制同进程内的请求起点间隔。长退避结束本轮，不截短后提前重试。"""
    global _last_start, _resume_after
    if _resume_after > time.monotonic():
        raise RuntimeError("仍在 Retry-After 退避期间，停止本轮")
    for attempt in range(1, retries + 1):
        wait = _last_start + max(interval, 0.25) - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_start = time.monotonic()
        try:
            response = get(url, params=params, headers={"User-Agent": UA}, timeout=60)
        except (requests.Timeout, requests.ConnectionError):
            if attempt == retries:
                raise
            time.sleep(5 * attempt)
            continue
        if response.status_code in (429, 500, 502, 503, 504):
            delay = _delay(response.headers.get("Retry-After"), 5 * attempt)
            _resume_after = time.monotonic() + delay
            if delay > 65:
                raise RuntimeError(
                    f"HTTP {response.status_code}：Retry-After {delay:g} 秒，停止本轮"
                )
            if attempt < retries:
                time.sleep(delay)
                continue
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise TypeError("MediaWiki 返回的不是 JSON 对象")
        if "error" in payload:
            raise RuntimeError(f"MediaWiki API 错误：{payload['error']}")
        return payload
    raise ValueError("请求次数须为正数")
