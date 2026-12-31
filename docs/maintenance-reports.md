# 维护报告与状态页

[维护总览](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/reports)先转置任务失败清单，再转置各任务最近一次完整检查的待办。**任务是否失败和检查是否完整是两件事**：任务中断时可能仍显示旧清单，完整检查也可能发现单项失败。总览不能替代退出码、断点或投递回执。

## 总览与子页

- 各页独立更新，不能用总览的修订时间判断任务是否运行。节标题随转置内容显隐，点标题查看单页。缺页显示「尚无完整报告」，不等于没有待办。说明、空分组、按规则跳过的消歧义页和已核对的跨语言冲突放在 `noinclude` 内，只在单页展示。
- `User:IchiSanNi/jobs` 是手工维护的任务说明，不是运行监控。与 [任务表](../src/jobs/jobs.py) 对应，用粗体任务名和一句话描述，不列命令行或「最后检查于」。
- 整理条目见 [maintenance-review](../.agents/skills/maintenance-review/SKILL.md)，发布与回读见 [报告验收](../.agents/skills/wiki-access/references/reports.md)。只修来源、映射或规则，不在自动报告中手工销项。

## 失败清单

[调度器](../src/jobs/run_job.py)持写锁按任务更新 `User:IchiSanNi/errors`，覆盖 `main.py` 的循环和点名执行。启动失败或非零退出时登记，成功只移除本任务。相同失败不重复编辑。模拟、手动中断和直接跑 pwb 脚本不更新此页。更新失败清单本身出错只记本地日志，不改变原任务结果。

图片 CDN 要求验证由 `image` 专用退出码标明。其他异常通过本次独占的临时文件传递异常类型或 HTTP 状态；没有分类时只报退出码。分类与展示见 [errors.py](../src/reports/errors.py)。

## 完整检查与归属

- `main.py` 的正式任务由 [report_job.py](../src/jobs/report_job.py) 装载，只接受登记的完整参数。是否另采集全量问题清单及其目标子页以 [jobs.py](../src/jobs/jobs.py) 的 `REPORT_PAGES` 为准。`category` 和 `tab-sync` 自带全量取数，直接使用同一[报告保存接口](../src/reports/__init__.py)。模拟不发布。
- 每份快照只由一个任务写入，目标限 `src/reports/` 登记的中文站用户子页。`category` 用主空间非重定向页源码和 en 终态快照刷新分类、重复认领及总览结构。即使 zh 已有同名重定向、`transferbot` 无缺页，重复认领仍会列出。建页限制、词干重定向、多重重定向与损坏重定向各有独立写入者，通过子页转置组合，不整页覆盖其他任务的结果。
- 在决定跳过的位置记录标题与原因，不解析日志。网络重试、外站匿名提示、凭据、异常原文、翻译输入和巡查内容不进报告。
- 未完成遍历、读取缺批或图片 CDN 验证中断时保留旧报告。检查完整时，即使有单项失败也可发布，原失败状态仍向上传播。完整空结果清除旧问题，内容未变不编辑。
- `fix:heading` 和 `fix:para` [检查实际应用规则后的残留](../src/reports/cleanup.py)，不另扫站。只报 Note(s) 与「注释」并存、应删而保留的信息框参数、书籍字段中能确认有多个已知语种的堆积；不把分册换行当成多语种。
- `nekoquote` 在状态锁内从已落账月表、未决 ID 和仍适用的翻译隔离记录重算，不触发补译或重投。视频待核项见[外部视频导入与核销](../.agents/skills/wiki-access/references/image-sync.md)。

## 已核对的跨语言冲突

`interwiki` 的多候选冲突默认待核。[复核逻辑](../src/reports/interwiki.py)先匹配[已核对清单](interwiki-reviewed.toml)里的中文页、冲突语种及候选，匹配后才批量回读中文页源码。全部外语直链也一致才移出总览。候选和直链忽略顺序，保留标题大小写、章节和重复项。

登记只影响报告分组，不放行同步。[手动整理工具](../src/tools/maintenance_review.py)的 `--interwiki` 仍追溯单页上的全部多候选冲突，包括已登记项。
