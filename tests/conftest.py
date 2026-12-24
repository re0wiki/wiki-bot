"""pytest 公共环境设置。

pywikibot 需要找到 user-config.py：设置 PYWIKIBOT_DIR 指向仓库根目录，
使测试从任意 cwd 运行都能找到配置。
"""

import os
import socket
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault("PYWIKIBOT_DIR", str(REPO_ROOT))


@pytest.fixture(autouse=True)
def offline_connections(monkeypatch):
    """测试进程的 DNS 和 TCP 只允许回环；本地 HTTP 重试测试不受影响。"""
    resolve, connect = socket.getaddrinfo, socket.socket.connect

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

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", local_connect)
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,::1")


@pytest.fixture(scope="session", autouse=True)
def isolated_write_lock(tmp_path_factory):
    """离线写入替身不能抢占正在运行的正式任务的锁。"""
    from src import wiki_write

    with pytest.MonkeyPatch.context() as mp:
        path = tmp_path_factory.mktemp("locks") / "writer.lock"
        mp.setattr(wiki_write, "LOCK_PATH", path)
        yield path
