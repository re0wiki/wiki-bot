# 模板信息架构与维护

索引在 wiki 的 `ReZero Wiki:模板`，用法见各模板 `/doc`。这里记录盘点口径、历史观测与维护约定。

## 信息分层（在哪放什么）

| 信息 | 位置 | 受众 |
|---|---|---|
| 模板用法（参数、示例） | wiki 各模板 `/doc` 子页（由 `Template:Documentation` 渲染进模板页） | wiki 编辑者 |
| 全站模板索引 | wiki `ReZero Wiki:模板` | 人类维护者 + agent 检索 |
| bot 依赖的结构约定 | `docs/wiki-structure.md`（页首、分类、导航）与 `docs/pywikibot-scripts.md`（`as-is` 作用范围） | bot 维护者/agent |
| 盘点数据与技术约定 | 本文件 | bot 维护者/agent |

模板用法以 wiki 为准，仓库不另存一套参数手册。新增模板用 `/doc`，通过 `{{Documentation}}` 在模板页展示；TemplateData 也放在 `/doc`（如 `Blur/doc`）。

## 盘点口径与快照

- `src/tools/template_inventory.py` 只读枚举 Template 空间并核对修订正文，区分顶层与子页。模板自身分类与转置时带入的分类分开看；有意带入分类的模板见下文。共享文档和 `content=` 要按实际目标和参数值核实。
- 2026-08-17 快照：221 页，顶层 49、子页 172。`Tab/*` 按前缀、`/doc` 按后缀统计，不能当成互斥分组相加。2026-07 的盘点记录为顶层模板均有文档并已归类；现状须重查。
- 引用量另查 `Page.embeddedin()`。`src/tools/recheck_template_usage.py` 只扫指定命名空间的源码，排除自身及自身 `/doc`，功能子页的调用仍计入；历史盘点列过 32 个候选，不能把该数或脚本的零命中当作全站零引用证明。删除前按 **template-usage-audit** 核实覆盖、实际展开、别名与依赖。
- 2026-07-30 的 `src/tools/template_complexity.py` 评估按解析函数数、嵌套深度与长度筛选。`Infobox character` 的罗马字、英译已交模块；保留 PortableInfobox 的声明式 XML，以兼容主题和移动端渲染。复杂度本身不是改写为 Lua 的理由。
- 收录范围、伪前缀与跨语言例外见 `docs/wiki-structure.md`；语录月表文档与导航用 `NekoQuoteDoc`，见 `docs/modules.md`。

## 角色信息框

- `name_ja` 填日文原名（汉字名填汉字本体），`name_ja_kana` 仅在汉字名时填读音。`fix:para` 将 `Kanji`、`name_ja_kanji` 归一到 `name_ja`。`Infobox character` 的罗马字由 `Kana2Romaji` 自动生成（优先用读音），不接受手填值；`fix:para` 的 `name_ja_romaji` 删行范围限于从该模板开头到字段之间不跨嵌套模板或闭合标记的匹配，不能据此清理其他信息框。
- 按站内平文式保留 `Ken'ichi`、`Oousagi`、`Kuroinu`、`Shirohitsuji` 等写法，不为追随 en 手写差异加特判。日文名含 `<br>（舊名）` 等注记时允许带入罗马字行。anime/music/bd/game/event/battle 维持手填罗马字：标题分词、助词读音和长音依赖语境。
- 图片用显式参数 `image_a/n/g/c`（m 段用 `image`），单图填文件名、多图填 `<gallery>` 块。不根据译名或文件名自动列图；保留已有 `*角色介绍图*` 文件和旧译名重定向，包括 `File:角色介绍图示例图.jpg`。

## 技术约定（实测）

- **参数名用小写蛇形英文**（如 `name_ja`、`date_ja`、`also_known_as`）。en/es 搬运旧名由 `fix:para` 归一，模板不长期保留旧名 fallback。官方繁中译名无条件记入 `name_zh_tw`，不要求与通用名不同。battle/event 的 `date` 是事件时间，不能与发售日 `date_ja` 合并。game 的 `subtitle` 与 `name_en`（英译）不同；旧 `Name_en` 不可加入忽略大小写的改名表，否则会误改 `name_en`。
- **信息框不声明 previous/next**（含 bd）。系列跳转用 `Tab/*`，`fix:para` 只清除信息框的直接行首参数，`name_ja_romaji` 只在 `Infobox character` 清除。按活动源码核对完整值，连同值内多行链接和嵌套模板删除，遇同行下一参数或外层 `}}` 即停；整行删除兼容 CRLF 和文件末尾无换行。覆盖、活链接中的自身条目和拆分对应须分别验证，流程见 **series-nav-sync**。
- `fix:navbox` 只按页级模板调用的名称清理导航，不根据参数、注释或示例里的关键词判断。删参或删模板的范围不明确时，保留原文人工核对。
- **书目参数按语言分列**：`Infobox book` 使用 `pages_*` / `date_*` / `isbn_*`。`fix:para` 按源码形态而非模板名判断：在可匹配的模板中，`*_ja` 的 `<br>` 分段必须都带已知语言括注，归一后含 `ja` 且语言不重复。已有目标参数时保留人工值；日期段可转成 ISO 格式。`JP`/`Japenese`/`Potuguese` 等写法由 `user-fixes.py` 的 `CRAM_LANGS` 归并；该表与 `Module:Infobox book` 的 `languages` 要同步维护。
- **参数改名**：先按大小写区分旧名与合法同名字段，再检查 `nocase` 的实际命中、嵌套表格、空值、同行闭合和不在任务范围的调用。`fix:para` 用 `generator_more`，不含 User 等空间；其标签例外为 `keep` 和 `interwiki`，并不默认跳过 `<pre>` 或 `<nowiki>`。
  1. 取样本页渲染基线，必要时给模板准备临时「新名 source + `<default>{{{旧名|}}}</default>`」过渡；模板改动也需获准。
  2. 用 `uv run python main.py fix:para -s` 审查整批 diff，确认范围后才正式执行。验证删行只影响目标参数，尤其是空值的下一行和文末。
  3. 复扫真实调用与范围外页面，另核模板体、`/doc` 示例和 TemplateData 键。确认调用方已迁完再移除 fallback，同步文档，复查残留与渲染等价。对比时只归一预期的 `data-source` 改名、无关注释和随机 tab id。
- **防分类泄漏靠 `<onlyinclude>`**：把模板体包在 `<onlyinclude>` 里后，标签之外的 `[[Category:...]]`（即使没放 `<noinclude>`）不会被引用页继承。Infobox 系、`Blur` 等都是这个写法。给模板加自身分类时，放 `<noinclude>` 或 onlyinclude 之外均可，但放 onlyinclude **里面**就会泄漏到每个引用页。
- **含 `<ref>` 的模板**：不要把生成脚注的模板再嵌进 `<ref>`。2026-07-29 的 `Ringa` 案例出现过嵌套脚注错误，现用 `{{Tooltip}}` 呈现注记。`<onlyinclude>` 管转置，`as-is` 只保护启用 `keep` 的路径；二者组合也不能保证 `noreferences` 不追加注释段。新模板要分别检查自身源码、实际调用页渲染和任务模拟结果。
- **有意给引用页加分类的模板**（设计如此，勿当 bug「修」掉）：

| 模板 | 给引用页加的分类 |
|---|---|
| `To do` | 待修撰 |
| `Infobox anime` | 剧集（仅主命名空间） |
| `Infobox bd` | 圆盘（仅主命名空间） |
| `Infobox battle` | 战役（经 `T category`） |
| `Infobox event` | 事件（分类在 onlyinclude 内，不限命名空间） |
| `Seirei or Elf` / `Yousei or Elf` | 需复核译名 |
| `Soft redirect` | 软重定向（onlyinclude 内） |
| `Ruby` 系（Ruby、Ruby-ja、Ruby-zh-ja） | Ruby transclusions with too many parameters（异常追踪） |
| `Category redirect` | 已重定向的分类、尚未清空的已重定向分类 |

- **`{{!}}`、`{{=}}` 是 MediaWiki 内置 magic word**，常规写法不转置同名模板。2026-07-28 `action=parse&prop=templates` 复核：图库中 `#tag:tabber` 参数里的 `{{!}}` 不是模板引用，不能据此推断 `embeddedin` 漏报 `#tag` 内的调用。grep 命中也可能只是语法；反之，按本名 grep 会漏掉别名与动态调用。
- **嵌套 tabber 的正确写法**（参考 `角色:爱蜜莉雅/图库`）：外层字面 `<tabber>`，内层 `{{#tag:tabber|...}}`，内层内容里深度 0（不在 `{{}}`/`[[]]` 内）的 `|` 全部转义为 `{{!}}`——所以分隔符写作 `{{!}}-{{!}}`，表格的 `{|`、`|-` 同样要转。字面嵌套两层 `<tabber>` 会让内层被转义成纯文本；模板 transclusion 时内层 tabber 能工作是因为「先展开模板再解析标签」的时序——2026-07-28 Portal 链内联首页时实测证实。
- **内联边界**：首页内容直接编辑首页。单个使用页也不等于应内联：同页重复使用的组件（`Copy`、`T/piece`）与体系族成员（`Tab/*`）保留抽象。新搬运页若带回没有 zh 对应的模板（如 `Web Novel Chapter List`），在新搬运待整理队列中核实。
- **元模板分类**：`Category:元模板` 用于被其他模板调用、不直接用于文章的模板。预填参数调用（`Tab/LN` 调 `Tab`）与组件调用（`T` 调 `T/piece`）都是转置，不据此区分「派生」与「组成」。
- **Tab 挂载惯例**（系列覆盖核对用 `src/tools/series_nav_audit.py` 和 **series-nav-sync**；页面布局须另按以下惯例核实）：
  - **每页只挂自己系列的一个 tab**，位置在 `{{To do}}` 行之后。跨章/跨季导航链接不算应挂——`Tab/Anime S2` 季行链接 `动画:第一季`，但该页只挂 `Tab/Anime S1`。
  - **漫画 Chapter/Volume** 按章使用双块 Tab。块 0 是章导航（粗体标记本章），块 1 是本章各话或各卷列表，只有块 1 的目标应挂该 Tab。单块 Tab（如 Synopsis）按本块内容链接核对。
  - **动画**：季页与集页共用该季双块 Tab；季行链接季条目，当前季格写 `[[动画:第一季|'''第一季''']]`，在集页是可跳转的粗体链接，在季页按自链接渲染。`/Neko` 镜像指向相应 `/猫语`，只列已有猫语页；无 To do 时挂在 Init 之后。
  - **Module/MediaWiki 页的 tab 挂在其 `/doc` 页**（Module 命名空间不渲染 wikitext，Gadget CSS 同理）——审计时这些是误报。
  - `allpages(prefix="Tab/")` 返回的标题已含 `Tab/`，核对标题和存在性后再读正文。检查应挂页时排除注释占位；区分冒号内联的 `[[:分类:X]]`（导航）和裸 `[[Category:X]]`（归类）。`Tab/Content` 的分类矩阵在 `{{Tab}}` 块外，先归一链接目标再比对。缺页先核实原因，不按红链自动建页。
- **模板的归类入口可能在其 `/doc` 子页**：`T`、`T/piece` 的分类是 `/doc` 里 `<includeonly>[[Category:...]]</includeonly>` 经 `{{Documentation}}` 注入的，模板本体 wikitext 里搜不到。改挂后核对登记分类；若尚未刷新，按批准范围用 `page.purge(forcelinkupdate=True)` 触发重解析，再回读。
- **文档盒也可能挂在 `Tab/*` 导航子页上**（2026-07-29 QUOTE 批实测）：`Tab/Quote` 曾用 `{{Documentation|Quote/doc}}` 给 QUOTE/Quote/Quote/main 三个页面共享渲染 Quote/doc。给模板挂 `{{Documentation}}` 前先在模板页 parse 确认现有文档盒来源，否则双盒；摘共享调用后须在被波及的其余模板体上补偿挂载。同类案例（2026-08-03）：`Documentation` 自身**不需要也不能**自挂——其 chrome 机制（`{{{{{1|{{FULLPAGENAME}}/doc}}}}}`）在自身页面上本就会渲染自己的 /doc，曾误当「缺 {{Documentation}} 调用」补挂导致文档盒重复显示，当日回退。即「顶层模板缺 {{Documentation}} 调用」的检查对 Documentation 这个渲染器本身是误报。
- **模板索引与功能分类对齐**：`ReZero Wiki:模板` 按功能分类树分节。出现冲突时修正功能上不符的一侧，如 `Kana2Romaji` 属注音，`Seirei or Elf` / `Yousei or Elf` 属字词转换，追踪复核只是副作用。删模板时同步核对索引、分类和导航；空分类列入清单，核对实际用途与授权后再处置。
- **文档写作**：用简体中文，结构 `;说明` / `;语法` / `;示例` + TemplateData。对照模板体核对参数次序、必填项与示例，包括 `BV` 的必填参数和 `Module:Bili` 的 av 兼容分支（如 `设定集、画集:Art Works Re:BOX`）。
- 字面 wikitext 包 `<nowiki>`：`<code>` 不阻止语言转换或链接解析。删除无信息量的空 `-{}-` 示例，不动模板功能性转换规则。链到模板写 `{{T|模板名}}`；对比 HTML 时先还原 `&#123;` 等实体。
- **源码搜索**：本站不能依赖 `insource:`，见 `docs/wiki-search.md`。CSS 引用用 `src/tools/check_css_imports.py` 定向查，再按需核 JS 等其他入口。
- **调用带标题 assert 模块的模板，invoke 必须包 `<includeonly>`**（2026-08-15 `Template:NekoQuoteDoc` 实证）：模板页自身会渲染自身代码——若被调模块对页面标题有断言（如 NekoQuoteDoc 限 `NekoQuote/YYYY-MM`），模板页与其 /doc 会被报「有脚本错误的页面」。修复 = invoke 包 includeonly + 文档里提及模板名处一律 nowiki（漏包一处 doc 里的 `{{NekoQuoteDoc}}` 同样触发）。
- **/doc 里以字面词讨论译名目标词时必须加 as-is 保护**（2026-08-23 实证）：fix:translation 的生成器含 template 命名空间，会归一 /doc 正文里被规则命中的字面词（`妖精`→`{{Yousei or Elf}}`、`精灵`→`{{Seirei or Elf}}`、`凛果`/`苹果`→`{{Ringa}}` 等），把叙述文字改成自指句并引入真实 transclusion——占位模板（`Seirei or Elf`/`Yousei or Elf`）的 includeonly 分类（仅豁免 ns2）会把引用它的文档页归入 `需复核译名`，污染追踪分类。写法：正文中被命中的字面词逐个包 `<!--as-is-->` 对；**templatedata 的 description 在本站渲染为转义纯文本**（模板不展开、HTML 注释原样显示，实测），故注释不能写进 JSON 字符串——含触发词时把整个 `<templatedata>` 块包进 as-is 对。`<pre>` 渲染时不展开模板，不代表 bot 跳过其中的源码；需保留的字面词仍要按实际规则保护。
- **繁简扫描的已知有意例外**（2026-08-03 三轮复查实证，复扫勿再报）：`Infobox character` 的 `<label>髮色</label>` 与 `國語（臺灣）` 是**有意繁体**（源码注释「使用繁體，原因：轉換錯誤」——简体「发色」在繁体模式会被错转成「發色」，直接写繁体让 langconv 反向归一）；`加护` 体的 `{{R|加护||加護|Kago}}` 繁体是 R 的繁体写法参数；`Quote/doc` 命中的繁体字是 Fate 召唤咒文**日语文本**（`素に銀と鉄`）。静态繁简扫描的其余误报类：三花括号参数（`{{{EQ|}}}` 会被粗正则看成模板调用 `{{EQ}}`）、`{{{2<includeonly>|</includeonly>}}}` 技巧、`除` 等繁简同形字。
- **`{{Documentation}}` 放入已有 `<noinclude>` 内部**。两个独立 noinclude 之间的换行会被转置，行内模板正文与其后 `<noinclude>` 之间的换行也可能多出空格（如 `（{{Seirei}}）族` 变成 `（精灵 ）族`）。`<onlyinclude>` 之外的换行不转置，块级模板也未必受影响；先在实际调用场景用 `action=parse` 确认。
