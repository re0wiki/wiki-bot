---
name: wiki-access
description: "Use when 读写 re0 wiki 或编写交互代码（含一次性脚本、裸 API）。"
version: 1.0.0
---

# wiki 读写配方（pywikibot 库方式 + 裸 API）

适用于 `re0` family（语言站见 `families/re0_family.py`）。环境和安全红线见 `AGENTS.md`，只允许写 zh，测试页范围与正式写入授权以该文件为准。

## 读

```python
import pywikibot

site = pywikibot.Site("zh", "re0")   # 其他语言站: Site("en", "re0") 等

p = pywikibot.Page(site, "角色:菜月·昴")
p.exists()            # bool
p.text                # wikitext 全文
if p.isRedirectPage():
    target = p.getRedirectTarget()  # 非重定向页直接调用会抛 IsNotRedirectPageError
p.namespace()         # 命名空间对象，str() 得到名字（主命名空间是空串）

# 历史版本
for rev in p.revisions(total=2, content=True):
    rev.timestamp, rev.user, rev.comment, rev.text  # rev.text 是该版本全文
```

取历史正文显式传 `content=True`；默认只请求修订元数据，不保证 `rev.text` 有值。取指定时刻的最近修订用 `Page.revisions(starttime=…, total=1, content=True)` 或单次 `simple_request`。`query_pages` 合并属性续页时要求同页修订一致，不能用它追历史：`rvlimit=1` 是每批一条，仍可能返回下一条修订的游标。

## 写

```python
site.login()  # 写入前必须；纯读取可以不登录
assert site.user() == "IchiSanNi"

p = pywikibot.Page(site, "User:IchiSanNi/沙盒")
p.text = p.text + "\n追加内容\n"
# 手工与批量二选一，不要连续保存两次
p.save(summary="编辑摘要", bot=False, minor=False)  # 手动编辑
# p.save(summary="编辑摘要", bot=True)              # 批量脚本
```

- **bot flag 的取舍**：bot flag 会阻止常规通知机制（避免批量编辑刷屏）。跑批量脚本时用 `bot=True` 没问题；但手动编辑特定页面时，操作更接近需人工审查的常规编辑，**不要加 bot flag**。
- **pywikibot ≥9.4 起 `save()` 默认 `bot=True, minor=True`**（None 选项已移除）——手动编辑不显式传 `bot=False, minor=False` 就会被标成 bot 小编辑，且 bot/minor 标记事后无法摘除（只能等滚出 recentchanges）。
- 验证 bot flag 要查 `list=recentchanges`（rcprop=flags）；`usercontribs` 的 ucprop=flags **不返回 bot 键**（即使编辑带 bot flag），会漏报。
- 用 `bot=` 代替已弃用的 `botflag=`。批量保存按需处理 `pywikibot.exceptions.PageSaveRelatedError`（含 `EditConflictError`）；失败项必须可追踪，先核实当前修订再决定是否重试。
- `main.py` 正式子任务与独立 LLM 发布、修正、打标共用 `src/wiki_write.py` 的写锁，覆盖同一检出，不覆盖其他检出或绕过调度器的脚本。LLM 新修订回读还核对父修订；不符时核查被覆盖的中间版本，不能当成已回滚。
- 为批次加保存范围检查时，预检与 pwb 入口分进程，入口先处理参数再建 `Site`。同一进程先建站再调用 `handle_args` 会触发警告，文件日志格式化也可能报错；不要因此盲重跑，先核对退出码和实际修订。
- **baserevid 冲突验证必须用不同账号的修订**：MediaWiki 会抑制同一账号的自我编辑冲突（2026-10-26 沙盒实证：同账号持旧 baserevid 仍可保存；改用最近编辑者为另一账号的 Sandbox 后，旧 baserevid + basetimestamp 正确返回 `EditConflictError`）。构造反例时先核对 `latest_revision.user`，不能用 bot 自己连续两次编辑充当并发用户。

## 维护报告验收

报告归属与刷新条件见 `docs/pywikibot-scripts.md`。只授权用户子页时，不跑会改内容页的正式任务来刷新报告。先只读采集并审阅清单，正式写入独立持 `wiki_write_lock`，用 `src.reports` 的受管页接口；手工维护的 `jobs` 不参与自动覆盖。用 `query_pages` 回读各目标的 `ids|content`，核对父修订与正文，复跑相同报告不得增加修订。API 返回标题里下划线会变为空格，按原请求名取结果。

离线复现任务故障要同时隔离子进程和父进程的报告写入。只替换 `subprocess.run` 不会拦截调度器对 `errors` 的更新；用内存站点或替换 `src.reports.errors.record`。本机 HTTP 代理也能转发外站请求，`tests/conftest.py` 在连接地址之外还检查 requests 目标；新起的解释器不继承 pytest 的拦截。

总览是转置页，不能只检查自身源码。对线上 `User:IchiSanNi/reports` 用 `action=parse&page=…&prop=text|templates|categories|langlinks&formatversion=2`：核对实际转置的用户子页集合（含嵌套子页）、非空区代表项，确认没有把单页的 `noinclude` 说明、已核项、空节、真实分类或语言链接带入总览。先子页后总览；检查全空提示、缺页警示及只有嵌套页非空的情况，不能用父页自身的条目数决定是否显示子页。

检查换行时看 `parse.text` 的 HTML 结构，不能只看源码或去标签后的换行。普通段落间用空行，同组 `*` 列表项间用单换行；在单页和总览分别确认说明与分组标题不共用 `<p>`、列表未拆成多个 `<ul>`，以及 `</noinclude>`、`__NOEDITSECTION__` 附近没有多出的 `<p><br /></p>`。

## 生成器（pagegenerators）

```python
from itertools import islice
from pywikibot import pagegenerators

# 全文搜索 —— 注意 Fandom 不支持 intitle: 前缀语法（实测返回空），用普通关键词
pagegenerators.SearchPageGenerator("菜月昴", site=site, total=5)

# 分类成员（含子分类用 cat.subcategories()）
cat = pywikibot.Category(site, "Category:新搬运待整理")
cat.articles(total=10)            # total= 在这里生效
cat.categoryinfo["size"]          # 成员数

# 最近更改（注意大小写: RecentChangesPageGenerator）
pagegenerators.RecentChangesPageGenerator(site=site, total=10)

# 链入：曾观测 backlinks(total=3) 返回 31 条；调用方需硬上限时用 islice
list(islice(pywikibot.Page(site, "角色:菜月·昴").backlinks(), 10))

# 模板引用页（embeddedin 的 total= 生效）
list(pywikibot.Page(site, "Template:Init").embeddedin(total=10))

# 按前缀枚举 —— 用 PrefixingPageGenerator（内部走 apprefix，严格限定前缀）
pagegenerators.PrefixingPageGenerator(prefix="小说:", namespace=0, site=site, filterredir=False)
```

- **坑：`AllpagesPageGenerator(start=前缀, total=N)` 不是前缀枚举**——`start` 只是字典序下界游标（上游文档原文 "pages >= this title"），`total` 仅是数量上限，枚举会越过前缀边界继续扫排序在后的全部页面。按前缀枚举一律用 `PrefixingPageGenerator`；`AllpagesPageGenerator` 要设终点只能用 11.4+ 的 `until=`（字典序上界，前缀语义需自行拼上界字符串，不如 Prefixing 直接）。

### 批量取内容：PreloadingGenerator

普通页面生成器若未预载，循环访问 `page.text` 会逐页取内容。用 `PreloadingGenerator` 按站点成批预取：

```python
from pywikibot import pagegenerators

gen = pagegenerators.AllpagesPageGenerator(site=site, namespace=0)
for page in pagegenerators.PreloadingGenerator(gen, groupsize=50):
    page.text  # 已随批预取，不再发请求
```

- `groupsize=50` 是默认值。内容查询每批最多 50 个标题，读路径不依赖登录后的高限额。可混用多个站点，内部按站点分组。
- **全量扫描**：按明确的命名空间和过滤条件独立枚举标题（`list=allpages`），按批取正文，逐页核实修订和内容键存在，再按相同归一口径对账标题、重复项与缺失项。空文本和未取到正文不同。差异先复查移动、删除及分页；未查清不能判零或批量写入。用 `src/wiki_read.py` 的 `read_namespace` 或 `query_pages` 合并属性续页并核对标题、修订和内容（`formatversion=2`），按原始请求标题取终态页；`siteinfo.articles` 只是粗略下限，不能替代对账。

## 裸 API（库没封装的功能走这里）

```python
# simple_request 复用 pywikibot 的已认证会话和重试逻辑
req = site.simple_request(action="query", list="allpages",
                          apprefix="译名表", apnamespace=4, aplimit=5)
data = req.submit()   # dict
# 注意: apprefix 不含命名空间前缀，命名空间用 apnamespace 单独指定

# 模板/解析器函数展开
site.expand_text("{{NUMBEROFPAGES}}", title="任意页名")
```

对照表：MediaWiki API action ↔ pywikibot 方法见 `pwb/docs/mwapi.rst`。

## 裸 requests 与认证边界

优先 pywikibot，其次 `site.simple_request`。确需裸请求时显式带 User-Agent（2026-08-18 实测 urllib 默认 UA 被拒），遵守 `docs/cloudflare-429.md` 的节流和退避要求。`formatversion=2` 的页面集合为列表。

凭据交给已配置的库和项目诊断入口处理，不在临时脚本中读取、求值或输出凭据文件。`src/tools/verify_wiki_access.py` 通过 `LoginManager` 取对应站点账号，独立 API 会话只验证登录和读取。裸 GET 复用 `src/wiki_http.py`；POST 不套用只读重试，结果不明先回读。

## Fandom 外部视频（video/youtube）导入

Fandom 外部视频是 `mime=video/youtube` 的无扩展名伪文件页，文件实体只有缩略图，播放走 YouTube embed，不能当普通图片上传。`src/scripts/re0_image.py` 的 `fetch_video_ids`、`fresh_csrf`、`import_videos` 是现有实现。它使用 Special:NewFiles「添加视频」调用的内部端点 `wikia.php`（`Fandom\Video\IngestionController` 的 `uploadVideo`），不是公开 API。不要把直接调用导入函数当成模拟操作。

同名视频也查 ID。同 ID 跳过，异 ID 或非视频占名记为冲突；不覆盖、不因标题冲突强投 `-2`。

`fetch_video_ids(site, titles)` 返回 `(ids, errors)`；`import_videos` 按 `videoId` 去重并返回失败数。常驻任务传入 zh 全量 `existing_ids`。独立调用缺省时只读回查待核 ID；最近上传列表没查到不证明未落账，仍保留待核记录，不补投。en 个别元数据缺失不阻止其他项，zh 清单有缺口时暂停新投递。POST 前先记入 `.cache/re0_image_pending_videos.json`；独立回读确认同 ID 后核销，明确失败才允许另次投递。超时、进程中断或结果不明时，先核对 zh 文件清单与 `imageinfo`，未确认前不删记录、不重投。图片和视频正式投递前均核对目标站和实际登录身份。图片传递绑定的 `(FilePage, 独占路径)`，不用净化后的文件名重新定位原图。

实测要点（2026-09-11）：

- en 侧视频的 YouTube `videoId` 从 `prop=imageinfo&iiprop=metadata` 匿名读
  （metadata 里还有 duration）。全部识别口径：`list=allimages&aiprop=mime`
  过滤 `video/youtube`。
- 创建的文件页**标题与正文自动取自 YouTube 当前值**（标题=视频标题、
  正文=视频简介），日志 comment 固定「视频已创建」。
- **标题冲突不覆盖也不报错**：目标标题已存在（哪怕只是重定向页）时会加 `-2` 后缀另建。先核实已有页和视频 id，处置占位页须另获授权。
- `success` 后回读实际生成的标题和 `imageinfo`，核对 `videoId`；若未立即可见，稍后再查，不盲目重发。
- **csrf token 必须现取，不能用 `site.tokens["csrf"]` 的缓存**：token 绑定
  会话，Fandom 跨站流量互踢后 pywikibot 自愈重登换新会话，TokenWallet
  缓存不感知轮换，继续发旧 token 会被 400「Request must be POSTed and
  provide a valid edit token」；裸调 `meta=tokens&type=csrf`（simple_request）
  则先经 userinfo 比对触发自愈重登、返回新会话 token（re0_image 的
  `fresh_csrf()`）。`import_videos` 对明确的 token 错误重取后只重试一次，仍失败须查日志和线上目标。

## 图片下载与上传（static CDN）

- `re0_image.download_original()` 通过 `src/image_cdn.py` 的独立无头浏览器下载 `images.wikia.com` 原图，不用个人会话。保留 `format=original` 与 `cb=<文件修订时间戳>`，因为 pywikibot `FileInfo` 会剥掉查询串，缺 `cb` 可能拿到旧版。
- `image -s` 跳过下载。只读复验用 en `FilePage` 和临时目录调用 `download_all()`，核对返回的成功项、推迟数和磁盘文件 SHA-1，不调用上传或视频导入。`Sleeping for 6.2 seconds` 可来自下载前的 25 倍本地读间隔，不凭此认定服务端限流。
- 复验进度条和日志用 `uv run pytest tests/test_image.py -k image_progress`，覆盖终端和重定向。保留 `pywiki` 分级输出的处理器：用 `logging_redirect_tqdm` 合并它们会沿用首个处理器的级别上限，导致终端漏报警告和错误。
- 下载遇 `403` 且 `CF-Mitigated: challenge` 时记录首个受阻标题、剩余数和 `CF-Ray`，停止本批后续下载。已校验的文件仍可上传，视频单独核对。仅当没有其他错误时返回 `src.jobs.IMAGE_CDN_CHALLENGE`。`main.py` 将验证受阻记入 `errors`，保留 `image_sync` 的上次完整检查，下一轮重算差量。普通 403、429、`Retry-After`、浏览器故障、校验或写入失败不能按验证页推迟。
- 保留 SHA-1 校验。CDN 可能剥掉 JPG 的 18 字节 JFIF APP0；按合法 JFIF 候选
  恢复后必须仍与 API 原始 SHA-1 完全一致才接受，未知候选继续失败，不放宽校验。
- 上传用显式 `File:` 加裸名构造目标，保留文件名内的冒号。核实实际站点、文件空间及规范名，
  上传前用最新 `imageinfo` 对照 zh 清单版本；原图和兜底图分别独立回读核对各自的 SHA-1。
  响应丢失但原图已落库时直接核销；结果不明、限流或目标已变时不盲目重发。
- 原图**上传**明确被拒（含非 JSON 403）且回读确认线上仍未变时，才用 Pillow 无损重编码兜底。
  只处理 IHDR 位深为 8 的静态 PNG，重新解码核对 RGBA 像素及
  sRGB/gAMA/DPI；其他位深与 APNG 响亮失败。输出使用同目录独占临时文件，
  原文件及同名候选均不被覆盖，但 zh 重编码文件的压缩字节与 SHA-1 可与 en
  不同。见 `re0_image.upload_one()`。
- URL 服务端上传仍返回 `copyuploaddisabled`，不可用。稳定性对照与异常样本见
  [references/image-download.md](references/image-download.md)。

## 实测结论与坑

- Fandom 搜索用于找线索，不用于证明源码不存在。`insource:` 对已知真样本也会返回零；语法实测见 `docs/wiki-search.md`。查字面用法按「批量取内容」扫源码，查渲染和实际引用须用相应的展开或登记证据。
- **按问题选择证据**：页面写了什么链接、分类或跨语言声明看源码。2026-08-08 实测 zh 的 `langlinks` 曾与修订史不符（希洛洛的 Tonerico、菜月父母的 en 链接），无编辑后自行恢复，不能用派生表代替源码。
- 查实际登记分类用 `prop=categories`，必要时 `redirects=1` 取最终目标。en 的类型分类常由信息框带入（2026-09-25 实测 1355/1877 个内容页源码无分类行而有登记分类）；zh 的 Init 和模板也能带入分类。`re0_category` 对照源码行与登记集合，分工及例外见 `docs/wiki-structure.md`。
- **信息框参数里的 `[[链接]]` 不进 links 表**（2026-08-13 实证：当时的 动画:第79集 等 4 页源码含 `| previous = [[X]]` 而 prop=links 无；2026-08-21 沙盒复证实证：新保存页面仅含 portable `<infobox>` 参数链接，等 60s 排除 job queue 延迟后 links 表仍为空）。机制是 portable infobox 扩展渲染参数值时不登记链接，与 #invoke 无关——`{{Init}}` 等 #invoke **输出**里的链接正常登记（同日实证：动画:第50集 links 表含 Init/Tab 模板族输出的子页链接，其 infobox 参数链接 小说:15卷 亦由模板输出带入）。`linkedPages()`/`prop=links`/`linkshere` 对 infobox 参数链接系统性漏报，依赖它们的工具（如上游 fixing_redirects）会永远漏改。链接审计/改写必须扫源码。其余任务已审计无此险（2026-08-13）：category remove/template replace（被操作对象均顶层调用）、redirect-do/br（redirect 表抽查一致）、interwiki/replace 各 fix/re0_move/noreferences（均源码驱动）。
- 只判断链接是否跨站时，在 APISite 上用 `pywikibot.Link(title, site).parse_site(resolve=False) != (site.family.name, site.code)`。`site.isInterwikiLink()` 和默认 `parse_site()` 会构造目标站并发 `userinfo` 请求；`w:` 甚至会探测同域的多个社区语言站。复验 `cleanUpLinks` 要覆盖同页的普通链接，并检查没有访问外站，不能只看 `-ignore:method` 下的退出码。
- **Special:WantedPages 在本 wiki 不可用**：被污染——Module:Init 的 tab() 对每个注册后缀做 `mw.title.exists`、Tab 模板做 prev/next 探测（探测与 `#ifexist` 同源登记进 pagelinks，是缓存失效的设计需求，Scribunto 无免登记探测 API，源头改不掉）；`{{Tab/Content}}`（分类页导航折叠表）**裸链**全量前缀×后缀矩阵分类、Init 的 category() 把页成员进未建分类（categorylinks）。实测 top-1000（querypage API 封顶 1000）中 946 探测子页 + 46 矩阵分类，真红链淹没其中。「实际显示的红链」只能渲染 HTML 提取：Fandom 红链标记是 `<span class="new" title="目标（页面不存在）" data-uncrawlable-url="base64(/zh/wiki/…?action=edit&redlink=1)">`（**不是 `<a>`、没有 href**，SEO 防爬定制——按 href 提取会全量假阴性，实测踩过；旧 parser cache 路径下亦出现 `<a class="new">` 与页脚红分类的 `<a class="newcategory">`），提取用 title 属性剥「（页面不存在）」后缀；页脚分类红链在 `prop=categorieshtml`。审计工具 `src/tools/redlinks_audit.py`（2026-10-22 实测各形态）。
- Fandom API **不支持** `list=mostlinkedtemplates`；查模板引用量改用 `Page.embeddedin(total=N)` 逐个查。
- `api.QueryGenerator` 按结果键逐项 yield：`generator=allpages` 产出页面 dict，`list=…` 产出对应列表项。需要整包响应和 `continue` 时用 `site.simple_request(...).submit()`。
- `allcategories` 不支持 `acsort` 参数，返回条目也没有 `size` 键；分类规模用 `Category.categoryinfo`。
- `site.namespaces` 迭代返回的是 int 键，取对象用 `site.namespaces[ns_id]`。
- `Page.getVersionHistory()` 在 11.x 不存在；最新版本用 `page.latest_revision`，最早版本用裸 API（`rvdir=newer, rvlimit=1`）。
- `Page.isRedirectPage()` 对 `#重定向 [[...]]` 的页面可能误报 `False`——信 wikitext 不信标志位。
- `embeddedin=0` 不能排除未展开的 `<includeonly>` 依赖；反过来，`#tag:tabber` 内的 `{{!}}` 是 magic word，不能据此推断 `#tag` 会漏报模板。删除前按 **template-usage-audit** 交叉核查。
- `RecentChangesPageGenerator` 返回有重复条目（同一编辑出现多次），统计时需去重。
- MediaWiki API `formatversion=2` 下 recentchanges 的 `bot`/`new`/`minor` 键**恒存在**（值为 true/false），过滤必须判断值而不是键存在性——`"bot" not in c` 会把所有编辑都滤掉。
- **正文可能静默缺失或分页提前结束**：曾有 `generator=allpages` 配 `rvprop=content` 只得到 253/2227 页正文。2026-08-18 复测 `api.QueryGenerator` 取齐 10157/10157 页；手工分页 `gaplimit=500` 时某批无 `continue`，只取到 764/2206 页。库会限制内容批大小（`data/api/_generators.py`），不保证检出服务端漏页；不能据此断言所有 generator 查询都会丢数据，或已确定唯一诱因。全量任务按「批量取内容」验收。
- `titles=` 一批 50 个标题时曾收到 HTTP 400 空响应体；拆成两批各 25 个后均成功。只读请求可尝试缩小批次并有限退避，持续失败时检查具体参数和缺口，不由拆批成功推断唯一原因。
- **PreloadingGenerator 预取的是快照，不是实时状态**：page 对象的 `isRedirectPage()`/`exists()`/`text` 全是预取时刻（批=50 提前抓取）的值。同轮任务内自己移动/编辑过的页面，后续轮到其旧标题对象时缓存检查返回操作前的状态——re0_move 实证（2026-09-25）：父页 `page.move(movesubpages=True)` 联动后，旧子页标题已成重定向，但预加载缓存的 `isRedirectPage()` 仍是 False，脚本把遗留重定向当内容页移走、抢占了全归一目标标题。**同轮有副作用（移动/编辑/联动副作用）的任务必须自记已操作标题并显式排除**（re0_move 的 `moved_sources` + `is_leftover`），不能信预加载缓存。
- 主空间 `allpages` 按字母序，CJK 前缀排在英文之后——采样统计前缀分布必须扫全量。
- 写入后独立读取准确目标的最新修订和正文（`action=query&prop=revisions&rvprop=ids|content&rvslots=main`），不要只检查先前的 Page 对象或保存回执。
- **读路径须匿名可达**：2026-08-13 实测跨站流量可能令会话失效，依赖 apihighlimits 的 500 titles 查询会间歇报 `toomanyvalues`。列表可按匿名上限分页，prop 每批不超过 50 个标题；大量存在性判断可用完整标题集。写入依赖登录，已缓存会话失效与首次取 userinfo 已匿名的重登路径不同（见 **pywikibot-update**）。重登不能替代写后核验。
- **限速**：按 `AGENTS.md` 与 `user-config.py` 的读写间隔执行，裸请求也不能降低；动作限额、累计负载及 429 恢复见 `docs/cloudflare-429.md`。
- **批量编辑**：先取原文与 revid，离线生成候选、逐页审查并确认授权，再以 `bot=True` 保存。既有页绑定已读基线并注意同账号冲突例外，新页使用 `createonly=True`；遇冲突重读重算，不能直接覆盖。

## 图库同步回放

- 同步范围与本地保留语法见 `docs/wiki-structure.md`「页首与图库」。从 zh 同步前的源码取 en 链接，按编辑时间查 en 当时修订；用 `merge_galleries` 对拍分栏、图片顺序和受保护块，再用 `tests/test_gallery_pipeline.py` 的离线入口核对保存正文与下游整理。模拟任务不落库，后续任务不会读到前序的候选稿。
- 复跑无差异也可能是根本没识别到图库。对真实嵌套分栏在内存中插入一条图片，验证能同步到对应位置、保留中文栏名和本地图；另测 en 改变块数时不会整段覆盖本地图。恢复线上页面前核对后续修订，并验证恢复稿再跑不会重现事故。

## 译名批次对账

模拟移动也按规范目标标题预报同批碰撞。正文中产出模板的译名不能进入内链目标或模板名，显示文字、参数值与纯文本译名仍可归一。月表 `jt`/`jq` 的单双引号和长括号字符串（含行内字段）须保持原文，`t`/`q` 归一后按 **nekoquote-incremental** 核对重放。

`move` 跳过冲突不会阻止 `fix:translation` 改链。新标准名复用另一角色的旧名时，按日文原名核对本页、子页和短名重定向的最终指向，确认正文不会串人。对照 `MediaWiki:Conversiontable/zh-hant` 的键和值，检查新增重键和仍指向旧角色的转换；带上下文限制的别名不一定能更新裸键。

检查 `/猫语` 的 `{{Q}}` 时，按 `Module:NekoQuote` 的任一参数子串匹配规则对比前后命中的条目，不能只比数量。完整译名更新后，其他参数可能仍是旧名片段，甚至命中别的角色。月表改动后按 **nekoquote-incremental** 回写。

1. 在仓库根目录用 `terminal` 跑 `uv run python main.py move fix:translation -s`，将完整 stdout、stderr 合并保存为独占的 UTF-8 日志（先建日志目录，Bash 可用 `set -C` 禁止覆盖，再重定向 `> logs/dry.log 2>&1`；各阶段使用不同的新文件）。确认进程成功，独立检查移动清单、碰撞与跳过项。模拟移动不改变后续替换读到的标题。正式移动时才发现的页面保护、标题黑名单、源页消失或目标被占会逐项报错，其余独立移动仍可完成；批末非零退出时，点名执行不会进入下一任务，常驻循环则会继续。
2. 用 `uv run python src/tools/audit_translation_log.py logs/dry.log` 核对正文。只接受与本次意图一致的替换；逐项看 `by_target` 和实际 diff，复核 `kana_pages` 中的日文引文及纯汉字原文，需保护时按 AGENTS.md 处理后重新干跑。`partial_hunks` 列出段头范围大于可见行对的片段，回查上下文，不把日志当成完整页面。
3. 正式执行须单独获准。执行后重跑同一模拟命令，用 `uv run python src/tools/audit_translation_log.py logs/dry.log --applied logs/apply.log --verify logs/after.log`。仅对干跑正文日志中出现过且已核实的移动源标题追加 `--move '旧标题' '新标题'`。对照相同版本的规则、逐页增删内容、保存回执和复跑范围；失败时先核实已写入的页面，不盲目重跑正式任务。
4. 脚本只审每份日志中唯一的 `fix:translation` 任务，按当前规则回放可见行。`changed_pages` 是页面数，`line_pairs` 是差异行对，`replacements` 是逐次实际改写（同一行可多次，分阶段规则分别计）；不要从摘要去重后的词对数推算次数。干跑可含模拟保存回执，但模拟标记、保存页和写计数必须对账；正式日志不接受模拟标记。中断即使有成功尾行仍判失败。不等长差异按页核销；可见的 `jt`/`jq` 赋值（含行内、转义和长括号）未完整闭合等跨行保护无法可靠回放时列入 `manual_review`，命令非零退出且不输出通过报告，须复核完整上下文。同页多次交互预览造成的重叠差异段不能确定最终稿，须重新取得一份完整且无歧义的干跑日志，不手删旧段。标题移动另查复跑零剩余，并回读新标题、重定向和需保护的引文。

## MediaWiki Conversiontable

- 自定义转换规则只解析 `-{ ... }-` 块；块外的说明/HTML 不影响规则加载。规则目标（`=>` 右侧）里的 `<!--as-is-->…<!--/as-is-->` 注释对用于保护繁体目标不被 bot 译名归一——注释随转换结果透传为惰性 HTML 注释，不可见、不影响转换（2026-08-22 实测）；简体键名保持裸写，随译名任务自动更新。
- 规则键名（`=>` 左侧）不能包 `<!--as-is-->` 注释对：转换表解析器不剥注释，键名含注释的规则永不命中（2026-09-15 实测：全表 684 条裸键规则正常触发，唯一被包键名的规则不触发）。std 为模板的条目（`{{Ringa}}` 类）其别名做不了键名——裸写会被 fix:translation 归一成模板调用、包注释又不生效，两头都是死规则；这类词的简繁转换内联进模板源码解决（`-{zh-hans:…;zh-hant:…;}-`，实测在 Tooltip 参数内双向生效）。
- `//` 注释必须写在分号**前**：`foo=>bar //注释;`。若写成 `foo=>bar; //注释`，MediaWiki 按分号切段后会把注释当作下一条规则 key 的前缀，导致下一条规则静默失效（2026-08-11 在 Fandom MediaWiki 1.43.9 实测；对应核心代码 `LanguageConverter::parseCachedTable()`）。
- 排查某条规则是否生效，可用只读 API 对任意片段直接解析：`action=parse&text=<片段>&title=User:IchiSanNi/Sandbox&prop=text&contentmodel=wikitext&variant=zh-tw`；这能排除条目页缓存因素。
- 修正转换表后，新解析会立即使用新规则，但既有条目仍可能命中旧 parser cache（2026-08-11 实测：转换表 13:35 UTC 更新后任意片段已生效，而 `page_touched=12:18 UTC` 的条目仍返回旧 HTML）；对受影响的条目做 `?action=purge`（或等待缓存自然失效）。

## 验证凭据是否仍然有效

```bash
uv run python src/tools/verify_wiki_access.py
```

只读不写，同时验证 pywikibot 库和裸 API 两条路径，期望输出 `ALL CHECKS PASSED`。
`src/tools/test_pwb_throttle.py` 默认只预载页面，获准后加 `--apply` 才实际写一次 zh 沙盒并回读。成功不证明未发生过退避或长期负载安全。

### 跨站任务报 `assertuserfailed`

re0 的匿名站点由 fork 隔离 Cookie（见 **pywikibot-update**）。优先用站点 API；需要底层调用时用 `http.request(site, ...)`，裸 `http.fetch(url)` 没有站点信息，不会按站点分流。

- 2026-12-26 实测：同一 HTTP 会话中，共用 Cookie 容器时，en 查询后 zh 首次断言失败，重载登录态后重试成功；只隔离 en 的 Cookie 容器，zh 首次断言即通过。`Forcing re-login` 不代表重新提交了凭据，也不能据此断定服务端已作废会话。
- `interwiki -async` 读取外站可与 zh 保存交错。复验时在 zh 只读 POST `action=query&meta=userinfo&assert=user` 的每次发送前（含重试）插入 en `preloadpages`。应首次即返回 zh 账号，无重登；检查每次响应，不只看 `submit()` 最终结果，不记录 Cookie 或令牌。`-simulate` 跳过编辑请求，不能验证这个重试窗口。
- 回放断点用 `uv run python pwb/pwb.py interwiki -async -localonly -restore -auto -force -simulate`。通过 `python -c` 插桩时，在导入 pywikibot 前将 `pwb/` 放到 `sys.path` 首位，否则可能找不到 `scripts.i18n` 的编辑摘要。按标题核对模拟差异和 `Aborted processing`；脚本正常退出也可能有跨语言链接冲突跳过的页面。
