# 枚举与取证

沿用 [wiki-access](../SKILL.md) 的 `site` 和 `pywikibot`。反例见 [Fandom API 实测](../../../../docs/wiki-api.md)。

## 全量扫描和已知标题

```python
from src.wiki_read import page_text, query_pages, read_namespace

# 已知标题：保留请求名，另看响应里的规范标题。
title = "角色:菜月·昴"
row = query_pages(site, [title], prop="revisions",
                  rvprop="ids|content", rvslots="main")[title]
if "missing" not in row:
    source = page_text(row)
    revid = row["revisions"][0]["revid"]
```

- `read_namespace(site, 0, filterredir=False)` 扫主空间非重定向页；含重定向省略 `filterredir`，取登记分类加 `categories=True`。`list=allpages` 按字典序，前几批不能代表 CJK 前缀分布；`siteinfo.articles` 不能代替标题对账。
- `query_pages` 会去重输入，查重复须在调用前做。下划线可能转为空格，`redirects="1"` 还可能让多标题指向同页。`missing` 表示明确不存在；响应漏页或缺所请求的正文则报错，复查移动、删除和分页。
- `query_pages` 合并续页的 `categories`，要求同页修订一致。`rvlimit=1` 是每批一条，仍可能返回历史游标。最新一版用 `page.latest_revision`，最早用单次 `rvdir=newer&rvlimit=1`。历史修订可查 `revid`、`timestamp`、`user`、`comment` 和 `text`。
- 只读批次遇 HTTP 400 空响应体，可缩至 `batch_size=25` 并有限退避。持续失败查参数和缺口，不跳批。大量存在性判断可复用完整标题集。

## 生成器与预载

```python
from itertools import islice
from pywikibot import pagegenerators as pg

pages = pg.PrefixingPageGenerator(prefix="小说:", namespace=0,
                                  site=site, filterredir=False)
for page in pg.PreloadingGenerator(pages, groupsize=50):
    text = page.text
```

预载按站点分批，避免 `page.text` 逐页请求。`AllpagesPageGenerator` 的 `start`、`until` 是字典序边界，`total` 只限数量。`page.move(movesubpages=True)` 后，预载的旧子页可能仍显示为非重定向；排除方法见 `src/scripts/re0_move.py` 的 `moved_sources` 与 `is_leftover`。

| 要查什么 | 入口与限制 |
|---|---|
| [搜索线索](../../../../docs/wiki-search.md) | `pg.SearchPageGenerator("菜月昴", site=site, total=5)` |
| 分类成员和规模 | `cat = pywikibot.Category(site, "Category:新搬运待整理")`；分别用 `cat.articles(total=10)`、`cat.subcategories()`、`cat.categoryinfo["size"]`。`allcategories` 不支持 `acsort`，条目没有 `size` 键 |
| 命名空间 | `page.namespace()` 返回对象，主空间名为空串。遍历 `site.namespaces` 得到整数键，用 `site.namespaces[ns_id]` 取对象 |
| 登记链入 | 要硬上限用 `list(islice(page.backlinks(), 10))`，不能只依赖 `total`。非重定向页直接调 `getRedirectTarget()` 会抛 `IsNotRedirectPageError` |
| 模板转置 | 不支持 `list=mostlinkedtemplates`，逐个用 `pywikibot.Page(site, "Template:Init").embeddedin(total=10)`。零命中再按 **template-usage-audit** 查 `<includeonly>` 等未展开依赖；`#tag:tabber` 内的 `{{!}}` 是魔术字 |
| 最近更改 | `pg.RecentChangesPageGenerator(site=site, total=10)` 可能重复，统计前须按编辑去重。查 `list=recentchanges`（`formatversion=2`）按 `bot`、`new`、`minor` 的值过滤 |

## 单次 API、展开和渲染

```python
data = site.simple_request(action="query", list="allpages", formatversion="2",
                           apprefix="译名表", apnamespace=4, aplimit=5).submit()
expanded = site.expand_text("{{NUMBEROFPAGES}}", title="任意页名")
```

`apprefix` 不含命名空间，另传 `apnamespace`。`api.QueryGenerator` 按结果键逐项产出页面字典或列表项；需要整包响应和 `continue` 时用 `simple_request`。`formatversion=2` 的 `query.pages` 是列表。方法对照见 `pwb/docs/mwapi.rst`。

- 查分类归属要区分源码分类行、模板带入和重定向终点，见 [跨站分类同步](../../../../docs/wiki-structure.md#跨站分类同步)。
- 复验 `cleanUpLinks` 时同页放入普通链接和跨站链接，既检查普通链接处理结果，也检查没有向外站发 `userinfo`；`-ignore:method` 下退出成功不足以证明两者。
- `expand_text` 用于模板和解析器函数展开。看实际显示用 `action=parse`；正文与页脚红分类分别查 `text` 和 `categorieshtml`，复用 `src/tools/redlinks_audit.py` 的 `red_targets`。
