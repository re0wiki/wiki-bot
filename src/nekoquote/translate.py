"""中文翻译：raw 推 ja→zh（Kimi K3.1 Pro，批量断点续跑）。

产物 zh.json：{tid: {"zh": 推文译文, "qzh": 提问推译文(如有),
"provider": 翻译提供者, "model": 翻译模型}}。正文译文缺失署名元数据时构建报错。
zh_deleted/qzh_deleted 是 pull_wiki 记录的人工删除标记，对应字段不再自动补译；
zh_blocked/qzh_blocked 是模型 content_filter 隔离标记，与 zh_blocked.json 一起
跨轮持久化避免重复送审付费。无 key 时跳过（退出 0）。
只在模块入口运行翻译；导入不读取配置、不启动付费请求。
"""

import json
import re
import sys
import time
from collections import defaultdict
from itertools import batched
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))
from src.nekoquote import DATA, build
from src.nekoquote.build import is_valid_tweet_month
from src.nekoquote.llm import (
    SYSTEM_PROMPT,
    BudgetExceededError,
    ContentFilterError,
    LengthError,
    RequestBudget,
    chat,
    get_config,
    glossary_lines,
)
from src.nekoquote.state import stage_lock, write_json

BATCH = 50
MISSING_RETRIES = 2  # 首轮后对仍缺漏子集最多补试 2 轮；不做单条递归重跑


def batch_prompt(items, prompt_prefix):
    """构造带译名对照的批量翻译 prompt。"""
    lines = [f"{i}\t{t}" for i, (_, t) in enumerate(items)]
    return (
        prompt_prefix
        + glossary_lines([t for _, t in items])
        + "\n\n每行输出「编号<TAB>译文」，不要输出其他内容：\n\n"
        + "\n".join(lines)
    )


class BatchStructureError(ValueError):
    """模型响应含越界编号、冲突重复编号或非正文行：先验后写，不自动重试。"""


def parse_batch_output(out, items):
    """解析并校验「编号<TAB>译文」，只接纳完整合法的响应行集合。

    - 缺项：未返回的合法索引不在结果 dict 中，由调用方按 MISSING_RETRIES 补试；
    - 越界（编号不在 [0, len(items))）、冲突（同编号不同译文）与非正文行
      （非「编号<TAB>非空译文」的输出行）抛 BatchStructureError，不返回部分结果。
    """
    res = {}
    out_of_range, conflicts = set(), set()
    non_content = 0
    for raw_line in (out or "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        m = re.match(r"^(-?\d+)\t(.*)$", line)
        if not m or not m.group(2).strip():
            non_content += 1
            continue
        idx = int(m.group(1))
        if idx < 0 or idx >= len(items):
            out_of_range.add(idx)
            continue
        zh = m.group(2).strip()
        if idx in res and res[idx] != zh:
            conflicts.add(idx)
            continue
        res[idx] = zh
    problems = []
    if out_of_range:
        problems.append(f"越界编号 {sorted(out_of_range)}")
    if conflicts:
        problems.append(f"冲突编号 {sorted(conflicts)}")
    if non_content:
        problems.append(f"非正文行 {non_content} 行")
    if problems:
        raise BatchStructureError("；".join(problems))
    return res


def _split_and_solve(
    items, prompt_prefix, label, budget, on_blocked, on_result, is_blocked=None
):
    half = len(items) // 2
    print(f"  {label}二分（{len(items)}→{half}+{len(items) - half}）", flush=True)
    left = _solve_batch(
        items[:half], prompt_prefix, budget, on_blocked, on_result, is_blocked
    )
    right = _solve_batch(
        items[half:], prompt_prefix, budget, on_blocked, on_result, is_blocked
    )
    return {**left, **right}


def _isolate_filter(
    items, prompt_prefix, budget, on_blocked, on_result, is_blocked=None
):
    """content_filter 二分隔离；单条触线记录并立即持久化，绝不重发其原文。"""
    if len(items) == 1:
        print("  !! 单条触发内容过滤，已隔离", flush=True)
        if on_blocked is not None:
            on_blocked(items[0][0], items[0][1])
        return {}
    return _split_and_solve(
        items, prompt_prefix, "触线", budget, on_blocked, on_result, is_blocked
    )


def _filter_blocked(pending, is_blocked, on_blocked):
    # 每次付费调用前重查隔离文本：前序子批刚落盘的同文隔离对后续递归同样生效。
    # 被跳过的 ID 补记隔离处置（不重发原文），也不计入缺项重试。
    if is_blocked is not None:
        skipped = [(k, t) for k, t in pending if is_blocked(t)]
        if skipped:
            pending = [(k, t) for k, t in pending if not is_blocked(t)]
            if on_blocked is not None:
                for k, t in skipped:
                    on_blocked(k, t)
    return pending


def _solve_batch(items, prompt_prefix, budget, on_blocked, on_result, is_blocked=None):
    if not items:
        return {}
    solved = {}
    pending = list(items)
    for _ in range(1 + MISSING_RETRIES):
        pending = _filter_blocked(pending, is_blocked, on_blocked)
        if not pending:
            break
        try:
            # chat 内部已做 429/5xx/网络退避；实际 HTTP 发送经 llm 共享预算扣减
            out = chat(
                batch_prompt(pending, prompt_prefix),
                system=SYSTEM_PROMPT,
                max_tokens=32768,
                timeout=1800,
                provider="kimi",
                budget=budget,
            )
            got = parse_batch_output(out, pending)
        except LengthError as e:
            if len(pending) == 1:
                raise SystemExit(f"译文截断且无法拆分: {pending[0][0]}") from e
            solved.update(
                _split_and_solve(
                    pending,
                    prompt_prefix,
                    "截断",
                    budget,
                    on_blocked,
                    on_result,
                    is_blocked,
                )
            )
            pending = []
            break
        except BatchStructureError as e:
            # 结构错误（冲突/越界/非正文）不是缺项或截断，绝不自动转为付费重试
            raise SystemExit(
                f"模型响应结构错误，保留既有断点并停止（{len(pending)} 条）：{e}"
            ) from e
        except BudgetExceededError as e:
            raise SystemExit(f"LLM HTTP 请求预算耗尽：{e}") from e
        except Exception as e:
            if not isinstance(e, ContentFilterError) and "content_filter" not in str(e):
                raise SystemExit(f"批次翻译请求失败（{len(pending)} 条）：{e}") from e
            solved.update(
                _isolate_filter(
                    pending, prompt_prefix, budget, on_blocked, on_result, is_blocked
                )
            )
            pending = []
            break
        by_key = {pending[i][0]: zh for i, zh in got.items() if zh}
        solved.update(by_key)
        if by_key and on_result is not None:
            on_result(by_key)
        pending = [(k, t) for k, t in pending if k not in solved]
    if pending:
        raise SystemExit(f"批次持续缺漏 {len(items) - len(pending)}/{len(items)}")
    return {k: solved[k] for k, _ in items if k in solved}


def run_batch(
    items, prompt_prefix, budget=None, on_blocked=None, on_result=None, is_blocked=None
):
    """items: [(key, text)]；返回 {key: zh}。

    length 二分（单条仍截断非零 SystemExit）；content_filter 二分隔离（单条跳过）。
    所有拆分与缺项补试共享同一 budget（实际 HTTP 预算），禁止单条重置预算。
    is_blocked(text) 在每次请求前重查文本是否已被隔离，已隔离项不再发出。
    """
    if budget is None:
        budget = RequestBudget(max(20, 20 * max(1, len(items))))
    return _solve_batch(items, prompt_prefix, budget, on_blocked, on_result, is_blocked)


PROMPT_T = "把以下作者推文逐条翻译成简体中文（编号与推文一一对应，推内换行已折叠为空格，译文保持单条一段）。"
PROMPT_Q = "把以下粉丝提问推文逐条翻译成简体中文（@前缀已剥除）。"


def _prompt_text(text):
    text = re.sub(r"\s*https?://(?:t\.co|a\.co)/\S+", "", text).strip()
    return re.sub(r"\s*\n\s*", " ", text)


def _collect_inputs(tweets, existing_ids):
    """正文按文本去重，保留关联的每个推文 ID；提问按回复目标 ID 收集。"""
    by_text = defaultdict(list)
    questions = {}
    merged = 0
    for tid, rec in tweets.items():
        if rec.get("author") != "nezumiironyanko" or tid in existing_ids:
            continue
        if not is_valid_tweet_month(build.snowflake_jst(tid).strftime("%Y-%m")):
            continue
        merged += 1
        if text := _prompt_text(rec.get("text", "")):
            by_text[text].append(tid)
        qid = rec.get("reply_to")
        if qid and qid in tweets and tweets[qid].get("author") != "nezumiironyanko":
            raw = re.sub(r"^(@\w+\s*)+", "", tweets[qid].get("text", "")).strip()
            if question := _prompt_text(raw):
                questions[qid] = question
    print(f"合流 raw 推 {merged} 条")
    return by_text, questions


def _load_blocked_entries(blocked_path):
    if not blocked_path.exists():
        return []
    raw = json.loads(blocked_path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise TypeError("隔离清单格式异常，停止翻译")
    entries = []
    for item in raw:
        if (
            isinstance(item, dict)
            and item.get("field") in ("zh", "qzh")
            and item.get("key") is not None
        ):
            entries.append(dict(item))
        elif isinstance(item, (list, tuple)) and len(item) == 2:
            key, text = item
            field = "qzh" if isinstance(key, str) and key.isdigit() else "zh"
            entries.append({"field": field, "key": key, "text": text})
        else:
            raise ValueError("无法识别的隔离记录，停止翻译")
    return entries


def _settled(record, field):
    """已有译文、人工删除和模型隔离均不得自动补写。"""
    return bool(
        record.get(field)
        or record.get(field + "_deleted")
        or record.get(field + "_blocked")
    )


def _signed_body(records):
    for record in records:
        if record.get("zh_deleted") or record.get("zh_blocked"):
            continue
        if record.get("zh") and record.get("provider") and record.get("model"):
            return record
    return None


class _TranslationCache:
    """本次翻译共享的译文、署名和隔离记录。成功子批和单条隔离均立即落盘。"""

    def __init__(self, data, model, by_text):
        self.model = model
        self.by_text = by_text
        self.zh_path = data / "zh.json"
        self.blocked_path = data / "zh_blocked.json"
        self.done = (
            json.loads(self.zh_path.read_text(encoding="utf-8"))
            if self.zh_path.exists()
            else {}
        )
        self.blocked = _load_blocked_entries(self.blocked_path)
        self.blocked_keys = {(e["field"], e["key"]) for e in self.blocked}
        self.blocked_questions = {
            e["text"] for e in self.blocked if e["field"] == "qzh" and e.get("text")
        }
        self.block_count = 0

    def persist(self):
        write_json(self.zh_path, self.done)
        write_json(self.blocked_path, self.blocked)

    def _fill(self, tid, field, value, provider, model):
        record = self.done.setdefault(tid, {})
        if not _settled(record, field):
            record.update({field: value, "provider": provider, "model": model})

    def body_blocked(self, text):
        return ("zh", text) in self.blocked_keys or any(
            self.done.get(tid, {}).get("zh_blocked") for tid in self.by_text[text]
        )

    def pending_bodies(self):
        todo = []
        for text, tids in self.by_text.items():
            if self.body_blocked(text):
                continue
            records = [self.done.get(tid, {}) for tid in tids]
            # 同文只复用带真实署名的首条译文；已有逐条译稿与署名不动。
            source = _signed_body(records)
            if source is not None:
                for tid in tids:
                    self._fill(
                        tid, "zh", source["zh"], source["provider"], source["model"]
                    )
            elif any(not _settled(r, "zh") for r in records):
                todo.append(text)
        return todo

    def restore_blocked_questions(self, questions):
        # 先恢复所有隔离文本，再筛选同文不同 ID 的提问，不依赖输入顺序。
        for qid, text in questions.items():
            if ("qzh", qid) in self.blocked_keys or self.done.get(qid, {}).get(
                "qzh_blocked"
            ):
                self.blocked_questions.add(text)

    def pending_questions(self, questions):
        self.restore_blocked_questions(questions)
        return [
            (qid, text)
            for qid, text in questions.items()
            if text not in self.blocked_questions
            and not _settled(self.done.get(qid, {}), "qzh")
        ]

    def record_bodies(self, batch):
        for text, zh in batch.items():
            for tid in self.by_text[text]:
                self._fill(tid, "zh", zh, "kimi", self.model)
        write_json(self.zh_path, self.done)

    def record_questions(self, batch):
        for qid, zh in batch.items():
            self._fill(qid, "qzh", zh, "kimi", self.model)
        write_json(self.zh_path, self.done)

    def _block(self, field, key, text, tids):
        self.block_count += 1
        for tid in tids:
            record = self.done.setdefault(tid, {})
            if not _settled(record, field):
                record[field + "_blocked"] = True
        if (field, key) not in self.blocked_keys:
            self.blocked_keys.add((field, key))
            entry = {"field": field, "key": key, "text": text}
            if field == "zh":
                entry["tids"] = sorted(tids)
            self.blocked.append(entry)
        self.persist()

    def block_body(self, _key, text):
        self._block("zh", text, text, self.by_text[text])

    def block_question(self, qid, text):
        self.blocked_questions.add(text)
        self._block("qzh", qid, text, [qid])


def isolated_fields(data, tweets, existing_ids):
    """沿用实际翻译的同文隔离判定，仅返回仍在用且待处理的 ID 与字段。"""
    by_text, questions = _collect_inputs(tweets, existing_ids)
    cache = _TranslationCache(data, None, by_text)
    cache.restore_blocked_questions(questions)
    for text, ids in by_text.items():
        if cache.body_blocked(text):
            for tid in ids:
                record = cache.done.get(tid, {})
                if not (record.get("zh") or record.get("zh_deleted")):
                    yield tid, "正文"
    for qid, text in questions.items():
        record = cache.done.get(qid, {})
        if text in cache.blocked_questions and not (
            record.get("qzh") or record.get("qzh_deleted")
        ):
            yield qid, "提问"


def _run_translation():
    try:
        model = get_config("kimi")[2]
    except FileNotFoundError as exc:
        print(f"跳过翻译：{exc}（新推将以日文上线，配置 key 后再次进入全链才补译）")
        return
    existing_ids = build.base_status_ids(DATA)
    tweets = json.loads((DATA / "tweets.json").read_text(encoding="utf-8"))
    by_text, questions = _collect_inputs(tweets, existing_ids)
    cache = _TranslationCache(DATA, model, by_text)
    t0 = time.time()
    todo_texts = cache.pending_bodies()
    todo_qs = cache.pending_questions(questions)
    cache.persist()  # 同文复用与既有隔离记录先落盘，再启动付费请求
    print(
        f"待译正文 {len(todo_texts)}（唯一文本 {len(by_text)}）；待译提问 {len(todo_qs)}"
    )
    batches = list(batched(todo_texts, BATCH))
    qbatches = list(batched(todo_qs, BATCH))
    budget = RequestBudget(max(120, 60 * (len(batches) + len(qbatches))))
    for bi, b in enumerate(batches):
        run_batch(
            [(t, t) for t in b],
            PROMPT_T,
            budget=budget,
            on_blocked=cache.block_body,
            on_result=cache.record_bodies,
            is_blocked=lambda text: ("zh", text) in cache.blocked_keys,
        )
        print(
            f"正文 {bi + 1}/{len(batches)} 批，{(time.time() - t0) / 60:.1f}min",
            flush=True,
        )
    for bi, b in enumerate(qbatches):
        # 更早的子批可能已隔离同文提问。
        run_batch(
            [(qid, text) for qid, text in b if text not in cache.blocked_questions],
            PROMPT_Q,
            budget=budget,
            on_blocked=cache.block_question,
            on_result=cache.record_questions,
            is_blocked=lambda text: text in cache.blocked_questions,
        )
        print(f"提问 {bi + 1}/{len(qbatches)} 批", flush=True)
    print(
        f"完成：{len(cache.done)} 条记录，本轮触线跳过 {cache.block_count} 条，"
        f"累计隔离 {len(cache.blocked)} 条，{(time.time() - t0) / 60:.1f}min"
    )


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    with stage_lock(DATA):
        _run_translation()
