# LLM 翻译管线（en → zh 全站内容翻新）

zh 站大部分条目处于未翻译/机翻/过时状态（全站 1657 页挂 `Category:待修撰`，2026-08-19 统计）。
本管线用 LLM 对照 en 站源码逐页翻译，直接覆盖 zh 页，不留人工逐页审核环节——机翻稿严格优于英文原文残留或劣质旧译。机翻标记由 `[[Category:机翻待校对]]` 承载（说明写在分类页），作为人工校对介入的入口：校对后由人类手动摘除分类。

## 职责划分

机械环节全部在 `src/tools/llm_translate.py`，LLM 只做两件事：翻译 prose、裁决登记表外专名。

```
refresh（重建选页队列）→ prepare（取队首、机械转换备料）→ agent 产出新源码 → publish（基线比对+打标+保存）→ done（核验）；done 失败时修正 new.txt → republish → done
```

- **refresh**：重建 `.cache/llm_translate/queue.json`（全量扫描 + 标记扫描重定冷度，约 5 分钟，低频跑）。
- **prepare**：取队列最冷的一页，拉 en 源码+revid、zh 现文，**本地机械转换**（en→zh 骨架，见「机械转换层」节），落工作文件到 `.cache/llm_translate/work/`；途中对机械可判定的页面（无 en 源 / en 仅标题骨架）自动打标记跳过，重定向页直接剔出队列（标记只落在正式条目页）。stdout 注入 agent prompt：conv 骨架与 zh 现文两份**全量注入，无大小上限**（agent 无需再读工作文件）。依据：①注入与 read_file 进上下文的 token 成本相同，收益是省回合（页越长省越多）；②Hermes 注入路径实测无截断——`scheduler_script._run_job_script` 全量捕获 stdout、`scheduler_prompt._build_job_prompt` 整体注入，全链路仅有的 8000 字符截断在未使用的 `context_from` 路径（2026-09-12 读本地源码确认）；③Kimi 侧限制即上下文窗口（K3.1 Pro 为 100 万 token），实测队列最大页（术语:术语，en 17.8 万字符 99.5% 非 CJK + zh 4.8 万字符）源估算 ~9 万 token；④真存在超窗页面时会以 API 错误响亮失败，届时再处理——不为假想限制预设机制。参考分布（2026-09-12 对队列 1648 页实测 骨架≈en 正文+zh 现文）：p50≈3k、p90≈21k、p99≈78k、max≈226k 字符。
- **agent**：以骨架为基础产出整页新源码（只翻 prose 并裁决 zh 原创段落），写入 `work/<slug>.new.txt`；同步标记与机翻待校对分类由 publish/republish 机械处理。
- **publish**：拒绝去除框架、分类与标记后无正文的成稿（Quote、Infobox 等内容模板计为正文）；对 agent 新源码做基线比对（wiki 最新源码 ≠ prepare 时 zh 现文即响亮中止）、登录校验，以标准摘要（`std_summary`）和刚核验的 live revid 作为 `baserevid` 保存，并在正文末机械挂 `[[Category:机翻待校对]]`（已挂不动、有分类段则并入）与打同步标记——摘要、分类与标记不再经 agent 之手。保存成功后，meta 记录实际发布 revid 与提交文本的 SHA-256，供受控修正核验。
- **republish**：done 失败后的受控修正入口。仅当 wiki 的 revid 与文本哈希仍等于 meta 记录的上次发布稿时，才以该 revid 为 `baserevid` 保存修正并更新发布元数据；任何发布后漂移都中止。无发布元数据的 WIP 拒绝重发布，先按错误提示用 done 或重备流程恢复。
- **done**：对 wiki 只读——以 prepare 时的 zh 现文与骨架为基线做事后机械核验（标记/页首/语言链接尾块/内链/模板/分类），通过即清场完成。脚本对 wiki 的内容写入统一走 publish/republish；skip/auto-skip 只做机械打标记。

## 机械转换层（prepare 的 en→zh 骨架生成）

`convert_en_body` 把 en 正文离线转成 zh 半成品骨架，本地复刻 replace.py 的应用路径（fix 表规则不经 wiki、不碰沙盒）：

1. `split_en_body` 剥离 en 框架：明确的页首/页尾框架模板行（Construction、Parent Tab、References 与 Navbox/Navigation 系；Quote、Infobox 等内容模板保留）、页尾分类/语言链接、页尾 `==Navigation==` 导航区（zh 系列导航由 Tab/* 承担）；
2. 模板名映射（`src/jobs/jobs.py` 的 `_template_replacements`，唯一事实源）；
3. `cosmetic_changes` 本地复用（`CosmeticChangesToolkit` 以真实页名的惰性 Page 构造，不拉取内容）：标题等号内侧空格归一（`cleanUpSectionHeaders`，fix:heading 的前置）、列表空格、空段清理等，与循环任务同套件同语义（`ignore=METHOD`）；
4. fix 表规则依次应用：para（参数名归一 + 多语言堆积拆分）→ heading（标题归一）→ date（日期 ISO 化）→ misc（间隔号/引号等）→ anti-ve（prose `<br>` 转段落；模板内受例外保护）；随后按 zh 标题前缀分派 heading_char/heading_term（`==History==` 章节名：角色页→经历、术语页→历史，wiki 侧由 fix 的 `-cat` 限定同一作用域）；
5. 内链目标替换：resolve_links 映射（en 标题 → zh 同名页 → 按 API normalized 归一并跟随多跳重定向，循环目标列为未解析——与 fixing-redirects 同链路等效，此处离线单遍完成）把 `[[X]]` 改写为 `[[zh 最终目标|X]]`，显示文字留 agent 翻译；映射查找带首字母大小写回退（前置 cosmetic 的 cleanUpLinks 会把 `[[Meteor|meteor]]` 折叠成 `[[meteor]]`，映射键是 en 原标题大小写）；解析失败（en 有 zh 无）保留 en 原名并列进报告；
6. **信息框字段级合并**（`merge_structure`，zh 策展内容不丢）：zh 同名参数值含中文（已策展）→ 保留 zh 行，英文残留/空值 → 用 en 转换值；zh 独有参数行（isbn_ko/painter/voice_zh_* 等）块尾保留；粘在模板头/尾行的内联参数（`{{Infobox X | name = ...`、`| modes = }}`）按顶层 `|` / `}}` 切开，同样参与合并；zh 有 image_a/n/g/c 分媒介图库时丢弃 en 的单 image 参数；previous/next 与 character 的 name_ja_romaji（fix:para 删除对象）永不带回；zh 独有的整个信息框（en 无对应）整块前置保留。

译名归一不在转换层——LLM 按译名表翻译，残留别名由主循环的 fix:translation 对成稿机械兜底。已裁决专名（译名表 en 字段=英文写法）由 prepare 词边界匹配 en 正文（专名大小写敏感；`{{Seirei}}`/`{{Elf}}` 等模板条目的 en 是普通名词，大小写不敏感，复数等变形不展开——漏网形态由 fix:translation 的占位模板兜底），命中且该 en 面未作为骨架内链显示文字出现（内链已覆盖的不重复注入）的写入 `{slug}.nouns.txt` 并在 stdout 列出（stdout 注入 agent prompt），译文须使用——这是 agent 新登记专名回灌后续 tick 的通道。未登记专名候选（en 正文的大写词序列减去译名表 en——整串命中或组成词全部已登记——与句首虚词/标题词）同样注入 stdout，每条附 wiki 线索（候选命中骨架内链/en 链目标的给 zh 目标页及其信息框 name_ja，否则给 zh 站搜索 top1 标题与摘要）——agent 裁决登记（agent 规则 7）所需的 ja 与 wiki 既有写法证据随备料给出。

表外专名的跨语料发现不在 prepare 自动执行：agent 按规则 7 对当前页候选按需调用 re0-corpus 的 `scripts/find_translation.py`，复用其固定模型运行时与持久缓存，再把发现候选交回既有精确计数和裁决登记流程。该工具只补充证据，不改写 `translations.py`，其运行产物也不是本管线的同步状态。

## 选页：编辑者冷度

冷度键为以下时间中**最近**者：

- 最近一次非 IchiSanNi 编辑时间，若存在（NiSanIchi 及其他账号均算人类）；
- 创建时间（搬运页的内容新鲜度即搬运日）；
- 已打标页的标记时间（编辑或 skip 打标都意味着「截至该时间 zh 与 en 已确认同步」，skip 即确认 en 无增量/无内容可搬）。

按冷度升序处理：最近有人类活动或刚被管线处理的页自然排队尾，避免与活跃编辑者（如 2026 年中活跃的 Nekomeow151）撞车，也避免反复追踪 en 微小更新而挤占从未翻过的远古条目。

2026-08-19 全量统计（`list=allrevisions` 排除 IchiSanNi 流式扫描 + 搬运页创建时间补正）：

| 距最后编辑 | 页数 | 占比 |
|---|---|---|
| <1个月 | 304 | 18.3% |
| 1-3个月 | 229 | 13.8% |
| 3-6个月 | 381 | 23.0% |
| 6-12个月 | 347 | 20.9%（含 192 搬运页） |
| >1年 | 396 | 23.9% |

第一阶段工作面 = >1 年的 396 页。

**prepare 的队首实际冷度校正**：queue.json 一周一建，间隔期内冷度会陈旧，walk 顺带校正：

- 对每个未处理候选取**实际冷度**：与 refresh 同规则——`rvexcludeuser` 精确取最近一次非 IchiSanNi 编辑时间，无人类编辑的搬运页取创建时间。
- 陈旧冷度单调偏低（时间只往前走），故扫到「下一条陈旧冷度 ≥ 当前最优候选实际冷度」即确定真队首；人类活动稀疏时每 tick 只多查一两页。
- 算出的实际冷度与已同步页的标记时间顺手写回 queue.json，懒修复排序。

效果：refresh 间隔期内被人类编辑的队首页在下一 tick 即让位，避让活跃编辑者不受 7 天重建周期限制。

## 同步标记（唯一状态载体）

每个处理过的条目源码末尾（正文末、语言链接块之前）带一个 HTML 注释标记，编辑（done）与跳过（skip/auto-skip）统一以此落账——状态随页面走，标记格式变更只是普通编辑：

- `<!-- LLM: revid <en_revid>; <ISO 时间> -->`：已同步到 en 该版本（含「en 仅标题骨架」「en 无增量」等无内容可搬的确认）。revid 为 `-` 表示无 en 源：zh 源码无 `[[en:...]]` 链接（zh 原创页，如 角色:沃尔夫），或 en 页不存在。标记名不随模型变（旧格式 `K3` 标记仍被识别，下次处理时原位换新）；翻译用的模型型号记录在编辑摘要（见「状态与产出」节），换模型只改摘要前缀。

prepare 的 walk 逐页读 zh 源码解析标记（源码本来必读）：

- 标记 revid 与 en 当前一致 → 跳过；**不一致即自动复活**重入处理（追更路径由此承载）。无 en 链接时 en 侧 revid 视为 `-`——zh 原创页后来加了 en 链接、悬空链接的 en 页被创建，都走 revid 不一致复活，无需专门分支。
- 无标记 → 处理；其中机械可判定的两种情况由 prepare 直接打标记跳过：无 en 源（标记 revid 为 `-`）、en 仅标题骨架（剥离后正文无一超过 20 字符的非标题行）。「en 无增量」由 agent 判断后 `skip <slug> [理由]` 打标记。

prepare 的 wip 自动收尾：`work/` 里有上轮残留项时先按 wiki 最新状态分流再备新页。管线编辑认两个痕迹：管线摘要前缀（`LLM(K3.1 Pro):`，publish/republish/skip 的编辑摘要）与同步标记——循环任务（fix:translation 等）对冷页的偶发编辑不算管线编辑。分流：zh 页无新编辑（agent 未编辑成，如 API 故障）、最新编辑是其他人（prepare 后有人类编辑，含人类在管线编辑后再改——人工改动即事实上的复核）、或最新编辑是无痕迹的本账号偶发编辑 → 丢弃旧备料按最新状态重备（改动由新基线自动吸收）；含匹配同步标记（管线编辑完成但 done 未跑）→ 自动补跑 done 核验（`verify_edit`，与 cmd_done 同一实现），通过则清场，不过则保留现场响亮失败；带管线摘要却标记缺失/不匹配的怪异态保留现场、拒绝备页，留人工排查。

## agent 规则（prepare 注入）

本节由 prepare 原样注入 agent prompt（唯一事实源——cron prompt 不复制本节，改 agent 规则只改这里）。agent 只做翻译与裁决；基线比对、登录校验、编辑摘要、机翻待校对分类与同步标记全在 publish/republish 脚本内。

1. 以骨架（`{slug}.conv.txt` 内容已全量注入）为基础产出整页新源码，写入 `.cache/llm_translate/work/<slug>.new.txt`，然后 `uv run python src/tools/llm_translate.py publish <slug>` → `done <slug>`。publish 基线不通过（wiki 最新源码 ≠ prepare 时 zh 现文）即中止本轮，报告中说明即可，下 tick 自动重备吸收。done 失败按其输出修正：publish 已成功后的内容问题改 new.txt 后运行 `republish <slug>` 再 done；republish 报告发布后漂移即停止，不覆盖其他编辑。反复失败保留工作文件并在报告中说明。
2. 页首：`{{Init}}`/`{{To do}}`/`{{Tab/...}}` 等行首模板块原样保留；唯一允许的改动是清理 `{{To do}}` 参数中的翻译类标注——K3 标注段与「本页翻译结果不准确…重新翻译」「AI翻译，待校对」等翻译任务类标注段按「；」分段丢弃，清空则还原裸 `{{To do}}`；**其他参数**（如「列表格式待整理」「内容待补充」）原样保留，裸 `{{To do}}` 不动（其 `Category:待修撰` 归入是队列数据源）。
3. 正文 = 翻译后的骨架。en 侧明确的框架模板、页尾分类/语言链接、`==Navigation==` 导航区已被 prepare 剥离，不带回（分类由 Module:Init 自动打，系列导航由 Tab/* 承担）；`[[Category:机翻待校对]]` 与同步标记由 publish/republish 挂载——新源码不写分类、不写标记。页尾 zh 现文的语言链接行原样保留（不增删、不改目标）。
4. 内链已解析为 `[[zh 最终目标|原显示文字]]`：只翻译显示文字，不碰目标。解析失败的（en 有 zh 无）保留 en 原名并在报告中列出。
5. 翻译：prose 段落、参数里的英文散文值、内链显示文字、未归一的标题；引号用「」；专名用注入的已裁决译名与 wiki 通行译名（残留别名由主循环 fix:translation 兜底）。骨架里含中文的 zh 策展内容（信息框合并保留的字段等）原样不动。zh 现文有而 en 没有的原创段落：质量良好的保留，质量低下的舍弃（可从页面历史恢复），报告中说明取舍。拿不准骨架转换时对照 `{slug}.body.en.txt`（en 原文）；`{slug}.zh.txt` 仅供原创段落裁决核对。
6. 仅当 en 无增量（对照 en 全文判定，含发售日期/封面/出处等字段——zh 已是中文不代表无增量）且 zh 无英文残留时才不编辑：`skip <slug> "en 无增量"`，然后直接进报告步。
7. **未登记专名当场自行裁决并登记进 `translations.py`**（一次登记全管线复利，下轮 prepare 自动注入）。prepare 注入的「未登记专名候选」节已附 wiki 线索（zh 目标页 name_ja / zh 搜索命中摘要），ja 与 wiki 既有写法直接从线索取；候选节未覆盖到的专名按同一流程自行取证：
   - 先 grep `translations.py`（std/en/aliases）确认查无；
   - 跨语料发现：对本页待登记源名一次调用 `cd ../re0-corpus && python scripts/find_translation.py 候选1 候选2 ... --direction en:zh-CN --target-authority official`；随后对同一批源名分别运行 `--target-authority official-derived`（青文台转简）与 `--target-authority fan-translation`（民汉），青文原始繁体再使用 `--direction en:zh-TW`，三层证据不得混算。工具默认执行 prompt v2、必要的源名恢复、本地/Qwen 双路场景检索及 10/20 窗口候选并集；hosted embedding 配置缺失时失败，不退回基础路线。stdout 每行给出源名、状态、候选、当前来源范围精确计数与分资源明细，审查产物路径在 stderr；五列单元格的 `\\`、`\t`、`\r`、`\n` 反斜杠转义须先逐字解码，再交给 `count_names.py` 计数或登记，不得把转义文本当作名称本身；`no-source-hit`、歧义或空候选只表示本次未发现，不证明译名不存在，继续原有 wiki/计数流程。工具自身报错时记录错误并回退原有流程，不伪称已完成发现。发现候选只提供对齐证据，**不替代计数与裁决**，不得直接把最高计数候选登记入库；
   - 姓与名分开登记（如 蕾拉妮、阿尔奈尔 各一条），全名不另登记条目——组成词全部已登记的候选 prepare 已查重滤除，若仍遇漏网（如异序全名）同此处理；
   - 语料核验：把发现候选、wiki 写法与其他异写全部一次出齐精确计数——re0-corpus 仓库根 `python scripts/count_names.py 候选1 候选2 ...`（单趟扫 corpus/merged+ex，输出总数与分卷明细）；官方简中内部不一致按出现次数最多裁决。青文与民汉使用 find_translation 对应 scope 的 target_count 和分资源明细，不与天角混算；count_names 的官方 0 命中不代表其他来源也为 0。译名采用顺序严格为官方简体（天闻角川） > 官方繁体（青文） > 民间译名；高层有可靠候选时仍记录低层差异，但不以低层覆盖高层。全部候选零命中 → 自拟（参考表内同音节既有用字）。判「wiki 写法 ≠ 官方写法」前先确认两者是否同词——衍生简称/别名不构成冲突（如 普勒阿得斯监视塔 vs 贤者塔），同词异写才是冲突；确为冲突时 std 取官方（译名规则官方简中优先），wiki 写法记进 note 并在报告说明；
   - 登记：按 en 忽略大小写的字典序插入 `Entry(std=..., en=..., ja=..., note=...)`（空 en 置尾按 std 排序）；ja 用注入线索的 name_ja，线索没有的省略；note 写裁决依据（「官方：N 处」或「LLM 自拟，语料无据（候选 X/Y/Z 均 0）」）；
   - 别名一并自动登记：裁决中遇到的异写（wiki 旧写法、语料异写候选等）直接写进 `aliases`（只写简体，p2st 自动补繁；guard/字符类直接作为写法文本，如 `"(?<!梅)裘斯"`）；
   - 验收：`uv run pytest tests/test_translation.py -q` 全绿；每 tick 一个 commit `feat(translation): add X, Y（<页面>）`——commit 消息用 write_file 写 `scratch/_msg_<slug>.txt` 再 `git commit -F`（文件名带 slug，防止沿用旧消息文件）。官方出版覆盖滞后的条目由 re0-corpus names 管线新卷重跑兜底复审。
8. 报告：处理/跳过了哪页、zh 原创段落取舍、新登记专名（如有）。

## 内链处理

prepare 把 en 正文里的 `[[wikilink]]` 批量解析成 zh 最终目标（en 标题 → zh 同名页 → API normalized 归一 → 多跳重定向，即 transferbot 搬运 + re0_move 移动留重定向的链路），并在骨架里机械改写为 `[[zh 最终目标|原显示文字]]`——agent 只翻译显示文字，不碰目标。`#` 锚点不参与 API 查询（非法标题字符会静默落空），按裸标题解析后接回最终目标。解析失败的（en 有而 zh 无对应页，或重定向成环）保留 en 原名并在报告中列出。done 侧的白名单核验见「护栏」。

## 护栏（done 的事后机械核验，不靠 LLM 自检）

1. **标记核验**：zh 页最新编辑必须是本账号，且源码含且仅含一个同步标记、revid 与 meta 的 en_revid 一致——防止「没编辑就记完成」与标记漂移。
2. **框架与正文完整性**：真正的页首框架（Init/To do/Tab 系；Quote、Infobox 等内容模板归正文）以 prepare 时的 zh 现文为基线逐行比对，仅 To do 翻译类标注可按规则清理（核验前先从新源码摘除标记行）；语言链接尾块独立逐字比对，目标、数量与顺序均不得变化。去除同步标记、分类、语言链接和真正页首框架后必须仍有正文，空稿拒绝 done。
3. **白名单**：正文内链目标（按 页面/文件/分类/语言链接 分类）⊆ link_map ∪ 未解析名 ∪ zh 现文已有目标（文件另含骨架出现的，分类另含机翻待校对）；正文模板调用 ⊆ conv 骨架 ∪ zh 现文 ∪ nouns.txt 注入专名的模板值（`Elf = {{Elf}}` 类——注入令译文须使用，白名单必须放行）。另核验 `[[Category:机翻待校对]]` 必挂（漏挂拒绝）。
4. **失败响亮**：核验不过非零退出，工作文件保留供排查；有发布元数据时改 new.txt 后 republish 再 done，无发布元数据的 WIP 按 republish 的恢复提示处理。

## 状态与产出

- 处理状态由**条目源码末尾的同步标记**承载（见「同步标记」节）——随页面走、格式可演进。机器判定只看同步标记；编辑摘要（`LLM(K3.1 Pro): revid <en_revid>（<时长>无人类编辑，据 [[en:<源条目>]] 自动更新；待修撰 N 条占全站 P%，机翻待校对 M 条占待修撰 Q%）`，统计为预测本次编辑后的值）是人类可读的说明，也是模型型号的记录处——换模型只改摘要前缀，按摘要扫描即可重建「哪页是哪个型号翻的」清单（用于换模型后的质量分层重翻、缺陷归因）。
- `.cache/llm_translate/`（gitignored）：`queue.json`（选页队列）、`work/`（进行中的工作文件）。表外专名由 agent 当场裁决登记进 `translations.py`（见「agent 规则」节），登记历史在 git log。

## 运行形态

Hermes cron 驱动，watchdog 同款「script + agent」两段式。cron 的 script 段（profile `scripts/llm_translate_daily.py` wrapper → 仓库脚本）每 tick 依次：

1. **refresh**：queue.json 超 7 天未更新才跑（约 5 分钟纯 API，零 token；失败沿用旧队列，下 tick 重试）。
2. **prepare**：备料，stdout 注入 agent prompt。

agent 只做产出与收尾。频率与每次页数随 token 预算调整（改 cron schedule 或 prompt 循环次数），token 富余时也可手动触发（`cronjob run`）或直接在会话里走 prepare → 写 new.txt → publish → done 流程。

每页的处理信息（冷度、en 源条目、预测编辑后的积压统计）由 publish/republish 的编辑摘要承载，随修订历史落账；skip 的摘要不含统计（沿用「同步标记：理由」格式）。

## 当前限制

- en 正文里的模板调用（罕见）原样保留，由既有 jobs 的模板替换接管。
- 映射表外的 en 模板参数名原样透传进骨架，由 agent 按语义合并或丢弃；高频出现再登记进 fix:para。
- 多语言堆积拆分遇保守判据（表外标注/分册/嵌套模板）跳过，对应参数保持堆积形态留 agent/人工。
