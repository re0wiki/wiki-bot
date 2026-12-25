"""增量链执行器：翻译 → 构建 → 校验 → 部署 → 非破坏同步部署快照。

任一阶段非零退出即 SystemExit（调用方据此不推进水位线/状态）。
子进程清掉 PYTHONPATH（防外部注入的 venv 路径遮蔽本项目依赖）。
全程持有 state.lock（与入口嵌套时同线程可重入）；失败不先毁 lua_live。
完整链发现 month_moves.json 时先跑受锁的真实 deploy 恢复原迁移，再翻译补译与新批。
"""

import os
import subprocess
import sys
import time

from . import DATA, bootstrap, resume
from .publication import MOVE_JOURNAL
from .state import state_lock

ROOT = DATA.parent.parent
STAGES = ("translate", "build", "verify_rt", "deploy")


def _run_stage(s: str, env: dict[str, str]) -> None:
    t0 = time.perf_counter()
    r = subprocess.run(
        [sys.executable, "-m", f"src.nekoquote.{s}"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )
    print((r.stdout or "")[-400:])
    print(f"[chain] {s} 耗时 {time.perf_counter() - t0:.1f}s")
    if r.returncode != 0:
        print((r.stderr or "")[-800:])
        raise SystemExit(f"nekoquote.{s} 失败")


def run_chain(stages: tuple[str, ...] = STAGES) -> None:
    with state_lock(DATA):
        if bootstrap.needed():
            raise SystemExit("本地语录基线不完整；先运行 src.nekoquote.bootstrap")
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        env["PYTHONIOENCODING"] = "utf-8"
        env["NEKOQUOTE_LOCKED_DATA"] = str(DATA.resolve())
        if tuple(stages) == STAGES and (DATA / MOVE_JOURNAL).exists():
            with resume.frozen_move_inputs(DATA):
                _run_stage("deploy", env)
        for s in stages:
            _run_stage(s, env)


def main() -> None:
    import argparse

    argparse.ArgumentParser(description=__doc__).parse_args()
    run_chain()


if __name__ == "__main__":
    main()
