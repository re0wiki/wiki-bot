"""裸读 API 的时钟和失败路径；本套也在巡查所用的 3.11 环境运行。"""

from email.utils import formatdate
from unittest.mock import Mock

import pytest
import requests

from src import wiki_http as http


def response(status=200, *, headers=None, data=None):
    r = Mock(status_code=status, headers=headers or {})
    if status >= 400:
        r.raise_for_status.side_effect = requests.HTTPError(str(status))
    r.json.return_value = data if data is not None else {"query": {}}
    return r


@pytest.fixture
def clock(monkeypatch):
    fake = Mock()
    fake.monotonic.return_value = 5
    fake.time.return_value = 0
    fake.sleep.side_effect = lambda seconds: setattr(
        fake.monotonic, "return_value", fake.monotonic.return_value + seconds
    )
    monkeypatch.setattr(http, "time", fake)
    monkeypatch.setattr(http, "_last_start", float("-inf"))
    monkeypatch.setattr(http, "_resume_after", 0.0, raising=False)
    return fake


@pytest.mark.parametrize("value", ["30", formatdate(30, usegmt=True)])
def test_throttle_and_retry_after(clock, value):
    get = Mock(
        side_effect=[
            response(429, headers={"Retry-After": value}),
            response(),
            response(),
        ]
    )
    for _ in range(2):
        assert http.get_json(get, "api", {}) == {"query": {}}
    assert [x.args[0] for x in clock.sleep.call_args_list] == [30, 0.25]
    assert all(
        c.kwargs["headers"]["User-Agent"] and c.kwargs["timeout"] > 0
        for c in get.call_args_list
    )


def test_read_retry_is_bounded(clock):
    get = Mock(side_effect=requests.Timeout)
    with pytest.raises(requests.Timeout):
        http.get_json(get, "api", {})
    assert get.call_count == 3


def test_outer_fallback_cannot_bypass_long_retry_after(clock):
    get = Mock(return_value=response(429, headers={"Retry-After": "300"}))
    for _ in range(2):
        with pytest.raises(RuntimeError, match="Retry-After"):
            http.get_json(get, "api", {})
    assert get.call_count == 1


def test_errors_not_read_as_empty_pages(clock):
    for result, error in [
        (response(403), requests.HTTPError),
        (response(data={"error": {"code": "badtitle"}}), RuntimeError),
    ]:
        get = Mock(return_value=result)
        with pytest.raises(error):
            http.get_json(get, "api", {})
        assert get.call_count == 1
