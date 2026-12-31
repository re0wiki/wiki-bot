---
name: wiki-access
description: "Use when 读写 re0 wiki 或编写交互代码（含一次性脚本、裸 API）。"
version: 1.0.0
---

# re0 wiki 读写

按 `AGENTS.md`「读写 wiki」核对授权。**只写 re0:zh，外站匿名读。** 测试只用规定的 zh 测试页；正式批量写入须先干跑、逐页审查并获明确授权。凭据由库加载，不读或输出凭据文件、Cookie、令牌。

在仓库根用 `uv run python …`。按任务先读对应的 `references/`，不必全读。

## 读

```python
import pywikibot

site = pywikibot.Site("zh", "re0")  # 英文站用 Site("en", "re0")
page = pywikibot.Page(site, "角色:菜月·昴")
if page.exists():
    text = page.text
    history = list(page.revisions(total=2, content=True))  # 每版正文在 rev.text
```

- 缺页读 `page.text` 也是空串，重定向返回自身源码。`isRedirectPage()` 为真才调 `getRedirectTarget()`；`#重定向` 可能漏判，须核对源码。
- 历史正文须传 `content=True`。查截至某时的最近一版用 `page.revisions(starttime=…, total=1, content=True)`，不用 `query_pages`。
- 优先用 pywikibot 批量预取，其次用 `site.simple_request(...).submit()`。裸请求显式设置 User-Agent，GET 用 `src/wiki_http.py` 的 `get_json`，POST 不套用只读重试。请求间隔不低于 `user-config.py` 配置，遵守动作限额和 `Retry-After`。
- 判跨站用 `pywikibot.Link(title, site).parse_site(resolve=False) != (site.family.name, site.code)`；默认解析和 `isInterwikiLink()` 可能访问外站。

### 先选证据

- **源码**：查修订正文。[搜索](../../../docs/wiki-search.md)零命中不能排除用法。`langlinks` 可能与原文不符；`prop=links`、反链会漏信息框参数链接。查字面用法或改链须扫源码。
- **登记**：模板也能带入分类，查 `prop=categories`，取终点加 `redirects=1`。`embeddedin=0` 不能排除未展开依赖，删模板前走 **template-usage-audit**。
- **显示**：看 `action=parse` 的 HTML。实际红链用 `src/tools/redlinks_audit.py`；`Special:WantedPages` 混有模板探测，只查 `href` 又会漏报。

## 批量取内容

枚举、批量读取、查引用或最近更改前读 [查询配方](references/query.md)。按匿名限额读取，`titles` 每批最多 50 个。前缀用 `PrefixingPageGenerator`，`AllpagesPageGenerator(start=…)` 只是下界。

- 全量用 `src/wiki_read.py` 的 `read_namespace` 独立列标题再分批取正文；已有标题集用 `query_pages`，按原请求名取终态页。按相同范围和归一口径核对重复、缺失、修订号与正文。空正文不等于没取到。缺口未查清，不判零、不批量写。
- 预载是快照。自行记录并排除同轮已编辑或移动的标题及联动子页，不再信 `PreloadingGenerator` 缓存的状态和正文。

## 写

写前用 `check_zh_site(site)` 核对站点、登录并验证实际账号 `IchiSanNi`。`main.py` 正式子任务与独立 LLM 写入共用 `wiki_write_lock`，不覆盖其他检出或未取锁的脚本。同账号旧 `baserevid` 仍可能被接受，勿并行改同一目标。

手动编辑示例：传入已审修订号和拟保存的完整正文。调用会**实际写入**已有沙盒。

```python
import pywikibot
from src.wiki_cli import check_zh_site
from src.wiki_read import page_text, query_pages
from src.wiki_write import wiki_write_lock


@wiki_write_lock()
def save_sandbox(site, base, text):
    check_zh_site(site)
    title = "User:IchiSanNi/沙盒"
    page = pywikibot.Page(site, title)
    old = page.get()
    if page.latest_revision.revid != base:
        raise RuntimeError("基线已变，重读重算")
    if old == text:
        return
    page.text = text
    page.save(summary="沙盒测试", bot=False, minor=False,
              baserevid=base, nocreate=True, apply_cosmetic_changes=False)
    live = query_pages(site, [title], prop="revisions",
                       rvprop="ids|content", rvslots="main")[title]
    if page_text(live) != text or live["revisions"][0]["parentid"] != base:
        raise RuntimeError("回读不符，先查修订史，不要重发")
```

- `save()` 默认 `bot=True, minor=True`。手动编辑显式关掉两者，避免抑制常规通知；标记事后不能摘除。批量用 `bot=True`。核验查 `list=recentchanges&rcprop=flags`，不用 `usercontribs`；`formatversion=2` 看布尔值，不看键是否存在。
- 既有页绑定基线并禁止新建，新页用 `createonly=True`。逐项记录 `pywikibot.exceptions.PageSaveRelatedError`，遇 `EditConflictError` 重读重算。独立回读实际目标的修订与正文，不能只看原 `Page` 或回执。父修订不符须查中间版本，不代表已回滚。结果不明先查落库情况，不盲重试。
- pwb 入口先处理参数再建 `Site`，保存范围预检另起进程。模拟不保证裸请求或独立子进程无副作用，也不会把候选稿传给下游任务。

## 专项操作

- [图片下载上传、外部视频导入与待核恢复](references/image-sync.md)：`image -s` 跳过下载，直接调用导入函数不等于模拟。
- [图库正文同步、回放与恢复](references/gallery-sync.md)。
- [信息框参数改名](references/template-params.md)：临时兼容、`fix:para` 迁移与渲染验收。
- [维护报告生成、复现与验收](references/reports.md)：只授权用户子页时不跑会改内容页的正式任务。整理待办用 **maintenance-review**。

### 译名批次对账

`move` → `fix:translation`、日志审查和 `MediaWiki:Conversiontable` 维护先读 [译名与转换表](references/translation.md)。移动跳过冲突不阻止正文改链，须分别验收。

### 会话与限速

遇到 HTTP 429、`ratelimited`、`assertuserfailed`，或要验证凭据、测试节流、复验编辑冲突、回放 `interwiki` 时，先读[会话与限速诊断](references/session.md)。底层用 `http.request(site, ...)`，裸 `http.fetch(url)` 不按站点隔离 Cookie。重登不能替代写后回读。
