"""pytest 公共环境设置。

pywikibot 需要找到 user-config.py：设置 PYWIKIBOT_DIR 指向仓库根目录，
使测试从任意 cwd 运行都能找到配置。
"""

import os
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from requests.adapters import HTTPAdapter

REPO_ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("PYWIKIBOT_DIR", str(REPO_ROOT))


@pytest.fixture(autouse=True)
def offline_connections(monkeypatch):
    """请求目标和实际连接都只允许回环；本机代理也不能代发外站请求。"""
    resolve, connect = socket.getaddrinfo, socket.socket.connect
    send = HTTPAdapter.send

    def check(host):
        if host not in {"127.0.0.1", "::1"}:
            pytest.fail(f"离线测试尝试连接外部主机：{host!r}")

    def getaddrinfo(host, *args, **kwargs):
        check(host)
        return resolve(host, *args, **kwargs)

    def local_connect(sock, address):
        if sock.family in {socket.AF_INET, socket.AF_INET6}:
            check(address[0])
        return connect(sock, address)

    def local_send(adapter, request, *args, **kwargs):
        check(urlsplit(request.url).hostname)
        return send(adapter, request, *args, **kwargs)

    monkeypatch.setattr(HTTPAdapter, "send", local_send)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", local_connect)
    monkeypatch.setenv("NO_PROXY", "*")


@pytest.fixture(scope="session", autouse=True)
def isolated_write_lock(tmp_path_factory):
    """离线写入替身不能抢占正在运行的正式任务的锁。"""
    from src import wiki_write

    with pytest.MonkeyPatch.context() as mp:
        path = tmp_path_factory.mktemp("locks") / "writer.lock"
        mp.setattr(wiki_write, "LOCK_PATH", path)
        yield path
