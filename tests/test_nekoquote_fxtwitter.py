"""FxTwitter v2 时间线采集（离线）。"""

import json
import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
from requests.adapters import HTTPAdapter

sys.path.insert(0, str(Path(__file__).parents[1]))
from src.nekoquote import build, fxtwitter


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self.payload = payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def get(self, url, *, params, timeout):
        self.calls.append((url, params.copy(), timeout))
        return self.responses.pop(0)


def status(tid, text="正文", *, author="nezumiironyanko", reposted=False, created=100):
    return {
        "type": "status",
        "id": str(tid),
        "text": text,
        "created_timestamp": created,
        "author": {"screen_name": author},
        "reposted_by": {"screen_name": "nezumiironyanko"} if reposted else None,
    }


def page(results, *, bottom=None, code=200):
    return FakeResponse(
        200, {"code": code, "results": results, "cursor": {"bottom": bottom}}
    )


def test_session_retries_transient_http_errors():
    statuses = [404, 500, 200]
    user_agents = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            status_code = statuses[len(user_agents)]
            user_agents.append(self.headers.get("User-Agent"))
            body = json.dumps(
                {"code": status_code, "results": [], "cursor": {"bottom": None}}
            ).encode()
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    session = fxtwitter.make_session()
    adapter = session.get_adapter(fxtwitter.TIMELINE_URL)
    assert isinstance(adapter, HTTPAdapter)
    adapter.max_retries.backoff_factor = 0
    session.mount(origin, adapter)
    try:
        response = session.get(origin, timeout=5)
        assert response.status_code == 200
        assert response.json()["code"] == 200
        assert user_agents == ["wiki-bot"] * 3
    finally:
        session.close()
        server.shutdown()
        server.server_close()
        thread.join()


def test_fetch_quotes_accepts_author_originals_and_long_text():
    long_text = "数千字长文\n～Fin～"
    session = FakeSession(
        [
            page(
                [
                    status(3, long_text, created=300),
                    status(4, "自己的转推", reposted=True, created=400),
                    status(5, "别人的内容", author="other", created=500),
                    status(2, "", created=200),
                ]
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session)

    assert quotes == {"3": long_text}
    assert newest == "3"
    assert session.calls == [
        (
            fxtwitter.TIMELINE_URL,
            {"count": 100, "with_replies": "1"},
            60,
        )
    ]


def test_fetch_quotes_follows_cursor_and_deduplicates():
    session = FakeSession(
        [
            page([status(3, "首版", created=300)], bottom="older"),
            page([status(3, "重复项", created=300), status(2, "较早", created=200)]),
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session)

    assert quotes == {"3": "首版", "2": "较早"}
    assert newest == "3"
    assert [call[1] for call in session.calls] == [
        {"count": 100, "with_replies": "1"},
        {"count": 100, "with_replies": "1", "cursor": "older"},
    ]


def test_fetch_quotes_stops_at_previous_original():
    session = FakeSession(
        [
            page(
                [
                    status(3, "新推", created=300),
                    status(2, "边界", created=200),
                    status(1),
                ],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, stop_id="2")

    assert quotes == {"3": "新推"}
    assert newest == "3"
    assert len(session.calls) == 1


def test_fetch_quotes_stops_before_migration_cutoff():
    session = FakeSession(
        [
            page(
                [status(3, "迁移期新推", created=300), status(1, "过旧", created=100)],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, stop_before=150)

    assert quotes == {"3": "迁移期新推"}
    assert newest == "3"
    assert len(session.calls) == 1


def test_fetch_quotes_accepts_204_empty_timeline():
    session = FakeSession([FakeResponse(204)])

    assert fxtwitter.fetch_quotes(session) == ({}, None)
    assert len(session.calls) == 1


def test_fetch_quotes_preserves_progress_before_204():
    session = FakeSession(
        [page([status(3, created=300)], bottom="older"), FakeResponse(204)]
    )

    assert fxtwitter.fetch_quotes(session) == ({"3": "正文"}, "3")
    assert len(session.calls) == 2


def test_fetch_quotes_stops_on_empty_page():
    session = FakeSession([page([], bottom="must-not-fetch")])

    assert fxtwitter.fetch_quotes(session) == ({}, None)
    assert len(session.calls) == 1


def test_fetch_quotes_rejects_repeated_cursor():
    session = FakeSession(
        [
            page([status(3)], bottom="same"),
            page([status(2)], bottom="same"),
        ]
    )

    with pytest.raises(RuntimeError, match="游标重复"):
        fxtwitter.fetch_quotes(session)


def test_fetch_quotes_rejects_error_payload():
    session = FakeSession([page([], code=500)])

    with pytest.raises(RuntimeError, match="code=500"):
        fxtwitter.fetch_quotes(session)


def test_latest_original_id_skips_reposts():
    session = FakeSession([page([status(9, reposted=True), status(7, "")])])

    assert fxtwitter.latest_original_id(session) == "7"
    assert len(session.calls) == 1


@pytest.mark.parametrize("kwargs", [{"stop_id": "2"}, {"stop_before": 150}])
def test_fetch_quotes_processes_entire_boundary_page(kwargs):
    session = FakeSession(
        [
            page(
                [
                    status(3, "新推", created=300),
                    status(2, "边界", created=100),
                    status(4, "页内乱序新推", created=400),
                ],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, **kwargs)

    assert quotes == {"3": "新推", "4": "页内乱序新推"}
    assert newest == "4"
    assert len(session.calls) == 1


@pytest.mark.parametrize(
    ("responses", "kwargs"),
    [
        ([FakeResponse(204)], {"stop_id": "2"}),
        ([page([], bottom="unused")], {"stop_id": "2"}),
        ([page([status(3, created=300)])], {"stop_id": "2"}),
        ([page([status(3, created=300)])], {"stop_before": 150}),
        ([FakeResponse(204)], {"stop_before": 150}),
        ([page([], bottom="unused")], {"stop_before": 150}),
    ],
)
def test_fetch_quotes_rejects_incomplete_boundary_traversal(responses, kwargs):
    session = FakeSession(responses)

    with pytest.raises(RuntimeError, match="未抵达"):
        fxtwitter.fetch_quotes(session, **kwargs)


def test_latest_original_id_uses_numeric_maximum_across_pages():
    session = FakeSession(
        [
            page([status(9)], bottom="older"),
            page([status(10)], bottom="older-still"),
            page([status(8)]),
        ]
    )

    assert fxtwitter.latest_original_id(session) == "10"
    assert len(session.calls) == 3


def null_cursor_page(results):
    return FakeResponse(200, {"code": 200, "results": results, "cursor": None})


def test_fetch_quotes_unbounded_accepts_null_cursor():
    session = FakeSession([null_cursor_page([status(3, "正文", created=300)])])

    assert fxtwitter.fetch_quotes(session) == ({"3": "正文"}, "3")
    assert len(session.calls) == 1


def test_fetch_quotes_bounded_null_cursor_before_boundary_fails_without_reaching():
    session = FakeSession([null_cursor_page([status(3, "正文", created=300)])])

    with pytest.raises(RuntimeError, match="未抵达"):
        fxtwitter.fetch_quotes(session, stop_id="2")


def test_fetch_quotes_empty_text_original_does_not_raise_watermark():
    session = FakeSession(
        [
            page(
                [
                    status(500, "", created=500),
                    status(400, "   ", created=400),
                    status(300, "有正文", created=300),
                    status(100, "边界", created=100),
                ],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, stop_id="100")

    assert quotes == {"300": "有正文"}
    assert newest == "300"


def test_fetch_quotes_only_empty_text_above_boundary_returns_none_newest():
    session = FakeSession(
        [
            page(
                [status(500, "", created=500), status(100, "边界", created=100)],
                bottom="must-not-fetch",
            )
        ]
    )

    assert fxtwitter.fetch_quotes(session, stop_id="100") == ({}, None)


def test_fetch_quotes_check_ids_recovers_below_stop_id_only():
    session = FakeSession(
        [
            page(
                [
                    status(400, "新", created=400),
                    status(200, "补文", created=200),
                    status(150, "非复查旧推", created=150),
                    status(300, "水位", created=300),
                ],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, stop_id="300", check_ids=["200"])

    assert quotes == {"400": "新", "200": "补文"}
    assert newest == "400"
    assert len(session.calls) == 1


def test_fetch_quotes_check_ids_seen_empty_does_not_fetch_extra_pages():
    empties = set()
    session = FakeSession(
        [
            page(
                [
                    status(400, "新", created=400),
                    status(350, "", created=350),
                    status(300, "水位", created=300),
                ],
                bottom="must-not-fetch",
            )
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(
        session, stop_id="300", check_ids=["350"], empty_ids=empties
    )

    assert quotes == {"400": "新"}
    assert newest == "400"
    assert empties == {"350"}
    assert len(session.calls) == 1


def test_fetch_quotes_missing_check_ids_accepts_natural_end_after_boundary():
    session = FakeSession(
        [
            page(
                [status(400, "新", created=400), status(300, "水位")],
                bottom="older",
            ),
            null_cursor_page([status(250, "旧", created=250)]),
        ]
    )

    quotes, newest = fxtwitter.fetch_quotes(session, stop_id="300", check_ids=["200"])

    assert quotes == {"400": "新"}
    assert newest == "400"
    assert len(session.calls) == 2


def test_fetch_quotes_missing_check_ids_stops_within_bounded_extra_pages():
    responses = [
        page([status(400, "新", created=400), status(300, "水位")], bottom="p0")
    ]
    for i in range(1, 20):
        responses.append(page([status(290 - i, "旧", created=290 - i)], bottom=f"p{i}"))
    session = FakeSession(responses)

    quotes, newest = fxtwitter.fetch_quotes(session, stop_id="300", check_ids=["200"])

    assert quotes == {"400": "新"}
    assert newest == "400"
    assert 2 <= len(session.calls) <= 10


def _snowflake(dt: datetime) -> str:
    return str((int(dt.timestamp() * 1000) - build.EPOCH) << 22)


def test_fetch_quotes_unifies_int_str_and_rejects_out_of_month_ids():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=build.JST)
    future = _snowflake(datetime(2027, 2, 1, 12, tzinfo=build.JST))
    valid = _snowflake(datetime(2026, 12, 10, 12, tzinfo=build.JST))
    ancient = _snowflake(datetime(2009, 12, 1, 12, tzinfo=build.JST))
    future_item = status(future, "未来越界")
    future_item["id"] = int(future)  # API 偶发返回 int 时也须统一为 str
    ancient_item = status(ancient, "过早越界")
    ancient_item["id"] = int(ancient)
    items = [
        future_item,
        status(valid, "合法新推"),
        ancient_item,
        status(int(future) + 10, "他人推不应记未决", author="other"),
    ]
    session = FakeSession([page(items)])

    unresolved = set()
    quotes, newest = fxtwitter.fetch_quotes(session, unresolved_ids=unresolved, now=now)

    assert quotes == {valid: "合法新推"}
    assert all(isinstance(k, str) for k in quotes)
    assert newest == valid
    assert unresolved == {future, ancient}


def test_fetch_quotes_invalid_id_types_do_not_crash_or_pollute_empty_ids():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=build.JST)
    items = []
    for raw_id in (True, "abc", "9" * 80):
        it = status("100", "正文")
        it["id"] = raw_id
        items.append(it)
    session = FakeSession([page(items)])

    empties, unresolved = set(), set()
    quotes, newest = fxtwitter.fetch_quotes(
        session, empty_ids=empties, unresolved_ids=unresolved, now=now
    )

    assert quotes == {} and newest is None
    assert empties == set()
    assert len(unresolved) == 3


def test_latest_original_id_uses_same_valid_id_rule_for_seeding():
    now = datetime(2026, 12, 15, 12, 0, tzinfo=build.JST)
    future = _snowflake(datetime(2027, 2, 1, 12, tzinfo=build.JST))
    valid = _snowflake(datetime(2026, 12, 10, 12, tzinfo=build.JST))
    f_item, v_item = status(future, "未来"), status(valid, "合法")
    f_item["id"], v_item["id"] = int(future), int(valid)
    session = FakeSession([page([f_item, v_item])])

    assert fxtwitter.latest_original_id(session, now=now) == valid

    only_bad = FakeSession([page([f_item])])
    with pytest.raises(RuntimeError, match="未找到长月原创"):
        fxtwitter.latest_original_id(only_bad, now=now)
