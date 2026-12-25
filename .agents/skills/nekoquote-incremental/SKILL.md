---
name: nekoquote-incremental
description: "Use when 维护 NekoQuote 语录月表、增量收录或排查回潮。"
version: 1.0.0
---

# NekoQuote 增量收录 Runbook

循环任务 `nekoquote`（`src/scripts/re0_nekoquote.py`）用 FxTwitter v2 采集长月原创（含 Note Tweet，剔除 RT），不依赖 Discord token。同步边界在 `.cache/nekoquote/sync_state.json`。Discord 导出仅作备份或排障；中英文 FBK 转发共用上游，不能互作独立兜底。

**执行边界**：`main.py nekoquote -s` 和模拟循环中的 `re0_nekoquote -simulate` 在加锁前跳过整个任务，不预览新推。正式入口、手工合流与直接启动的全链都可能调用翻译服务、部署到 zh 正式页，先核对授权及基线。读写 wiki 遵守 `AGENTS.md` 和 **wiki-access**。

## 直连采集与备用来源

- **FxTwitter API v2（自动主通道）**（[文档](https://docs.fxembed.com/api/introduction)、[OpenAPI](https://api.fxtwitter.com/2/openapi.json)）：无密钥，采集器为 `src/nekoquote/fxtwitter.py`。时间线混有转推、同页时间序不严格且可能重复，按 id 去重、按 `author.screen_name` / `reposted_by` 过滤；`count=100` 实测仍每页 20，必须按 `cursor.bottom` 翻页。每轮从最新页扫到上次全链成功的 `last_original_id` 所在页，至少处理完该页；FBK 旧状态首轮改用 `stop_before=2026-08-18`，全新 wiki 基线以全时间线数值最大的原创 id 播种、不收录存量（当次实测 164 页）。`since` 只对不带游标的请求生效，后续游标页会回到未过滤时间线，生产不依赖它；无界扫描遇 204/空页正常结束，有界扫描若 204、空页或游标耗尽仍未抵达边界则非零且不推进，游标重复、重试耗尽后的 HTTP/API 错误同样非零。生产 Session 对 GET 的 404/429/500/502/503/504 有界重试 5 次（指数退避）；404 空 `results` 不得当作正常空页或推进边界。2026-12-16 实测本机同一路径约两分钟内 404→500→200，上游 [issue #2303](https://github.com/FxEmbed/FxEmbed/issues/2303) 评论亦记录 statuses 间歇 404。长文 `is_note_tweet=true` 时 `text` 仍含完整全文；公共实例无 SLA。2026-10-26 隔离数据真实干跑：首轮 90 页补出 3 篇长文，第二轮 5 页命中边界且零新增。`/2/search` 当次 `from:` 查询返回 404，不用于发现。
- **未决 ID**：采集和播种统一使用规范十进制 ID，以构建器的日本时间月份范围为准。有效项照常处理；本轮发现格式异常或月份越界的未决项时，记录 `unresolved_ids` 并非零退出，不以该项推进水位。自动入口清除待办、推进水位前核对 `lua_live` 的 `src`，仅在原文库、生成文件或引文中出现不算已发布。手工合流的异常新 ID 在入库前拦截。
- **空文复查**：空文本身不推进水位。若更新的有文原创越过它，`sync_state.json` 的 `empty_ids` 记录缺口。后续遇到补齐的正文仍收录，同轮已有非空副本就不用再查。过边界后最多再取 `fxtwitter.MAX_CHECK_PAGES` 页，仍空或未再出现的 ID 保留，不为它单独触发翻译部署，也不阻塞有文新推；别把已越过水位等同于已补齐。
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

自动与手工入口都先用既有 `tweets.json` 恢复 `chain_pending.json` 指示的未完成批次，成功清标记后才接纳新推。标记记录本批 `ids`，先于原文切换，二者在同一份恢复清单下提交。若中断，下一次加锁先恢复整组旧状态；已提交的批次只在全链成功后清除。恢复按存在性判断；旧空标记或 `{}` 也会续跑，但不能证明哪条推尚未部署。无新增且无 pending 时跳过全链。同一导出可重跑，`wb_pending.txt` 存在时划掉命中的新增 id。两入口、独立全链 `uv run python -m src.nekoquote.chain` 及改动共享数据的独立阶段用 `state.lock` 串行处理；全链子进程由父进程持锁。

验收：`verify_rt` 和独立 `deploy` 都会对照 `build.MAIN`，从基线和增量重新按月渲染，检查文件集合与全文、本批 `ids` 是否入表、基线条目重数及已上线增量的 ID、日文、中文和署名。不符先查来源再重建，勿直接改派生文件。不要用空档或旧译冒充补译；非空译文的自动变化须能重放现行译名规则。逐项核对新增内容、变更月表及 `/doc`、主模块和本地 `lua_live`，确认本批 pending、待补文档回执已清。自动入口另核对 `last_original_id` 和仍待复查的空文；手工合流不推进水位。

**动画播出期**：等 en 对应 `Episode N` 页补上 Air Date 后，依次运行 `uv run python -m src.nekoquote.epcalendar` 和 `uv run python -m src.nekoquote.epmarks`。仅取活动模板内的 Air Date 参数。已有日期消失、日期字段冲突或局部解析失败时停止并保留旧表；先核对该集是否改期或撤销，不用其他日期顶替。集数覆盖范围见 `epcalendar.py`，实况标记按长月的 `#rezeroneko` 与播出窗口匹配。核对映射后再构建、校验、部署；新建 `动画:第n集/猫语` 时参照同季页首与 `Tab`，用对应季、集的 `{{Q|S4第n集}}` 查询。

## 故障处理

- **wiki 改月表后回写**：运行 `uv run python -m src.nekoquote.pull_wiki`。回写前与部署共用基线、清单和快照完整性检查。按推文 ID 区分原基线和本地增量；即使同月，已上线的增量也不并入 `lua_base`，仍由原文库和译文库重建，保留后续补译能力。raw 条目的 t/q 和 jt/jq 分别对应 `zh.json` 和 `tweets.json`。显式清空、或删除上次已上线的译文才写入 `zh_deleted`/`qzh_deleted`，阻止自动补回。增量条目的空译文行与删行等价，旧署名只在与已确认快照一致时可随空正文译文移除。缺页、条目减少、解析失败、raw 译文无法如实署名或逐月重放不一致均中止。只在暂存区完整重放成功后成组发布本地源数据、构建结果、清单、`lua_live` 和未核销的月表回执；中断后下次加锁按 `.pull-backup` 恢复，不手删备份。
- **待部署批次与人工改动并存**：只有本批 `ids` 中线上、`lua_live` 和月表回执均未收录的推文，才可暂时剔除后核对线上。线上和上次确认稿都缺少译文行时，保留本地待发补译。先重放已上线部分，再合入未发推和补译重建，逐 ID 核对待发字段及正文署名；`lua_live` 仍记实际线上内容，保留 pending 供复跑。不要手填 ID 绕过缺条检查。
- **区分已有空表与缺页**：`lua_base` 中已有的标准空月表也要在 `lua` 和 `lua_live` 逐月重放。不要为未来月份预建空占位；没有部署基线的既有页会触发保护。缺页由首条语录部署时走 create-only 创建月表与 `/doc`。`Module:NekoQuoteDoc` 当前年的月签截止当前月（UTC），历史年份显示 12 个月。
- **部署与重试**：检查本地构建与 `lua_live` 不同、缺快照或仍欠 `/doc` 确认的月份。月表保存前在 `pending_docs.json` 登记文档待办，并在 `deploy_intents.json` 记录本月送存稿及保存前的确认基线；意图不证明写入成功。独立回读一致后才写 `deploy_receipts.json`，按月优先于旧快照及意图。仅当 `/doc` 的活动源码中有独立 `NekoQuoteDoc` 模板调用时才更新部署快照并核销该月待办、意图和回执，注释、示例和条件分支不算。若先 `pull_wiki`，它会同步刷新已读回月表和未核销回执，不会代替 `/doc` 的确认。重试部署会补查文档；勿手删回执。
- **跨月归位**：归月范围遵守 `docs/modules.md`：派生月越界时保留原合法月待核，迁空的原月也生成标准空表。`month_moves.json` 固定迁移前快照和目标稿，先复制并确认所有目标，再从原月撤下；互换月份先保留两边原条目。中断后重跑完整链，先按冻结稿部署，再启动翻译和后续批次。若本地已有未发补译，只有暂时剔除带署名的补译字段后可逐字重建原计划，才允许暂存换入。`.move-resume-backup` 在退出或下次最外层加锁时恢复；遇哈希、署名或字段冲突，保留备份核查。不要在迁移中 `pull_wiki`、`bootstrap` 或手删记录，否则可能把临时重复当成正式数据。若输入或线上被改，核对两端历史和未决批次后再处理。全部月表和文档确认后，按新归属成组切换基线、清单及快照，不把同月 raw 增量并入基线。
- **三方核对**：忽略文件尾换行，线上已等于新稿时不重复写。若从最新确认稿、尚无回执的送存稿或冻结的迁移阶段稿整表重放 `fix:translation` 后与线上一致，且仅 `t/q` 有变化，独立回读后按原署名合入源数据，重建并校验；其他线上偏离、人工删页或既有页缺基线均中止。已有页绑定修订并禁止新建，新页用 create-only。主模块按 `build.MAIN` 同步；变更月的 `/doc` 缺 `{{NekoQuoteDoc}}` 时保留原文并补骨架。主模块与 `/doc` 没有月表的三方比对，部署前仍须核对人工改动。
- **翻译请求与断点**：只有 `finish_reason=stop` 且 `message.content` 为非空正文才解析编号，不使用推理字段补译。编号冲突、越界和非正文行中止本批，不按缺项自动重发。`length` 二分，单条仍截断则非零退出；缺项只重试缺失子集，重试轮数见 `MISSING_RETRIES`。正文、提问、拆分和 HTTP 重试共用显式传递的发送次数预算；不自动跟随 HTTP 跳转；每个成功批次或子批次即时落盘。预算用尽或持续缺项时先检查断点，不整批清空重跑。`src.nekoquote.llm` 只有显式 `--self-test` 才会请求自检翻译，可能计费，须另获授权。
- **LLM 请求排障日志**：每次请求、HTTP 响应与网络异常追加到 `logs/nekoquote_llm.jsonl`；chain stdout 只保留各阶段末尾 400 字，完整诊断以该文件为准。日志记录 payload SHA-256、输入字符数、逐次耗时、HTTP 状态、request id、CF-Ray、Server、Retry-After、错误响应字符数，以及成功响应的 `finish_reason`、`usage`、正文/reasoning 字符数；不记录 prompt、译文或错误响应原文。
- **Kimi 长生成 504 实测（2026-10-27）**：同一 7465 字 prompt 重放，第一次 184.374 秒返回 200（prompt 6632 / completion 9003 tokens，其中 reasoning 5736，`finish_reason=stop`），第二次 300.241 秒返回 nginx 504；本地 1800 秒读超时未触发。该样本支持网关约 300 秒超时路径，不能据此认定固定阈值或归因为 token 上限。
- **本地基线完整性**：`bootstrap` 严格解析月表并成对发布 `lua_base`/`lua_live`，失败回滚，旧备份在下次重建前恢复或清理。`lua_base.complete` 的 v1 清单记录基线月份与各文件字节的 SHA-256；旧空标记、`{}` 或无标记状态须同时有可解析的非空基线和部署快照。目录损坏、清单不符或基线零条目不能部署，核对现场后再重建。合法的单月空表仍须逐月保留。
- **重建与补译**：新环境只从站点建立基线。已有增量时，`lua_live` 仍记录实际线上稿，待补译的增量由原文库和译文库重放，不吸收为存量。核对同一推文及提问的已确认字段；快照缺失时，只有未决批次、事前基线与线上整表一致、送存意图能证明对应译文及正文署名，才可以恢复该补译。其他推文尚未发布不能证明本条未曾有译文。遇疑似人工清空或删推先核对历史及快照，不能清缓存强行重建。
- **翻译过滤与署名**：`content_filter` 二分隔离，`zh_blocked.json` 按 `field`（`zh` 正文、`qzh` 提问）、`key` 和 `text` 记录，旧二元组仍可读；对应记录保留 `zh_blocked`/`qzh_blocked`，后续不再送审。每个递归子批发出前重查隔离原文，同文不同 ID 也不重投。正文同文复用只补缺项并沿用原 `provider` 和 `model`，不能覆盖已有译文或删除、隔离标记。人工增改 raw 正文不能借用旧署名或当前模型名，无法如实表示时停下核对来源。
- **译名注入与归一**：按日文原文检出译名表实体，排除歧义面，将「ja = zh」注入 prompt。不要对 `zh.json` 做全局规则归一；若在线上修正译文，按上述回写流程验收。
- **FBK 时期的「无库外新推」不等于长月没发原创（长文漏转）**：2026-10-26 对照 X 原创时间线与本地库，确认 `2109591572061020504`、`2109607854743400823`（10-12）和 `2111733988796899816`（10-18）三条 `#リゼロ小話` 长文漏收；回查中文 FBK 频道同时段 400 条消息也无这三个 id，普通短推与转推仍持续到达。当时任务正常报「无库外新推」只代表 FBK 没供稿；手动 Discord 备份排查停更时仍须对照 [X 原创时间线](https://x.com/nezumiironyanko?filter=posts)（可用 teapaw 镜像辅助读取），重跑 FBK 同步或改走 EN 频道都无法补回未转发消息。
- **导出缺最近内容**：先怀疑解析覆盖——正文可能在新版组件里（递归 walk）或与头部同组件链接之后；核对 `tests/test_nekoquote_parse.py` 的 content、embeds 和组件样例。
- **部署后 wiki 上没变化**：查 `.cache/nekoquote/lua_live` 快照是否滞后（每次部署后必须同步，deploy 链已自动做）。

## 数据流备查

```
FxTwitter v2（自动主通道） → re0_nekoquote.py（fxtwitter 采集） ─┐
EN Discord 导出（Discrub JSON，手动备份） → merge.py（parse 解析） ─┴→ 新推入 tweets.json
  → chain.py 链：translate.py（按配置补译 → zh.json）→ build.py（lua_base + raw 合流 → lua/）
    → verify_rt.py（既有条目零缺失校验，失败非零并阻断部署）→ deploy.py（增量部署，vs lua_live）
```

翻译入口和型号由 `src/nekoquote/translate.py` 与 `llm.get_config` 决定，独立于 Hermes 会话。正文署名按生成时的记录构建。
