"""re0_* 脚本入口：先校验参数与目标站，再允许任务读取或写入。"""

import sys

import pywikibot as pwb
from pywikibot import config
from pywikibot.pagegenerators import GeneratorFactory

BOT = "IchiSanNi"


def script_args(factory: GeneratorFactory | None = None) -> bool:
    """消费 pwb 全局参数及脚本支持的生成器；返回是否指定 -always。"""
    args = pwb.argvu[1:]
    if any(arg in {"-h", "-help", "--help"} for arg in args):
        generators = " [生成器]" if factory is not None else ""
        print(f"{pwb.argvu[0]}{generators} [-simulate] [-always]")
        print(sys.modules["__main__"].__doc__ or "")
        raise SystemExit(0)

    argv = ["-simulate" if arg in {"-s", "--simulate"} else arg for arg in args]
    local = pwb.handle_args(argv, init_site=False)
    # 同时拦截脚本名前由 wrapper 消费的站点和账号覆盖。
    if (config.family, config.mylang) != ("re0", "zh"):
        raise SystemExit("re0_* 任务只允许以 re0:zh 为目标站")
    if config.usernames["re0"].get("zh") != BOT:
        raise SystemExit("re0:zh 配置账号不符")
    if factory is not None:
        local = factory.handle_args(local)
    if unknown := [arg for arg in local if arg != "-always"]:
        raise SystemExit(f"不支持的参数：{' '.join(unknown)}")
    return "-always" in local


def check_zh_site(site, *, login=True) -> None:
    """登录前核实目标站，写入前核实实际身份。"""
    if (site.family.name, site.code) != ("re0", "zh"):
        raise RuntimeError("目标不是 re0:zh")
    if login:
        site.login()
        if site.user() != BOT:
            raise RuntimeError("re0:zh 登录账号不符")


def zh_site():
    """显式选择中文站。模拟不要求写权限。"""
    site = pwb.Site("zh", "re0")
    check_zh_site(site, login=not config.simulate)
    return site
