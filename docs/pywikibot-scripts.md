# Pywikibot 脚本速查

移动、模板替换、分类调整等标准批量操作，在筛选范围、保护条件和写入行为都符合需求时复用现成脚本。仓库根目录调用格式：`uv run python pwb/pwb.py 脚本名 [生成器] [脚本选项] -simulate`。具体参数见当前 `pwb/scripts/` 对应脚本的 `-help`。

- 写入边界与测试页范围见 `AGENTS.md`「读写 wiki」。默认目标是 zh，其他语言站只匿名读；跨站脚本另核写入目标，不能只看 `-lang:`。先用 `-simulate` 审查将要操作的页面与 diff。它拦截当前进程的 pywikibot 写请求，不保证裸请求或独立子进程无副作用。
- `main.py` 运行项目任务，默认正式执行。**干跑用 `uv run python main.py 任务名 -s`，不要省略任务名**。模拟时 `nekoquote` 整项跳过，其余任务追加 `-simulate`；正式 `interwiki` 追加 `-auto -force`，其他任务追加 `-always`。这些自动确认选项不是全局开关。见 `src/jobs/jobs.py` 和 `src/jobs/run_job.py`。
- 自定义 `re0_*` 脚本在脚本名后也接受 `-s` / `--simulate`；不支持的参数、目标站或账号会报错退出。自带脚本的模拟参数用 `-simulate`，不要套用短选项。
- Windows 管道依赖 `src/jobs/run_job.py` 的 `PYTHONIOENCODING=utf-8` 和 UTF-8 解码；传正则须核对当前 shell 的引号和转义。
- `redirect-do` 拉直以普通页面为终点的多重重定向。`redirect-br` 保留 `-delete`：沿移动日志与现存跳转查找同站同命名空间的有效终点并修复；只在移动链上始终是缺页、链尾无移动记录，且复核源修订与目标未变时自动删除。环、跨界、现存重定向指向缺页、结果不明或修复失败均不转删。删除接口不能像编辑一样绑定修订号。
- `interwiki` 在本站限定 `-localonly`，只给 zh 配账号。正式运行保留异步写入，退出前等待保存结果。中断或失败把待处理和未确认的源标题写入 `data/interwiki-dumps/` 并非零退出。核查失败原因、实际页面与断点后用 `-localonly -restore` 恢复；常规调度不会自动消费断点，模拟不改断点文件。
- `main.py` 以单个正式子任务为边界，与独立 LLM 发布、修正和打标共用 `.cache/wiki-write.lock`。同一检出内，预载、写入及异步保存结束后才允许另一方写入。锁不覆盖模拟、轮间休眠、其他检出或直接调用的 pwb 脚本；不要并行手动编辑相同目标。
- 任务名不一定是脚本名。`transferbot`、`category`、`image`、`fixing-redirects` 分别运行同名的 `re0_*` 入口（连字符换成下划线）。`re0_transferbot` 按缺页和 en 链接覆盖情况只建新正文或重定向；自带 `transferbot` 不接受 `-always`，`-overwrite` 才允许覆盖。

## [维护报告](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/reports)

- 手动整理入口：`uv run python -m src.tools.maintenance_review` 列出各子页待办和待整理分类成员的当前修订。链接检查、分类软重定向、按修订修复锚点和出队见 `--help` 及 **maintenance-review**。不传 `--apply` 不写入。
- `interwiki` 的多候选冲突默认待核。仅当中文页、冲突语种及候选与 [已核对清单](interwiki-reviewed.toml) 相符时，才批量回读中文页源码；全部语言直链也一致才移出总览。候选和直链忽略顺序，保留标题大小写、章节和重复项。仅影响报告展示，不放行同步；`--interwiki` 仍追溯单页上的全部多候选冲突。
- `main.py` 的正式任务经 `src/jobs/report_job.py` 装载，只接受登记的完整参数。`src/jobs/jobs.py` 的 `REPORT_PAGES` 指定哪些任务另采集全量问题清单；`category` 和 `tab-sync` 自带全量取数，直接使用同一保存接口。模拟不发布。
- `User:IchiSanNi/errors` 由调度器持写锁按任务更新，覆盖循环和点名执行。启动失败或非零退出登记，成功只移除本任务，重复失败不重复编辑。手动中断和直接跑 pwb 脚本不更新此页。图片 CDN 验证由 `image` 专用退出码标明，其他异常通过本次独占的临时文件传递类型或 HTTP 状态；没有分类时只报退出码。报告本身更新失败记本地日志，不改变任务结果。
- 在作出跳过决定的位置记录标题与原因，不解析日志。网络重试、外站匿名提示、凭据、异常原文、翻译输入和巡查内容不进报告。新任务只写 `src/reports/` 登记的中文站用户子页，独占一份快照；跨任务组合与入口见 `docs/wiki-structure.md`。
- 未完成遍历、读取缺批或图片 CDN 中断时保留旧报告。完整扫描中的单项失败可写报告，任务原有失败状态仍向上传播。完整空结果移除旧问题；未变化不编辑。总览不替代进程退出码、断点或投递回执。
- `fix:heading` 和 `fix:para` 检查实际应用规则后的残留，不另扫站。只报 Note(s) 与「注释」并存、应删而保留的信息框参数、书籍字段中能确认有多个已知语种的堆积；不把分册换行当成多语种。`nekoquote` 在状态锁内从已落账月表、未决 ID 和仍适用的翻译隔离记录重算，不触发补译或重投。视频待核项的处理见 **wiki-access**。

## 常见任务选用

| 操作 | 自带脚本 | 选用边界 |
|---|---|---|
| 移动 | `movepages` | 可重复 `-from:X -to:Y`。`-pairsfile:` 交替读 `[[旧名]] [[新名]]`；无链接时每两行一对，不是单行 TSV。核对配对、冲突、留链、讨论页与联动子页。`-prefix:` 直接拼接，不创建命名空间。 |
| 替换、追加 | `replace`、`template`、`add_text` | 文本与模板替换见下文。追加时 `-create` 允许新建，`-createonly` 只建不改。 |
| 导入文本 | `pagefromfile` | 已有页默认跳过，`-force` 可覆盖。不替代[翻译管线](llm-translation.md)的基线检查、发布和核验。 |
| 删除、恢复、保护 | `delete`、`protect` | `delete -undelete` 恢复页面。`-always` 会跳过交互提示，不能靠 `-isorphan` 确认安全；删模板先走 **template-usage-audit**。 |
| 回退近期编辑 | `revertbot` | `-username:` 和 `-limit:` 限定账号与贡献数，不锁定批次或修订。见[失败与回退](#失败与回退)。 |
| 分类 | `category` | 与跨站同步任务不同。[受管分类](wiki-structure.md#跨站分类同步)改映射，不手改成员行。`remove -from:Sandbox` 操作整个分类，不是沙盒页；保留分类页用 `-nodelete`。 |
| 枚举与引用 | `listpages`、`templatecount`、`unlink` | `listpages -format:3` 列标题，`-put:` 会写 wiki。登记转置或链入不能证明源码覆盖，`unlink` 会漏信息框等链接。 |
| 换图、移图 | `image` | 只给旧图名是移除，不是查询。en→zh 文件与外部视频同步用 `re0_image`，见 **wiki-access**。 |
| 外部死链、消歧义 | `weblinkchecker`、`solve_disambiguation` | 前者用 `-notalk` 禁止向讨论页报告，后者需人工选目标。 |
| 沙盒复位 | `clean_sandbox` | 用 `-page:` 指定获准的 zh 测试页；省略生成器会尝试从 Wikibase 定位，`-hours:` 会周期运行。 |

## 页面生成器

支持 `pagegenerators` 的脚本一般合并多个来源，`-intersect` 改取交集。完整选项见 `pwb/pywikibot/pagegenerators/__init__.py`；可用范围以脚本实际解析为准。

- **限定范围**：少量目标用 `-page:`；`-file:` 有 `[[标题]]` 时按链接提取，否则按行读标题，核对跨站前缀。`-catr:` 比 `-cat:` 多递归子分类。
- **前缀**：`-prefixindex:角色:` 限前缀，`-start:` 只是字典序下界，上界用 `-until:`。多命名空间起点见 `src/jobs/starts.py`。
- **数量与命名空间**：不要用 `-limit:` 保证写入上限或与 `-ns:` 组合圈定授权范围。当前 fork 的 `GeneratorFactory` 在合并前逐个限量，部分生成器还会丢失命名空间过滤。离线实测 `-page:A -page:B -ns:10` 返回空，加 `-limit:1` 反而返回 A、B 两个主空间页。写前按实际生成的标题和命名空间逐项对账。
- **登记与源码**：`-transcludes:` 查转置，`-links:` / `-ref:` 查链出 / 引用，不等于源码字面用法。`-search:` 只找线索，见[搜索限制](wiki-search.md)。
- **可见红链**：`-wantedpages:` 包含模板存在性探测。查实际显示用 `src/tools/redlinks_audit.py`（ns 0/4/10/14 的非重定向页；失败轮只写 `.partial` 报告）。

## 常用配方

### 文本替换与译名上线

译名变更按 `AGENTS.md`「译名维护工作流」走 `move` → `fix:translation`，审查与对账见 **wiki-access**。不要用普通字符串替换代替译名规则，也不要顺带移动文件页。

其他一次性文本替换先限定一页模拟，核对保护区与作用域后再扩展到批准的页面集合：

```bash
uv run python pwb/pwb.py replace -automaticsummary -simulate \
  -exceptinsidetag:keep -exceptinsidetag:interwiki \
  -page:'User:IchiSanNi/沙盒' '旧文本' '新文本'
```

- `-exceptinsidetag:` 指定 textlib 异常类别，`-exceptinside:` 指定内部排除模式；`-regex` 下替换串可用 `\1`。删参数时须检查 diff 的完整上下文，避免跨行误删。
- `<!--as-is-->…<!--/as-is-->` 只保护显式启用 `keep` 的规则，不是全局保护区。`fix:translation` 启用了它；`cosmetic_changes` 各方法自选异常，`noreferences` 的默认 `removeDisabledParts()` 也不含 `keep`。按实际任务验证，不能由一种 fix 推断其他脚本。

### 模板与导航

- 系列挂载及缺项按 **series-nav-sync** 审计。`-links:` 取链出页，不是应挂 Tab 的页面集合。改模块后核对实际引用和缓存，需要刷新时只处理批准范围。
- `template` 可一次给多对旧名、新名，用多个 `-page:` 指定页面或用 `-titleregex:` 过滤。`-remove` 移除调用，不删除模板页；`-subst` 展开原模板，`-assubst` 先替换再展开。

### 失败与回退

`pwb.py` 某些用法错误只显示帮助就返回 0。核对脚本名、参数、实际遍历范围、保存回执与最终页面；不能把进程成功当成编辑成功。

若结果异常，先停止后续写入，按日志和修订历史列出本批实际修改的页面、前后 revid、移动及联动子页，核对有无后续编辑。`revertbot -limit:N` 查的是用户最近的贡献，可能混入其他任务，也不会反向执行页面移动。仅在确认回退范围并获准后处理，保留他人后续编辑，逐页回读并复核重定向。
