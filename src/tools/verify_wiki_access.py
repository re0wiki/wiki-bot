"""分别验证 pywikibot 及独立 API 会话的 zh 登录与只读访问。"""

import argparse
import sys
import time
from pathlib import Path

import requests

import pywikibot
from pywikibot.login import LoginManager

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.wiki_http import UA, get_json
from src.wiki_read import page_text

API = "https://rezero.fandom.com/zh/api.php"
SANDBOX = "User:IchiSanNi/沙盒"


def _verify_api(site, session):
    manager = LoginManager(site=site)
    if not manager.password or manager.username != site.user():
        raise RuntimeError("未取得与当前账号匹配的登录配置")
    token = get_json(
        session.get,
        API,
        {"action": "query", "meta": "tokens", "type": "login", "format": "json"},
    )["query"]["tokens"]["logintoken"]
    # 登录是 POST；结果不明或受限时直接中止，不能套用只读重试。
    time.sleep(2)
    response = session.post(
        API,
        data={
            "action": "login",
            "lgname": manager.login_name,
            "lgpassword": manager.password,
            "lgtoken": token,
            "format": "json",
        },
        headers={"User-Agent": UA},
        timeout=60,
        allow_redirects=False,
    )
    response.raise_for_status()
    if response.json()["login"]["result"] != "Success":
        raise RuntimeError("API 登录未成功")
    time.sleep(0.25)
    query = get_json(
        session.get,
        API,
        {
            "action": "query",
            "meta": "userinfo",
            "prop": "revisions",
            "rvprop": "content",
            "rvslots": "main",
            "titles": SANDBOX,
            "format": "json",
            "formatversion": "2",
        },
    )["query"]
    (page,) = query["pages"]
    if (
        query["userinfo"]["name"] != site.user()
        or page["title"] != SANDBOX
        or not page_text(page)
    ):
        raise RuntimeError("API 会话或沙盒正文核验失败")
    print(f"[2] raw API: sandbox {len(page_text(page))} chars")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    site = pywikibot.Site("zh", "re0")
    site.login()
    if site.user() != "IchiSanNi":
        raise RuntimeError("登录账号不符")
    text = pywikibot.Page(site, SANDBOX).text
    if not text:
        raise RuntimeError("沙盒正文为空")
    print(f"[1] pywikibot: sandbox {len(text)} chars")
    with requests.Session() as session:
        _verify_api(site, session)
    print("ALL CHECKS PASSED")


if __name__ == "__main__":
    main()
