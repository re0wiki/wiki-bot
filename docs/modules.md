# Module（Lua）审查

## NekoQuote 月表与文档

- `Module:NekoQuote/YYYY-MM` 存语录，已发布月表是重建基线的来源。`{{Q}}` 调用主模块，检索来源、中日文提问和回答；`table=YYYY-MM` 限定单月（也只能筛选该枚举集合内的月份）。`src/nekoquote/build.py` 的 `MAIN` 与 `bootstrap` 从 2010-01 枚举到当前 JST 月（与 `is_enumerable_month` 判据一致），`pcall(require, …)` 跳过未建月表。若从条目推算出的月份越界，构建时保留在原合法月并列出待核。基线源月越界时拒绝构建；产物或迁移目标越界时拒绝部署。加载出错也可能被跳过，空结果不能证明该月没有数据。
- 未来月份不预建空表，该月首条语录部署时创建月表和 `/doc`。主模块 `/doc` 用 `{{#invoke:NekoQuoteDoc|nav}}`，月表 `/doc` 用 `{{NekoQuoteDoc}}`。导航由 `Module:NekoQuoteDoc` 生成，当年只显示截至当前 UTC 月的月签，往年显示全年。部署、人工修订后的本地回写与验证见 **nekoquote-incremental**。
- 查询输出须经 `frame:preprocess`，否则 `<ref>` 会显示成字面文本，模板也不展开。验证查询时既看命中条目，也看脚注、模板和空结果分类。

## 模块维护与渲染验证

Scribunto 自动在代码上方渲染模块的 `/doc`，不靠 `{{Documentation}}`。功能模块文档参照 `Module:Kana2Romaji/doc`：导航模板首行（没有对应 Tab 则省略），正文用 `;` 定义列表。`-{...}-`、`[[en:...]]` 等字面示例用 `<nowiki>`，分类链接加前导冒号。`Dev:` 是 `require` 前缀，不是链接前缀；链接写 `[[w:c:dev:Module:Arguments|Dev:Arguments]]`。

- 对照 `action=parse` 时固定输入、页面标题、版本和语言环境。确认实际展开的是待比较的模块版本，再归一 PortableInfobox 每次生成的 `pi-tab-<哈希>-N` / `pi-tabpanel-<哈希>-N`（仅对这些 ID 用 `re.sub(r"pi-tab(panel)?-[0-9a-f]+-", r"pi-tab\1-", html)`）。保留正文、链接和警告的差异。
- 解析缓存可能陈旧；连续两次结果相同不能证明基线新鲜。优先在允许的沙盒对照，必要时按批准范围刷新缓存并重取。不要为取基线擅自回退线上模块。
- **post-expand include size 按整页聚合**。2026-08 语录实测：同页多次调用合计超过 2 MB 时出现 `template omitted, post-expand include size too large`，拆成同页多个调用无效。相同样本裸 `#invoke` 为 22.6 KB，经一、两层模板为 45.2、67.8 KB。接近上限时查实际展开量，优先分页或减少包装；样本倍数不是所有模板的通式。

## 引用与依赖

- `Page.embeddedin()` 查当前转置，不能替代依赖核查。按相关命名空间扫 `#invoke:` 和模块间 `require`，核对别名、动态拼接、文档调用与实际展开。注意间接入口，如 `{{Init}}` 对 Title、Tab 的依赖，`{{R}}`、`{{BV}}` 对 Auto ruby、Bili 的调用。`Module:Sandbox` 即使零引用也按沙盒惯例保留。
- `src/tools/dump_modules.py` 按标题核对修订和正文，排除 `/doc`。按 `logs/modules/manifest.json` 的 `modules` 映射定位文件，不按标题猜文件名。核对清单、抓取失败和空内容；快照或[站内搜索](wiki-search.md)零命中不能证明没有依赖。
- 变更内容另存，整批就绪后原子替换清单，再清理过期的顶层 `.lua`。中断时以清单为准，重跑可清理孤立文件；`logs/modules/new/` 等子目录及非 `.lua` 文件保留。

## 维护约定

- `Init.display_title` 的多变体 `-{T|...}-` 写法不因看似冗余就改动；大范围模板依赖要先验证各变体回退与重渲染影响。`Module:Title` 的 `prefixes` 与 `user-fixes.py` 的 `PSEUDO_PREFIXES` 手工同步，子页后缀另见 `docs/wiki-structure.md`。
- `Module:Kana2Romaji/doc` 是罗马字规则入口。角色信息框按站内平文式生成，不逐页跟随 en 手写差异：ん 在 b/p/m 前同化为 m、促音 chi→tch、长音符用 macron。`name_ja` 填原文，汉字名另填 `name_ja_kana` 读音，不手填 `name_ja_romaji`。其他信息框和删行范围见 `docs/templates.md`。
- `MONO_LIST` 只收单字符，双字形式（如 ウィ、ウェ、ウォ、トゥ、ドゥ）放 `DI_LIST`。保留 `メィ→mei`、`リィ→ri`：`メィリィ·ポートルート` 去掉特判会残留小假名；罗马字 `Meiri` 与英文名 `Meili` 属不同字段。核对 en 时注意内联模板参数和合并角色页，不能把多行 Kanji 按行号强行配对。
