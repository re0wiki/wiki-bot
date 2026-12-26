"""NekoQuote 语录增量同步：FxTwitter v2 时间线 → 月表全链更新。

数据流：FxTwitter v2 拉长月原创（含 Note Tweet 长文，RT 剥除）→ 新推入
tweets.json（src=fxtwitter_v2）→ nekoquote.chain 全链（翻译→归一→构建→校验→部署）
→ 推进原创边界；被越过的新空正文 id 记入 empty_ids 续查，补到正文后同样入库。

- 无 Discord token 依赖；公共实例失败时非零退出，不推进边界
- 本地基线缺失时自动从 wiki 重建（nekoquote.bootstrap）——新 clone 开箱即用
- 幂等：推 id 级去重；原创边界在全链成功后才推进
- FBK 旧状态首次迁移时回扫到其启用日期，补收其漏转内容
"""

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pywikibot as pwb
from pywikibot import config, maintenance

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from src.nekoquote import DATA, bootstrap, build
from src.nekoquote.chain import run_chain
from src.nekoquote.fxtwitter import (
    canonical_tweet_id,
    fetch_quotes,
    latest_original_id,
    make_session,
)
from src.nekoquote.state import (
    PENDING,
    clear_pending,
    pending_ids,
    state_lock,
    store_batch,
    write_json,
)
from src.wiki_cli import script_args

SOURCE = "fxtwitter_v2"
MIGRATION_SINCE = int(datetime(2026, 8, 18, tzinfo=UTC).timestamp())
STATE = DATA / "sync_state.json"


def _ensure_baseline(session) -> None:
    """本地基线缺失时重建；状态缺失时播种到最新原创，不吃存量。"""
    if bootstrap.needed():
        pwb.info("本地语录基线缺失，从 wiki 重建…")
        bootstrap.run()
    if not STATE.exists():
        write_json(
            STATE,
            {"source": SOURCE, "last_original_id": latest_original_id(session)},
        )


def _store_new_quotes(found: dict) -> bool:
    """入库库外新推；返回是否有新增。待完成标记先于数据落盘。"""
    tw_path = DATA / "tweets.json"
    tw = json.loads(tw_path.read_text(encoding="utf-8"))
    new = {t: x for t, x in found.items() if t not in tw}
    if not new:
        return False
    pwb.info(f"库外新推 {len(new)} 条")
    store_batch(tw_path, tw, new, SOURCE)
    return True


def _next_state(state: dict, newest: str | None) -> dict:
    previous = state.get("last_original_id") if state.get("source") == SOURCE else None
    previous = canonical_tweet_id(previous)
    newest_norm = canonical_tweet_id(newest)
    if newest_norm and (not previous or int(newest_norm) > int(previous)):
        previous = newest_norm
    return {"source": SOURCE, "last_original_id": previous}


def _require_published(ids: set[str]) -> None:
    """已入库、文件已构建或子进程返回 0 都不是站点落账的证据。"""
    if ids and (missing := ids - build.status_ids(DATA / "lua_live")):
        raise SystemExit(f"月表未确认以下 ID，不推进水位：{sorted(missing)[:10]}")


def _main() -> None:
    session = make_session()

    _ensure_baseline(session)
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    if not isinstance(state, dict):
        state = {}
    previous = state.get("last_original_id") if state.get("source") == SOURCE else None
    previous = canonical_tweet_id(previous)
    raw_gaps = state.get("empty_ids") if previous else None
    old_gaps = (
        {
            t
            for x in raw_gaps
            if isinstance(x, str) and (t := canonical_tweet_id(x)) is not None
        }
        if isinstance(raw_gaps, list)
        else set()
    )
    round_empties: set[str] = set()
    round_unresolved: set[str] = set()
    found, newest = fetch_quotes(
        session,
        stop_id=previous,
        stop_before=None if previous else MIGRATION_SINCE,
        check_ids=old_gaps,
        empty_ids=round_empties,
        unresolved_ids=round_unresolved,
    )

    # 先恢复旧 pending（此时 tweets.json 尚未混入本批新推），成功后才接纳新批。
    recovered = False
    if PENDING.exists():
        old_pending_ids = pending_ids(PENDING)
        tw_before = json.loads((DATA / "tweets.json").read_text(encoding="utf-8"))
        missing_local = old_pending_ids - {
            canonical_tweet_id(k) or k for k in tw_before
        }
        if missing_local:
            raise SystemExit(
                "旧 pending 记录的推文不在 tweets.json 中，不当成功处理："
                f"{sorted(missing_local)}"
            )
        pwb.info("上次语录全链未完成，先恢复旧 pending")
        run_chain()
        _require_published(old_pending_ids)
        clear_pending(PENDING)
        recovered = True

    next_state = _next_state(state, newest)
    watermark = next_state["last_original_id"]
    gaps = {
        tid
        for tid in (old_gaps | round_empties) - found.keys()
        if watermark is None or int(tid) <= int(watermark)
    }
    if gaps:
        next_state["empty_ids"] = sorted(gaps, key=int)
    # 暂时消失的未决项不是已解决项；若日后以有效身份收录，再从记录中消去。
    old_unresolved = state.get("unresolved_ids", [])
    if isinstance(old_unresolved, list):
        unresolved = {
            x for x in old_unresolved if isinstance(x, str)
        } | round_unresolved
    else:
        unresolved = round_unresolved
    if unresolved := unresolved - found.keys():
        next_state["unresolved_ids"] = sorted(unresolved)
    new = _store_new_quotes(found)
    if new:
        run_chain()
    _require_published(set(found))
    if new:
        clear_pending(PENDING)
    write_json(STATE, next_state)
    if maintenance.active():
        from src.nekoquote import report

        report.collect(DATA, next_state)
        maintenance.complete()
    if round_unresolved:
        raise SystemExit(
            f"存在格式或月份未决的原创 ID，未让其定义水位，待核查：{sorted(round_unresolved)}"
        )
    if new:
        pwb.info("语录同步全链完成 ✓")
    elif recovered:
        pwb.info("旧 pending 恢复完成 ✓")
    else:
        pwb.info("无库外新推")


def main() -> None:
    script_args()
    # 锁本身会创建数据目录，且翻译、部署子进程不继承 pwb 的模拟状态。
    if config.simulate:
        pwb.info("模拟：跳过 NekoQuote 采集、入库及翻译部署全链")
        return
    with state_lock(DATA):
        _main()


if __name__ == "__main__":
    main()
