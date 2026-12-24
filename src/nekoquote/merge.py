"""手动增量合流：Discrub 导出目录 → 新推入库 → 全链。

用法：python -m src.nekoquote.merge [导出目录]（默认 Desktop\\tappei_tweets）
自动通道（src/scripts/re0_nekoquote.py 循环任务）之外的备份/排障手段。
幂等：已入库 id 跳过，可反复对同一导出跑。
"""

import argparse
import json
from pathlib import Path

from . import DATA
from .chain import run_chain
from .parse import extract
from .state import PENDING, clear_pending, mark_pending, state_lock, write_json


def _read_export_messages(export_dir: Path) -> list[dict]:
    export_dir = Path(export_dir)
    if not export_dir.exists():
        raise FileNotFoundError(f"导出目录不存在: {export_dir}")
    if not export_dir.is_dir():
        raise NotADirectoryError(f"导出路径不是目录: {export_dir}")
    files = sorted(f for f in export_dir.glob("*.json") if f.is_file())
    if not files:
        raise ValueError(f"导出目录没有 JSON 分页文件: {export_dir}")
    msgs = []
    for f in files:
        try:
            data = json.loads(f.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as e:
            raise ValueError(f"导出文件不是有效 JSON: {f.name}") from e
        if isinstance(data, list):
            batch = data
        elif isinstance(data, dict):
            batch = data.get("messages")
            if batch is None:
                raise ValueError(f"导出对象缺少 messages 数组: {f.name}")
            if not isinstance(batch, list):
                raise TypeError(f"导出对象 messages 字段不是数组: {f.name}")
        else:
            raise TypeError(
                f"导出文件格式不支持（应为数组或含 messages 数组的对象）: {f.name}"
            )
        if not all(isinstance(m, dict) for m in batch):
            raise ValueError(f"导出文件含非对象消息: {f.name}")
        msgs.extend(batch)
    return msgs


def _store_new_tweets(tw_path, tw, new):
    # 先落待完成标记再入库，失败后的同一导出或其他入口都会续跑。
    mark_pending(PENDING, {"ids": sorted(new)})
    for tid, text in new.items():
        tw[tid] = {"text": text, "author": "nezumiironyanko", "src": "dc_manual"}
    write_json(tw_path, tw)


def _reconcile_wb_pending(new):
    pend_path = DATA / "wb_pending.txt"
    if pend_path.exists():
        pending = set(pend_path.read_text(encoding="utf-8").split())
        still = pending - set(new)
        if len(still) != len(pending):
            pend_path.write_text("\n".join(sorted(still)), encoding="utf-8")
            print(f"pending 划掉 {len(pending) - len(still)}，余 {len(still)}")


def _main(export_dir: Path) -> None:
    # 先校验并解析导出（纯本地读取），无效路径在动状态与跑链之前失败。
    msgs = _read_export_messages(export_dir)
    print(f"导出消息 {len(msgs)}")

    found = extract(msgs)
    print(f"长月本人推文 {len(found)}（非 RT）")

    # 先恢复旧 pending（重建自既有 tweets.json），再接纳本批新推。
    recovered = False
    if PENDING.exists():
        print("上次语录全链未完成，先恢复旧 pending")
        run_chain()
        clear_pending(PENDING)
        recovered = True

    tw_path = DATA / "tweets.json"
    tw = json.loads(tw_path.read_text(encoding="utf-8"))
    new = {t: x for t, x in found.items() if t not in tw}
    print(f"库外新推 {len(new)}")
    if new:
        _store_new_tweets(tw_path, tw, new)

    _reconcile_wb_pending(new)
    if new:
        run_chain()
        clear_pending(PENDING)
        print("全链完成 ✓")
    elif recovered:
        print("旧 pending 恢复完成 ✓")
    else:
        print("无新增，结束")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "export_dir",
        nargs="?",
        type=Path,
        default=Path.home() / "Desktop" / "tappei_tweets",
    )
    args = parser.parse_args(argv)
    with state_lock(DATA):
        _main(args.export_dir)


if __name__ == "__main__":
    main()
