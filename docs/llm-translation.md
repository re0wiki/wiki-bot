# LLM 翻译管线（en → zh 全站内容翻新）

管线从 `Category:待修撰` 选页，对照 en 源码更新 zh 正文。该分类也包括内容待补充、格式待整理等条目，不是未翻译页计数。

`publish` 直接发布，没有逐页人工预审。`[[Category:机翻待校对]]` 是后续人工校对的入口，校对后由人手动摘除；机器核验不判断译文质量。

## 职责划分

`src/tools/llm_translate.py` 负责备料、发布和结构核验。agent 负责翻译、取舍 zh 原创内容、裁决并登记表外专名。

```
refresh（重建选页队列）→ prepare（选页、机械转换备料）→ agent 产出新源码 → publish（基线比对+打标+保存+回读）→ done（核验）；done 失败时修正 new.txt → republish → done；隔离或旧标记卡死时人工核对后用 requeue 重排
```

- **refresh**：全量重建 `.cache/llm_translate/queue.json`，按编辑时间与同步标记排序。
- **prepare**：先处理遗留工作文件，再从队列选页，拉取 en 源码与版本、zh 现文与版本，生成骨架和 `.cache/llm_translate/work/` 下的备料。**不是只读命令**：会移出重定向与已删除页（出队）、回写队列，并可能在正式条目上自动打标记（无 en 源或 en 仅标题骨架）。候选级单页失败会隔离该页并继续选其他页（见「单页隔离与重排」）。
- 有候选时，脚本将完整骨架、zh 现文、译名线索和本文件的 agent 规则写到 stdout。正常执行不必重复读工作文件；输入缺段时核对工作文件和实际注入内容，不凭残缺输入发布。脚本未截短两份正文不代表调度器和模型一定能接收。2026-09-12 的 1648 页样本中，en 正文与 zh 现文合计约 p50 3k、p90 21k、p99 78k、最大 226k 字符。
- **agent**：以骨架为基础产出整页新源码，裁决并登记表外专名。成稿写入 `work/<slug>.new.txt`，不写分类与同步标记。
- **publish**：仅首次发布使用。拒绝纯框架、纯注释、没有正文或最终为重定向的成稿；保存前先对定稿（含重建分类与同步标记）跑与 `done` 同一套页首、语言链接、分类、内链和模板核验，不过则不写入；`done` 仍独立回读线上最新修订再核验一次。框架与正文判定见下文核验规则。已有 `published` 时即使回退成了相同文本也不得再次首发。
  - 核对最新 zh 与备料基线，计算摘要、核实执行模型与登录账号后，最后再读一次页面，确认仍存在、不是重定向、修订号与正文均未变。
  - 落盘待确认稿后，带 `baserevid` 和 `nocreate=True` 提交。独立回读核对全文、唯一标记、保存返回的修订号，若产生新修订还要核对 `parentid == base_revid`。全部一致才记 `published`，否则非零退出并保留现场。
  - 发布、修正和打标与同一检出的 `main.py` 正式子任务共用写锁（范围见 `pywikibot-scripts.md`）。锁外同账号并发仍可能绕过站点冲突检查；父修订不符须人工核查中间编辑，不表示已经回滚。
- **分类**：`split_categories` 分离独占一行的归类声明（含简繁命名空间、排序键），以链接开闭括号（`[[` 与 `]]`）是否在活动源码中判定是否激活：排序键或目标内的 HTML 注释不使整条分类失效，原行（含注释与排序键）按原文切片保留；`[[:Category:X]]`、整链位于注释或 nowiki 内的示例不当作分类（遮罩后也不计作正文）。嵌套或无法独立拆分的活动归类（含行尾附加非空白内容）抛 `CategoryLayoutError` 停止核对、保存前拒绝。备料保留完整 `.zh.txt`；首次发布和修正都丢弃成稿分类，按这份 zh 基线逐行重建分类段，仅将机翻待校对按去注释后的分类名去重（保留基线首条原行，缺时补一条裸 `[[Category:机翻待校对]]`）。分类段放在标记和语言链接前。`re0_category` 另按映射更新受管行，不能恢复人工分类或新搬运待整理。
- **republish**：修正已确认的稿件。仅当线上修订号和全文 SHA-256 均等于 `meta.published` 时才按同样流程提交。存在未决写入先用 `prepare` 核对；基线漂移不得重发。
- **done**：对 wiki 只读。以备料时的 zh 源码和骨架核验线上发布稿；有 `published` 时还要匹配其修订号和哈希。首发后只有 `pending_publish` 时，最新修订也须符合下述未决稿认领条件。通过才清场。
  - 本地清场先在 meta 记 `cleanup`，最后移除 meta；中断后 `prepare` 或原收尾命令只续清场，不重投、不依赖已删的基线文件。
- **requeue**（别名 `recover`）：仅作本地恢复。优先用准确标题，slug 匹配多个标题时拒绝猜测并列出准确命令。将该标题的工作文件移入 `work/archive/`，最后移动 meta；同 slug 其他标题的现场不动。解除隔离，在 `work/_requeue.json` 登记一次性请求。评估该页时绕过旧同步标记，按最新 zh 重备。仅评估但未获选时保留请求；备料、成功打标、出队或重新隔离后清除。已不在队列的标题报告延期，保留请求等重新入队，不扩大自动选页范围。

## 机械转换层（prepare 的 en→zh 骨架生成）

`convert_en_body` 把 en 正文离线转成 zh 半成品骨架。`apply_fix` 复用 fix 表，按规则编译 `inside` 并应用 `inside-tags`，不改原表。`CosmeticChangesToolkit` 和跨语言例外使用独立的本地 `BaseSite`，不创建登录会话。站点信息按本地命名空间、语言和伪前缀处理，不代表线上扩展和魔术字的完整配置。

1. `split_en_body` 剥离 en 分类行、明确的页首/页尾框架模板（Construction、Parent Tab、References 与 Navbox/Navigation 系；Quote、Infobox 等内容模板保留）、页尾语言链接和 `==Navigation==` 导航区（zh 系列导航由 Tab/* 承担）。框架模板按实际模板调用边界剥离而非整行贪心匹配：`{{Parent Tab}}{{Quote|…}}` 只剥 Parent Tab 调用，同行的 Quote 完整保留；纯模板行混有导航与内容模板时也只剥其中的框架调用；
2. 模板名映射（`src/jobs/jobs.py` 的 `_template_replacements`，唯一事实源）；
3. `cosmetic_changes` 本地复用（`CosmeticChangesToolkit` 以真实页名的 Page 构造于上述无网 `BaseSite` 上，不拉取内容）：标题等号内侧空格归一（`cleanUpSectionHeaders`，fix:heading 的前置）、列表空格、空段清理等，与循环任务同套件同语义（`ignore=METHOD`）；
4. fix 表规则依次应用：para（参数名归一 + 多语言堆积拆分）→ heading（标题归一）→ date（日期 ISO 化）→ misc（间隔号/引号等）→ anti-ve（prose `<br>` 转段落；模板内受例外保护）；随后按 zh 标题前缀分派 heading_char/heading_term（`==History==` 章节名：角色页→经历、术语页→历史，wiki 侧由 fix 的 `-cat` 限定同一作用域）；
5. 内链目标替换：resolve_links 映射（en 标题 → zh 同名页 → 按 API normalized 归一并跟随多跳重定向，循环目标列为未解析——与 fixing-redirects 同链路等效，此处离线单遍完成）把 `[[X]]` 改写为 `[[zh 最终目标|X]]`，显示文字留 agent 翻译；映射查找带首字母大小写回退（前置 cosmetic 的 cleanUpLinks 会把 `[[Meteor|meteor]]` 折叠成 `[[meteor]]`，映射键是 en 原标题大小写）；解析失败（en 有 zh 无）保留 en 原名并列进报告；
6. **信息框字段级合并**（`merge_structure`）：zh 同名参数值含中文→ 保留 zh 行，英文残留/空值 → 用 en 转换值；zh 独有参数行（isbn_ko/painter/voice_zh_* 等）块尾保留；`parse_params` 对单行与多行统一按顶层 `|` 与模板收尾 `}}` 切分（粘在头/尾行的内联参数、位置参数如 `|1=` 同样解析），跳过嵌套 `{{…|…}}`、`[[…|…]]`、注释与 `<gallery>`/`<tabber>` 内的 `|` 并把续行留在所属参数内，因此单行×单行、单行 en×多行 zh、多行 en×单行 zh 三种组合都合并成**恰好一个**规范多行信息框，不产生重复块或游离参数行；zh 有 image_a/n/g/c 分媒介图库时丢弃 en 的单 image 参数；previous/next 与 character 的 name_ja_romaji（fix:para 删除对象）永不带回；zh 独有的整个信息框（en 无对应）整块前置保留。

译名归一不在转换层。agent 按译名表翻译，主循环 `fix:translation` 处理规则覆盖的残留别名。`prepare` 提供两类线索：

- 已登记：`translations.py` 的 en 至少 3 字符，在 en 正文按词边界匹配；专名区分大小写，模板条目不区分，不展开词形。优先长名，略过其中的短名和已在骨架内链显示文字中出现的写法。结果写进 `{slug}.nouns.txt` 并注入，译文须使用。
- 未登记：从大写词序列中过滤虚词、核心不足 4 个 ASCII 字母、整串或组成词均已登记等情况。优先给出骨架内链或映射指向的 zh 页与可取得的 `name_ja`，否则给出 zh 搜索首条结果或无命中提示。候选不穷尽，搜索命中也不等于同一实体。

表外专名的跨语料发现不在 prepare 自动执行：agent 按规则 7 对当前页候选按需调用 re0-corpus 的 `scripts/find_translation.py`，运行配置与缓存由该仓库维护，再把发现候选交回既有精确计数和裁决登记流程。该工具只补充证据，不改写 `translations.py`，其运行产物也不是本管线的同步状态。

## 选页：编辑者冷度

`refresh` 对分类成员取最近一次非 IchiSanNi 修订的时间（包括 NiSanIchi 和其他 bot；按账号排除，不按 bot 标志）。无此修订的搬运页取创建时间。已有同步标记时再与标记时间取较晚者。按时间升序排列，优先处理久未编辑的页面，减少与活跃编辑者撞车。

2026-08-19 全量统计（`list=allrevisions` 排除 IchiSanNi 流式扫描 + 搬运页创建时间补正）：

| 距最后编辑 | 页数 | 占比 |
|---|---|---|
| <1个月 | 304 | 18.3% |
| 1-3个月 | 229 | 13.8% |
| 3-6个月 | 381 | 23.0% |
| 6-12个月 | 347 | 20.9%（含 192 搬运页） |
| >1年 | 396 | 23.9% |

**队首校正只覆盖已有队列的一部分**。`prepare` 逐页检查：en 版本未变的已同步页跳过，并用标记时间调晚旧值；无源且已挂 `revid -` 标记的页同样用标记时间调晚旧值，不再每轮占据陈旧冷度队首；已删除的 zh 页直接出队（不重建、不打标）；骨架自动打标成功后按当前时间调晚 `cold`。有实质正文、需处理的候选按 `rvexcludeuser=BOT` 重取最近编辑时间，无记录时取创建时间。变动和出队会触发排序回写，不会纳入新分类成员。处于隔离（`_quarantine.json`）或仍有未清场 `.meta.json` 的页面在 walk 中跳过，不会被重复评估或覆盖备料。

`_find_best_candidate` 遇到下一项旧时间不早于当前最佳候选的重查时间就停止。只有旧值是实际值下界时，这个提前停止条件才保证找出队列中最冷的候选。例如 en 版本变动后，重查值不再与旧标记时间取最大值，可能反而更早。不要把队列选择解释成全站实时排名。

## 同步标记

`publish` / `republish` 在保存正文时打标记，`skip` / auto-skip 只更新标记，`done` 不写 wiki。标记位于正文末、语言链接块之前：

- `<!-- LLM: revid <en_revid>; <ISO 时间> -->`：已同步到 en 该版本（含「en 仅标题骨架」「en 无增量」等无内容可搬的确认）。revid 为 `-` 表示无 en 源：zh 源码无 `[[en:...]]` 链接（zh 原创页，如 角色:沃尔夫），或 en 页不存在。标记名不随模型变（旧格式 `K3` 标记仍被识别，下次处理时原位换新）。

en 源识别与打标护栏：

- en 源链接取 `src.wiki_text.en_title(zh_text)`：只看有效源码中的首个 `[[en:…]]`，忽略 HTML 注释、`nowiki` 等失效块与 `[[:en:…]]` 内联链，剥掉 `#` 锚点、管道与首尾空白。含锚点链接请求的是裸标题而非带 `#` 的非法标题。
- **只有 en 源查询传 `redirects="1"`**：zh 链到 en 重定向时跟随至最终目标页，正文与 `en_revid` 都取最终目标的版本，目标正文后续更新（或再次改名重定向）会改变 revid 从而触发追更复活。zh 读取不跟随重定向，遇到 `#REDIRECT`/`#重定向`（按遮蔽注释后的源码判断）出队或拒绝打标。en 跟随重定向后仍返回重定向源码的，作为单页数据异常隔离，不当骨架或正文处理。
- **invalid 不打标**：API 返回 `invalid`/跨站条目，或页面非 `missing` 却缺修订/正文/revid 时，`get_page` 抛 `CandidatePageError`，绝不返回 `(None, None, None)` 伪装成「en 无源」，绝不写 `revid -` 标记。
- `stamp_page`（skip 与 auto-skip 共用）要求显式提供决策时的 zh 基线。登录前和提交前都要核对存在性、非重定向、修订号与正文，提交和独立回读要求与 `publish` 相同。保存前基线变化，或提交时由站点以 `EditConflictError` / `NoCreateError` 明确拒绝（已知未写入的冲突/删除）时，auto-skip 暂缓该页：不改冷度、不消费强制重备请求、不隔离，继续评估并备料其他候选，已确认的删除项照常出队回写。未决写入、登录、传输故障和写后回读异常不当作暂缓：写后回读不符或结果未确认非零退出。无 en 源时，成功打标或已有 `revid -` 无需重写才消费请求。`cmd_skip` 遇上述明确拒绝同样非零退出并保留 WIP，且不留下未决打标记录；仅遇到写入结果不明的异常才保留 `pending_stamp` 交由恢复核对。

prepare 的 walk 逐页读 zh 源码解析标记（源码本来必读）：

- 标记 revid 与 en 当前一致 → 跳过；**不一致即自动复活**重入处理（追更路径由此承载）。无 en 链接时 en 侧 revid 视为 `-`——zh 原创页后来加了 en 链接、悬空链接的 en 页被创建，都走 revid 不一致复活，无需专门分支。
- 无标记或需重新处理 → 无 en 源或 en 仅标题骨架（剥离后没有长度超过 20 字符且不以 `=` 开头的行）时自动打标记；其余进入选页。内容层面的「en 无增量」由 agent 对照后用 `skip <slug> [理由]` 打标记。

**遗留工作（WIP）**：队列存在时，`prepare` 在选页前按 `work/*.meta.json` 查 zh 最新修订，依次处理：

1. 无 `pending_publish`/`pending_stamp` 的未发布（无 `published`）WIP 页面已删除、版本仍是备料基线、最新编辑来自其他账号或为无管线摘要的非管线 bot 编辑：清除旧备料。这不代表有人复核过译文，也不保证本次重新选中该页。
2. 本账号的管线编辑：用 `PIPELINE_SUMMARY` 识别稳定前缀和历史格式。摘要与唯一同步标记都必须匹配备料 en 版本；内容发布还须通过 `verify_edit`。只打标记的 skip 不算翻译，但恢复收尾必须与打标正常回读同一判据：父修订等于备料 `zh_revid`，且正文等于 zh 基线加上该同步标记后的全文（缺 `zh.txt` 或父修订/正文不符则隔离保留现场）。核验失败保留现场。
3. **已发布 WIP 隔离**：页面被删、他人或同账号另有编辑、已确认稿不匹配、`verify_edit` 未通过，均保留现场并写 `work/_quarantine.json`。其余 WIP 与队列候选继续处理；后续 `prepare` 跳过隔离页并提示如何恢复。线上仍等于确认稿时可核验 `done` 或修正后 `republish`；已漂移时人工核对后用准确标题 `requeue` 重备。
4. **写后未决与恢复**：首发和修正在保存前最后复核通过后，将 `pending_publish: {base_revid, sha256}` 原子写入 meta。哈希取提交定稿的 UTF-8 正文。确认后改记 `published: {revid, sha256}`，哈希取实际回读文本。未决状态下 `publish`、`republish`、`skip` 均不得重投。`resolve_wip` 按 `_wip_revision_page` 返回的近期修订处理：
   - 最新仍是基线：首发视作未落账，按最新状态重备；再发仍为上次确认稿时撤回未决标记，核验已确认稿。
   - 仅当父修订是提交基线、作者是本账号、内容发布摘要与 en 版本匹配、正文哈希（去尾换行）与待确认稿一致时，才补记该修订。若它是最新修订，继续核验；若之后另有修订（包括同账号译名归一），隔离并保留现场。
   - 已偏离基线、但查不到符合上述条件的修订：隔离，不能根据最后一条非管线摘要丢弃证据。
   - 纯打标（`skip`）在提交前另写入 `pending_stamp: {op: "stamp", base_revid, en_revid, sha256, summary}`，分别记录操作类型、zh 基线修订、en 版本、目标正文哈希和精确编辑摘要。存在 `pending_stamp` 时不得重投 `skip`、`publish`、`republish` 或用 `done` 盖过；线上仍为基线修订说明打标未落账，按旧备料丢弃重备；否则只有最新修订满足 `parentid == base_revid`、作者为 `BOT`、摘要精确等于 `summary`、唯一标记指向 `en_revid` 且去尾换行正文哈希等于 `sha256` 时才收尾清场，其余（含后续另有修订）一律隔离保留现场。
   重新备料前确认不存在同 slug 的活动 meta，清理孤立旧文件（特别是 `.new.txt`）；备料最后写 meta，不把旧成稿绑定到新的源版本。
5. **WIP 基线文件缺失单页隔离**：`resolve_wip` 需要调用 `verify_edit` 核验时，若该 slug 的 `.zh.txt` 或 `.conv.txt` 缺失，`done` 会报错，自动收尾只把该页按原因记入隔离并保留其余现场，继续处理后续 WIP 与队列候选，不让单页缺文件中断整轮 `prepare`。

### 单页隔离与重排

区分**单页不可自动处理**与**系统性故障**：

- **单页失败隔离与 auto-skip 暂缓**：候选评估（`evaluate_candidate`）或备料（`write_work_files`）抛 `CandidatePageError`（含分类非独立整行的 `CategoryLayoutError`、`get_page` 的 invalid/缺修订数据、en 重定向异常、`noun_clues` 显式抛出的 `CandidatePageError` 单页线索错误）时，`prepare` 把标题、原因、阶段与时间记入 `work/_quarantine.json`，保留既有现场，不给该页打同步标记，继续评估后续候选；auto-skip 的基线竞争与提交时 `EditConflictError`/`NoCreateError` 拒绝则只暂缓该页、不记隔离、保留冷度与强制重备，两种情形都不阻塞后续候选。随后 `write_work_files` 或其余候选仍可正常产出备料与完整 agent 规则 stdout，`prepare`/`daily` 正常退出。隔离项保留在 `queue.json` 中但后续 walk 跳过，不会每轮反复首选重试，也不会因每周 refresh 重建队列而自动丢隔离。线索失败不会留下半成品 `.meta.json`（备料全部在内存算完才写文件，`.meta.json` 最后原子写入）。`status` 额外列出隔离与待重排标题。
- **系统性错误仍非零传播**：`queue.json` 读写失败或 `prepare` 读取时格式错误、`get_json` 的 HTTP 429/5xx 长退避、网络 `requests` 异常以及 HTTP 200 但响应含 `error` 的 MediaWiki API 错误（`get_json` 抛出的 `RuntimeError`）、`agent_rules` 小节缺失或为空（在选页 walk 前预检）、`pywikibot` 登录/配置错误、断言（`AssertionError`）与代码异常均不被候选隔离捕获（`noun_clues` 不再做宽泛异常包装），`daily` 保持非零失败（队列刷新失败降级规则不变）。
- **`requeue <slug|标题>`**：见「职责划分」。只动本地状态、不写 wiki，解决「旧 WIP 已带当前 en revid 标记，直接移走 meta 后 `prepare` 又因标记匹配跳过」的死结。

## agent 规则（prepare 注入）

本节由 prepare 原样注入。只在生成译文的同一 Hermes 会话中发布或修正，不接手别的会话的成稿署名。发布脚本自行核对主循环调用记录；无法确认唯一模型时停止并报告，不用默认模型代替。

1. 以骨架（`{slug}.conv.txt` 内容已全量注入）为基础产出整页新源码，写入 `.cache/llm_translate/work/<slug>.new.txt`，然后 `uv run python src/tools/llm_translate.py publish <slug>` → `done <slug>`。publish 基线不通过或保存前复核不一致（wiki 最新源码 ≠ prepare 时 zh 现文）即中止本轮，报告中说明即可，下次选中时以最新状态重备。done 失败按其输出修正：publish 已成功后的内容问题改 new.txt 后运行 `republish <slug>` 再 done；republish 报告发布后漂移或 done 报告最新修订偏离 `published` 即停止，不覆盖其他编辑。反复失败保留工作文件并在报告中说明（后续 `prepare` 会隔离未通过的已发布 WIP，不再阻塞其他页）。**正常 tick 的 agent 不得自行运行 `requeue`/`recover` 绕过旧标记或归档他人现场**；`requeue <slug|标题>` 是人工核对后使用的恢复入口（归档旧 WIP、清隔离并在下次 prepare 强制绕过旧标记）。
2. 页首：`{{Init}}`/`{{To do}}`/`{{Tab/...}}` 等行首模板块原样保留；唯一允许的改动是清理 `{{To do}}` 参数中的特定翻译标注段——按顶层模板参数与「；」分段后，**只丢弃包含以下三个精确子串之一（区分大小写与空格）的分段**：`本页翻译结果不准确`、`AI翻译`（四字连续，不含空格）、`由 K3 翻译自英文站，待校对润色`。清空则还原裸 `{{To do}}`。**其他段一律原样保留**：包括「列表格式待整理」「内容待补充」以及不含上述子串的其他 K3/AI 提法（如 `K3 翻译`、`AI 翻译` 带空格写法），拿不准就不要改。`To do` 的 `Template:`/`模板:` 前缀、多行参数与尾随空段在比较时与 `strip_todo` 按同一规范形态归一；`strip_todo`、`publish` 保存前核验与 `done` 只认上述三个字面子串，删非标注业务段或漏删标注段都会被判页首改动拒绝。裸 `{{To do}}` 不动（其 `Category:待修撰` 归入是队列数据源）。
3. 正文 = 翻译后的骨架。不要带回 en 框架、分类、语言链接和导航区。成稿不写分类、不写标记；publish/republish 从 zh 基线恢复原分类，补齐并去重机翻待校对，再打同步标记。保留 zh 页尾全部语言链接行，顺序和目标逐字不变（包括原来夹在分类行之间的语言链接）。
4. 内链已解析为 `[[zh 最终目标|原显示文字]]`：只翻译显示文字，不碰目标。解析失败的（en 有 zh 无）保留 en 原名（cosmetic 已归一成首字母大小写或空格形式的，与原名属同一站点标题身份，二者均可）并在报告中列出。
5. 翻译：prose 段落、参数里的英文散文值、内链显示文字、未归一的标题；引号用「」；专名用注入的已裁决译名与 wiki 通行译名（残留别名由主循环 fix:translation 兜底）。骨架里含中文的 zh 策展内容（信息框合并保留的字段等）原样不动。zh 现文有而 en 没有的原创段落：质量良好的保留，质量低下的舍弃（可从页面历史恢复），报告中说明取舍。拿不准骨架转换时对照 `{slug}.body.en.txt`（en 原文）；`{slug}.zh.txt` 仅供原创段落裁决核对。
6. 仅当 en 无增量（对照 en 全文判定，含发售日期/封面/出处等字段——zh 已是中文不代表无增量）且 zh 无英文残留时才不改正文，只打同步标记：`skip <slug> "en 无增量"`，然后直接进报告步。`skip` 只允许未发布（`meta.published` 不存在）的 WIP，且要求线上 zh 仍存在、非重定向、`revid` 与正文仍逐字等于 prepare 基线；打标用 `baserevid` + `nocreate=True` 并经独立回读确认后才清场。`skip` 失败会非零退出并保留 WIP，不要改用编辑文件或重跑旧 `publish` 强行贴标，把失败原因写进报告。
7. **未登记专名当场自行裁决并登记进 `translations.py`**。prepare 注入的「未登记专名候选」节已附 wiki 线索（zh 目标页 name_ja / zh 搜索命中摘要），先核对所指实体再取用 ja 与 wiki 既有写法；候选节未覆盖到的专名按同一流程自行取证：
   - 先 grep `translations.py`（std/en/aliases）确认查无；
   - 跨语料发现：对本页待登记源名一次调用 `(cd ../re0-corpus && python scripts/find_translation.py 候选1 候选2 ... --direction en:zh-CN --target-authority official)`；随后对同一批源名分别运行 `--target-authority official-derived`（青文台转简）与 `--target-authority fan-translation`（民汉），青文原始繁体用 `--direction en:zh-TW`（该方向默认且只接受 `official-derived`）。青文原繁与转简是同一来源，不重复计票；三层证据不得混算。运行要求见 re0-corpus 的 `docs/translation-discovery-runtime.md`。stdout 每行给出源名、状态、候选、当前来源范围精确计数与分资源明细，审查产物路径在 stderr；五列单元格须先逐字解码（反斜杠后接反斜杠、`t`、`r`、`n` 分别还原为反斜杠、制表符、回车、换行），再交给 `count_names.py` 计数或登记，不得把转义文本当作名称本身；`no-source-hit`、歧义或空候选只表示本次未发现，不证明译名不存在，继续原有 wiki/计数流程。工具自身报错时记录错误并回退原有流程，不伪称已完成发现。发现候选只提供对齐证据，**不替代计数与裁决**，不得直接把最高计数候选登记入库；
   - 姓与名分开登记（如 蕾拉妮、阿尔奈尔 各一条），全名不另登记条目——组成词全部已登记的候选 prepare 已查重滤除，若仍遇漏网（如异序全名）同此处理；
   - 语料核验：把发现候选、wiki 写法与其他异写全部一次出齐精确计数——re0-corpus 仓库根 `python scripts/count_names.py 候选1 候选2 ...`（按 catalog 选 `language=zh-CN`、`authority=official`、`preferred=true`、有 `text_path` 且非 `unverified-ocr` 的资源，逐候选按非重叠子串计数，输出总数与分资源明细）；官方简中内部不一致按出现次数最多裁决。青文与民汉使用 find_translation 对应 scope 的 target_count 和分资源明细，不与天角混算；count_names 的官方 0 命中不代表其他来源也为 0。译名采用顺序严格为官方简体（天闻角川） > 官方繁体（青文） > 民间译名；高层有可靠候选时仍记录低层差异，但不以低层覆盖高层。工具报错、未发现候选或歧义不算已核实的零命中。全部候选零命中 → 自拟（参考表内同音节既有用字）。判「wiki 写法 ≠ 官方写法」前先确认两者是否同词——衍生简称/别名不构成冲突（如 普勒阿得斯监视塔 vs 贤者塔），同词异写才是冲突；确为冲突时 std 取官方（译名规则官方简中优先），wiki 写法记进 note 并在报告说明；
   - 登记：按 en 忽略大小写的字典序插入 `Entry(std=..., en=..., ja=..., note=...)`（空 en 置尾按 std 排序）；ja 只用与登记词粒度一致的 name_ja，没有可靠线索则省略；note 写裁决依据（「官方：N 处」或「LLM 自拟，语料无据（候选 X/Y/Z 均 0）」）；
   - 别名一并自动登记：裁决中确认是同词的异写（wiki 旧写法、语料异写候选等）直接写进 `aliases`（只写简体，p2st 自动补繁；guard/字符类直接作为写法文本，如 `"(?<!梅)裘斯"`）；
   - 验收：`uv run pytest tests/test_translation.py -q` 全绿；每 tick 一个 commit `feat(translation): add X, Y（<页面>）`——commit 消息用 write_file 写 `scratch/_msg_<slug>.txt` 再 `git commit -F`（文件名带 slug，防止沿用旧消息文件）。官方出版覆盖滞后的条目由 re0-corpus names 管线新卷重跑兜底复审。
8. 报告：处理/跳过了哪页、zh 原创段落取舍、新登记专名（如有）。

## 内链处理

prepare 把 en 正文里的 `[[wikilink]]` 批量解析成 zh 最终目标（en 标题 → zh 同名页 → API normalized 归一 → 多跳重定向，即 transferbot 搬运 + re0_move 移动留重定向的链路），并在骨架里机械改写为 `[[zh 最终目标|原显示文字]]`——agent 只翻译显示文字，不碰目标。`#` 锚点不参与 API 查询（非法标题字符会静默落空），按裸标题解析后接回最终目标。解析失败的（en 有而 zh 无对应页，或重定向成环）保留 en 原名并在报告中列出。骨架转换在 cosmetic 之后按统一站点标题身份键（`_site_title_key`：空格/下划线归一、首字母大小写等价、非首字母大小写保持、命名空间前缀与 `#` 锚点各自独立）回查映射。`角色:`、`Re:` 等主空间前缀是标题的一部分，冒号后不再折叠大小写。因此 `[[Test_Page|…]]` 经 cleanUpLinks 变为 `Test Page` 后仍能替换为映射终态；未解析链接不被映射改写。done 侧的白名单核验见「护栏」。

## 护栏（publish/republish 保存前核验 + done 事后独立回读，不靠 LLM 自检）

1. **修订核验**：zh 页最新编辑必须是备料后的本账号内容发布，摘要和唯一同步标记所指的 en 版本都须与 meta 一致；meta 已有 `published` 时，最新 revid 与全文哈希还必须等于该次已确认发布稿（发布后另有编辑不得直接 done 清场）。
2. **框架与正文完整性**：真正的页首连续框架（Init/To do/Tab 系，识别时统一 `Template:`/`模板:` 前缀并在 `active_text` 有效源码上连续匹配各顶层模板调用；Quote、Infobox 等内容模板归正文）以 prepare 时的 zh 现文为基线逐个模板比对，仅 `strip_todo` 允许的 To do 精确子串标注段可按规则 2 清理（核验前先从新源码摘除标记行）；语言链接尾块独立逐字比对，目标、数量与顺序均不得变化。去除同步标记、分类（按上述开闭括号活动判定，排序键内嵌注释仍计归类并剥除）、语言链接和真正页首框架，并以 `active_text` 遮蔽注释与 `nowiki`/`pre`/`source`/`syntaxhighlight` 等块后必须仍有正文，空稿或纯框架/纯分类（含带注释排序键的分类）/纯注释稿在 publish/republish 保存前与 done 均拒绝；选页自动打标的「仅标题骨架」长度判定同样剔除遮罩空白行。页首与正文白名单核验同样忽略注释/nowiki 内的链接与模板调用。同一套内容核验在 publish/republish 保存前对定稿先跑一遍，`done` 再对线上最新修订独立跑一遍。
3. **分类与白名单**：按 zh 基线重算应有分类行并逐行比对，缺失、新增、排序键漂移或重复挂机翻待校对均拒绝。内链提取、骨架目标转换与白名单校验都遍历活动源码中的内外层 `[[...]]` 链接（不扁平截到第一个 `]]`，因此 `File` 图注里的内链也会计入目标与解析/转换），转换与校验共用 `_site_title_key` 站点标题身份（空格/下划线、首字母大小写差异视为同目标，非首字母大小写变化、锚点或命名空间不同、未准入目标均不同），正文内链目标限 link_map 终态值、未解析名（含其空格/首字母等价拼写）与 zh 已有目标（文件另含骨架出现的；骨架里其余未映射原始目标不因此进入白名单）；模板限 conv 骨架、zh 现文与 nouns.txt 注入专名的模板值（如 `Elf = {{Elf}}`）。
4. **失败响亮**：核验不过非零退出，工作文件保留供排查。直接 `done` 失败时，若线上仍是 `meta.published` 记录的上次发布稿且无待确认写入，可改 new.txt 后按适用入口修正并重新核验；若已发生发布后漂移或 WIP 已被 `prepare` 隔离，按隔离/恢复提示用 `requeue <准确标题>` 归档重排（或人工核对后再处理），不要强行清场或借 `skip` 盖标。

## 状态与产出

- 内容摘要以 `LLM: revid ` 开头，模型单列。`execution_model` 按 `HERMES_SESSION_ID` 只读 `$HERMES_HOME/state.db` 中 `session_model_usage` 的主循环调用（`task=''`），排除辅助任务。缺失、多模型或无法核对时拒绝发布。署名表示执行会话记录的模型，不是对任意外来稿件或提供方内部路由的证明。机械打标不署模型，历史摘要不用于推断实际型号。NekoQuote 另有配置。
- `.cache/llm_translate/`（gitignored）：`queue.json`（选页队列）、`work/`（进行中的工作文件；隔离记录 `work/_quarantine.json`、待消费强制重备 `work/_requeue.json`、`requeue` 归档 `work/archive/`）。表外专名由 agent 当场裁决登记进 `translations.py`（见「agent 规则」节），登记历史在 git log。

## 运行形态

Hermes cron 的启停、排期和模型选择以任务配置为准。恢复任务前核对任务是否固定模型及其实际路由，在生成译文的会话内可用 `uv run python src/tools/llm_translate.py model` 只读核对；当前聊天的输出不能代替另一个 tick 的记录。

profile 中的 `scripts/llm_translate_daily.py` 只用仓库虚拟环境的解释器从仓库根运行 `src/tools/llm_translate.py daily`，移除外部 `PYTHONPATH`、`PYTHONHOME`，以 UTF-8 透传输出和退出码。`daily` 包含可能写入正式页的 `prepare`，不能用来试跑。

1. `refresh` 将队列 `items` 与成功时间 `refreshed_at` 一起原子替换。`prepare` 懒更新和出队保留该时间。`daily` 在队列缺失、格式损坏、无可信时间（含旧列表）或已满一周时尝试全量刷新。损坏的队列不用于降级，只有成功重建后才能继续。
2. 全量刷新没有有效成员、取数或写入失败，不覆盖旧队列。有可用旧队列才降级备料，下次仍重试。没有可用队列或备料失败则非零退出；没有合适候选仅报告队列已空，不发布。

每页的处理信息（冷度、en 源条目、预测编辑后的积压统计）由 publish/republish 的编辑摘要承载，随修订历史落账；skip 的摘要不含统计（沿用「同步标记：理由」格式）。

## 当前限制

- 模板名仅按已有映射替换，未映射的调用原样进入骨架。不能假定后续任务一定能处理。
- 映射表外的 en 模板参数名原样透传进骨架，由 agent 按语义合并或丢弃；高频出现再登记进 fix:para。
- 多语言堆积拆分遇保守判据（表外标注/分册/嵌套模板）跳过，对应参数保持堆积形态留 agent/人工。
