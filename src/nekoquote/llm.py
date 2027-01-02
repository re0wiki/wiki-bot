"""语录管线 OpenAI Chat Completions 客户端。

- 临时限流和网关错误指数退避（尊重 Retry-After），额度耗尽停止
- finish_reason 只接纳 stop 且 content 非空（不回退 reasoning_content）；
  length/content_filter 单独抛错且不返回部分内容
- 共享 HTTP 预算（RequestBudget）在实际 requests.post 前扣减，超限在出网前拦截；
  关闭自动跳转，避免 3xx 在底层隐式重发绕过预算
- 译名保障 = prompt 注入（glossary_lines）：推文中出现的译名表实体按 ja 面形态
  确定性检出并给出 ja→zh 对照；ja 面形态歧义（多名共用）的不注入
"""

import hashlib
import json
import re
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import requests

PROVIDER = "openai"
ENDPOINT = "https://api.openai.com/v1/chat/completions"
KEYS_FILE = Path(__file__).parents[2] / "secrets.json"
LOG_FILE = Path(__file__).parents[2] / "logs" / "nekoquote_llm.jsonl"

_GLOSSARY: dict[str, str] | None = None

# 与普通词同形的 ja 面形态不注入（ジュース=果汁、ゴージャス=gorgeous、
# タイガー=阪神タイガース棒球联动推 等），避免非实体语境误导
_COMMON_WORD_SURFACES = {"ジュース", "ゴージャス", "タイガー"}


def _exact_surfaces(entries):
    surf: dict[str, str | None] = {}
    # 先全段（精确）
    for e in entries:
        if e.ja:
            s = e.ja.strip()
            if len(s) >= 2 and s not in _COMMON_WORD_SURFACES:
                surf[s] = e.std if surf.get(s) in (None, e.std) else None
    return surf


def _segment_surfaces(entry):
    for s in re.split(r"[\s·・]+", entry.ja):
        s = s.strip()
        if len(s) < 2 or s == entry.ja.strip() or s in _COMMON_WORD_SURFACES:
            continue
        yield s


def _add_segment_surfaces(surf, exact, entries):
    # 再分段：不覆盖已有精确归属
    for e in entries:
        if not e.ja or not e.split_ja:
            continue
        for s in _segment_surfaces(e):
            if s in exact:
                continue
            if s in surf and surf[s] != e.std:
                surf[s] = None  # 歧义
            else:
                surf[s] = e.std


def _build_glossary() -> dict[str, str]:
    """ja 面形态 -> 标准中文名。全文精确登记，只对允许拆分的条目补充名段。

    冲突裁决：ja 全文精确相等者优先于「别的条目 ja 的段」（ロズワール → 罗兹瓦尔
    精确命中，压过 罗兹瓦尔·K.梅札斯 ja=ロズワール·K·メイザース 的段）；仍歧义（多名共用）的不注入。
    """
    import translations  # 仓库根（调用方已把根目录入 sys.path）

    entries = translations.ENTRIES
    surf = _exact_surfaces(entries)
    exact = {k: v for k, v in surf.items() if v}
    _add_segment_surfaces(surf, exact, entries)
    return dict(sorted((k, v) for k, v in surf.items() if v))


def glossary_lines(texts: list[str]) -> str:
    """texts 中出现的实体的译名对照块（无命中返回空串）。"""
    import translations

    global _GLOSSARY
    if _GLOSSARY is None:
        _GLOSSARY = _build_glossary()
    hits = {}
    # 不可拆分的术式先匹配整名，避免把ヘルファイアフォーム中的イア当成人名。
    # 隔开各条推文和已匹配的位置，不影响同批其他位置独立出现的短名。
    text = "\0".join(texts)
    whole = (e.ja.strip() for e in translations.ENTRIES if not e.split_ja)
    for surface in sorted(whole, key=len, reverse=True):
        if surface in _GLOSSARY and surface in text:
            hits[surface] = _GLOSSARY[surface]
            text = text.replace(surface, "\0")
    for surface, zh in _GLOSSARY.items():
        if surface in text:
            hits[surface] = zh
    if not hits:
        return ""
    lines = "\n".join(f"{ja} = {zh}" for ja, zh in sorted(hits.items()))
    return f"\n\n译名对照（必须使用）：\n{lines}\n"


SYSTEM_PROMPT = """你是 Re:Zero（Re:从零开始的异世界生活）的日译中译者。
把作者长月达平（推特 @nezumiironyanko）的推文翻译成简体中文。

要求：
- 忠实原文，保留作者口语化的吐槽语气，不增不减
- 推文末尾的 #rezeroneko 标签忽略不译
- 只输出译文本身：不要原文、不要解释、不要注音、不要引号包裹"""


@dataclass(frozen=True)
class OpenAIConfig:
    api_key: str = field(repr=False)
    model: str
    reasoning_effort: str

    def authorize(self, request):
        # 显式 auth 阻止 requests 用全局 .netrc 覆盖项目密钥。
        request.headers["Authorization"] = f"Bearer {self.api_key}"
        return request


def _unique_object(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("重复的 JSON 字段")
    return obj


def get_config() -> OpenAIConfig:
    """仅用本项目密钥；整轮请求与署名共享同一份配置。"""
    try:
        settings = json.loads(
            KEYS_FILE.read_text(encoding="utf-8"), object_pairs_hook=_unique_object
        )
        config = settings["llm"][PROVIDER]
    except KeyError, FileNotFoundError:
        raise FileNotFoundError("未配置 secrets.json 的 llm.openai") from None
    except ValueError, TypeError:
        raise ValueError("secrets.json 的 llm.openai 配置无效") from None
    if (
        not isinstance(config, dict)
        or set(config) != {"api_key", "model", "reasoning_effort"}
        or not all(
            isinstance(v, str) and re.fullmatch(r"[!-~]+", v) for v in config.values()
        )
        or config["reasoning_effort"] not in ("low", "medium", "high", "xhigh", "max")
    ):
        raise ValueError("请检查 llm.openai 的 api_key、model 和 reasoning_effort")
    return OpenAIConfig(**config)


def _log_event(event):
    """追加脱敏诊断事件；日志故障不影响翻译主流程。"""
    event = {"timestamp": datetime.now(UTC).isoformat(), **event}
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False) + "\n")
    except OSError as e:
        print(f"  LLM 诊断日志写入失败: {e}", flush=True)


def _response_data(resp, api_key):
    try:
        data = resp.json(object_pairs_hook=_unique_object)
    except ValueError:
        return {}
    if not isinstance(data, dict) or api_key in json.dumps(data, ensure_ascii=False):
        return {}
    return data


def _log_http_response(resp, data, context, api_key):
    """只记用量和诊断字段，不记正文或服务端错误详情。"""

    def header(name):
        value = getattr(resp, "headers", {}).get(name)
        return value if isinstance(value, str) and api_key not in value else None

    event = {
        **context,
        "event": "http_response",
        "status": resp.status_code,
        "request_id": header("x-request-id") or header("request-id"),
        "retry_after": header("Retry-After"),
        "cf_ray": header("cf-ray"),
        "server": header("server"),
    }
    if resp.status_code == 200:
        try:
            choice = data["choices"][0]
            message = choice["message"]
            event.update(
                response_id=data.get("id"),
                finish_reason=choice.get("finish_reason"),
                usage=data.get("usage"),
                content_chars=len(message.get("content") or ""),
            )
        except (KeyError, IndexError, TypeError, AttributeError) as e:
            event["parse_error"] = type(e).__name__
    else:
        event["error_chars"] = len(resp.text)
    _log_event(event)
    return event


class LengthError(RuntimeError):
    """模型输出被 max_completion_tokens 截断；即使已有部分 content 也不能当成功译文。"""


class ContentFilterError(RuntimeError):
    """内容审核拦截（content_filter）；不接纳也不回显任何响应正文。"""


class BudgetExceededError(RuntimeError):
    """共享实际 HTTP 请求预算耗尽，已在出网前拦截。"""


class RequestBudget:
    """共享的实际 HTTP 请求预算：每次 requests.post 前 consume 一次，不随拆批/重试重置。"""

    def __init__(self, limit: int):
        if not isinstance(limit, int) or limit < 1:
            raise ValueError(f"HTTP 预算上限须为正整数: {limit!r}")
        self.limit = limit
        self.used = 0

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def consume(self) -> None:
        if self.used >= self.limit:
            raise BudgetExceededError(
                f"LLM HTTP 请求预算耗尽（已发送 {self.used}/{self.limit} 次）"
            )
        self.used += 1


def _response_content(data, model):
    if data.get("model") != model:
        raise RuntimeError("OpenAI 响应模型缺失或与配置不符")
    usage = data.get("usage")
    if (
        not isinstance(usage, dict)
        or not all(
            type(usage.get(k)) is int and usage[k] >= 0
            for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        or usage["total_tokens"] != usage["prompt_tokens"] + usage["completion_tokens"]
    ):
        raise RuntimeError("OpenAI 响应用量无效")
    choices = data.get("choices")
    if (
        not isinstance(choices, list)
        or len(choices) != 1
        or not isinstance(choices[0], dict)
    ):
        raise RuntimeError("OpenAI 响应 choices 无效")
    choice = choices[0]
    finish = choice.get("finish_reason")
    message = choice.get("message")
    if finish == "content_filter" or (
        isinstance(message, dict) and message.get("refusal")
    ):
        raise ContentFilterError("content_filter：模型拒绝翻译")
    if finish == "length":
        raise LengthError("finish_reason=length")
    if finish != "stop" or not isinstance(message, dict) or message.get("tool_calls"):
        raise RuntimeError("OpenAI 未正常完成文本翻译")
    raw = message.get("content")
    if not isinstance(raw, str) or not raw.strip():
        raise RuntimeError("空 content（finish_reason=stop）")
    return raw.strip()


def _retry_wait(resp, data, delay):
    error = data.get("error")
    if not isinstance(error, dict):
        error = {}
    code = error.get("code") or error.get("type")
    if code in ("content_filter", "content_policy_violation"):
        raise ContentFilterError("content_filter：请求被拒绝")
    if code in (
        "credit_balance_exhausted",
        "insufficient_quota",
        "billing_hard_limit_reached",
        "organization_usage_limit_exceeded",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
    ):
        raise RuntimeError(f"OpenAI 额度不足：{code}")
    if resp.status_code == 429 and code != "rate_limit_exceeded":
        raise RuntimeError("HTTP 429：请检查 OpenAI 用量和限额")
    if resp.status_code not in (429, 500, 502, 503, 504):
        raise RuntimeError(f"HTTP {resp.status_code}：请求被拒绝")
    try:
        return float(resp.headers.get("Retry-After", delay))
    except TypeError, ValueError:
        return delay


def chat(
    user_text,
    system=SYSTEM_PROMPT,
    max_tokens=32768,
    max_attempts=6,
    *,
    config: OpenAIConfig | None = None,
    timeout=1800,
    budget=None,
):
    config = config or get_config()
    payload = {
        "model": config.model,
        "messages": [
            {"role": "developer", "content": system},
            {"role": "user", "content": user_text},
        ],
        "max_completion_tokens": max_tokens,
        "reasoning_effort": config.reasoning_effort,
        "store": False,
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    context = {
        "provider": PROVIDER,
        "model": config.model,
        "reasoning_effort": config.reasoning_effort,
        "max_attempts": max_attempts,
    }
    delay = 5.0
    for attempt in range(1, max_attempts + 1):
        if budget is not None:
            budget.consume()
        context["attempt"] = attempt
        _log_event(
            {
                **context,
                "event": "request_start",
                "user_chars": len(user_text),
                "system_chars": len(system),
                "max_completion_tokens": max_tokens,
                "timeout": timeout,
                "payload_sha256": hashlib.sha256(payload_json.encode()).hexdigest(),
            }
        )
        print(
            f"  [请求 {attempt}/{max_attempts}] {PROVIDER}/{config.model}，输入 {len(user_text)} 字",
            flush=True,
        )
        started = time.perf_counter()
        try:
            resp = requests.post(
                ENDPOINT,
                auth=config.authorize,
                headers={"Content-Type": "application/json"},
                json=payload,
                timeout=timeout,
                allow_redirects=False,
            )
        except requests.RequestException as e:
            _log_event(
                {
                    **context,
                    "event": "network_error",
                    "elapsed_s": round(time.perf_counter() - started, 3),
                    "error_type": type(e).__name__,
                }
            )
            raise RuntimeError(
                f"OpenAI 网络错误 {type(e).__name__}，请求结果未知"
            ) from None
        elapsed = time.perf_counter() - started
        data = _response_data(resp, config.api_key)
        response_event = _log_http_response(
            resp, data, {**context, "elapsed_s": round(elapsed, 3)}, config.api_key
        )
        print(
            f"  [响应 {attempt}/{max_attempts}] HTTP {resp.status_code}，"
            f"{elapsed:.1f}s，request_id={response_event['request_id']}",
            flush=True,
        )
        if resp.status_code == 200:
            return _response_content(data, config.model)
        wait = _retry_wait(resp, data, delay)
        if attempt == max_attempts:
            raise RuntimeError(f"HTTP {resp.status_code} 重试耗尽")
        print(
            f"  [重试 {attempt}/{max_attempts}] HTTP {resp.status_code}，{wait:.0f}s 后重试"
        )
        time.sleep(wait)
        delay *= 2
    raise AssertionError("unreachable")


def _main(argv=None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        allow_abbrev=False,
        description="语录 LLM 客户端自检；仅显式 --self-test 才读取配置并请求模型",
    )
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="显式执行一次自检翻译；缺省、--help 与非法参数均只退出，不发请求",
    )
    args = parser.parse_args(argv)
    if not args.self_test:
        parser.print_help()
        return 0
    out = chat("今週はメモリースノーです！  #rezeroneko")
    print("自检翻译:", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
