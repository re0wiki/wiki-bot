# AGENTS.md — wiki-bot

Re:Zero Fandom Wiki（<https://rezero.fandom.com/zh>）的维护机器人，基于 Pywikibot。
主要工作：把英文站内容同步到中文站，并对中文站做译名/格式规范化。

## 知识归处

- 在本仓库或 wiki 上验证的知识随 git 提交：数据、决策、实测与代码消费的文档归 `docs/`，流程归 `.agents/skills/`。即使是看似通用的 pywikibot、Fandom 或 Cloudflare 经验，也不复制到 profile skill 或全局记忆。跨仓库流程只在 profile 里保留通用方法和入口。
- 项目技能由主 agent 用文件工具维护，不用 `skill_manage`；只有记忆和技能工具的后台审查跳过仓库知识。新 clone 的技能信任步骤见 `README.md`；未索引时直接读 `.agents/skills/<名称>/SKILL.md`。
- 文档写现行规则、原因和不变量。仓库变更查 git；外部系统实测与 wiki 侧决策可留日期。跨任务待办归 `docs/todo.md`，完成后只留仍有用的结论。

## 环境与验证

- 递归克隆后 `uv sync`，在仓库根用 `uv run python …`，不依赖 PATH 上的解释器。Python 约束、依赖与检查范围见 `pyproject.toml`，解释器选择见 `.python-version`。根目录也是 pywikibot 发现 `user-config.py` 的入口。
- `pwb/` 是定制 fork 的 submodule，gitlink 锁版本，uv 按路径 editable 安装。保留 ty 的 `./pwb` extra-path（静态解析需要）。更新前加载 **pywikibot-update**，按技能清单核对定制行为，提交信息 `chore: update pywikibot`；push 由用户执行。
- 离线验证：`uv run pytest tests/`、`uv run ruff check`、`uv run ruff format --check`、`uv run ty check`。检查范围含 `src/oneoff/`，不要手动扩大到 `pwb/`、`logs/`。新增带 shebang 的脚本注意 Linux 可执行位（Windows 可用 `git update-index --chmod=+x`）。
- `user-password.py` 与 `secrets.json` 由程序自行加载，勿读、勿打印、勿提交。

## 架构地图

- 自有代码统一放 `src/`，不增加顶层目录。多模块功能放 `src/<feature>/`，常驻工具放 `src/tools/`，只保留仍需复跑的专项检查在 `src/oneoff/`，已完成迁移由 Git 留档。工具导入和 `--help` 不访问站点、不读写运行状态；测试写入必须显式选择。`src/scripts/` 只放 pwb 按名查找的 `re0_*` 入口，`user_script_paths` 不递归。
- `scratch/` 放临时探索脚本和一次性产物；`logs/` 只放可再生成的输出；`.cache/` 放跨运行状态、队列和昂贵缓存。状态路径是接口，迁移须保证断点连续。代码不放后两者，文档不依赖本地临时产物。
- `uv run python main.py -h` 列任务；用稳定任务名指定执行范围和顺序，点名执行失败即停。**不指定任务会无限循环**，单项失败继续本轮，轮间仍按 `main.py` 的 `CYCLE_SLEEP` 休眠。正式执行的失败清单与完整检查报告分开刷新，见 `docs/pywikibot-scripts.md`；用法错误还要看输出。任务与顺序查 `src/jobs/jobs.py`，模拟和正式参数查 `src/jobs/run_job.py`（保留 `sys.executable` 与 UTF-8 管道），任务和 `user-fixes.py` 共用 `src/jobs/starts.py` 的命名空间生成器。末尾随机 touch 用于刷新缓存。
- 先查 `docs/pywikibot-scripts.md` 选现成脚本。干跑明确指定已核验的任务。`-s` 下 `nekoquote` 整项跳过；其他任务的裸请求和独立子进程也须单独核实模拟边界。
- `src/tools/recent_changes_watchdog.py` 由 cron 经 `runpy` 调用，按 `pyproject.toml` 的 `py311` 目标保持兼容。`.cache/rc_watchdog.json` 中取数水位、逐组审查与投递分开记录，恢复和确认命令见脚本注入的 `docs/recent-changes.md`。无待办时保留末行唤醒门 `{"wakeAgent": false}`。
- 巡查排除 IchiSanNi、bot 标记及 User 空间；只报机翻覆盖、语法破坏和恶意内容，不查译名。NiSanIchi 的问题仅在巡查回复说明，不发 Discord。排期和投递目标以任务配置为准。

## wiki 侧结构（zh 站）

- 处理 `User:IchiSanNi/reports` 或 `Category:新搬运待整理` 用 **maintenance-review**。按审过的修订出队，不手改自动报告。
- 前缀、页首、子页、跨语言链接、分类和导航见 `docs/wiki-structure.md`。伪命名空间清单以 `user-fixes.py` 的 `PSEUDO_PREFIXES` 为准。图库摘掉源码中的 en 链接即退出同步；受管分类改映射，不手改成员行。
- 模板和 Lua 约定见 `docs/templates.md`、`docs/modules.md`。删模板前加载 **template-usage-audit**；系列 Tab 维护用 **series-nav-sync**。实际显示的红链用 `src/tools/redlinks_audit.py`（仅 ns 0/4/10/14 的非重定向页），源码检索限制见 `docs/wiki-search.md`。
- 语录用 **nekoquote-incremental**。数据根统一用 `src/nekoquote/__init__.py` 的 `DATA`。人工改动 wiki 月表后运行 `uv run python -m src.nekoquote.pull_wiki`，确认完整重放成功再继续同步。
- `src/tools/llm_translate.py` 的 `prepare` 从 `docs/llm-translation.md` 唯一的「agent 规则」小节注入指令。正常 tick 按注入内容执行，隔离项核对后用 `requeue` 归档重备，不手删工作文件；恢复边界见设计文档。管线内的自主登记权限不外推至普通核查。

## 读写 wiki

- **红线**：写入测试只允许在 zh 站的测试页面——`User:IchiSanNi` 的所有子页面，或任意命名空间的 `Sandbox`/`沙盒` 页及其子页面；正式批量写入需用户明确指示；**绝不写 zh 以外的语言站**；不读不打印 `user-password.py`（pywikibot 会自己加载）。
- **门规**：读写 re0 wiki 或编写任何 wiki 交互代码前（含临时脚本和裸 API）加载 **wiki-access**；批量取数、会话和派生表的实测坑见该技能。凭据诊断用 `uv run python src/tools/verify_wiki_access.py`（只读 wiki）；`src/tools/test_pwb_throttle.py` 默认只读，加 `--apply` 才实际写 zh 沙盒并回读。
- `user-config.py` 只给 zh 配账号，外站匿名读，避免会话互踢。保持 `minthrottle >= 0.25`、`put_throttle >= 2` 和轮间休眠；限速与恢复验证见 `docs/cloudflare-429.md`。批量写前干跑审查，获准后按实际目标回读验证。

## GitHub Issues

- **译名提案**：按 `.github/ISSUE_TEMPLATE/` 选表单。从改动起草时核对 `translations.py` 在指定范围的实际差异。用新旧写法查重，追溯误引或子串误替换的旧提案。独立改名分开提，同一模式可合并列明细。先交草稿，缺图标待补，复用附件先核原图；发布另需授权。
- **拒绝**：先拟关闭理由。维护者明确确认按该理由关闭后，重查目标议题，添加 `wontfix`，用 `gh issue close` 附已确认的理由关闭。回读标签、评论与关闭状态；部分成功时只补尚缺的步骤。
- **采纳**：复核修复差异并通过离线验证后，在解决问题的提交中逐项写 `Close #N`，由维护者推送。等提交进入默认分支后自动关闭，不手动关。合入后回读议题状态再报告关闭结果。

## 译名维护工作流（最常见的改动）

1. 译名选择见 wiki `ReZero Wiki:译名表`（官方简中 > 官方繁体 > 民间 > 保留英文）；翻译管线缺名裁决按其专项规则。已有条目的标题和正文即为用例，不逐条同步 wiki 清单。译名提议走 GitHub Issues，不手工全站替换或移动。
2. 数据唯一来源是 `translations.py` 的 `ENTRIES`，规则装配在 `user-fixes.py`，标题由 `src/scripts/re0_move.py` 消费。`std`、`ja`、`en` 保持同一称谓粒度，姓与名分记，不同日文真名、旧名、称呼不互转；`note` 仅作注释。按 en 忽略大小写排序，空 en 置尾按 std 排序，表序不决定替换优先级。
3. 新异写写进 `aliases`，只写简体；`p2st()` 补繁体，含手写字符类。精确对优先，需防子串误伤时把 guard 写入别名（如 `(?<!梅)裘斯`），读音组合可写 `[艾爱][米蜜][莉利][娅亚雅]`。用 wiki 源码验证正反例，官方语料零命中不能证明 guard 多余。`std` 含 `{{` 不生成名字规则，模板结构替换归 `translation_manual`。
4. 正文单趟匹配优先长名，纯繁简差异不改写（MediaWiki 已转换，且可能是同形日文）；标题仍归一为简体。月表 `jq`/`jt`、信息框日文原名字段和含假名的日文连段有例外保护。会命中别名的纯汉字日文引文用 `<!--as-is-->…<!--/as-is-->` 成对保护。标题碰撞留人工处理；无有效扩展名的视频文件页不改名。
5. 提交信息 `feat(translation): add X` / `fix(translation): 旧 -> 新`。批量上线按 `move` → `fix:translation` 干跑、审查、获准后执行并复跑。用 `src/tools/audit_translation_log.py` 逐页对账，命令及验收口径见 **wiki-access**「译名批次对账」。

## 新增自动化：进 fix 表还是单建脚本

只有同时满足以下条件才进 `user-fixes.py` 的常驻 replace 任务：

- 源码到源码的纯变换，所需上下文能由正则匹配提供；需要 API、其他页面、跨运行状态、移动、上传或审计报告则单建脚本。
- 规则幂等且由构造避免误判，拿不准就留人工。无作用域的字符串替换先查全站文件名等命中面，避免破坏 `[[File:…]]` 链接。
- 新搬运页会持续受益；一次性清理按用途归档或放临时目录。

参数删行规则要验证 diff **只删目标行**。匹配 `{{` 的负向前瞻写 `(?!\{\{)`；DOTALL 下行值用 `[^\n]*`，参数名和等号两侧用 `[ \t]*`，防止空值行吞掉下一行或截尾。
