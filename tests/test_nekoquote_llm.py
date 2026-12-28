"""NekoQuote LLM 截断与重试行为（离线，不调用外部 API）。"""

import json
import re
import runpy
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import requests
import requests.adapters

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
from test_nekoquote_pull_wiki import OCT_TITLE, TID, TID2, make_world

import src.nekoquote as pkg
from src.nekoquote import build, deploy, llm, translate, verify_rt
from src.nekoquote import state as nq_state

USAGE = {"prompt_tokens": 12, "completion_tokens": 34, "total_tokens": 46}


class FakeResponse:
    status_code = 200

    def __init__(self, content: str, finish_reason: str):
        self.content = content
        self.finish_reason = finish_reason

    def json(self, **kwargs):
        return {
            "model": "gpt-6.3-astra",
            "usage": USAGE,
            "choices": [
                {
                    "message": {"content": self.content, "reasoning_content": ""},
                    "finish_reason": self.finish_reason,
                }
            ],
        }


def _config():
    return llm.OpenAIConfig(**_openai_config())


@pytest.fixture(autouse=True)
def _isolate_llm_log(tmp_path, monkeypatch):
    monkeypatch.setattr(
        llm, "LOG_FILE", tmp_path / "nekoquote_llm.jsonl", raising=False
    )
    monkeypatch.setattr(
        llm, "KEYS_FILE", tmp_path / "missing-secrets.json", raising=False
    )


class DiagnosticResponse:
    def __init__(self, status_code, *, headers=None, text="", data=None):
        self.status_code = status_code
        self.headers = headers or {}
        self.text = text
        self._data = data

    def json(self, **kwargs):
        return self._data if self._data is not None else json.loads(self.text)


def _openai_config(**changes):
    return {
        "api_key": "wiki-only-test-key",
        "model": "gpt-6.3-astra",
        "reasoning_effort": "low",
        **changes,
    }


def _configure_openai(**changes):
    config = {"llm": {"openai": _openai_config(**changes)}}
    llm.KEYS_FILE.write_text(json.dumps(config), encoding="utf-8")


def test_openai_translation_uses_one_project_config_for_both_fields(
    monkeypatch, tmp_path
):
    _configure_openai()
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-global-key")
    monkeypatch.setattr(
        requests.sessions,
        "get_netrc_auth",
        lambda *a: ("global-user", "not-this-project"),
    )
    monkeypatch.setattr(translate, "DATA", tmp_path)
    tid, qid = _tids(2)
    tw = {
        tid: {"author": "nezumiironyanko", "text": "回答", "reply_to": qid},
        qid: {"author": "reader", "text": "@name 質問"},
    }
    nq_state.write_json(tmp_path / "tweets.json", tw)
    prompts = []

    def send(self, req, **kwargs):
        assert req.method == "POST"
        assert req.url == "https://api.openai.com/v1/chat/completions"
        assert req.headers["Authorization"] == "Bearer wiki-only-test-key"
        payload = json.loads(req.body)
        prompts.append(payload["messages"][1]["content"])
        assert payload == {
            "model": "gpt-6.3-astra",
            "reasoning_effort": "low",
            "store": False,
            "max_completion_tokens": 32768,
            "messages": [
                {"role": "developer", "content": llm.SYSTEM_PROMPT},
                {"role": "user", "content": prompts[-1]},
            ],
        }
        _configure_openai(model="different", api_key="changed-test-key")
        return _adapter_response(req, {"content": "0\t译文"})

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    translate._run_translation()
    assert [p.splitlines()[-1] for p in prompts] == ["0\t回答", "0\t質問"]
    signed = {"provider": "openai", "model": "gpt-6.3-astra"}
    assert json.loads((tmp_path / "zh.json").read_bytes()) == {
        tid: {**signed, "zh": "译文"},
        qid: {**signed, "qzh": "译文"},
    }
    log = llm.LOG_FILE.read_text(encoding="utf-8")
    assert all(
        s not in log for s in ("test-key", "unrelated-global-key", "回答", "質問")
    )
    assert all(
        json.loads(line)["reasoning_effort"] == "low" for line in log.splitlines()
    )


def test_missing_openai_config_never_uses_subscription_or_global_key(
    monkeypatch, tmp_path
):
    monkeypatch.setattr(translate, "DATA", tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "unrelated-global-key")
    llm.KEYS_FILE.write_text(json.dumps({"llm": {"kimi": _openai_config()}}))
    nq_state.write_json(
        tmp_path / "tweets.json", {TID: {"author": "nezumiironyanko", "text": "原文"}}
    )
    monkeypatch.setattr(
        llm.requests, "post", lambda *a, **kw: pytest.fail("unexpected POST")
    )
    translate._run_translation()
    assert not llm.LOG_FILE.exists()
    assert not (tmp_path / "zh.json").exists()


@pytest.mark.parametrize(
    "changes",
    [
        {"api_key": " "},
        {"model": ""},
        {"reasoning_effort": "typo"},
        {"base_url": "https://example.invalid"},
    ],
)
def test_invalid_openai_config_fails_before_transport(changes):
    _configure_openai(**changes)
    with pytest.raises(ValueError, match="openai"):
        llm.get_config()


@pytest.mark.parametrize(
    "code",
    [
        "insufficient_quota",
        "credit_balance_exhausted",
        "organization_usage_limit_exceeded",
        "project_spend_limit_exceeded",
        "organization_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
    ],
)
def test_openai_exhaustion_is_not_transient(monkeypatch, code):
    _configure_openai()
    error = {"error": {"message": "sensitive text", "code": code}}
    response = DiagnosticResponse(429, text=json.dumps(error), data=error)
    monkeypatch.setattr(llm.requests, "post", lambda *a, **kw: response)
    monkeypatch.setattr(llm.time, "sleep", lambda _: pytest.fail("额度耗尽不重发"))
    budget = llm.RequestBudget(2)
    with pytest.raises(RuntimeError, match=code):
        llm.chat("text", budget=budget)
    assert budget.used == 1
    assert "sensitive text" not in llm.LOG_FILE.read_text(encoding="utf-8")


def test_transient_rate_limit_respects_retry_after(monkeypatch):
    _configure_openai()
    error = {"error": {"code": "rate_limit_exceeded"}}
    responses = [
        DiagnosticResponse(
            429, headers={"Retry-After": "7"}, data=error, text=json.dumps(error)
        ),
        FakeResponse("译文", "stop"),
    ]
    waits = []
    monkeypatch.setattr(llm.requests, "post", lambda *a, **kw: responses.pop(0))
    monkeypatch.setattr(llm.time, "sleep", waits.append)
    assert llm.chat("text") == "译文"
    assert waits == [7]


@pytest.mark.parametrize("failure", ["model", "refusal", "usage", "tool_calls"])
def test_unverified_response_never_becomes_translation(monkeypatch, failure):
    _configure_openai()
    data = FakeResponse("不应接纳", "stop").json()
    if failure == "model":
        data["model"] = "another-model"
    elif failure == "usage":
        data["usage"] = {"total_tokens": True}
    else:
        data["choices"][0]["message"][failure] = "not a translation"
    monkeypatch.setattr(
        llm.requests, "post", lambda *a, **kw: DiagnosticResponse(200, data=data)
    )
    with pytest.raises(RuntimeError):
        llm.chat("text")


def test_openai_secret_in_response_metadata_is_not_logged(monkeypatch, capsys):
    _configure_openai()
    response = DiagnosticResponse(
        200,
        headers={"x-request-id": "wiki-only-test-key"},
        data=FakeResponse("译文", "stop").json(),
    )
    monkeypatch.setattr(llm.requests, "post", lambda *a, **kw: response)
    assert llm.chat("原文") == "译文"
    log = llm.LOG_FILE.read_text(encoding="utf-8")
    assert "wiki-only-test-key" not in log + capsys.readouterr().out


def test_openai_timeout_is_not_replayed_or_logged_verbatim(monkeypatch, capsys):
    _configure_openai()
    budget = llm.RequestBudget(2)

    def timeout(*a, **kw):
        raise requests.ReadTimeout("wiki-only-test-key")

    monkeypatch.setattr(llm.requests, "post", timeout)
    with pytest.raises(RuntimeError, match="ReadTimeout") as error:
        llm.chat("原文", budget=budget)
    assert budget.used == 1
    assert "wiki-only-test-key" not in str(
        error.value
    ) + capsys.readouterr().out + llm.LOG_FILE.read_text(encoding="utf-8")


def test_http_diagnostics_are_logged(monkeypatch, tmp_path):
    monkeypatch.setattr(llm, "get_config", _config)
    log_path = tmp_path / "nekoquote_llm.jsonl"
    responses = [
        DiagnosticResponse(
            200,
            headers={"x-request-id": "req-success", "server": "test-server"},
            data={
                "id": "chatcmpl-test",
                "model": "gpt-6.3-astra",
                "choices": [
                    {
                        "message": {"content": "0\t译文", "reasoning_content": ""},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 12,
                    "completion_tokens": 34,
                    "total_tokens": 46,
                },
            },
        ),
        DiagnosticResponse(
            504,
            headers={
                "x-request-id": "req-504",
                "Retry-After": "7",
                "cf-ray": "cf-test",
                "server": "cloudflare",
            },
            text="upstream timeout",
        ),
    ]
    monkeypatch.setattr(llm.requests, "post", lambda *args, **kwargs: responses.pop(0))

    assert llm.chat("text", "system", 1000, 1) == "0\t译文"
    with pytest.raises(RuntimeError, match="HTTP 504"):
        llm.chat("text", "system", 1000, 1)

    events = [
        json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()
    ]
    requests = [e for e in events if e["event"] == "request_start"]
    responses = [e for e in events if e["event"] == "http_response"]
    assert len(requests) == len(responses) == 2
    assert requests[0]["payload_sha256"] == requests[1]["payload_sha256"]
    assert requests[0]["user_chars"] == 4
    assert requests[0]["system_chars"] == 6
    assert requests[0]["max_completion_tokens"] == 1000
    assert responses[0]["status"] == 200
    assert responses[0]["request_id"] == "req-success"
    assert responses[0]["server"] == "test-server"
    assert responses[0]["response_id"] == "chatcmpl-test"
    assert responses[0]["finish_reason"] == "stop"
    assert responses[0]["usage"]["total_tokens"] == 46
    assert responses[1]["status"] == 504
    assert responses[1]["request_id"] == "req-504"
    assert responses[1]["retry_after"] == "7"
    assert responses[1]["cf_ray"] == "cf-test"
    assert responses[1]["server"] == "cloudflare"
    assert responses[1]["error_chars"] == len("upstream timeout")
    assert "body_preview" not in responses[1]
    assert all(e["elapsed_s"] >= 0 for e in responses)


def test_partial_length_response_is_not_returned(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(
        llm.requests,
        "post",
        lambda *args, **kwargs: FakeResponse("0\t被截断", "length"),
    )
    with pytest.raises(RuntimeError, match="length"):
        llm.chat("text", "system", 32768, 3)


def test_openai_length_at_cap_does_not_retry(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    calls = []

    def post(url, headers, json, timeout, **kwargs):
        calls.append(json["max_completion_tokens"])
        return FakeResponse("", "length")

    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    with pytest.raises(RuntimeError, match="length"):
        llm.chat("text", "system", 32768, 3)
    assert calls == [32768]


def test_length_does_not_escalate_token_limit(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    calls = []

    def post(url, headers, json, timeout, **kwargs):
        calls.append(json["max_completion_tokens"])
        return FakeResponse("", "length")

    monkeypatch.setattr(llm.requests, "post", post)
    with pytest.raises(RuntimeError, match="length"):
        llm.chat("text", "system", 1000, 1)
    assert calls == [1000]


def test_run_batch_splits_length_errors(monkeypatch, tmp_path):
    (tmp_path / "lua_base").mkdir()
    (tmp_path / "tweets.json").write_text("{}", encoding="utf-8")
    (tmp_path / "zh.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pkg, "DATA", tmp_path)
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(build, "base_status_ids", lambda data: set(), raising=False)
    monkeypatch.delitem(sys.modules, "src.nekoquote.translate", raising=False)
    ns = runpy.run_module("src.nekoquote.translate")
    run_batch = ns["run_batch"]
    calls = []

    def fake_chat(prompt, **kwargs):
        calls.append(prompt)
        if len(calls) == 1:
            raise getattr(llm, "LengthError", RuntimeError)("finish_reason=length")
        ids = re.findall(r"(?m)^(\d+)\t", prompt)
        return "\n".join(f"{i}\t译文" for i in ids)

    monkeypatch.setitem(run_batch.__globals__, "chat", fake_chat)
    result = run_batch([("a", "甲"), ("b", "乙")], "")
    assert result == {"a": "译文", "b": "译文"}
    assert len(calls) == 3


def test_new_translation_records_provider_and_model(monkeypatch, tmp_path):
    (tmp_path / "lua_base").mkdir()
    tid = "2105311705297846272"  # 2026-10-01
    (tmp_path / "tweets.json").write_text(
        json.dumps({tid: {"text": "原文", "author": "nezumiironyanko"}}),
        encoding="utf-8",
    )
    (tmp_path / "zh.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(pkg, "DATA", tmp_path)
    monkeypatch.setattr(build, "base_status_ids", lambda data: set(), raising=False)
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(llm, "chat", lambda *args, **kwargs: "0\t译文")
    monkeypatch.delitem(sys.modules, "src.nekoquote.translate", raising=False)
    monkeypatch.setattr(sys, "argv", ["translate"])
    runpy.run_module("src.nekoquote.translate", run_name="__main__")
    record = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))[tid]
    assert record["zh"] == "译文"
    assert record["provider"] == "openai"
    assert record["model"] == "gpt-6.3-astra"


def _tids(n):
    base = datetime(2026, 10, 1, tzinfo=UTC)
    return [
        str((int((base + timedelta(minutes=i)).timestamp() * 1000) - build.EPOCH) << 22)
        for i in range(n)
    ]


def _setup_translate(monkeypatch, tmp_path, tw, zh=None, base_ids=None):
    (tmp_path / "lua_base").mkdir(exist_ok=True)
    (tmp_path / "tweets.json").write_text(
        json.dumps(tw, ensure_ascii=False), encoding="utf-8"
    )
    if zh is not None:
        (tmp_path / "zh.json").write_text(
            json.dumps(zh, ensure_ascii=False), encoding="utf-8"
        )
    monkeypatch.setattr(pkg, "DATA", tmp_path)
    monkeypatch.setattr(build, "DATA", tmp_path)
    if base_ids is not None:
        monkeypatch.setattr(
            build,
            "base_status_ids",
            lambda data: set(base_ids(data)) if callable(base_ids) else set(base_ids),
            raising=False,
        )
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)


def _run_translate(monkeypatch):
    monkeypatch.delitem(sys.modules, "src.nekoquote.translate", raising=False)
    monkeypatch.setattr(sys, "argv", ["translate"])
    return runpy.run_module("src.nekoquote.translate", run_name="__main__")


def test_openai_does_not_spoof_user_agent(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    seen_headers = []

    def post(url, headers=None, json=None, timeout=None, **kwargs):
        seen_headers.append(headers or {})
        return FakeResponse("译文", "stop")

    monkeypatch.setattr(llm.requests, "post", post)
    assert llm.chat("原文") == "译文"
    ua = seen_headers[0].get("User-Agent", "")
    assert "claude" not in ua.lower()


@pytest.mark.parametrize("finish_reason", ["tool_calls", None, "unknown", ""])
def test_finish_reason_only_stop_is_accepted(monkeypatch, finish_reason):
    monkeypatch.setattr(llm, "get_config", _config)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        return FakeResponse("0\t非 stop 的内容", finish_reason)

    monkeypatch.setattr(llm.requests, "post", post)
    with pytest.raises(RuntimeError):
        llm.chat("text", "system", 1000, 3)
    assert len(calls) == 1


def test_content_filter_response_rejected_without_partial_content(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    calls = []

    def post(*args, **kwargs):
        calls.append(1)
        return FakeResponse("0\t被拦截的部分译文", "content_filter")

    monkeypatch.setattr(llm.requests, "post", post)
    cf_cls = getattr(llm, "ContentFilterError", None)
    assert cf_cls is not None
    with pytest.raises(cf_cls) as exc_info:
        llm.chat("原文")
    assert "content_filter" in str(exc_info.value)
    assert "被拦截的部分译文" not in str(exc_info.value)
    assert len(calls) == 1


@pytest.mark.parametrize("status", [400, 503])
def test_http_error_body_content_filter_raises_filter_error(monkeypatch, status):
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(
        llm.time, "sleep", lambda _: pytest.fail("过滤不是可重试的网关错误")
    )
    monkeypatch.setattr(
        llm.requests,
        "post",
        lambda *a, **k: DiagnosticResponse(
            status,
            headers={},
            text='{"error": {"code": "content_filter", "message": "不应落日志的输入"}}',
        ),
    )
    cf_cls = getattr(llm, "ContentFilterError", None)
    assert cf_cls is not None
    with pytest.raises(cf_cls):
        llm.chat("原文")
    assert "不应落日志的输入" not in llm.LOG_FILE.read_text(encoding="utf-8")


def test_shared_http_budget_caps_actual_sends(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    posts = []

    def post(*args, **kwargs):
        posts.append(1)
        return DiagnosticResponse(504, headers={}, text="upstream timeout")

    monkeypatch.setattr(llm.requests, "post", post)
    budget_cls = getattr(llm, "RequestBudget", None)
    budget_err = getattr(llm, "BudgetExceededError", None)
    assert budget_cls is not None and budget_err is not None

    budget = budget_cls(5)
    for _ in range(3):
        with pytest.raises(RuntimeError):
            llm.chat("原文", max_attempts=6, budget=budget)
    assert len(posts) == budget.used == 5

    # 跨多次 chat 调用共享同一预算，前一次成功也只计一次实际 HTTP 发送
    posts.clear()

    def mixed_post(*args, **kwargs):
        if not posts:
            posts.append(1)
            return FakeResponse("译文", "stop")
        posts.append(1)
        return DiagnosticResponse(504, headers={}, text="upstream timeout")

    monkeypatch.setattr(llm.requests, "post", mixed_post)
    budget2 = budget_cls(4)
    assert llm.chat("甲", budget=budget2) == "译文"
    with pytest.raises(budget_err):
        llm.chat("乙", max_attempts=6, budget=budget2)
    assert len(posts) == budget2.used == 4


def test_checkpoint_first_50_saved_when_51st_truncated(monkeypatch, tmp_path):
    tids = _tids(51)
    tw = {
        tid: {"text": f"推文{i}", "author": "nezumiironyanko"}
        for i, tid in enumerate(tids, start=1)
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=set())

    def fake_chat(prompt, **kwargs):
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        if any(t == "推文51" for _, t in pairs):
            raise llm.LengthError("finish_reason=length")
        return "\n".join(f"{idx}\t译{txt}" for idx, txt in pairs)

    monkeypatch.setattr(llm, "chat", fake_chat)
    with pytest.raises(SystemExit) as exc_info:
        _run_translate(monkeypatch)
    assert exc_info.value.code != 0

    saved = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    for i, tid in enumerate(tids[:50], start=1):
        assert saved[tid]["zh"] == f"译推文{i}"
        assert saved[tid]["provider"] == "openai"
        assert saved[tid]["model"] == "gpt-6.3-astra"
    assert "zh" not in saved.get(tids[50], {})


def test_missing_items_bounded_without_recursive_storm(monkeypatch, tmp_path):
    _setup_translate(monkeypatch, tmp_path, {}, zh={}, base_ids=set())
    ns = _run_translate(monkeypatch)
    run_batch = ns["run_batch"]
    calls = []

    def fake_chat(prompt, **kwargs):
        calls.append(prompt)
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        return "\n".join(f"{idx}\t译{txt}" for idx, txt in pairs if txt != "缺漏乙")

    monkeypatch.setitem(run_batch.__globals__, "chat", fake_chat)
    with pytest.raises(SystemExit):
        run_batch([("a", "缺漏甲"), ("b", "缺漏乙"), ("c", "缺漏丙")], "")
    assert len(calls) <= 6


def test_504_uses_shared_bounded_http_budget(monkeypatch, tmp_path):
    tids = _tids(2)
    tw = {
        tid: {"text": f"原文{i}", "author": "nezumiironyanko"}
        for i, tid in enumerate(tids)
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=set())
    posts = []

    def post(*args, **kwargs):
        posts.append(1)
        return DiagnosticResponse(504, headers={}, text="upstream timeout")

    monkeypatch.setattr(llm.requests, "post", post)
    with pytest.raises((SystemExit, RuntimeError)):
        _run_translate(monkeypatch)
    assert 0 < len(posts) <= 12


def test_run_batch_budget_not_reset_on_splits(monkeypatch, tmp_path):
    _setup_translate(monkeypatch, tmp_path, {}, zh={}, base_ids=set())
    ns = _run_translate(monkeypatch)
    posts = []

    def post(*args, **kwargs):
        posts.append(1)
        return DiagnosticResponse(504, headers={}, text="upstream timeout")

    monkeypatch.setattr(llm.requests, "post", post)
    budget = llm.RequestBudget(4)
    with pytest.raises((SystemExit, RuntimeError)):
        ns["run_batch"]([("a", "甲"), ("b", "乙")], "", budget=budget)
    assert len(posts) == budget.used == 4


def test_content_filter_isolated_persisted_and_not_rebilled(monkeypatch, tmp_path):
    t0, t1, t2, qid = _tids(4)
    tw = {
        t0: {"text": "正常甲", "author": "nezumiironyanko"},
        t1: {"text": "禁词原文", "author": "nezumiironyanko"},
        t2: {
            "text": "正常乙",
            "author": "nezumiironyanko",
            "reply_to": qid,
        },
        qid: {"text": "@fan 禁词提问", "author": "fan"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=set())
    prompts = []

    def post(url, headers=None, json=None, timeout=None, **kwargs):
        assert json is not None
        prompt = json["messages"][-1]["content"]
        prompts.append(prompt)
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        if any("禁词" in text for _, text in pairs):
            data = {
                "id": "cf",
                "choices": [
                    {
                        "message": {
                            "content": "0\t被拦截的部分内容",
                            "reasoning_content": "",
                        },
                        "finish_reason": "content_filter",
                    }
                ],
            }
        else:
            data = {
                "id": "ok",
                "choices": [
                    {
                        "message": {
                            "content": "\n".join(
                                f"{i}\t译:{text}" for i, text in pairs
                            ),
                            "reasoning_content": "",
                        },
                        "finish_reason": "stop",
                    }
                ],
            }
        return DiagnosticResponse(
            200, data={**data, "model": "gpt-6.3-astra", "usage": USAGE}
        )

    monkeypatch.setattr(llm.requests, "post", post)
    _run_translate(monkeypatch)

    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    assert done[t0]["zh"] == "译:正常甲"
    assert not done.get(t1, {}).get("zh")
    assert done[t2]["zh"] == "译:正常乙"
    assert "qzh" not in done[t2]
    assert not done.get(qid, {}).get("qzh")
    assert "zh" not in done.get(qid, {})

    blocked = json.loads((tmp_path / "zh_blocked.json").read_text(encoding="utf-8"))
    assert blocked
    assert {entry["field"] for entry in blocked} == {"zh", "qzh"}

    # 第二轮：被隔离的正文与提问都不得再次进入 prompt（零重复付费）
    prompts.clear()
    _run_translate(monkeypatch)
    assert prompts == []
    assert all("禁词" not in p for p in prompts)


def test_content_filter_block_persisted_before_later_failure(monkeypatch, tmp_path):
    t0, t1 = _tids(2)
    tw = {
        t0: {"text": "a_禁词", "author": "nezumiironyanko"},
        t1: {"text": "z_截断", "author": "nezumiironyanko"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=set())

    def fake_chat(prompt, **kwargs):
        if "z_截断" in prompt:
            raise llm.LengthError("finish_reason=length")
        if "a_禁词" in prompt:
            raise llm.ContentFilterError("content_filter")
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        return "\n".join(f"{idx}\t译{txt}" for idx, txt in pairs)

    monkeypatch.setattr(llm, "chat", fake_chat)
    with pytest.raises(SystemExit):
        _run_translate(monkeypatch)

    assert (tmp_path / "zh_blocked.json").exists()
    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    assert not done.get(t0, {}).get("zh")
    raw_blocked = (tmp_path / "zh_blocked.json").read_text(encoding="utf-8")
    assert "a_禁词" in raw_blocked

    # 下一轮即使只剩被过滤原文，也不会再送入模型
    tw2 = {t0: tw[t0]}
    (tmp_path / "tweets.json").write_text(
        json.dumps(tw2, ensure_ascii=False), encoding="utf-8"
    )

    def no_resend_chat(prompt, **kwargs):
        raise AssertionError(f"已隔离原文被重新发送: {prompt[:80]}")

    monkeypatch.setattr(llm, "chat", no_resend_chat)
    _run_translate(monkeypatch)


def test_legacy_blocks_cover_body_and_repeated_questions(monkeypatch, tmp_path):
    a, b, q1, q2 = _tids(4)
    tweets = {
        a: {"text": "正文 https://t.co/a", "author": "nezumiironyanko", "reply_to": q1},
        b: {"text": "正文", "author": "nezumiironyanko", "reply_to": q2},
        q1: {"text": "@a 提问", "author": "fan"},
        q2: {"text": "@b 提问", "author": "fan"},
    }
    _setup_translate(monkeypatch, tmp_path, tweets)
    blocked = tmp_path / "zh_blocked.json"
    blocked.write_text(json.dumps([["正文", "正文"], [q1, "提问"]]), encoding="utf-8")
    monkeypatch.setattr(llm, "chat", lambda *a, **k: pytest.fail("旧隔离记录不得重发"))
    _run_translate(monkeypatch)
    _run_translate(monkeypatch)
    assert json.loads(blocked.read_text(encoding="utf-8")) == [
        {"field": "zh", "key": "正文", "text": "正文"},
        {"field": "qzh", "key": q1, "text": "提问"},
    ]


def test_same_text_cannot_bypass_block(monkeypatch, tmp_path):
    a, b = _tids(2)
    tw = {k: {"author": "nezumiironyanko", "text": "原文"} for k in (a, b)}
    zh = {a: {"zh": "译文", "provider": "p", "model": "m"}, b: {"zh_blocked": True}}
    _setup_translate(monkeypatch, tmp_path, tw, zh)
    monkeypatch.setattr(llm, "chat", lambda *a, **kw: pytest.fail("隔离原文不得送出"))
    _run_translate(monkeypatch)
    assert json.loads((tmp_path / "zh.json").read_text(encoding="utf-8")) == zh


def test_same_text_reuse_real_attribution_and_preserve_records(monkeypatch, tmp_path):
    tid_a, tid_b, tid_c, tid_d, tid_e, tid_f = _tids(6)
    tw = {
        tid_a: {"text": "同文 https://t.co/aaa", "author": "nezumiironyanko"},
        tid_b: {"text": "同文 https://t.co/bbb", "author": "nezumiironyanko"},
        tid_c: {"text": "同文 https://t.co/ccc", "author": "nezumiironyanko"},
        tid_d: {"text": "同文 https://t.co/ddd", "author": "nezumiironyanko"},
        tid_e: {"text": "无署名源 https://t.co/eee", "author": "nezumiironyanko"},
        tid_f: {"text": "无署名源 https://t.co/fff", "author": "nezumiironyanko"},
    }
    zh = {
        tid_a: {"zh": "已有译A", "provider": "deepseek", "model": "ds-1"},
        tid_c: {"zh": "人工另一译", "provider": "kimi", "model": "old-m"},
        tid_d: {"zh_deleted": True},
        tid_e: {"zh": "无署名旧译"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh=zh, base_ids=set())
    prompts = []

    def fake_chat(prompt, **kwargs):
        prompts.append(prompt)
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        assert all(t == "无署名源" for _, t in pairs)
        return "\n".join(f"{idx}\t新模型译" for idx, _ in pairs)

    monkeypatch.setattr(llm, "chat", fake_chat)
    _run_translate(monkeypatch)

    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    # 复用真实来源署名（不是当前 get_config 的模型）
    assert done[tid_b]["zh"] == "已有译A"
    assert done[tid_b]["provider"] == "deepseek"
    assert done[tid_b]["model"] == "ds-1"
    # 绝不覆盖已有不同译文，也不改写其原署名
    assert done[tid_a]["zh"] == "已有译A"
    assert done[tid_a]["provider"] == "deepseek"
    assert done[tid_c]["zh"] == "人工另一译"
    assert done[tid_c]["model"] == "old-m"
    # tombstone 保留且不写入 zh
    assert done[tid_d]["zh_deleted"] is True
    assert "zh" not in done[tid_d]
    # 无署名记录不外推复用、不借用当前模型署名补写；缺译的 tid 走新模型翻译并如实署名
    assert done[tid_e]["zh"] == "无署名旧译"
    assert "provider" not in done[tid_e]
    assert "model" not in done[tid_e]
    assert done[tid_f]["zh"] == "新模型译"
    assert done[tid_f]["provider"] == "openai"
    assert done[tid_f]["model"] == "gpt-6.3-astra"
    assert prompts and all("同文" not in p for p in prompts)


def test_question_translation_attributed_and_tombstone_kept(monkeypatch, tmp_path):
    t0, q_ok, q_tomb, q_keep = _tids(4)
    tw = {
        t0: {"text": "回答", "author": "nezumiironyanko", "reply_to": q_ok},
        q_ok: {"text": "@a 提问甲", "author": "fan"},
        q_tomb: {"text": "@a 提问乙", "author": "fan"},
        q_keep: {"text": "@a 提问丙", "author": "fan"},
    }
    # q_tomb / q_keep 需被 merged 中的推 reply_to 引用才进入提问候选
    tw["2105311705297846273"] = {
        "text": "回答2",
        "author": "nezumiironyanko",
        "reply_to": q_tomb,
    }
    tw["2105311705297846274"] = {
        "text": "回答3",
        "author": "nezumiironyanko",
        "reply_to": q_keep,
    }
    zh = {
        q_tomb: {"qzh_deleted": True},
        q_keep: {"qzh": "已有提问译", "provider": "kimi", "model": "m0"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh=zh, base_ids=set())

    def fake_chat(prompt, **kwargs):
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        return "\n".join(f"{idx}\t译:{text}" for idx, text in pairs)

    monkeypatch.setattr(llm, "chat", fake_chat)
    _run_translate(monkeypatch)

    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    assert done[q_ok]["qzh"] == "译:提问甲"
    assert done[q_ok]["provider"] == "openai"
    assert done[q_ok]["model"] == "gpt-6.3-astra"
    assert "zh" not in done[q_ok]
    assert done[q_tomb]["qzh_deleted"] is True and "qzh" not in done[q_tomb]
    assert done[q_keep]["qzh"] == "已有提问译"


def test_baseline_ids_use_contract_base_status_ids(monkeypatch, tmp_path):
    tid_base, tid_mentioned = _tids(2)
    base_lua = build.emit_table(
        [
            {
                "fields": [
                    (
                        "src",
                        '"',
                        f"2026-10-01 [https://twitter.com/nezumiironyanko/status/{tid_base} 原推]",
                    ),
                    (
                        "t",
                        '"',
                        f"正文引用 https://twitter.com/nezumiironyanko/status/{tid_mentioned}",
                    ),
                ]
            }
        ]
    )
    tw = {
        tid_base: {"text": "基线内原文", "author": "nezumiironyanko"},
        tid_mentioned: {"text": "非基线原文", "author": "nezumiironyanko"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=None)
    (tmp_path / "lua_base" / "2026-10.lua").write_text(base_lua, encoding="utf-8")

    calls = []

    def fake_base_status_ids(data):
        calls.append(data)
        ids = set()
        for f in sorted((data / "lua_base").glob("*.lua")):
            for fields, _ in build.parse_table(f.read_text(encoding="utf-8")):
                src = build.fget(fields, "src") or ""
                ids.update(build.STATUS_RE.findall(src))
        return ids

    monkeypatch.setattr(build, "base_status_ids", fake_base_status_ids, raising=False)

    def fake_chat(prompt, **kwargs):
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        return "\n".join(f"{idx}\t译:{text}" for idx, text in pairs)

    monkeypatch.setattr(llm, "chat", fake_chat)
    _run_translate(monkeypatch)

    assert calls == [tmp_path]
    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    assert tid_base not in done
    assert done[tid_mentioned]["zh"] == f"译:{tw[tid_mentioned]['text']}"


def _offline_session(monkeypatch):
    monkeypatch.setattr(requests.sessions.Session, "trust_env", False, raising=False)
    monkeypatch.setattr(requests.sessions, "get_netrc_auth", lambda *a: None)


def _adapter_response(req, message, *, status=200, headers=None, finish="stop"):
    r = requests.Response()
    r.request = req
    r.url = req.url
    r._content_consumed = True
    r.status_code = status
    r.headers["Content-Type"] = "application/json"
    for k, v in (headers or {}).items():
        r.headers[k] = v
    payload = {
        "model": json.loads(req.body)["model"],
        "usage": USAGE,
        "choices": [{"finish_reason": finish, "message": message}],
    }
    r._content = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return r


_LLM_PY = Path(llm.__file__).resolve()


@pytest.mark.parametrize(
    "argv_tail", [["--help"], ["--unknown-option"], ["--self"], []]
)
def test_llm_cli_help_unknown_and_no_args_never_touch_service(monkeypatch, argv_tail):
    class Reached(Exception):
        pass

    calls = []
    watched = {
        "get_config",
        "_log_event",
        "chat",
    }

    def trace(frame, event, arg):
        if (
            event == "call"
            and Path(frame.f_code.co_filename).resolve() == _LLM_PY
            and frame.f_code.co_name in watched
        ):
            calls.append(frame.f_code.co_name)
            raise Reached(frame.f_code.co_name)

    def no_http(self, req, **kwargs):
        raise AssertionError("CLI 入口未授权发出 HTTP 请求")

    monkeypatch.setattr(sys, "argv", ["llm", *argv_tail])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", no_http)
    code = None
    monkeypatch.delitem(sys.modules, "src.nekoquote.llm", raising=False)
    sys.setprofile(trace)
    try:
        runpy.run_module("src.nekoquote.llm", run_name="__main__")
    except Reached as exc:
        pytest.fail(f"未授权 CLI 入口调用了 {exc}")
    except SystemExit as exc:
        code = exc.code
    finally:
        sys.setprofile(None)
    assert code == (2 if argv_tail and argv_tail != ["--help"] else 0)
    assert calls == []


def test_llm_cli_explicit_self_test_reaches_model(monkeypatch):
    class Reached(Exception):
        pass

    calls = []

    def trace(frame, event, arg):
        if (
            event == "call"
            and Path(frame.f_code.co_filename).resolve() == _LLM_PY
            and frame.f_code.co_name == "get_config"
        ):
            calls.append(frame.f_code.co_name)
            raise Reached

    monkeypatch.setattr(sys, "argv", ["llm", "--self-test"])
    monkeypatch.delitem(sys.modules, "src.nekoquote.llm", raising=False)
    sys.setprofile(trace)
    try:
        with pytest.raises(Reached):
            runpy.run_module("src.nekoquote.llm", run_name="__main__")
    finally:
        sys.setprofile(None)
    assert calls and calls[0] == "get_config"


def test_redirect_does_not_bypass_http_budget(monkeypatch):
    monkeypatch.setattr(llm, "get_config", _config)
    monkeypatch.setattr(llm.time, "sleep", lambda _: None)
    _offline_session(monkeypatch)

    attempts = []

    def send_redirect(self, req, **kwargs):
        attempts.append((req.method, req.url))
        if len(attempts) == 1:
            return _adapter_response(
                req,
                {},
                status=307,
                headers={"Location": "https://example.invalid/routed"},
            )
        return _adapter_response(req, {"content": "跳转后译文"})

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send_redirect)
    budget = llm.RequestBudget(1)
    with pytest.raises(RuntimeError, match="307"):
        llm.chat("原文", budget=budget)
    assert attempts == [("POST", "https://api.openai.com/v1/chat/completions")]
    assert budget.used == 1

    # 不跳转正例：适配器一次 POST，预算计 1，正常译文可用；下一次预算耗尽不发请求
    plain_attempts = []

    def send_ok(self, req, **kwargs):
        plain_attempts.append(req.url)
        return _adapter_response(req, {"content": "正常译文"})

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send_ok)
    budget2 = llm.RequestBudget(1)
    assert llm.chat("原文", budget=budget2) == "正常译文"
    assert len(plain_attempts) == 1 and budget2.used == 1
    with pytest.raises(llm.BudgetExceededError):
        llm.chat("原文", budget=budget2)
    assert len(plain_attempts) == 1


def test_same_question_text_quarantine_rechecked_across_splits_and_restart(
    monkeypatch, tmp_path
):
    t0, t1, q1, q2 = _tids(4)
    tw = {
        t0: {"text": "", "author": "nezumiironyanko", "reply_to": q1},
        t1: {"text": "", "author": "nezumiironyanko", "reply_to": q2},
        q1: {"text": "@a 原始提问", "author": "reader1"},
        q2: {"text": "@b 原始提问", "author": "reader2"},
    }
    _setup_translate(monkeypatch, tmp_path, tw, zh={}, base_ids=set())
    monkeypatch.setattr(translate, "DATA", tmp_path)
    monkeypatch.setattr(translate, "get_config", _config)

    calls = []

    def fake_chat(prompt, **kwargs):
        blocked_file = tmp_path / "zh_blocked.json"
        blocked = (
            json.loads(blocked_file.read_text(encoding="utf-8"))
            if blocked_file.exists()
            else []
        )
        blocked_texts = {e["text"] for e in blocked}
        texts = [t for _, t in re.findall(r"(?m)^(\d+)\t(.*)$", prompt)]
        calls.append((texts, blocked_texts))
        raise llm.ContentFilterError("content_filter")

    monkeypatch.setattr(translate, "chat", fake_chat)
    translate._run_translation()

    # 首次同批触线 + 左半单条触线落盘后，右半同文不得再交给 chat
    assert len(calls) == 2
    for texts, already_blocked in calls:
        assert not (set(texts) & already_blocked)

    blocked_after_first = json.loads(
        (tmp_path / "zh_blocked.json").read_text(encoding="utf-8")
    )
    assert any(
        e["field"] == "qzh" and e["text"] == "原始提问" for e in blocked_after_first
    )
    done = json.loads((tmp_path / "zh.json").read_text(encoding="utf-8"))
    assert not done.get(q1, {}).get("qzh") and not done.get(q2, {}).get("qzh")

    # 重启后再跑：隔离文本零重发、隔离清单不重复增长
    def forbidden_chat(*args, **kwargs):
        raise AssertionError("重启后已隔离提问不得重发")

    monkeypatch.setattr(translate, "chat", forbidden_chat)
    translate._run_translation()
    assert json.loads((tmp_path / "zh_blocked.json").read_text(encoding="utf-8")) == (
        blocked_after_first
    )


def _make_world_with_adapter(monkeypatch, tmp_path, responder):
    """以合成 HTTPAdapter.send 驱动真实解包、批量解析、落盘、构建、校验与内存部署。"""
    data, _, wiki = make_world(monkeypatch, tmp_path, {}, {})
    tw = {
        TID: {"text": "甲原文", "author": "nezumiironyanko"},
        TID2: {"text": "乙原文", "author": "nezumiironyanko"},
    }
    nq_state.write_json(data / "tweets.json", tw)
    monkeypatch.setattr(translate, "DATA", data)
    cfg = llm.OpenAIConfig(**_openai_config(model="fixture-model"))
    monkeypatch.setattr(llm, "get_config", lambda *a, **k: cfg)
    monkeypatch.setattr(translate, "get_config", lambda *a, **k: cfg)
    _offline_session(monkeypatch)

    budgets = []
    real_budget_cls = translate.RequestBudget

    def make_budget(limit):
        b = real_budget_cls(limit)
        budgets.append(b)
        return b

    monkeypatch.setattr(translate, "RequestBudget", make_budget)

    adapter_calls = []

    def send(self, req, **kwargs):
        body = json.loads(req.body.decode("utf-8"))
        prompt = body["messages"][-1]["content"]
        pairs = re.findall(r"(?m)^(\d+)\t(.*)$", prompt)
        adapter_calls.append(pairs)
        message, finish = responder(pairs, len(adapter_calls))
        if isinstance(message, str):
            message = {"content": message}
        return _adapter_response(req, message, finish=finish)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    return data, wiki, adapter_calls, budgets


def _remote_fields_by_tid(wiki_text):
    out = {}
    for fields, _ in build.parse_table(wiki_text):
        m = build.STATUS_RE.search(build.fget(fields, "src") or "")
        if m:
            out[m.group(1)] = fields
    return out


def _deploy_and_verify(data, wiki):
    build.main(data)
    assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    return _remote_fields_by_tid(wiki[OCT_TITLE])


def test_pipeline_accepts_unique_ids_and_deploys_correct_fields_and_credit(
    monkeypatch, tmp_path
):
    def responder(pairs, n):
        return "0\t译甲\n1\t译乙", "stop"

    data, wiki, adapter_calls, budgets = _make_world_with_adapter(
        monkeypatch, tmp_path, responder
    )
    translate._run_translation()
    assert len(adapter_calls) == 1 and budgets[0].used == 1

    saved = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved[TID] == {"zh": "译甲", "provider": "openai", "model": "fixture-model"}
    assert saved[TID2] == {"zh": "译乙", "provider": "openai", "model": "fixture-model"}

    remote = _deploy_and_verify(data, wiki)
    assert build.fget(remote[TID], "t") == "译甲"
    assert "译甲" not in (build.fget(remote[TID], "src") or "")
    assert (build.fget(remote[TID], "src") or "").endswith(
        " · 译：OpenAI fixture-model"
    )
    assert build.fget(remote[TID2], "t") == "译乙"
    assert (build.fget(remote[TID2], "src") or "").endswith(
        " · 译：OpenAI fixture-model"
    )


@pytest.mark.parametrize(
    ("content", "forbidden"),
    [
        ("0\t译甲\n1\t译乙\n0\t冲突行", ["译甲", "译乙", "冲突行"]),
        ("0\t译甲\n5\t越界行", ["越界行"]),
        ("0\t译甲\n以下是翻译说明", ["以下是翻译说明"]),
    ],
)
def test_pipeline_rejects_structural_errors_without_paid_retry_or_partial_write(
    monkeypatch, tmp_path, content, forbidden
):
    def responder(pairs, n):
        return content, "stop"

    data, wiki, adapter_calls, budgets = _make_world_with_adapter(
        monkeypatch, tmp_path, responder
    )
    with pytest.raises(SystemExit) as exc_info:
        translate._run_translation()
    assert exc_info.value.code

    # 结构错误不得触发缺项补试、二分拆分等新付费请求
    assert len(adapter_calls) == 1
    assert budgets[0].used == 1
    saved = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert "zh" not in saved.get(TID, {}) and "zh" not in saved.get(TID2, {})

    remote = _deploy_and_verify(data, wiki)
    assert build.fget(remote[TID], "t") is None
    assert build.fget(remote[TID2], "t") is None
    assert " · 译：" not in (build.fget(remote[TID], "src") or "")
    assert " · 译：" not in (build.fget(remote[TID2], "src") or "")
    for text in forbidden:
        assert text not in wiki[OCT_TITLE]


def test_structural_error_keeps_confirmed_prior_batch_checkpoint(monkeypatch, tmp_path):
    def responder(pairs, n):
        if n == 1:
            return "0\t译甲", "stop"
        return "0\t乙译\n0\t乙冲突", "stop"

    data, wiki, adapter_calls, budgets = _make_world_with_adapter(
        monkeypatch, tmp_path, responder
    )
    monkeypatch.setattr(translate, "BATCH", 1)
    with pytest.raises(SystemExit) as exc_info:
        translate._run_translation()
    assert exc_info.value.code
    assert len(adapter_calls) == 2 and budgets[0].used == 2

    saved = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved[TID] == {"zh": "译甲", "provider": "openai", "model": "fixture-model"}
    assert "zh" not in saved.get(TID2, {})

    remote = _deploy_and_verify(data, wiki)
    assert build.fget(remote[TID], "t") == "译甲"
    assert (build.fget(remote[TID], "src") or "").endswith(
        " · 译：OpenAI fixture-model"
    )
    assert build.fget(remote[TID2], "t") is None
    assert "乙译" not in wiki[OCT_TITLE] and "乙冲突" not in wiki[OCT_TITLE]


def test_pipeline_rejects_reasoning_fallback_when_content_empty(monkeypatch, tmp_path):
    def responder(pairs, n):
        return (
            {
                "content": "",
                "reasoning_content": "</final>0\t非正文甲\n1\t非正文乙",
            },
            "stop",
        )

    data, wiki, adapter_calls, budgets = _make_world_with_adapter(
        monkeypatch, tmp_path, responder
    )
    with pytest.raises(SystemExit) as exc_info:
        translate._run_translation()
    assert exc_info.value.code
    assert len(adapter_calls) == 1 and budgets[0].used == 1
    saved = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert "zh" not in saved.get(TID, {}) and "zh" not in saved.get(TID2, {})

    remote = _deploy_and_verify(data, wiki)
    assert build.fget(remote[TID], "t") is None
    assert build.fget(remote[TID2], "t") is None
    assert "非正文甲" not in wiki[OCT_TITLE] and "非正文乙" not in wiki[OCT_TITLE]


def test_normal_missing_item_retries_only_missing_subset_then_restarts_clean(
    monkeypatch, tmp_path
):
    def responder(pairs, n):
        if n == 1:
            assert [t for _, t in pairs] == ["甲原文", "乙原文"]
            return "0\t译甲", "stop"
        return "0\t译乙", "stop"

    data, wiki, adapter_calls, budgets = _make_world_with_adapter(
        monkeypatch, tmp_path, responder
    )
    translate._run_translation()
    assert len(adapter_calls) == 2 and budgets[0].used == 2
    # 第二次请求只含缺失的第 2 条（子批内编号重排为 0）
    assert adapter_calls[1] == [("0", "乙原文")]

    saved = json.loads((data / "zh.json").read_text(encoding="utf-8"))
    assert saved[TID]["zh"] == "译甲" and saved[TID2]["zh"] == "译乙"
    _deploy_and_verify(data, wiki)
    assert build.fget(_remote_fields_by_tid(wiki[OCT_TITLE])[TID], "t") == "译甲"
    assert build.fget(_remote_fields_by_tid(wiki[OCT_TITLE])[TID2], "t") == "译乙"

    # 重启后两条均已确认，零新增付费请求
    translate._run_translation()
    assert len(adapter_calls) == 2
