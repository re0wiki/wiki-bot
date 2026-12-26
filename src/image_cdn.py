"""用独立的无头浏览器读取 en 图片原图。站点 API 和上传仍走 pywikibot。"""

import sys
from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from http import HTTPStatus

from playwright import sync_api


class StopDownloads(RuntimeError):
    """服务端要求停止本批下载，不再逐项请求。"""


class CDNChallenge(StopDownloads):
    """原图 CDN 明确返回验证页，可在后续维护轮次重新比对。"""


@contextmanager
def open_page() -> Generator[sync_api.Page]:
    """每批共用一页，不读用户配置文件，不执行图片或错误页中的脚本。"""
    channel = "msedge" if sys.platform == "win32" else None
    with (
        sync_api.sync_playwright() as pw,
        pw.chromium.launch(channel=channel, headless=True) as browser,
    ):
        yield browser.new_page(accept_downloads=False, java_script_enabled=False)


def fetch_original(url: str, *, page: sync_api.Page | None = None) -> bytes:
    """只取指定原图的导航响应；不提交验证，不接收跳转页或 HTML。"""
    if not url.startswith("https://images.wikia.com/rezero/images/"):
        raise ValueError("非预期的 en 图片地址")
    with open_page() if page is None else nullcontext(page) as tab:
        response = tab.goto(url, wait_until="load", timeout=45_000)
        if response is None:
            raise RuntimeError(f"图片 CDN 无响应：{url}")
        status = response.status
        headers = response.headers
        mime = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        retry = headers.get("retry-after")
        detail = f"HTTP {status} {mime} CF-Ray={headers.get('cf-ray', '-')} {url}"
        if status == HTTPStatus.TOO_MANY_REQUESTS or retry:
            raise StopDownloads(f"{detail} Retry-After={retry}")
        if response.url != url:
            raise ValueError(f"图片 CDN 跳转到非预期地址：{url}")
        if (
            status == HTTPStatus.FORBIDDEN
            and headers.get("cf-mitigated") == "challenge"
        ):
            raise CDNChallenge(detail)
        if status != HTTPStatus.OK or not mime.startswith("image/"):
            raise ValueError(f"图片 CDN 未返回原图：{detail}")
        return response.body()
