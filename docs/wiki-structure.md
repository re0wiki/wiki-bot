# wiki 侧结构（zh 站）

## 标题、收录与搬运

- 伪命名空间是主空间的标题前缀，不是自定义 namespace。清单以 `user-fixes.py` 的 `PSEUDO_PREFIXES` 为准；改动须同步 wiki `Module:Title` 的 `prefixes` 和 `Template:Tab/Content` 矩阵。`Module:Init` 按简体前缀归类，繁体前缀不能替代简体登记。审计用 `src/tools/scan_title_prefixes.py`。
- 收录范围原则上跟随 en（2026-08-09 决策），不因其他语言站收录就增设前缀。声优、制作人员等站外资料优先链中文维基百科，其次英文、日文；`[[wikipedia:zh:X|…]]` 经英文维基百科跳转到中文条目。`特典:`、`存档:` 不作现役前缀。zh 原创例外见下文。
- `src/scripts/re0_transferbot.py` 比对 en 主空间非重定向标题与 zh 主空间全部标题。zh 同名重定向也算存在；缺失标题若已有 zh 正文通过源码 `[[en:X]]` 声明对应，则建指向该正文的重定向，不重复搬运。新搬正文剥掉匹配的 en 分类行，加入页首、来源链接和 `[[Category:新搬运待整理]]`。后者是人工整理队列，处理后摘除。
- 改前缀走 bot 移动，不手工替换全站。`src/scripts/re0_move.py` 的 `TITLE_PATTERNS` 管卷、话和子页等整题模式；译名规则归一标题。无前缀的非子页可按 en 登记分类归位，`classify_prefix` 遇消歧义或多命中跳过。目标已存在时留给人工合并。移动通常留重定向，核对联动子页；退役子页另见下文。

## 页首与图库

- 页首顺序：`{{Init}}` → `{{To do}}`（适用时）→ `{{Tab/...}}`（适用时）→ 正文。`Init` 初始化分类与 Tab；`To do` 带入 `Category:待修撰`，不等于未翻译。自动同步的 `/图库` 和查询生成的 `/猫语` 不挂 `To do`。
- `src/scripts/re0_gallery.py` 从 zh **源码**解析 `[[en:...]]`，不用 `iterlanglinks`。**摘掉 en 链接即退出图库同步**。例如沃尔夫的图库保留专属内容，不跟随 en 合并页的图库。
- 常规按顺序替换 `<gallery>`。数量不一致时，仅在双方各有一个字面 `<tabber>` 块时才尝试整体替换该块，复核仍不一致则跳过；不会整页照抄。之后另做 cosmetic 规范化，核对 diff 时注意区分。
- 系列导航用 `Tab/*` 与 `{{Tab}}`，增补与合并、拆分按 **series-nav-sync** 审计。信息框用 `Infobox X`（X 小写英文），搬运映射见 `src/jobs/jobs.py` 的 `_template_replacements`。模板索引在 `ReZero Wiki:模板`，注音可查 `Ruby-zh-ja`、`R`、`Ruby-ja`，页首引语与语音见 `QUOTE`。参数与文档约定见 `docs/templates.md`。

## 站点导航

- `MediaWiki:Wiki-navigation` 用 `{{#invoke:Wiki-navigation|main}}`。`Module:Wiki-navigation` 通过 `mw.title.getContent` 读取 `Project:Wiki-navigation`，只处理 `*` 行，层级加 3、词干剥 `[]`、裸词干补 `|`。维护源页，无需再跑编译脚本。
- 2026-08-16 实测：消息登记了对源页的依赖，但模块返回值不会二次展开模板，源页要直接写展开后的内容。验收先核对源页和展开结果，再登录查看实际导航；匿名视图可能仍是旧缓存。
- **导航简繁转换（Custom-nav- 消息）**：导航显示文本一律写成 `[[目标|Custom-nav-<英文 key>]]`（裸标签直接 `Custom-nav-<英文 key>`），显示值按**界面语言（uselang，与 ?variant= 无关——variant 只转页面正文）**取 `MediaWiki:Custom-nav-<key>/zh-hans` / `/zh-hant`；缺 hant 时自动 fallback 到 hans 内容（2026-08-16 实测）。约定：hans 值**不包**保护标记——fix:translation 的 generator_more 含 mediawiki 命名空间，译名归一会自动修正；hant 值包 `<!--as-is-->…<!--/as-is-->` 注释对，防止触发别名替换，由繁体使用者维护。key 惯例取 en 站条目名（结构性标签拟名），`/ `需消毒为 ` - `（否则被子页化）。导航片段缓存独立于页面缓存：purge 消息页或内容页都不立即刷新（实测），等其 TTL 自愈。写法约定同步在 Project:Wiki-navigation 页首「简繁转换」节。

## 子页与跨语言链接

- 新增后缀须同步 `Module:Title` 的 `suffixes`（Init 分类与 Tab 探测）和 `Template:Tab/Content` 前缀×后缀矩阵的对应行。涉及搬运标题时也核对 `re0_move` 的后缀映射。`/Synopsis`、`/Relationships`、`/Image Gallery` 分别对应 `/梗概`、`/关系`、`/图库`。
- 翻译子页只对应 en 实有子页，不用 `[[en:X#章节]]` 把多页指向一个 en 条目。角色生平留在主页面「经历」章节；`History` 在术语页译作「历史」，章节名映射见 `user-fixes.py`。Tab 通过 `mw.title.exists` 探测子页，重定向也算存在。退役子页留重定向会造成指回主页面的页签，应先核对链入与删除授权。
- en 合并、拆分一般跟随；已有更完整的 zh 原创内容可保留。沃尔夫与其图库不挂 en 链接（en 并入 Salum Pristis）；璞可、沃尔夫的游戏剧情梗概是原创例外。`/猫语`、`/改动`、`鼠色猫语录` 不要求补 en 对照。
- `/攻略` 指玩法数值数据（如 `游戏:INFINITY/攻略`），不是剧情路线。`游戏:Lost in Memories/梗概` 合并 en `/Synopsis` 和 `/Routes`，只链 `/Synopsis`；不为这个例外增加后缀。
- 语言链接只加到最终正文页，按语言码字母序并入页尾块；子站清单见 `families/re0_family.py`。改语言范围时核对脚本内的语言码匹配，如 `re0_category.LANGLINK_LINE_RE`。
- 只读审计 `src/tools/audit_langlinks.py`：en 非重定向页 → zh 同名页 → 最终目标，与 zh 源码首个匹配的 `[[en:...]]` 双向比对，不用派生 `langlinks` 表。两侧都先列标题再核对修订正文；注释、nowiki 等禁用区和行内冒号链接不作声明。报告另列错链、重复声明、重定向链和未解析目标；双向统计可能重叠。2026-08-08 复核的 1852 个 en 正文页中，1850 个一致；首页的空目标 `[[en:]]` 不被正则识别，另一个例外是上述合并页。新结果须重新核实，不把历史例外当作通用豁免。

## 跨站分类同步

`category` 任务运行 `src/scripts/re0_category.py`。它读取 zh 主空间非重定向页的源码、版本和登记分类（`prop=categories`），按源码首个匹配的 en 链接查询 en 最终目标的登记分类。源码里没有分类行不代表没有分类，信息框等模板也能带入分类。 两站的属性续页都要合并完再判定；缺响应页、游标重复或修订矛盾时停止，不能把未取全的分类当空集合。

### 映射、排除与冲突

- 映射权威是 zh `Category:<中文名>` 上的 `[[en:Category:X]]`。zh 的 `Category:X`（en 名）用 `{{Category redirect|<中文名>}}` 做读者跳转和交叉校验。分类重定向只保留 en 同名软重定向；硬重定向、非 en 名软重定向另核链入和删除授权。
- 单页声称多个 en 分类、同一 en 分类被多页声称或软重定向指向不一致，均视为冲突。**en 分类列表中含冲突项的页面整轮不改**。未映射、冲突、缺失或孤立的软重定向提示见 `User:IchiSanNi/cat_sync`，报告内容有变才更新。修好映射后下轮重新计算。
- 不同步项：en 名分类页挂 `[[Category:自动清空分类]]`，或属于脚本内 `TRACKING_CATEGORIES`（再生成依据见脚本）。排除优先于映射，残留的相应分类行会被清理。即使语义不是一对一（如 `图库` ↔ `Image Gallery`），仍可为读者保留跨语言链接。

### 页面改写边界

- 受管名称为有效映射的键与值。**不要手工增删受管成员行**。任务按映射重算、去重并清除排除项，匹配独占一行的分类声明；`[[:Category:X]]` 是内联链接。`fix:translation` 跳过分类链接与 `{{Category redirect}}`，避免与同步任务互相覆盖。
- **没有匹配的 en 链接**时按空分类列表计算，仍可删除受管行和排除行。**有链接但 en 页明确缺失**时警告并跳过整页。不要靠摘链保留受管分类。
- Init 覆盖集从 wiki 的 `Module:Title`、`Module:Init` 解析，命中时不补源码行，只检查登记分类，缺失进报告的「Init 覆盖缺失」。`category` 早于 `move`，新页可能在归位前短暂出现，持续缺失再排查。其余分类用「已登记集合 − 源码分类集合」估算模板带入项，不额外写这些行。
- 保存成员页绑定快照 `baserevid` 并禁止新建；编辑冲突时重读 zh 源码、版本和登记分类，重算一次。zh 分类改名要同步处理中文分类页、en 名软重定向目标和原名残留；旧名移出受管集合后不能指望任务自动清掉。
- `category` 不改既有非受管、非排除行（如新搬运待整理、机翻待校对和人工分类），也不能替其他任务恢复已丢的这些行。搬运与翻译不引入 en 分类行；翻译按原 zh 源码恢复分类，规则见 `docs/llm-translation.md`。

### 分类树

分类页挂父由人工维护，不把 en 的整条祖先链抄到成员页。以 en 树和主题为参照，翻译已映射父节点，排除根 `Browse`，保留多父，无映射父时回退 `内容分类`。按 is-a 关系判断：成员整体可归入父类（容许少数例外）才挂父，仅相关则在正文互链。不要按当前成员类型占比推断主题。

复查时另看成员闭包（含间接成员）：全为同一类型的分类应直接或间接挂在对应「X分类」元节点下；成员构成变动后重新判断。Init 前缀分类属页面类型树，不与内容树互挂。

## 状态页与其他入口

`User:IchiSanNi/jobs` 手工维护，与 `src/jobs/jobs.py` 的任务对应，不是运行监控。用粗体任务名和一句话描述，不列命令行或「最后检查于」。

译名维护见 `AGENTS.md`；`as-is` 的适用范围见 `docs/pywikibot-scripts.md`，fork 实现见 **pywikibot-update**。
