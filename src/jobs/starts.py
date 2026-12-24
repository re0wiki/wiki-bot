def ns2start(ns: str):
    return f"-start:{ns}:!"


def nss2starts(nss):
    return [ns2start(ns) for ns in nss]


# jobs 和 user-fixes.py 共用以下命名空间生成器。
ns_base = ["", "project", "template", "category"]
ns_more = ns_base + ["module", "mediawiki"]

# 站点脚本每次修改都需 Fandom 审核；普通消息页仍参与规范化。
MEDIAWIKI_JS = r"^MediaWiki:.*\.js$"

starts_base = nss2starts(ns_base)
starts_more = nss2starts(ns_more)

if __name__ == "__main__":
    print(" ".join(starts_base))
    print(" ".join(starts_more))
