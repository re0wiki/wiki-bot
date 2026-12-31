# Pywikibot 定制行为清单

主仓依赖 `pwb/`（`re0wiki/pywikibot` 的 `main`）的以下行为。各项开头的文件路径相对 `pwb/`，测试路径相对主仓。更新流程见 [pywikibot-update](../.agents/skills/pywikibot-update/SKILL.md)。

## 会话与请求

- `pywikibot/family.py`、`pywikibot/comms/http.py`、`pywikibot/site/_apisite.py`：`Family.isolate_anonymous_cookies` 默认关闭，主仓 `families/re0_family.py` 开启。无配置用户名的站点走独立的内存会话，初始化也不加载账号 Cookie 或切换保存文件。按 `site.username()` 分流，不能用登录中可能为空的 `site.user()`，也不能在线程间临时调换全局 Cookie。见 `tests/test_fork_sessions.py`、[跨站任务复验](../.agents/skills/wiki-access/references/session.md#跨站任务复验)。
- `pywikibot/site/_decorators.py`：首次取 `userinfo` 就是匿名时，不能依赖已有登录态的自愈路径。`need_right` 检查失败、`user() is None` 且配置了账号时，调用 `_relogin()` 一次再复查；权限仍不足抛 `UserRightsError`，重登失败的 `NoUsernameError` 照常传播。
- `pywikibot/data/api/_requests.py`：`upload` 的传输异常、超时或非 JSON 回包不在请求层直接重发；非 JSON 403 保留明确拒绝信号，由调用方核对目标文件和服务端版本后处理。有效 API 错误（如 badtoken）的既有处理和普通查询重试不变。见 `tests/test_fork_maintenance.py`、`tests/test_image_upload.py`。
- `pywikibot/page/_filepage.py`：下载时按有无查询串追加 `&format=original` 或 `?format=original`，避免取得 WebP。保留文件扩展名，不从以 `/revision/latest` 结尾的 URL 推断后缀。

## 任务、生成器与报告

- `pywikibot/bot.py`：`handle_args(init_site=False)` 只解析全局参数，不隐式构造默认 Site；自定义脚本通过 `src/wiki_cli.py` 先校验目标和脚本参数。`_save_page` 即使允许跳过单页拒编，也要向外传播被 `OtherPageSaveError` 包装的站点异常，不能把服务端失败计作成功。见 `tests/test_wiki_cli.py`、`tests/test_fork_maintenance.py`。
- `pywikibot/maintenance.py`：调用方显式采集的任务级诊断。`interwiki` 的强制中止与最终组装冲突、`redirect` 的不可修复链、`cosmetic_changes` 忽略的单方法失败、`bot._save_page` 跳过的单页拒编要在决定点发结构化事件，不串任务、不存异常正文。`replace` 把规则处理后的源码交给本次回调检查（含无改动页），不缓存正文。只有完整遍历、异步写入已确认才标完成，批缺口不能由后续完成信号抹去。主仓的[报告归属与刷新条件](maintenance-reports.md#完整检查与归属)见 `src/jobs/report_job.py`、`tests/test_reports.py`、`tests/test_fork_redirect.py`。
- `pywikibot/pagegenerators/_factory.py`：多个 `-start` 默认取并集，不能只扫首个命名空间。`-start` 与 `-until` 配对后按首个边界的参数位置参与合并；`interwiki -restore` 清空原来源时也要丢弃待构建的区间。见 `src/jobs/starts.py`。
- `pywikibot/pagegenerators/_factory.py`、`pywikibot/tools/itertools.py`：`-ns` 对所有来源生效，分类查询不能清空共享条件。`-limit` 在并集去重或取交集后、其他过滤与预载前统一截断；轮询到量即停，不预取本轮余项。不能用总上限覆盖来源自身的条数限制。见 `tests/test_fork_pagegenerators.py`。
- `scripts/listpages.py`：`-notitle`（含 `-format:` 空值）抑制标题后 `treat()` 不再 pop 空 `output_list`——上游 bug：非 preloading 且无 `-tofile` 时逐页 `pop()`，首页即 IndexError 崩溃。

## 链接与页面操作

- `pywikibot/cosmetic_changes.py`、`pywikibot/page/_links.py`、`pywikibot/site/_interwikimap.py`：`cleanUpLinks` 在 APISite 上用 `Link.parse_site(resolve=False)`，对归一后的前缀只查本站命名空间、同族语言码和跨站表，不取目标 Site。`w:` 的 URL 反查会遍历同域社区语言站，失效站点的重试和异常缓存会拖累所有带该前缀的页面。保留显式解析目标站的默认行为及离线 BaseSite 的自定义判断。见 `tests/test_fork_maintenance.py`。
- `pywikibot/cosmetic_changes.py`、`pywikibot/textlib.py`：`standardizePageFooter` 在提取和删除语言链接前检查空目标（首页用法见[子页与跨语言链接](wiki-structure.md#子页与跨语言链接)）。命中时原样返回，不构造目标站、不记录方法失败。核对提取与删除对 `includeonly` 的不同处理，禁用区示例和行内链接不能阻止正常整理。见 `tests/test_fork_maintenance.py`。
- `pywikibot/textlib.py`：`replaceLanguageLinks` 在模板页及子页绕过 CategorySelect 分支，按 `<noinclude>` 边界整理，不能把内部分类挪到页尾。
- `scripts/interwiki.py`：`-async` 的串行写线程与取数并行；退出前逐笔核对保存结果。预建断点目录，逐行保存未处理和未确认的源标题，`-restore:all` 支持带数字的家族名。异常与中断保留断点（包括恢复时尚未读完的部分）并向外传播，只有正式成功才清理已恢复文件，模拟不改断点。见 `tests/test_fork_maintenance.py`。
- `pywikibot/site/_apisite.py`：`movepage` 以页面的规范标题判同名、提交目标（不能按 `Namespace` 真值拼接，主空间对象也为真）。`missingtitle`、`titleblacklist-forbidden` 分别映射到源页 `NoPageError` 和目标页 `TitleblacklistError`，使 `re0_move` 区分单页失败和站点故障。见 `tests/test_move.py`。
- `scripts/redirect.py`：`do` 沿多跳链遇到正文页的 `IsNotRedirectPageError` 是正常终点，需拉直原重定向并保留锚点及附文。`br -delete -always` 沿移动日志及现有跳转修复到同站同命名空间的有效终点；忽略章节判环。仅纯缺页移动链确认无可用目标、最后复核目标和源修订未变时自动删除；不因环、跨界、现存跳转失效或修复失败而删除。编辑同步确认、绑定基线并禁止重建。见 `tests/test_fork_redirect.py`。

## 文本替换与格式整理

- `setup.py` 以外的独立 `import re` 改为 `import regex as re`，`requirements.txt` 声明 `regex`。译名大规模交替匹配依赖其 trie 优化。
- `scripts/replace.py`：`generate_summary` 用 callable 的 `take_summary_pairs()` 回读本页实际命中的（原文，目标）对并清空，摘要打印真实转换而非整条 pattern。逐页开始前丢弃因交互拒绝或无净改动遗留的命中，同页多轮替换之间不清空。跳页要识别各 fix 按自身正则选项编译的标题例外，任一规则可处理仍须进入正文处理。
- `pywikibot/textlib.py`：`replaceExcept` 的快速路径（marker 为空且不 allowoverlap）合并排序异常区间，编辑后随 delta 平移，避免逐候选全文重扫。快慢路径都要拒绝与任一非空保护区部分重叠的匹配，即使起点在保护区外；跳过时不调用替换函数、不占 count。行为锚点测试在主仓 `tests/test_fork_replaceexcept.py`。
- `pywikibot/textlib.py`、`pywikibot/fixes.py`：`keep` 识别成对的 `<!--as-is-->…<!--/as-is-->`，含行内整词。HTML、syntax、isbn、specialpages 的 exceptions 须启用 `keep`；标记不配对时保护会静默失效。
- `scripts/template.py`：普通模板替换和 `-remove` 跳过与注释、`nowiki`、`pre`、`source` 或 `syntaxhighlight` 相交的调用，避免因同页真实引用而误改示例。`-subst` 和 `-assubst` 沿用各自的例外。见 `tests/test_fork_template.py`。
- `pywikibot/fixes.py`：HTML fix 把 `<br>` 归一到不闭合形式（MediaWiki 渲染等价，不闭合是本 wiki 惯例）。
- `pywikibot/fixes.py`：syntax fix 注释掉外链竖线规则（误报太多）。
- `scripts/noreferences.py`：`put_current` 显式传 `asynchronous=False`，防止 `-always` 隐式异步保存丢失站点失败。主仓 `cosmetic` 也须同步保存，见 `tests/test_fork_maintenance.py`。zh 参考资料段标题首选「注释」；预载 `pageprops`，保留 `isDisambig()` 判定而不逐页请求。
