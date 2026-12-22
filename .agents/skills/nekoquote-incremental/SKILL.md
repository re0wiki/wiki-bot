---
name: nekoquote-incremental
description: "Use when 维护 NekoQuote 语录月表、增量收录或排查回潮。"
version: 1.0.0
---

# NekoQuote 增量收录 Runbook

循环任务 `nekoquote`（`src/scripts/re0_nekoquote.py`）用 FxTwitter v2 采集长月原创（含 Note Tweet，剔除 RT），不依赖 Discord token。同步边界在 `.cache/nekoquote/sync_state.json`。Discord 导出仅作备份或排障；中英文 FBK 转发共用上游，不能互作独立兜底。

**执行边界**：`main.py nekoquote -s` 和模拟循环中的 `re0_nekoquote -simulate` 在加锁前跳过整个任务，不预览新推。正式入口、手工合流与直接启动的全链都可能调用翻译服务、部署到 zh 正式页，先核对授权及基线。读写 wiki 遵守 `AGENTS.md` 和 **wiki-access**。

## 直连采集与备用来源

- **FxTwitter API v2（自动主通道）**（[文档](https://docs.fxembed.com/api/introduction)、[OpenAPI](https://api.fxtwitter.com/2/openapi.json)）：无密钥，采集器为 `src/nekoquote/fxtwitter.py`。时间线混有转推、同页时间序不严格且可能重复，按 id 去重、按 `author.screen_name` / `reposted_by` 过滤；`count=100` 实测仍每页 20，必须按 `cursor.bottom` 翻页。每轮从最新页扫到上次全链成功的 `last_original_id` 所在页，处理完该页后停止；FBK 旧状态首轮改用 `stop_before=2026-08-18`，全新 wiki 基线以全时间线数值最大的原创 id 播种、不收录存量（当次实测 164 页）。`since` 只对不带游标的请求生效，后续游标页会回到未过滤时间线，生产不依赖它；无界扫描遇 204/空页正常结束，有界扫描若 204、空页或游标耗尽仍未抵达边界则非零且不推进，游标重复、重试耗尽后的 HTTP/API 错误同样非零。生产 Session 对 GET 的 404/429/500/502/503/504 有界重试 5 次（指数退避）；404 空 `results` 不得当作正常空页或推进边界。2026-12-16 实测本机同一路径约两分钟内 404→500→200，上游 [issue #2303](https://github.com/FxEmbed/FxEmbed/issues/2303) 评论亦记录 statuses 间歇 404。长文 `is_note_tweet=true` 时 `text` 仍含完整全文；公共实例无 SLA。2026-10-26 隔离数据真实干跑：首轮 90 页补出 3 篇长文，第二轮 5 页命中边界且零新增。`/2/search` 当次 `from:` 查询返回 404，不用于发现。
- **teapaw HTML**（`https://teapaw.org/nezumiironyanko?filter=posts`）：首页 20 条原创即含 10-12 两篇与 10-18 一篇长文；`.timeline-item` 可关联状态 id，`.tweet-content` 含长文全文与结尾，可作免费补漏/对账来源。RSS 与 HTML 覆盖不同，当次 RSS（含 `?filter=posts` 变体）不含这三条，不能以 RSS 覆盖推断原创停更。HTML 不是稳定接口，结构变化须响亮失败。
- **X 官方 API**（[用户时间线](https://docs.x.com/x-api/users/get-posts)、[定价](https://docs.x.com/x-api/getting-started/pricing)）：文档支持 `since_id`、游标分页、排除转推及长文全文字段。使用前查当前计费及授权，本仓库未做凭据实测。
- **ReZeroDB 作者推存档**（[入口](https://rezerodb.com/series_meta/author_tweets)）：作品向筛选友好，但页面自述每三个月更新，只宜低频对账/补漏，不宜承担及时同步。

## 上游：EN Discord 转发频道

频道经 nitter 持续追 `nezumiironyanko`（另有 `Rezero_official` 等）。三个转发账号：
- `Tappei Nagatsuki`——长月专线 webhook（旧式 content 格式，尾部带 `[Link](url)` 行）
- `FBK`——混合 bot（Discord 新版组件布局，content/embeds 全空，正文在组件树里；附机翻段）
- `Re:Zero Official`——官推（不收）

## 导出（Discrub）

用 **Discrub**（浏览器扩展）导出频道全部消息，JSON 格式，分页文件放一个目录（如 `Desktop/tappei_tweets/`）。

> [!WARNING] 不要用 DiscordChatExporter 配用户 token——有已知的封号问题（[issue #1497](https://github.com/Tyrrrz/DiscordChatExporter/issues/1497)，Discord 判平台滥用）。

## 手工合流与验收

确认导出目录含 Discrub JSON 分页、基线完整且持有本地 `tweets.json`。若是新环境，先在仓库根用 `uv run python -m src.nekoquote.bootstrap` 从 wiki 重建基线；不要用重建覆盖尚未核对的本地改动。将 Bash 变量 `export_dir` 设为核对过的导出目录，获准后在仓库根运行：

```bash
uv run python -m src.nekoquote.merge "${export_dir:?请指定导出目录}"
```

核对解析条数、原创 id 和新增范围。新推写入 `tweets.json`，与自动入口走同一条链（见下图）。缺少翻译配置时跳过翻译，不跳过部署；配置就绪后要等再次进入全链才会补译。入库只对 `tweets.json` 查重，构建时再按 `lua_base` 已有 id 去重；导出中显示的库外新推数不等于月表新增数。

自动与手工合流都在写新推前设置 `chain_pending.json`，全链成功才清除。已有 pending 时，即使没有新 id 也会续跑；无新增且无 pending 时不进入全链。同一导出可重跑，`wb_pending.txt` 存在时会划掉命中的新增 id。两入口用 `state.lock` 串行处理，状态 JSON 以同目录临时文件原子替换。

验收：检查 `verify_rt` 的基线条目多重集无缺失，逐项核对新增内容、线上变更月表与 `/doc`、主模块和本地 `lua_live` 快照；检查 pending 已清。自动入口还要核对 `last_original_id`，手工合流不推进该边界。

**动画播出期**：等 en 对应 `Episode N` 页补上 Air Date 后，依次运行 `uv run python -m src.nekoquote.epcalendar` 和 `uv run python -m src.nekoquote.epmarks`。集数覆盖范围见 `epcalendar.py`，实况标记按长月的 `#rezeroneko` 与播出窗口匹配。核对映射后再构建、校验、部署；新建 `动画:第n集/猫语` 时参照同季页首与 `Tab`，用对应季、集的 `{{Q|S4第n集}}` 查询。

## 故障处理

- **wiki 改月表后回写**：运行 `uv run python -m src.nekoquote.pull_wiki`，避免重建时覆盖人工修译或消歧。`lua_base` 月份整表刷新；raw 条目回写 `zh.json`（t/q）和 `tweets.json`（jt/jq）。清空或删除译文会写 `zh_deleted`/`qzh_deleted`，阻止自动补回。raw 条目缺失会中止。只有完整重建与线上逐月一致才刷新 `lua_live`；失败时先核对已写的本地源数据，不把旧部署基线当作源数据未改的证明。
- **区分已有空表与缺页**：`lua_base` 中已有的标准空月表也要在 `lua` 和 `lua_live` 逐月重放。不要为未来月份预建空占位；没有部署基线的既有页会触发保护。缺页由首条语录部署时走 create-only 创建月表与 `/doc`。`Module:NekoQuoteDoc` 当前年的月签截止当前月（UTC），历史年份显示 12 个月。
- **部署保护的范围**：`deploy.py` 只对本地构建与 `lua_live` 不同或无快照的月表取线上现文，忽略文件尾换行。线上已等于新稿就只检查 `/doc`；否则线上偏离基线或已有页缺基线均中止。先核对差异，再按需 `pull_wiki`。主模块按 `build.MAIN` 同步；变更月的 `/doc` 缺 `{{NekoQuoteDoc}}` 时写入骨架。两者都没有月表的三方比对，部署前要另核人工改动。已有页保存绑定已读 revid，新页用 create-only；遇冲突停下核对。
- **模型截断不等于翻译成功**：任何 `finish_reason=length` 都不入库；可拆批次自动二分，单条仍截断则非零终止。不要用已有部分 content 冒充完整译文。
- **LLM 请求排障日志**：每次请求、HTTP 响应与网络异常追加到 `logs/nekoquote_llm.jsonl`；chain stdout 只保留各阶段末尾 400 字，完整诊断以该文件为准。日志记录 payload SHA-256、输入字符数、逐次耗时、HTTP 状态、request id、CF-Ray、Server、Retry-After、错误摘要，以及成功响应的 `finish_reason`、`usage`、正文/reasoning 字符数；不记录 prompt 或译文正文。
- **Kimi 长生成 504 实测（2026-10-27）**：同一 7465 字 prompt 重放，第一次 184.374 秒返回 200（prompt 6632 / completion 9003 tokens，其中 reasoning 5736，`finish_reason=stop`），第二次 300.241 秒返回 nginx 504；本地 1800 秒读超时未触发。该样本支持网关约 300 秒超时路径，不能据此认定固定阈值或归因为 token 上限。
- **本地基线只认完整发布**：bootstrap 在临时目录抓完所有月表后成对发布 `lua_base`/`lua_live`，发布期间保留旧版本备份，目录或完成标记任一步失败都回滚；`lua_base.complete` 只在两张目录均发布成功后写入。异常退出留下的备份由下次 bootstrap 先恢复或清理；`run_chain` 在完成标记缺失时拒绝启动，先运行 `uv run python -m src.nekoquote.bootstrap`。
- **翻译过滤与署名**：`content_filter` 逐步二分隔离，核对当次 `zh_blocked.json`，区分作者正文与提问。不要把触发过滤的原文再次带入模型上下文。手工补译或回写新正文时不能只补 `zh`：raw 正文构建还需要真实的 `provider` 和 `model`（`build._add_translation`）。缺署名或人工译文无法如实表示时停下核对，不能借用当前模型署名。提问译文 `qzh` 与正文不是同一字段。
- **译名靠注入**：按日文原文检出译名表实体，排除歧义面，将「ja = zh」注入 prompt。不要对 `zh.json` 做全局规则归一；若在线上修正译文，按上述回写流程验收。
- **FBK 时期的「无库外新推」不等于长月没发原创（长文漏转）**：2026-10-26 对照 X 原创时间线与本地库，确认 `2109591572061020504`、`2109607854743400823`（10-12）和 `2111733988796899816`（10-18）三条 `#リゼロ小話` 长文漏收；回查中文 FBK 频道同时段 400 条消息也无这三个 id，普通短推与转推仍持续到达。当时任务正常报「无库外新推」只代表 FBK 没供稿；手动 Discord 备份排查停更时仍须对照 [X 原创时间线](https://x.com/nezumiironyanko?filter=posts)（可用 teapaw 镜像辅助读取），重跑 FBK 同步或改走 EN 频道都无法补回未转发消息。
- **导出缺最近内容**：先怀疑解析覆盖——正文可能在新版组件里（递归 walk）或与头部同组件链接之后；`src/nekoquote/parse.py` 的注释有三种格式的完整判例。
- **部署后 wiki 上没变化**：查 `.cache/nekoquote/lua_live` 快照是否滞后（每次部署后必须同步，deploy 链已自动做）。

## 数据流备查

```
FxTwitter v2（自动主通道） → re0_nekoquote.py（fxtwitter 采集） ─┐
EN Discord 导出（Discrub JSON，手动备份） → merge.py（parse 解析） ─┴→ 新推入 tweets.json
  → chain.py 链：translate.py（按配置补译 → zh.json）→ build.py（lua_base + raw 合流 → lua/）
    → verify_rt.py（既有条目零缺失校验，失败非零并阻断部署）→ deploy.py（增量部署，vs lua_live）
```

翻译入口和型号由 `src/nekoquote/translate.py` 与 `llm.get_config` 决定，独立于 Hermes 会话。正文署名按生成时的记录构建。
