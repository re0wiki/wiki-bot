"""由调度器独占的失败清单。只改本次任务，不用局部执行覆盖其他任务的结果。"""

import re

import requests

import pywikibot as pwb
from src import reports
from src.jobs import IMAGE_CDN_CHALLENGE
from src.jobs.jobs import jobs

_CDN_STATUS = (
    f"图片同步未完成：CDN 要求验证，下一轮重新比对，退出码 {IMAGE_CDN_CHALLENGE}"
)
_DETAIL = r"[A-Za-z][A-Za-z0-9]*|(?:FxTwitter )?HTTP [45][0-9]{2}"
_ROW = re.compile(
    rf"\* <code>([a-zA-Z0-9:_-]+)</code>："
    rf"(启动失败|{re.escape(_CDN_STATUS)}|(?:(?:{_DETAIL})，)?退出码 -?[0-9]+)"
)


def classify(exc: Exception) -> str:
    """只传异常类型或 HTTP 状态，不传异常原文、请求地址或响应正文。"""
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        from src.nekoquote.fxtwitter import TIMELINE_URL

        response = exc.response
        if response.status_code is not None and 400 <= response.status_code < 600:
            url = (response.url or "").partition("?")[0]
            source = "FxTwitter " if url == TIMELINE_URL else ""
            return f"{source}HTTP {response.status_code}"
    return type(exc).__name__


def render(previous: str, name: str, code: int | None, detail: str = "") -> str:
    """以受管页为唯一状态；只保留格式已知的行，不转发任意 wiki 源码。"""
    names = {job.name for job in jobs}
    if name not in names:
        raise ValueError(f"未登记的任务：{name}")
    rows = {}
    for line in previous.splitlines():
        if line.startswith("*"):
            match = _ROW.fullmatch(line)
            if not match:
                raise ValueError("无法识别任务失败记录，保留原报告")
            if match[1] in names:
                rows[match[1]] = match[2]
    if code == 0:
        rows.pop(name, None)
    elif code is None:
        rows[name] = "启动失败"
    elif name == "image" and code == IMAGE_CDN_CHALLENGE:
        rows[name] = _CDN_STATUS
    else:
        prefix = f"{detail}，" if re.fullmatch(_DETAIL, detail) else ""
        rows[name] = f"{prefix}退出码 {code}"
    items = "\n".join(f"* <code>{key}</code>：{rows[key]}" for key in sorted(rows))
    notice = reports.detail(
        f"本页由机器人自动维护。[[{reports.ROOT}reports|查看维护总览]]\n\n"
        "仅列出正式执行失败、尚未成功重跑的任务。模拟和手动中断不更新此表。"
    )
    return notice + "\n\n" + (items or reports.detail("（无）")) + "\n"


def record(name: str, code: int | None, detail: str = "") -> bool:
    try:
        return reports.update(
            pwb.Site("zh", "re0"), "errors", lambda old: render(old, name, code, detail)
        )
    finally:
        # 父进程随后只等待子任务，不应计入其并发限速。
        pwb.stopme()
