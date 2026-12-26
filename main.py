import argparse
import logging
import sys
import time
from subprocess import CalledProcessError

from src.jobs import IMAGE_CDN_CHALLENGE
from src.jobs.jobs import Job, jobs
from src.jobs.run_job import run_job

# region logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
)
logger = logging.getLogger(__name__)
# endregion


# region parser
def gen_help(cmd: list[str]) -> str:
    return f"uv run python pwb/pwb.py {' '.join(f'"{s}"' for s in cmd)}"


parser = argparse.ArgumentParser(
    description=(
        "下方列出底层脚本参数。通过 main.py 正式执行任务会刷新对应的维护报告"
        "（User:IchiSanNi/reports），模拟不发布报告。"
    ),
    epilog="\n\n".join(
        f"{i} {job.name}\n{gen_help(job.cmd)}" for i, job in enumerate(jobs)
    ),
    formatter_class=argparse.RawDescriptionHelpFormatter,
)
parser.add_argument(
    "job",
    nargs="*",
    help="任务名字或编号，可传多个依次执行；不传则无限循环所有任务",
)
parser.add_argument(
    "-s",
    "--simulate",
    help="不对服务器内容做任何实际更改，只显示将更改的内容",
    action="store_true",
)
# endregion


def resolve(job_arg: str) -> Job:
    """把命令行参数解析为任务。"""
    # 编号会随插入平移，名字才是稳定引用
    if job_arg.isdigit() and 0 <= int(job_arg) < len(jobs):
        return jobs[int(job_arg)]
    for job in jobs:
        if job.name == job_arg:
            return job
    parser.error(f"未知任务: {job_arg}（可用名字见下方任务列表）")


# 无限循环模式下每轮结束后的休眠时长（秒）。
# Cloudflare 按多小时累计请求量限流（docs/cloudflare-429.md 2026-08-13 事件），
# 轮间休眠直接削减日总请求量。
CYCLE_SLEEP = 3600


def run_cycle(simulate: bool) -> None:
    """仅正式常驻循环允许图片 CDN 验证页延至下一轮重新比对差量。"""
    for job in jobs:
        try:
            run_job(job.cmd, simulate)
        except CalledProcessError as exc:
            if simulate or job.name != "image" or exc.returncode != IMAGE_CDN_CHALLENGE:
                raise
            logger.warning("图片同步未完成：CDN 要求验证，继续其他任务，下一轮重新比对")


if __name__ == "__main__":
    args = parser.parse_args()
    try:
        if args.job:
            for job in [resolve(name) for name in args.job]:
                run_job(job.cmd, args.simulate)
        else:
            while True:
                run_cycle(args.simulate)
                logger.info("本轮结束，休眠 %d 秒", CYCLE_SLEEP)
                time.sleep(CYCLE_SLEEP)
    except CalledProcessError as e:
        # 点名任务和常驻循环中的其他失败仍退出，避免故障期空转锤站。
        logger.error("任务失败（exit %s），退出等待人工修复: %s", e.returncode, e.cmd)
        sys.exit(e.returncode or 1)
    except KeyboardInterrupt:
        sys.exit(130)
