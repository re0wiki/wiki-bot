# Fandom API 返回值的证据边界

以下是 re0 站点的观测，不是所有 MediaWiki 安装的保证。操作入口见 [wiki-access](../.agents/skills/wiki-access/SKILL.md)。搜索语法与 HTTP 限速分别见 [wiki-search.md](wiki-search.md) 和 [cloudflare-429.md](cloudflare-429.md)。

## 分页与正文完整性

- 模板用量复核中，`generator=allpages` 配 `gapnamespace=*` 返回 `badvalue`；多页查询指定历史修订参数 `rvlimit`、`rvdir=newer` 曾返回 `invalidparammix`。逐个命名空间取最新正文；首版另按单页查询，见[查询配方](../.agents/skills/wiki-access/references/query.md)。
- `generator=allpages` 配 `rvprop=content` 曾仅取到 253/2227 页正文。2026-08-18 复测 `api.QueryGenerator` 取齐 10157/10157 页；手工设 `gaplimit=500` 时某批没有 `continue`，只取到 764/2206 页。库会限制内容批大小，但不能据此断定所有生成器都会漏页、已找到唯一诱因，或没有游标就代表全量取齐。
- `titles` 请求 50 个标题曾收到 HTTP 400 空响应体，拆成两批各 25 个后均成功。这不证明 25 是固定上限。2026-08-13 跨站读取时，依赖登录高限额的 500 标题请求间歇报 `toomanyvalues`。列表分页上限和一次可查的标题数不能混用。
- `backlinks(total=3)` 曾实际返回 31 条；`RecentChangesPageGenerator` 曾重复返回同一编辑。进入统计前要区分生成器产出数、不同页面数和不同编辑数。

## 源码、登记与显示

- **语言链接**（2026-08-08）：希洛洛的 Tonerico、菜月父母的 en 链接曾在 zh `langlinks` 与修订史间不一致，无编辑后自行恢复。派生表不能证明某次修订写了什么。
- **分类**（2026-09-25）：en 当次 1877 个内容页中，1355 页源码无分类行而有登记分类。信息框和其他模板可以带入分类；zh 的 Init 也会分类。见 [跨站分类同步](wiki-structure.md#跨站分类同步)。
- **信息框链接**：2026-08-13，`动画:第79集` 等 4 页源码含 `| previous = [[X]]`，`prop=links` 未列出。2026-08-21 沙盒中只有 portable `<infobox>` 参数链接，保存 60 秒后 `links` 仍空；同日 `动画:第50集` 的 Init/Tab 输出链接有登记，参数中的 `小说:15卷` 也因模板另行输出而被登记。不能把漏报归因于所有 `#invoke` 输出，也不能用 `linkedPages()`、`linkshere` 的命中反推链接来自哪个参数。
- **红链**（2026-10-22）：`mw.title.exists` 与 `#ifexist` 的探测也会登记。`Special:WantedPages` 因此混入并不显示的目标；`{{Tab/Content}}` 的矩阵分类又会实际显示。渲染可见没有 `href` 的 `<span class="new">`，也有 `<a class="new">` 和页脚的 `<a class="newcategory">`。样本计数及 `title` 提取口径见 [红链审计工具](../src/tools/redlinks_audit.py)。

## 登录断言与编辑冲突

- 2026-08-18，裸 `urllib` 使用默认 User-Agent 时被拒。这不意味着仅换 UA 就能解决其他入口的拒绝。
- 2026-12-26，同一 HTTP 会话共用 Cookie 容器时，en 查询后 zh 首次断言失败，重载登录态后重试成功；只隔离 en 的 Cookie 容器，zh 首次断言即通过。最终成功不能证明首次请求正常，重登日志也不足以证明服务端作废了会话。
- 2026-10-26，zh 沙盒中同一账号持旧 `baserevid` 仍能保存；改用最近编辑者为另一账号的 Sandbox，旧 `baserevid` 加 `basetimestamp` 返回 `EditConflictError`。MediaWiki 的自我冲突抑制使单账号连续编辑不适合作为并发冲突验证。

## 外部视频导入

2026-09-11，en 的 `imageinfo` 元数据可匿名读取 YouTube `videoId` 和时长。Fandom 的 `uploadVideo` 以 YouTube 当前标题、简介创建文件页，日志摘要为「视频已创建」。同名页哪怕只是重定向，端点也可能不报冲突而加 `-2` 另建。en 标题和成功回执都不能替代按 ID 回读。

当次跨站读取后，缓存的 CSRF 令牌曾使整批导入返回 HTTP 400「provide a valid edit token」。令牌与会话绑定，`TokenWallet` 的缓存可能不再匹配当前会话。该现象本身不能确定会话变化的原因。

## 简繁转换与缓存

- 2026-08-11，Fandom MediaWiki 1.43.9 的 `LanguageConverter::parseCachedTable()` 按分号切段。分号后的 `//` 注释会成为下一条键名的前缀。转换表于 13:35 UTC 更新后，新片段已生效，`page_touched=12:18 UTC` 的条目仍返回旧 HTML。
- 2026-08-22，`-{ ... }-` 块外的说明和 HTML 不影响规则加载；目标侧的 `<!--as-is-->…<!--/as-is-->` 随转换结果作为不可见 HTML 注释输出，不影响转换。
- 2026-09-15，表内 684 条裸键规则正常触发，唯一包注释的键不触发。解析器不剥键名中的注释。模板内联的简繁转换在 Tooltip 参数中也能双向生效。
