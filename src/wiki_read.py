"""基于 MediaWiki formatversion=2 的按标题对账读取；不将缺失数据解释为空。"""

from collections.abc import Iterable
from itertools import batched


def resolve_title(title: str, normalized: dict, redirects: dict) -> str:
    seen = set()
    while title in normalized or title in redirects:
        if title in seen:
            raise ValueError(f"标题归一或重定向成环：{title}")
        seen.add(title)
        title = normalized[title] if title in normalized else redirects[title]
    return title


def page_text(page: dict) -> str:
    try:
        text = page["revisions"][0]["slots"]["main"]["content"]
    except KeyError, IndexError, TypeError:
        text = None
    if text is None:
        raise ValueError(f"未取得修订正文：{page.get('title')}")
    if not isinstance(text, str):
        raise TypeError(f"修订正文不是字符串：{page.get('title')}")
    return text


def _merge_page(pages: dict, page: dict) -> None:
    title = page["title"]
    if "invalid" in page or "interwiki" in page:
        raise ValueError(f"无效或跨站标题：{title}")
    target = pages.setdefault(title, {})
    if target and ("missing" in page) != ("missing" in target):
        raise ValueError(f"续页时页面存在性改变：{title}")
    for key, value in page.items():
        if key == "categories":
            target.setdefault(key, []).extend(value)
        elif target.setdefault(key, value) != value:
            raise ValueError(f"续页时页面数据改变：{title} ({key})")


def _merge_query(query, pages, aliases):
    """同一响应内不能重复，跨响应按标题拼接属性续页。"""
    for key in ("normalized", "converted", "redirects"):
        for link in query.get(key, []):
            start, end = link["from"], link["to"]
            if aliases.setdefault(start, end) != end:
                raise ValueError(f"标题映射冲突：{start}")
    titles = set()
    for page in query.get("pages", []):
        if page["title"] in titles:
            raise ValueError(f"响应页重复：{page['title']}")
        titles.add(page["title"])
        _merge_page(pages, page)


def _finish_page(page, params):
    if "missing" in page:
        return
    if "revisions" in params["prop"].split("|"):
        if not page.get("revisions"):
            raise ValueError(f"缺少修订：{page['title']}")
        props = params.get("rvprop", "").split("|")
        if "content" in props:
            page_text(page)
        if "ids" in props and not page["revisions"][0].get("revid"):
            raise ValueError(f"缺少修订号：{page['title']}")
    if "categories" in page:
        page["categories"] = list({c["title"]: c for c in page["categories"]}.values())


def _read_batch(site, batch, params):
    pages, aliases, cursor = {}, {}, {}
    seen = set()
    while True:
        result = site.simple_request(
            action="query",
            format="json",
            formatversion="2",
            titles="|".join(batch),
            **params,
            **cursor,
        ).submit()
        if "error" in result or "warnings" in result or "query" not in result:
            raise ValueError(f"页面查询不完整：{batch}")
        _merge_query(result["query"], pages, aliases)
        if "continue" not in result:
            break
        cursor = result["continue"]
        token = tuple(sorted(cursor.items()))
        if not token or token in seen or cursor.keys() & params.keys():
            raise ValueError(f"无效或重复的分页游标：{cursor}")
        seen.add(token)

    mapping = {t: resolve_title(t, {}, aliases) for t in batch}
    if diff := set(pages) ^ set(mapping.values()):
        raise ValueError(f"响应标题与请求不符：{sorted(diff)}")
    for page in pages.values():
        _finish_page(page, params)
    return {t: pages[final] for t, final in mapping.items()}


def query_pages(
    site, titles: Iterable[str], *, batch_size: int = 50, **params
) -> dict[str, dict]:
    """原始请求名 → 终态页。保留明确的 missing，缺页、环或不完整正文则中止。"""
    if not 1 <= batch_size <= 50:
        raise ValueError("标题批次须为 1–50")
    params.setdefault("prop", "info")
    result = {}
    for batch in batched(dict.fromkeys(titles), batch_size):
        if any(not t.strip() or "|" in t for t in batch):
            raise ValueError(f"无效请求标题：{batch}")
        result.update(_read_batch(site, batch, params))
    return result


def read_namespace(
    site, namespace, *, filterredir=None, categories=False, batch_size=50
) -> dict[str, dict]:
    """先独立列标题，再逐批取正文。两阶段之间移动或删除须重新核对。"""
    options = {} if filterredir is None else {"filterredir": filterredir}
    titles = [p.title() for p in site.allpages(namespace=namespace, **options)]
    if len(titles) != len(set(titles)):
        raise ValueError(f"命名空间 {namespace} 枚举标题重复")
    params = {"prop": "revisions", "rvslots": "main", "rvprop": "ids|content"}
    if categories:
        params.update(prop="revisions|categories", cllimit="500")
    pages = query_pages(site, titles, batch_size=batch_size, **params)
    for title, page in pages.items():
        if "missing" in page or page["title"] != title:
            raise ValueError(f"枚举后页面消失或改名：{title}")
    return pages


def fetch_categories(site, titles: Iterable[str]) -> dict[str, list[str] | None]:
    """分类同步和前缀归位共用终态页登记分类。"""
    return category_lists(category_targets(site, titles))


def category_targets(site, titles: Iterable[str]) -> dict[str, dict]:
    return query_pages(site, titles, prop="categories", cllimit="500", redirects="1")


def category_lists(pages: dict[str, dict]) -> dict[str, list[str] | None]:
    return {
        title: None
        if "missing" in page
        else [c["title"].removeprefix("Category:") for c in page.get("categories", [])]
        for title, page in pages.items()
    }
