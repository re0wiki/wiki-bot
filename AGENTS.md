# AGENTS.md — wiki-bot

Re:Zero Fandom Wiki（<https://rezero.fandom.com/zh>）的维护机器人，基于 Pywikibot。
主要工作：把英文站内容同步到中文站，并对中文站做译名/格式规范化。

## 知识归处

- 在本仓库或 wiki 上验证的知识随 git 提交。`docs/` 存放项目数据、行为约定、决策、实测和代码直接读取的文档；`.agents/skills/` 按任务组织操作步骤、判断顺序和验收方法，引用依据，不重复维护。
- 项目经验（含 pywikibot、Fandom 和 Cloudflare）不复制到 profile skill 或全局记忆。跨仓库流程只在 profile 里保留通用方法和入口。
- 项目技能由主 agent 用文件工具维护，不用 `skill_manage`；只有记忆和技能工具的后台审查跳过仓库知识。新 clone 的技能信任步骤见 `README.md`；未索引时直接读 `.agents/skills/<名称>/SKILL.md`。
- 文档写现行规则、原因和不变量。仓库变更查 git；外部系统实测与 wiki 侧决策可留日期。跨任务待办归 `docs/todo.md`，完成后只留仍有用的结论。

## 环境与验证

- 在仓库根用 `uv run python …`，不依赖 PATH 上的解释器。pywikibot 从仓库根发现 `user-config.py`。
- 主仓只长期保留 `main`。日常改动在 `main` 上验证并提交；大规模重构、实验性功能和高风险改动从 `main` 开临时分支，走 PR，CI 通过后再合并。主仓和子模块均由用户推送。
- `pwb/` 是定制 fork 子模块，行为清单见 `docs/pywikibot-fork.md`。更新前加载 **pywikibot-update**。
- 离线验证：`uv run pytest tests/`、`uv run ruff check`、`uv run ruff format --check`、`uv run ty check`。检查范围含 `src/oneoff/`，不要手动扩大到 `pwb/`、`logs/`。新增带 shebang 的脚本注意 Linux 可执行位（Windows 可用 `git update-index --chmod=+x`）。
- `user-password.py` 与 `secrets.json` 由程序自行加载，勿读、勿打印、勿提交。

## 架构地图

- 自有代码统一放 `src/`，不增加顶层目录。多模块功能放 `src/<feature>/`，常驻工具放 `src/tools/`，只保留仍需复跑的专项检查在 `src/oneoff/`，已完成迁移由 Git 留档。工具导入和 `--help` 不访问站点、不读写运行状态；测试写入必须显式选择。`src/scripts/` 只放 pwb 按名查找的 `re0_*` 入口，`user_script_paths` 不递归。
- `scratch/` 放临时探索脚本和一次性产物；`logs/` 只放可再生成的输出；`.cache/` 放跨运行状态、队列和昂贵缓存。状态路径是接口，迁移须保证断点连续。代码不放后两者，文档不依赖本地临时产物。
- `uv run python main.py -h` 列任务。运行任务默认会写入 wiki。用稳定任务名指定顺序，失败即停；**不指定任务会无限循环**，单项失败继续本轮。失败清单与完整检查报告分开刷新，见 `docs/maintenance-reports.md`；排查用法错误还要看输出。
- 标准批量操作（移动、模板替换、分类调整等）的现成脚本及参数见 `docs/pywikibot-scripts.md`。干跑明确指定已核验的任务。`-s` 下 `nekoquote` 整项跳过；其他任务的裸请求和独立子进程也须单独核实模拟边界。
- 巡查与翻译的 cron 入口见 `README.md`，排期和投递目标以任务配置为准。巡查按脚本注入的 `docs/recent-changes.md` 执行。
- 翻译管线的正常 tick 按 `prepare` 注入的规则执行。隔离项保留现场，不自行重排或手删工作文件；人工恢复见 `docs/llm-translation.md`。管线内的自主登记权限不外推至普通核查。

## wiki 侧结构（zh 站）

- 处理 `User:IchiSanNi/reports` 或 `Category:新搬运待整理` 用 **maintenance-review**。按审过的修订出队，不手改自动报告。
- 前缀、页首、子页、跨语言链接、分类和导航见 `docs/wiki-structure.md`。伪命名空间清单以 `user-fixes.py` 的 `PSEUDO_PREFIXES` 为准。图库摘掉源码中的 en 链接即退出同步；受管分类改映射，不手改成员行。
- 模板和 Lua 约定见 `docs/templates.md`、`docs/modules.md`。删模板前加载 **template-usage-audit**；系列 Tab 维护用 **series-nav-sync**。实际显示的红链用 `src/tools/redlinks_audit.py`（仅 ns 0/4/10/14 的非重定向页），源码检索限制见 `docs/wiki-search.md`。
- 语录用 **nekoquote-incremental**。人工改动 wiki 月表后，先确认没有未完成的跨月迁移，再按技能回写。完整重放成功后才继续同步。

## 读写 wiki

- **红线**：写入测试只允许在 zh 站的测试页面——`User:IchiSanNi` 的所有子页面，或任意命名空间的 `Sandbox`/`沙盒` 页及其子页面；正式批量写入需用户明确指示；**绝不写 zh 以外的语言站**。
- **门规**：读写 re0 wiki 或编写任何 wiki 交互代码前（含临时脚本和裸 API）加载 **wiki-access**。
- `user-config.py` 只给 zh 配账号，外站匿名读，避免会话互踢。保持 `minthrottle >= 0.25`、`put_throttle >= 2` 和轮间休眠；限速实测见 `docs/cloudflare-429.md`，恢复验证见 **wiki-access**「会话与限速」。批量写前干跑审查，获准后按实际目标回读验证。

## GitHub Issues

- **译名提案**：按 `.github/ISSUE_TEMPLATE/` 选表单。从改动起草时核对 `translations.py` 在指定范围的实际差异。用新旧写法查重，追溯误引或子串误替换的旧提案。独立改名分开提，同一模式可合并列明细。先交草稿，缺图标待补，复用附件先核原图；发布另需授权。
- **拒绝**：先拟关闭理由。维护者明确确认按该理由关闭后，重查目标议题，添加 `wontfix`，用 `gh issue close` 附已确认的理由关闭。回读标签、评论与关闭状态；部分成功时只补尚缺的步骤。
- **采纳**：复核修复差异并通过离线验证后，在解决问题的提交中逐项写 `Close #N`，由维护者推送。等提交进入默认分支后自动关闭，不手动关。合入后回读议题状态再报告关闭结果。

## 译名维护工作流

普通译名核查、拟名和翻译管线共用[译名取证](docs/llm-translation.md#译名取证)。缺名时先用 `re0-corpus` 的 `find_translation.py` 查候选，优先日文原名，整名查不到再拆词。普通核查只取证，不继承管线的登记和发布权限。

1. `ReZero Wiki:译名表` 说明选取规则、提议方式与术语模板用法，链接项目译名表，不另列现用译名。按采用名称的版本判定优先级，中文版采用的英文名也算该版用名。查用例看条目标题、信息框和正文；`/部分译名版本整合` 仅供考据。翻译管线缺名裁决按其专项规则。译名提议走 GitHub Issues，不手工全站替换或移动。
2. 译名数据唯一来源是 `translations.py` 的 `ENTRIES`，字段与排序见文件头。姓与名分记，不同日文真名、旧名、称呼不互转。
3. 异写与防误伤条件写入 `aliases`，用 wiki 源码验证正反例。官方语料零命中不能证明保护条件多余。模板结构替换归 `user-fixes.py` 的 `translation_manual`。
4. 正文不改纯繁简差异。会命中别名的纯汉字日文引文用 `<!--as-is-->…<!--/as-is-->` 成对保护。标题归一为简体，碰撞留人工处理；无有效扩展名的视频文件页不改名。
5. 提交信息 `feat(translation): add X` / `fix(translation): 旧 -> 新`。批量上线按 **wiki-access**「译名批次对账」干跑审查，获准后执行、复跑并逐页对账。

## 新增自动化：进 fix 表还是单建脚本

只有同时满足以下条件才进 `user-fixes.py` 的常驻 replace 任务：

- 只依赖当前页源码的纯变换；需要 API、其他页面、跨运行状态、移动、上传或审计报告则单建脚本。
- 规则幂等且由构造避免误判，拿不准就留人工。无作用域的字符串替换先查全站文件名等命中面，避免破坏 `[[File:…]]` 链接。
- 新搬运页会持续受益；一次性清理按用途归档或放临时目录。

删参时核对 diff：只删目标参数，保留相邻参数、模板闭合符和保护区。边界不明不删。
