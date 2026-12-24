"""预载主空间最多 100 页，只有 --apply 会实际写一次 zh 沙盒。"""

import argparse
import time

import pywikibot
from pywikibot import pagegenerators

SANDBOX = "User:IchiSanNi/沙盒"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="确认在 zh 沙盒追加时间戳")
    args = parser.parse_args(argv)
    site = pywikibot.Site("zh", "re0")
    t0 = time.monotonic()
    gen = site.allpages(namespace=0, total=100)
    loaded = list(pagegenerators.PreloadingGenerator(gen, groupsize=50))
    texts = sum(len(p.text) for p in loaded)
    print(f"[read] {len(loaded)} 页, {texts} 字符, {time.monotonic() - t0:.1f}s")
    if not args.apply:
        print("只读检查结束，未写沙盒")
        return
    site.login()
    if site.user() != "IchiSanNi":
        raise RuntimeError("登录账号不符")
    sandbox = pywikibot.Page(site, SANDBOX)
    old = sandbox.text
    revision = sandbox.latest_revision.revid
    t0 = time.monotonic()
    expected = old + f"\nthrottle 配置测试 {time.strftime('%Y-%m-%d %H:%M:%S')}\n"
    sandbox.text = expected
    sandbox.save(
        summary="throttle 配置测试（可回退）",
        baserevid=revision,
        nocreate=True,
        bot=False,
        minor=False,
    )
    if pywikibot.Page(site, SANDBOX).text.rstrip("\n") != expected.rstrip("\n"):
        raise RuntimeError("沙盒回读与预期不符，请核对最新修订，勿直接重试")
    print(f"[write] 沙盒写入已核实, {time.monotonic() - t0:.1f}s")
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
