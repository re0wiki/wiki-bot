"""离线测试不能通过本机代理访问站点。"""

import socket
from unittest.mock import Mock

import pytest
import requests


def test_loopback_proxy_does_not_make_external_requests_local(monkeypatch):
    connect = Mock(side_effect=AssertionError("不应连接代理"))
    monkeypatch.setattr(socket.socket, "connect", connect)
    with pytest.raises(pytest.fail.Exception, match="example.invalid"):
        requests.post(
            "https://example.invalid/api.php",
            proxies={"https": "http://127.0.0.1:8080"},
            timeout=1,
        )
    connect.assert_not_called()
