"""同一主机下的匿名语言站不能借用或覆盖中文站的登录 Cookie。"""

import json
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread
from unittest.mock import Mock
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from requests.cookies import RequestsCookieJar, create_cookie

import pywikibot as pwb
from pywikibot import config
from pywikibot.comms import http
from pywikibot.data.api import Request
from pywikibot.site import BaseSite


@pytest.fixture
def wiki(monkeypatch, tmp_path):
    """真 Site 初始化和 HTTP 收发；只在回环地址模拟同名、同路径 Cookie。"""
    monkeypatch.setattr(pwb, "_sites", {})
    monkeypatch.setattr(config, "base_dir", str(tmp_path))
    monkeypatch.setattr(config, "usernames", {"re0": {"zh": "Writer"}})
    monkeypatch.setattr(config, "password_file", None)
    monkeypatch.setattr(config, "simulate", False)
    monkeypatch.setattr(BaseSite, "throttle", Mock())
    jar = http.PywikibotCookieJar()
    monkeypatch.setattr(http, "cookie_jar", jar)
    monkeypatch.setattr(http.session, "cookies", jar)
    monkeypatch.setattr(http._anonymous_session, "cookies", RequestsCookieJar())
    jar.load("Writer")
    jar.set_cookie(create_cookie("wiki", "writer", domain="127.0.0.1"))
    jar.save(ignore_discard=True)
    jar.clear()
    seen = []
    reading, resume = Event(), Event()

    class Handler(BaseHTTPRequestHandler):
        def reply(self, data, *, guest=False):
            body = json.dumps(data).encode()
            self.send_response(200)
            if guest:
                self.send_header("Set-Cookie", "wiki=guest; Path=/")
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            path = urlsplit(self.path).path
            named = self.headers.get("Cookie") == "wiki=writer"
            seen.append((path, named))
            if path == "/pause":
                reading.set()
                resume.wait(5)
            guest = path in {"/api.php", "/ru/api.php", "/pause"}
            user = {"id": 0, "anon": True, "name": "127.0.0.1"}
            if named and not guest:
                user = {"id": 1, "name": "Writer"}
            self.reply({"query": {"userinfo": user}}, guest=guest)

        def do_POST(self):
            params = parse_qs(
                self.rfile.read(int(self.headers["Content-Length"])).decode()
            )
            named = self.headers.get("Cookie") == "wiki=writer"
            seen.append((self.path, params["action"], params.get("assert"), named))
            if named:
                self.reply({"edit": {"result": "Success"}})
            else:
                self.reply({"error": {"code": "assertuserfailed", "info": "anonymous"}})

        def log_message(self, format, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setattr(
            BaseSite,
            "base_url",
            lambda self, uri, **kw: urljoin(origin, uri),
            raising=False,
        )
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield seen, reading, resume
        finally:
            resume.set()
            server.shutdown()
            thread.join()


def test_anonymous_site_setup_preserves_account_cookie_file(wiki):
    seen, _, _ = wiki
    zh = pwb.Site("zh", "re0")
    assert zh.user() == "Writer"
    path = http.cookie_jar.filename
    for code in ("en", "ru"):
        assert pwb.Site(code, "re0").user() is None
    assert http.cookie_jar.filename == path
    http.request(zh, "/zh/wikia.php")
    http.request(BaseSite("en", "wikipedia"), "/w/api.php")
    assert seen == [
        ("/zh/api.php", True),
        ("/api.php", False),
        ("/ru/api.php", False),
        ("/zh/wikia.php", True),
        ("/w/api.php", True),  # 未启用隔离的 family 仍走默认会话
    ]


def test_foreign_read_before_each_edit_attempt(wiki, monkeypatch):
    seen, _, _ = wiki
    en = pwb.Site("en", "re0")
    zh = pwb.Site("zh", "re0")
    edit = Request(
        site=zh, use_get=False, parameters={"action": "edit", "title": "Sandbox"}
    )
    send = edit._http_request

    def interleave(*args, **kwargs):
        en.simple_request(action="query", meta="userinfo").submit()
        return send(*args, **kwargs)

    monkeypatch.setattr(edit, "_http_request", interleave)
    seen.clear()
    assert edit.submit()["edit"]["result"] == "Success"
    assert seen == [("/api.php", False), ("/zh/api.php", ["edit"], ["user"], True)]


def test_zh_session_stays_available_during_anonymous_request(wiki):
    seen, reading, resume = wiki
    en = pwb.Site("en", "re0")
    zh = pwb.Site("zh", "re0")
    seen.clear()
    with ThreadPoolExecutor(max_workers=1) as worker:
        read = worker.submit(http.request, en, "/pause")
        try:
            assert reading.wait(5)
            http.request(zh, "/zh/api.php")
        finally:
            resume.set()
        read.result(timeout=5)
    http.request(zh, "/zh/api.php")
    assert seen == [("/pause", False), ("/zh/api.php", True), ("/zh/api.php", True)]
