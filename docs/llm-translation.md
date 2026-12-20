# LLM 翻译管线（en → zh 全站内容翻新）

管线从 `Category:待修撰` 选页，对照 en 源码更新 zh 正文。该分类也包括内容待补充、格式待整理等条目，不是未翻译页计数。

`publish` 直接发布，没有逐页人工预审。`[[Category:机翻待校对]]` 是后续人工校对的入口，校对后由人手动摘除；机器核验不判断译文质量。

## 职责划分

`src/tools/llm_translate.py` 负责备料、发布和结构核验。agent 负责翻译、取舍 zh 原创内容、裁决并登记表外专名。

```
refresh（重建选页队列）→ prepare（选页、机械转换备料）→ agent 产出新源码 → publish（基线比对+打标+保存）→ done（核验）；done 失败时修正 new.txt → republish → done
```

- **refresh**：全量重建 `.cache/llm_translate/queue.json`，按编辑时间与同步标记排序。
- **prepare**：先处理遗留工作文件，再从队列选页，拉取 en 源码与版本、zh 现文与版本，生成骨架和 `.cache/llm_translate/work/` 下的备料。**不是只读命令**：会移出重定向、回写队列，并可能在正式条目上自动打标记（无 en 源或 en 仅标题骨架）。
- 有候选时，脚本将完整骨架、zh 现文、译名线索和本文件的 agent 规则写到 stdout。正常执行不必重复读工作文件；输入缺段时核对工作文件和实际注入内容，不凭残缺输入发布。脚本未截短两份正文不代表调度器和模型一定能接收。2026-09-12 的 1648 页样本中，en 正文与 zh 现文合计约 p50 3k、p90 21k、p99 78k、最大 226k 字符。
- **agent**：以骨架为基础产出整页新源码，裁决并登记表外专名。成稿写入 `work/<slug>.new.txt`，不写分类与同步标记。
- **publish**：拒绝去除框架、分类与标记后无正文的成稿（Quote、Infobox 等内容模板计为正文）；比对最新 zh 源码与 prepare 基线，核对执行模型和登录账号，以标准摘要（`std_summary`）和刚核验的 live revid 作为 `baserevid` 保存。保存成功后，meta 记录实际发布 revid 与提交文本的 SHA-256，供受控修正核验。
- **分类**：`split_categories` 分离独占一行的归类声明（含简繁命名空间、排序键），不把 `[[:Category:X]]`、注释或 nowiki 里的示例当作分类。嵌套或无法独立拆分的归类停止核对。备料保留完整 `.zh.txt`；首次发布和修正都丢弃成稿分类，按这份 zh 基线逐行重建分类段，仅将机翻待校对保留首条或缺时补一条。分类段放在标记和语言链接前。`re0_category` 另按映射更新受管行，不能恢复人工分类或新搬运待整理。
- **republish**：done 失败后的受控修正入口。仅当 wiki 的 revid 与文本哈希仍等于 meta 记录的上次发布稿时，才以该 revid 为 `baserevid` 保存修正并更新发布元数据；任何发布后漂移都中止。无发布元数据的 WIP 拒绝重发布，先按错误提示用 done 或重备流程恢复。
- **done**：对 wiki 只读——以 prepare 时的 zh 现文与骨架为基线做事后机械核验（标记/页首/语言链接尾块/内链/模板/分类），通过即清场完成。脚本对 wiki 的内容写入统一走 publish/republish；skip/auto-skip 只做机械打标记。

## 机械转换层（prepare 的 en→zh 骨架生成）

`convert_en_body` 把 en 正文离线转成 zh 半成品骨架，本地复刻 replace.py 的应用路径（fix 表规则不经 wiki、不碰沙盒）：

1. `split_en_body` 剥离 en 分类行、明确的页首/页尾框架模板行（Construction、Parent Tab、References 与 Navbox/Navigation 系；Quote、Infobox 等内容模板保留）、页尾语言链接和 `==Navigation==` 导航区（zh 系列导航由 Tab/* 承担）；
2. 模板名映射（`src/jobs/jobs.py` 的 `_template_replacements`，唯一事实源）；
3. `cosmetic_changes` 本地复用（`CosmeticChangesToolkit` 以真实页名的惰性 Page 构造，不拉取内容）：标题等号内侧空格归一（`cleanUpSectionHeaders`，fix:heading 的前置）、列表空格、空段清理等，与循环任务同套件同语义（`ignore=METHOD`）；
4. fix 表规则依次应用：para（参数名归一 + 多语言堆积拆分）→ heading（标题归一）→ date（日期 ISO 化）→ misc（间隔号/引号等）→ anti-ve（prose `<br>` 转段落；模板内受例外保护）；随后按 zh 标题前缀分派 heading_char/heading_term（`==History==` 章节名：角色页→经历、术语页→历史，wiki 侧由 fix 的 `-cat` 限定同一作用域）；
5. 内链目标替换：resolve_links 映射（en 标题 → zh 同名页 → 按 API normalized 归一并跟随多跳重定向，循环目标列为未解析——与 fixing-redirects 同链路等效，此处离线单遍完成）把 `[[X]]` 改写为 `[[zh 最终目标|X]]`，显示文字留 agent 翻译；映射查找带首字母大小写回退（前置 cosmetic 的 cleanUpLinks 会把 `[[Meteor|meteor]]` 折叠成 `[[meteor]]`，映射键是 en 原标题大小写）；解析失败（en 有 zh 无）保留 en 原名并列进报告；
6. **信息框字段级合并**（`merge_structure`）：zh 同名参数值含中文→ 保留 zh 行，英文残留/空值 → 用 en 转换值；zh 独有参数行（isbn_ko/painter/voice_zh_* 等）块尾保留；粘在模板头/尾行的内联参数（`{{Infobox X | name = ...`、`| modes = }}`）按顶层 `|` / `}}` 切开，同样参与合并；zh 有 image_a/n/g/c 分媒介图库时丢弃 en 的单 image 参数；previous/next 与 character 的 name_ja_romaji（fix:para 删除对象）永不带回；zh 独有的整个信息框（en 无对应）整块前置保留。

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

**队首校正只覆盖已有队列的一部分**。`prepare` 逐页检查：en 版本未变的已同步页跳过，并用标记时间调晚旧值；有实质正文、需处理的候选按 `rvexcludeuser=BOT` 重取最近编辑时间，无记录时取创建时间。变动和出队会触发排序回写，不会纳入新分类成员。

`_find_best_candidate` 遇到下一项旧时间不早于当前最佳候选的重查时间就停止。只有旧值是实际值下界时，这个提前停止条件才保证找出队列中最冷的候选。例如 en 版本变动后，重查值不再与旧标记时间取最大值，可能反而更早。不要把队列选择解释成全站实时排名。

## 同步标记

`publish` / `republish` 在保存正文时打标记，`skip` / auto-skip 只更新标记，`done` 不写 wiki。标记位于正文末、语言链接块之前：

- `<!-- LLM: revid <en_revid>; <ISO 时间> -->`：已同步到 en 该版本（含「en 仅标题骨架」「en 无增量」等无内容可搬的确认）。revid 为 `-` 表示无 en 源：zh 源码无 `[[en:...]]` 链接（zh 原创页，如 角色:沃尔夫），或 en 页不存在。标记名不随模型变（旧格式 `K3` 标记仍被识别，下次处理时原位换新）。

prepare 的 walk 逐页读 zh 源码解析标记（源码本来必读）：

- 标记 revid 与 en 当前一致 → 跳过；**不一致即自动复活**重入处理（追更路径由此承载）。无 en 链接时 en 侧 revid 视为 `-`——zh 原创页后来加了 en 链接、悬空链接的 en 页被创建，都走 revid 不一致复活，无需专门分支。
- 无标记或需重新处理 → 无 en 源或 en 仅标题骨架（剥离后没有长度超过 20 字符且不以 `=` 开头的行）时自动打标记；其余进入选页。内容层面的「en 无增量」由 agent 对照后用 `skip <slug> [理由]` 打标记。

**遗留工作（WIP）**：队列存在时，`prepare` 在选页前按 `work/*.meta.json` 查 zh 最新修订，依次处理：

1. 页面已删除、版本仍是备料基线或最新编辑来自其他账号：清除旧备料。这不代表有人复核过译文，也不保证本次重新选中该页。
2. 本账号的管线编辑：用 `PIPELINE_SUMMARY` 识别稳定前缀和历史格式。摘要与唯一同步标记都必须匹配备料 en 版本；内容发布还须通过 `verify_edit`。只打标记的 skip 不算翻译。核验失败保留现场。
3. 其余本账号编辑即使沿用了页面上的标记也不算管线发布。已有发布记录时保留现场核对，否则清除旧备料重备。

## agent 规则（prepare 注入）

本节由 prepare 原样注入。只在生成译文的同一 Hermes 会话中发布或修正，不接手别的会话的成稿署名。发布脚本自行核对主循环调用记录；无法确认唯一模型时停止并报告，不用默认模型代替。

1. 以骨架（`{slug}.conv.txt` 内容已全量注入）为基础产出整页新源码，写入 `.cache/llm_translate/work/<slug>.new.txt`，然后 `uv run python src/tools/llm_translate.py publish <slug>` → `done <slug>`。publish 基线不通过（wiki 最新源码 ≠ prepare 时 zh 现文）即中止本轮，报告中说明即可，下次选中时以最新状态重备。done 失败按其输出修正：publish 已成功后的内容问题改 new.txt 后运行 `republish <slug>` 再 done；republish 报告发布后漂移即停止，不覆盖其他编辑。反复失败保留工作文件并在报告中说明。
2. 页首：`{{Init}}`/`{{To do}}`/`{{Tab/...}}` 等行首模板块原样保留；唯一允许的改动是清理 `{{To do}}` 参数中的翻译类标注——K3 标注段与「本页翻译结果不准确…重新翻译」「AI翻译，待校对」等翻译任务类标注段按「；」分段丢弃，清空则还原裸 `{{To do}}`；**其他参数**（如「列表格式待整理」「内容待补充」）原样保留，裸 `{{To do}}` 不动（其 `Category:待修撰` 归入是队列数据源）。
3. 正文 = 翻译后的骨架。不要带回 en 框架、分类、语言链接和导航区。成稿不写分类、不写标记；publish/republish 从 zh 基线恢复原分类，补齐并去重机翻待校对，再打同步标记。保留 zh 页尾全部语言链接行，顺序和目标逐字不变（包括原来夹在分类行之间的语言链接）。
4. 内链已解析为 `[[zh 最终目标|原显示文字]]`：只翻译显示文字，不碰目标。解析失败的（en 有 zh 无）保留 en 原名并在报告中列出。
5. 翻译：prose 段落、参数里的英文散文值、内链显示文字、未归一的标题；引号用「」；专名用注入的已裁决译名与 wiki 通行译名（残留别名由主循环 fix:translation 兜底）。骨架里含中文的 zh 策展内容（信息框合并保留的字段等）原样不动。zh 现文有而 en 没有的原创段落：质量良好的保留，质量低下的舍弃（可从页面历史恢复），报告中说明取舍。拿不准骨架转换时对照 `{slug}.body.en.txt`（en 原文）；`{slug}.zh.txt` 仅供原创段落裁决核对。
6. 仅当 en 无增量（对照 en 全文判定，含发售日期/封面/出处等字段——zh 已是中文不代表无增量）且 zh 无英文残留时才不改正文，只打同步标记：`skip <slug> "en 无增量"`，然后直接进报告步。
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

prepare 把 en 正文里的 `[[wikilink]]` 批量解析成 zh 最终目标（en 标题 → zh 同名页 → API normalized 归一 → 多跳重定向，即 transferbot 搬运 + re0_move 移动留重定向的链路），并在骨架里机械改写为 `[[zh 最终目标|原显示文字]]`——agent 只翻译显示文字，不碰目标。`#` 锚点不参与 API 查询（非法标题字符会静默落空），按裸标题解析后接回最终目标。解析失败的（en 有而 zh 无对应页，或重定向成环）保留 en 原名并在报告中列出。done 侧的白名单核验见「护栏」。

## 护栏（done 的事后机械核验，不靠 LLM 自检）

1. **修订核验**：zh 页最新编辑必须是备料后的本账号内容发布，摘要和唯一同步标记所指的 en 版本都须与 meta 一致。
2. **框架与正文完整性**：真正的页首框架（Init/To do/Tab 系；Quote、Infobox 等内容模板归正文）以 prepare 时的 zh 现文为基线逐行比对，仅 To do 翻译类标注可按规则清理（核验前先从新源码摘除标记行）；语言链接尾块独立逐字比对，目标、数量与顺序均不得变化。去除同步标记、分类、语言链接和真正页首框架后必须仍有正文，空稿拒绝 done。
3. **分类与白名单**：按 zh 基线重算应有分类行并与线上逐行比对，缺失、新增、排序键漂移或重复挂机翻待校对均拒绝。正文内链目标限 link_map、未解析名与 zh 已有目标（文件另含骨架出现的）；模板限 conv 骨架、zh 现文与 nouns.txt 注入专名的模板值（如 `Elf = {{Elf}}`）。
4. **失败响亮**：核验不过非零退出，工作文件保留供排查；有发布元数据时改 new.txt 后 republish 再 done，无发布元数据的 WIP 按 republish 的恢复提示处理。

## 状态与产出

- 内容摘要以 `LLM: revid ` 开头，模型单列。`execution_model` 按 `HERMES_SESSION_ID` 只读 `$HERMES_HOME/state.db` 中 `session_model_usage` 的主循环调用（`task=''`），排除辅助任务。缺失、多模型或无法核对时拒绝发布。署名表示执行会话记录的模型，不是对任意外来稿件或提供方内部路由的证明。机械打标不署模型，历史摘要不用于推断实际型号。NekoQuote 另有配置。
- `.cache/llm_translate/`（gitignored）：`queue.json`（选页队列）、`work/`（进行中的工作文件）。表外专名由 agent 当场裁决登记进 `translations.py`（见「agent 规则」节），登记历史在 git log。

## 运行形态

Hermes cron 的启停、排期和模型选择以任务配置为准。恢复任务前核对任务是否固定模型及其实际路由，在生成译文的会话内可用 `uv run python src/tools/llm_translate.py model` 只读核对；当前聊天的输出不能代替另一个 tick 的记录。

profile 中的 `scripts/llm_translate_daily.py` 只用仓库虚拟环境的解释器从仓库根运行 `src/tools/llm_translate.py daily`，移除外部 `PYTHONPATH`、`PYTHONHOME`，以 UTF-8 透传输出和退出码。`daily` 包含可能写入正式页的 `prepare`，不能用来试跑。

1. `refresh` 将队列 `items` 与成功时间 `refreshed_at` 一起原子替换。`prepare` 懒更新和出队保留该时间。`daily` 在队列缺失、无可信时间（含旧列表）或已满一周时尝试全量刷新。
2. 全量刷新没有有效成员、取数或写入失败，不覆盖旧队列。有可用旧队列才降级备料，下次仍重试。没有可用队列或备料失败则非零退出；没有合适候选仅报告队列已空，不发布。

每页的处理信息（冷度、en 源条目、预测编辑后的积压统计）由 publish/republish 的编辑摘要承载，随修订历史落账；skip 的摘要不含统计（沿用「同步标记：理由」格式）。

## 当前限制

- 模板名仅按已有映射替换，未映射的调用原样进入骨架。不能假定后续任务一定能处理。
- 映射表外的 en 模板参数名原样透传进骨架，由 agent 按语义合并或丢弃；高频出现再登记进 fix:para。
- 多语言堆积拆分遇保守判据（表外标注/分册/嵌套模板）跳过，对应参数保持堆积形态留 agent/人工。
