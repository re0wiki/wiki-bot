# pywikibot 自带脚本速查

原则：**能直接用 `pwb/scripts/` 里的现成脚本就别手写**。手写只用于现成脚本确实覆盖不了的场景（如 `src/scripts/re0_*.py` 那几个）。

运行方式（仓库根目录）：

```bash
uv run python pwb/pwb.py <script> [生成器] [脚本选项] [-simulate]
```

- 写入边界与测试页范围见 `AGENTS.md`「读写 wiki」。默认目标是 zh，其他语言站只匿名读；跨站脚本另核写入目标，不能只看 `-lang:`。先用 `-simulate` 审查将要操作的页面与 diff。它拦截当前进程的 pywikibot 写请求，不保证裸请求或独立子进程无副作用。
- `main.py` 是主仓入口，不是 pwb 脚本。任务和参数见 `src/jobs/jobs.py`、`src/jobs/run_job.py`：模拟追加 `-simulate`；正式 `interwiki` 追加 `-auto -force`，其他任务追加 `-always`。后两者是脚本选项，不是所有脚本都支持的全局开关。
- 自定义 `re0_*` 脚本在脚本名后也接受 `-s` / `--simulate`；不支持的参数、目标站或账号会报错退出。自带脚本的模拟参数用 `-simulate`，不要套用短选项。
- `redirect-do` 拉直以普通页面为终点的多重重定向。`redirect-br` 保留 `-delete`：沿移动日志与现存跳转查找同站同命名空间的有效终点并修复；只在移动链上始终是缺页、链尾无移动记录，且复核源修订与目标未变时自动删除。环、跨界、现存重定向指向缺页、结果不明或修复失败均不转删。删除接口不能像编辑一样绑定修订号。
- `interwiki` 正式运行保留异步写入，退出前等待保存结果。中断或失败把待处理和未确认的源标题写入 `data/interwiki-dumps/` 并非零退出。核查失败原因、实际页面与断点后用 `-localonly -restore` 恢复；常规调度不会自动消费断点，模拟不改断点文件。
- `main.py` 以单个正式子任务为边界，与独立 LLM 发布、修正和打标共用 `.cache/wiki-write.lock`。同一检出内，预载、写入及异步保存结束后才允许另一方写入。锁不覆盖模拟、轮间休眠、其他检出或直接调用的 pwb 脚本；不要并行手动编辑相同目标。
- 任务名不是脚本名。`transferbot`、`category`、`fixing-redirects` 分别跑 `re0_transferbot`、`re0_category`、`re0_fixing_redirects`。自带 `transferbot` 不接收 `-always`，默认跳过已存在的目标页，`-overwrite` 才允许覆盖。自定义入口按缺页及 en 链接覆盖情况建正文或重定向，使用 create-only。

## [维护报告](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/reports)

- 手动整理入口：`uv run python -m src.tools.maintenance_review` 列出各子页待办和待整理分类成员的当前修订。链接检查、分类软重定向、按修订修复锚点和出队见 `--help` 及 **maintenance-review**。不传 `--apply` 不写入。
- `interwiki` 的多候选冲突默认待核。仅当中文页、冲突语种及候选与 [已核对清单](interwiki-reviewed.toml) 相符时，才批量回读中文页源码；全部语言直链也一致才移出总览。候选和直链忽略顺序，保留标题大小写、章节和重复项。仅影响报告展示，不放行同步；`--interwiki` 仍追溯单页上的全部多候选冲突。
- `main.py` 的正式任务经 `src/jobs/report_job.py` 装载，只接受登记的完整参数。`src/jobs/jobs.py` 的 `REPORT_PAGES` 指定哪些任务另采集全量问题清单；`category` 和 `tab-sync` 自带全量取数，直接使用同一保存接口。模拟不发布。
- `User:IchiSanNi/errors` 由调度器持写锁按任务更新，覆盖循环和点名执行。启动失败或非零退出登记，成功只移除本任务，重复失败不重复编辑。手动中断和直接跑 pwb 脚本不更新此页。图片 CDN 验证由 `image` 专用退出码标明，其他异常通过本次独占的临时文件传递类型或 HTTP 状态；没有分类时只报退出码。报告本身更新失败记本地日志，不改变任务结果。
- 在作出跳过决定的位置记录标题与原因，不解析日志。网络重试、外站匿名提示、凭据、异常原文、翻译输入和巡查内容不进报告。新任务只写 `src/reports/` 登记的中文站用户子页，独占一份快照；跨任务组合与入口见 `docs/wiki-structure.md`。
- 未完成遍历、读取缺批或图片 CDN 中断时保留旧报告。完整扫描中的单项失败可写报告，任务原有失败状态仍向上传播。完整空结果移除旧问题；未变化不编辑。总览不替代进程退出码、断点或投递回执。
- `fix:heading` 和 `fix:para` 检查实际应用规则后的残留，不另扫站。只报 Note(s) 与「注释」并存、应删而保留的信息框参数、书籍字段中能确认有多个已知语种的堆积；不把分册换行当成多语种。`nekoquote` 在状态锁内从已落账月表、未决 ID 和仍适用的翻译隔离记录重算，不触发补译或重投。视频待核项的处理见 **wiki-access**。

## 常见任务选用

| 任务 | 脚本 | 说明与示例 |
|---|---|---|
| 指定页面改名 | `movepages` | 可重复 `-from:X -to:Y`。`-pairsfile:文件` 按 `[[旧名]] [[新名]]` 交替读链接；无链接时每行一个标题，每两行一对，不是单行 TSV。先核对配对、目标站和冲突。按需用 `-noredirect`、`-notalkpage`、`-nosubpages`。`-prefix:角色:` 直接拼接前缀，伪命名空间不等于真实 namespace。 |
| 批量在页首/页尾加文字 | `add_text` | `-text:"..."`（`\n` 表换行）或 `-textfile:路径`；`-up` 加到页首；`-create` 页面不存在则创建；`-createonly` 只建不改。例：给某分类所有页页首补模板：`add_text -cat:某分类 -text:"{{某模板}}" -up -simulate` |
| 批量删除 / 恢复页面 | `delete` | `-summary:` 给出原因，`-undelete` 恢复。`-isorphan` 配合交互检查链入，`-always` 会跳过提示。删模板先走 **template-usage-audit**。 |
| 解除链接 | `unlink` | `unlink "页面名" -namespace:0 -simulate` 检查主空间；按链入表发现，不能保证覆盖信息框等源码链接。 |
| 分类整理 | `category` | `add`、`remove`、`move`、`tidy`、`tree`、`listify`、`clean` 等。受管分类改映射而非手改成员，先查 `docs/wiki-structure.md`。 |
| 模板盘点 | `templatecount` | `-count` 统计或 `-list` 列出转置页，配 `-namespace:0` 过滤。不能单独判定零引用。 |
| 页面盘点 | `listpages` | `-format:3` 输出纯标题，`-tofile:文件` 写标题清单，`-save:目录` 逐页保存正文；`-put:` 会写 wiki。 |
| 图片替换/移除 | `image` | `image 旧图名 新图名` 全站换图；只给一个名字 = 移除。`-loose` 宽松匹配。 |
| 从文本文件批量建页/覆盖页 | `pagefromfile` | UTF-8 文件，`-begin:`/`-end:` 标记页边界，`-notitle` + `-titlestart:`/`-titleend:` 指定标题来源。大批量导入翻译稿时可用。 |
| 回退近期编辑 | `revertbot` | `-username:X`、`-limit:n` 限定检查的账号和贡献数；`-rollback` 改用服务器回退。不是按批次或指定 revid 撤销。 |
| 保护/解除保护 | `protect` | 需管理员。`-unprotect`、`-edit:autoconfirmed` 等。 |
| 死链检查 | `weblinkchecker` | 用 `-notalk` 禁止向讨论页报告。结果存于 `deadlinks/`，对照历史再次确认。 |
| 交互式消歧义 | `solve_disambiguation` | 人工逐个选目标链接，交互式，不适合无人值守。 |
| 沙盒复位 | `clean_sandbox` | `-text:"..."` 重置沙盒内容，`-hours:x` 周期运行。 |

图片和外部视频的 en→zh 同步用 `re0_image`，见 **wiki-access**。依赖 Wikibase 或 Commons 的脚本不适用于本站的常规维护。

## 页面生成器（pagegenerators）速查

所有带 `&params;` 的脚本都吃这套参数，可叠加（默认并集；加 `-intersect` 取交集）：

| 参数 | 作用 |
|---|---|
| `-page:"标题"` | 单个页面 |
| `-file:路径` | 有 `[[标题]]` 时按链接提取，否则按行读标题；核对跨站前缀 |
| `-cat:分类名` / `-catr:` | 分类成员（`-catr` 递归子分类） |
| `-start:!` / `-start:某标题` | 字典序下界，不限标题前缀；上界用 `-until:`。多命名空间见 `src/jobs/starts.py` |
| `-prefixindex:前缀` | 标题以某前缀开头的所有页（整理 `角色:` 等伪命名空间时最顺手） |
| `-transcludes:模板名` | 引用了某模板的所有页 |
| `-links:页面` / `-ref:页面` | 按登记关系查链出 / 链入，查源码字面用法另扫正文 |
| `-search:"关键词"` | 渲染文本搜索，限制见 `docs/wiki-search.md` |
| `-newpages:x` / `-recentchanges:x` | 最新 x 个新页面 / 最近改动 |
| `-random:x` / `-randomredirect:x` | 随机页面 / 随机重定向 |
| `-lonelypages:x` / `-unusedfiles:x` / `-uncat` | 孤立页 / 未使用文件 / 未分类页 |
| `-wantedpages:x` | 登记为缺失的目标；本站含模板存在性探测，实际显示红链用 `src/tools/redlinks_audit.py`（ns 0/4/10/14 的非重定向页；失败轮只写 `.partial` 报告） |
| `-usercontribs:用户名` | 某用户编辑过的页面 |
| `-withoutinterwiki` | 缺跨语言链接的页 |

过滤器（与生成器叠加）：

- `-ns:0,10` / `-ns:not:2` — 按命名空间过滤
- `-grep:正则` / `-grepnot:正则` — 按正文过滤
- `-titleregex:正则` / `-titleregexnot:` — 按标题过滤
- `-limit:n` — 只取前 n 个
- `-redirect` / `-redirect:false` — 只要 / 排除重定向
- `-subpage:n` — 最大子页深度为 n（含更浅页面）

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

### Tab 与导航

系列挂载及缺项按 **series-nav-sync** 审计。改模板名用 `template`，`-links:` 取的是链出页，不是转置页；不能对整批链出页面无条件追加 Tab。改模块后先核对实际引用和缓存，需要刷新时再按批准范围处理。

### template 脚本进阶

- 多对一次跑：`template "Re:Zero Ex Manga" "Infobox book" "Re:Zero Daisanshou Manga" "Infobox book" ...`
- 多 `-page:` 限定页面集合（拆季替换 Tab/Anime → Tab/Anime S1/S2/S3 就是这么干的）。
- `-titleregex:'第1章'` 按标题过滤引用页。
- `-subst 模板名` 展开给定模板；`-assubst` 则先替换为指定的新模板再展开。
- `-remove` 在选定范围移除模板调用，不等于删除模板页。

### 失败与回退

`pwb.py` 某些用法错误只显示帮助就返回 0。核对脚本名、参数、实际遍历范围、保存回执与最终页面；不能把进程成功当成编辑成功。

若结果异常，先停止后续写入，按日志和修订历史列出本批实际修改的页面、前后 revid、移动及联动子页，核对有无后续编辑。`revertbot -limit:N` 查的是用户最近的贡献，可能混入其他任务，也不会反向执行页面移动。仅在确认回退范围并获准后处理，保留他人后续编辑，逐页回读并复核重定向。

## 运行注意

- `category remove -from:Sandbox` 的目标是整个 Sandbox 分类而非沙盒页面。明确成员范围，保留分类页时加 `-nodelete`；清空不等于获准删页。
- `interwiki` 在本站限定 `-localonly`。只给 zh 配账号，外站匿名读，避免跨站会话互踢。
- Windows 管道依赖 `src/jobs/run_job.py` 的 `PYTHONIOENCODING=utf-8` 和 UTF-8 解码；传正则须核对当前 shell 的引号和转义。
