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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[2]))
from src.nekoquote import DATA, build, llm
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
BLOCKED = []


def batch_prompt(items, prompt_prefix):
    """构造带译名对照的批量翻译 prompt。"""
    lines = [f"{i}\t{t}" for i, (_, t) in enumerate(items)]
    return (
        prompt_prefix
        + glossary_lines([t for _, t in items])
        + "\n\n每行输出「编号<TAB>译文」，不要输出其他内容：\n\n"
        + "\n".join(lines)
    )


def parse_batch_output(out, items):
    """解析编号<TAB>译文，忽略越界、空译文与不完整行。"""
    res = {}
    for line in (out or "").splitlines():
        m = re.match(r"^(\d+)\t(.+)$", line.strip())
        if m and int(m.group(1)) < len(items):
            zh = m.group(2).strip()
            if zh:
                res[int(m.group(1))] = zh
    return res


def _split_and_solve(items, prompt_prefix, label, budget, on_blocked, on_result):
    half = len(items) // 2
    print(f"  {label}二分（{len(items)}→{half}+{len(items) - half}）", flush=True)
    left = _solve_batch(items[:half], prompt_prefix, budget, on_blocked, on_result)
    right = _solve_batch(items[half:], prompt_prefix, budget, on_blocked, on_result)
    return {**left, **right}


def _isolate_filter(items, prompt_prefix, budget, on_blocked, on_result):
    """content_filter 二分隔离；单条触线记录并立即持久化，绝不重发其原文。"""
    if len(items) == 1:
        print("  !! 单条触发内容过滤，已隔离", flush=True)
        BLOCKED.append(items[0])
        if on_blocked is not None:
            on_blocked(items[0][0], items[0][1])
        return {}
    return _split_and_solve(items, prompt_prefix, "触线", budget, on_blocked, on_result)


def _solve_batch(items, prompt_prefix, budget, on_blocked, on_result):
    if not items:
        return {}
    solved = {}
    pending = list(items)
    for _ in range(1 + MISSING_RETRIES):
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
            )
            got = parse_batch_output(out, pending)
        except LengthError as e:
            if len(pending) == 1:
                raise SystemExit(f"译文截断且无法拆分: {pending[0][0]}") from e
            solved.update(
                _split_and_solve(
                    pending, prompt_prefix, "截断", budget, on_blocked, on_result
                )
            )
            pending = []
            break
        except BudgetExceededError as e:
            raise SystemExit(f"LLM HTTP 请求预算耗尽：{e}") from e
        except Exception as e:
            if not isinstance(e, ContentFilterError) and "content_filter" not in str(e):
                raise SystemExit(f"批次翻译请求失败（{len(pending)} 条）：{e}") from e
            solved.update(
                _isolate_filter(pending, prompt_prefix, budget, on_blocked, on_result)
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


def run_batch(items, prompt_prefix, budget=None, on_blocked=None, on_result=None):
    """items: [(key, text)]；返回 {key: zh}。

    length 二分（单条仍截断非零 SystemExit）；content_filter 二分隔离（单条跳过）。
    所有拆分与缺项补试共享同一 budget（实际 HTTP 预算），禁止单条重置预算。
    """
    if budget is None:
        budget = RequestBudget(max(20, 20 * max(1, len(items))))
    with llm.use_request_budget(budget):
        return _solve_batch(items, prompt_prefix, budget, on_blocked, on_result)


PROMPT_T = "把以下作者推文逐条翻译成简体中文（编号与推文一一对应，推内换行已折叠为空格，译文保持单条一段）。"
PROMPT_Q = "把以下粉丝提问推文逐条翻译成简体中文（@前缀已剥除）。"


def _run_translation():
    try:
        model = get_config("kimi")[2]
    except FileNotFoundError as exc:
        print(f"跳过翻译：{exc}（新推将以日文上线，配置 key 后再次进入全链才补译）")
        return
    existing_ids = set(build.base_status_ids(DATA))

    tw = json.loads((DATA / "tweets.json").read_text(encoding="utf-8"))
    merged = {}
    for tid, rec in tw.items():
        if rec.get("author") != "nezumiironyanko" or tid in existing_ids:
            continue
        if not is_valid_tweet_month(build.snowflake_jst(tid).strftime("%Y-%m")):
            continue
        merged[tid] = rec
    print(f"合流 raw 推 {len(merged)} 条")

    zh_path = DATA / "zh.json"
    blocked_path = DATA / "zh_blocked.json"
    done = json.loads(zh_path.read_text(encoding="utf-8")) if zh_path.exists() else {}

    tids_by_text = defaultdict(list)
    tid2text = {}
    texts = {}  # 归一文本 -> None（去重池，保留输入顺序）
    for tid, rec in merged.items():
        t = re.sub(r"\s*https?://(?:t\.co|a\.co)/\S+", "", rec.get("text", "")).strip()
        t = re.sub(r"\s*\n\s*", " ", t)
        if t:
            tid2text[tid] = t
            tids_by_text[t].append(tid)
            texts.setdefault(t)

    qids = {}
    for tid, rec in merged.items():
        qid = rec.get("reply_to")
        if qid and qid in tw and tw[qid].get("author") != "nezumiironyanko":
            qt = re.sub(r"^(@\w+\s*)+", "", tw[qid].get("text", "")).strip()
            qt = re.sub(r"\s*https?://(?:t\.co|a\.co)/\S+", "", qt)
            qt = re.sub(r"\s*\n\s*", " ", qt).strip()
            if qt:
                qids[qid] = qt

    def load_blocked_entries():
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

    blocked_entries = load_blocked_entries()
    blocked_entry_keys = {(e["field"], e["key"]) for e in blocked_entries}
    blocked_body_texts = {e["key"] for e in blocked_entries if e["field"] == "zh"}
    blocked_qids = {e["key"] for e in blocked_entries if e["field"] == "qzh"}
    for tid, rec in done.items():
        if not isinstance(rec, dict):
            continue
        if rec.get("zh_blocked") and tid in tid2text:
            blocked_body_texts.add(tid2text[tid])
        if rec.get("qzh_blocked"):
            blocked_qids.add(tid)
    blocked_q_texts = {qids[q] for q in blocked_qids if q in qids}
    blocked_q_texts.update(
        e["text"] for e in blocked_entries if e["field"] == "qzh" and e.get("text")
    )

    # 可复用池只收有真实 provider/model 署名的已有译文，且不含 tombstone/隔离记录
    text_signed = {}
    for tid, t in tid2text.items():
        rec = done.get(tid)
        if not isinstance(rec, dict):
            continue
        if rec.get("zh_deleted") or rec.get("zh_blocked"):
            continue
        if rec.get("zh") and rec.get("provider") and rec.get("model"):
            text_signed.setdefault(
                t,
                {
                    "zh": rec["zh"],
                    "provider": rec["provider"],
                    "model": rec["model"],
                },
            )

    def persist_state():
        write_json(zh_path, done)
        write_json(blocked_path, blocked_entries)

    def fill_body(tid, zh, provider, model):
        """只补缺译正文；绝不覆盖已有 zh，绝不动 zh_deleted tombstone 或其原署名。"""
        rec = done.get(tid)
        if rec is not None and (
            rec.get("zh_deleted") or rec.get("zh_blocked") or rec.get("zh")
        ):
            return False
        rec = done.setdefault(tid, {})
        rec["zh"] = zh
        rec["provider"] = provider
        rec["model"] = model
        return True

    def fill_question(qid, qzh, provider, model):
        rec = done.get(qid)
        if rec is not None and (
            rec.get("qzh_deleted") or rec.get("qzh_blocked") or rec.get("qzh")
        ):
            return False
        rec = done.setdefault(qid, {})
        rec["qzh"] = qzh
        rec["provider"] = provider
        rec["model"] = model
        return True

    def record_body_result(batch):
        for text, zh in batch.items():
            for tid in tids_by_text[text]:
                fill_body(tid, zh, "kimi", model)
        write_json(zh_path, done)

    def record_body_block(_key, text):
        blocked_body_texts.add(text)
        tids = list(tids_by_text.get(text, ()))
        for tid in tids:
            rec = done.get(tid)
            if rec is not None and (rec.get("zh") or rec.get("zh_deleted")):
                continue
            done.setdefault(tid, {})["zh_blocked"] = True
        ekey = ("zh", text)
        if ekey not in blocked_entry_keys:
            blocked_entry_keys.add(ekey)
            blocked_entries.append(
                {"field": "zh", "key": text, "text": text, "tids": sorted(tids)}
            )
        persist_state()

    def record_question_result(batch):
        for qid, zh in batch.items():
            fill_question(qid, zh, "kimi", model)
        write_json(zh_path, done)

    def record_question_block(qid, text):
        blocked_qids.add(qid)
        if text:
            blocked_q_texts.add(text)
        rec = done.get(qid)
        if rec is None or not (rec.get("qzh") or rec.get("qzh_deleted")):
            done.setdefault(qid, {})["qzh_blocked"] = True
        ekey = ("qzh", qid)
        if ekey not in blocked_entry_keys:
            blocked_entry_keys.add(ekey)
            blocked_entries.append({"field": "qzh", "key": qid, "text": text})
        persist_state()

    def body_settled(tid):
        rec = done.get(tid)
        if not isinstance(rec, dict):
            return False
        return bool(rec.get("zh") or rec.get("zh_deleted") or rec.get("zh_blocked"))

    def question_settled(qid):
        rec = done.get(qid)
        if not isinstance(rec, dict):
            return False
        return bool(rec.get("qzh") or rec.get("qzh_deleted") or rec.get("qzh_blocked"))

    t0 = time.time()
    # 离线同文复用先落盘（零请求），随后每批/每子批增量断点写 zh.json
    for tid, t in tid2text.items():
        src = text_signed.get(t)
        if src is not None and t not in blocked_body_texts:
            fill_body(tid, src["zh"], src["provider"], src["model"])
    persist_state()

    todo_texts = [
        t
        for t in texts
        if t not in blocked_body_texts
        and any(not body_settled(tid) for tid in tids_by_text[t])
    ]
    todo_qs = {
        q: t
        for q, t in qids.items()
        if q not in blocked_qids
        and t not in blocked_q_texts
        and not question_settled(q)
    }
    print(
        f"待译正文 {len(todo_texts)}（唯一文本 {len(texts)}）；待译提问 {len(todo_qs)}"
    )

    batches = [todo_texts[i : i + BATCH] for i in range(0, len(todo_texts), BATCH)]
    qlist = list(todo_qs.items())
    qbatches = [qlist[i : i + BATCH] for i in range(0, len(qlist), BATCH)]
    budget = RequestBudget(max(120, 60 * max(1, len(batches) + len(qbatches))))
    for bi, b in enumerate(batches):
        run_batch(
            [(t, t) for t in b],
            PROMPT_T,
            budget=budget,
            on_blocked=record_body_block,
            on_result=record_body_result,
        )
        print(
            f"正文 {bi + 1}/{len(batches)} 批，{(time.time() - t0) / 60:.1f}min",
            flush=True,
        )
    for bi, b in enumerate(qbatches):
        # 更早的子批可能已隔离同文提问。
        run_batch(
            [(qid, text) for qid, text in b if text not in blocked_q_texts],
            PROMPT_Q,
            budget=budget,
            on_blocked=record_question_block,
            on_result=record_question_result,
        )
        print(f"提问 {bi + 1}/{len(qbatches)} 批", flush=True)
    print(
        f"完成：{len(done)} 条记录，本轮触线跳过 {len(BLOCKED)} 条，"
        f"累计隔离 {len(blocked_entries)} 条，{(time.time() - t0) / 60:.1f}min"
    )


if __name__ == "__main__":
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    with stage_lock(DATA):
        _run_translation()
