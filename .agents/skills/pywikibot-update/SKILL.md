---
name: pywikibot-update
description: "Use when 更新 pwb 子模块或变基 pywikibot 定制补丁。"
version: 1.0.0
---

# pywikibot submodule 更新流程

将 fork（`re0wiki/pywikibot` 的 `main`）rebase 到 upstream。本技能是**定制行为清单的唯一权威**：按行为逐项核销，不按清单行数推算提交数。

**仅限获准的 fork 更新**：变基重写本地历史，保留上游到定制终态的最短路径。去掉无意义的中间态，保留各项定制的作用和原因。推送（含 force push）及清理备份由用户执行。

## 定制行为清单

- `cosmetic_changes.py`、`page/_links.py`、`site/_interwikimap.py`：`cleanUpLinks` 在 APISite 上用 `Link.parse_site(resolve=False)`，对归一后的前缀只查本站命名空间、同族语言码和跨站表，不取目标 Site。`w:` 的 URL 反查会遍历同域社区语言站，失效站点的重试和异常缓存会拖累所有带该前缀的页面。保留显式解析目标站的默认行为及离线 BaseSite 的自定义判断。见 `tests/test_fork_maintenance.py`。
- `cosmetic_changes.py`、`textlib.py`：`standardizePageFooter` 在提取和删除语言链接前检查空目标（首页用法见 `docs/wiki-structure.md`）。命中时原样返回，不构造目标站、不记录方法失败。核对提取与删除对 `includeonly` 的不同处理，禁用区示例和行内链接不能阻止正常整理。见 `tests/test_fork_maintenance.py`。
- `pywikibot/maintenance.py`：调用方显式采集的任务级诊断。`interwiki` 的强制中止与最终组装冲突、`redirect` 的不可修复链、`cosmetic_changes` 忽略的单方法失败、`bot._save_page` 跳过的单页拒编要在决定点发结构化事件，不串任务、不存异常正文。`replace` 把规则处理后的源码交给本次回调检查（含无改动页），不缓存正文。只有完整遍历、异步写入已确认才标完成，批缺口不能由后续完成信号抹去。主仓消费边界见 `src/jobs/report_job.py`、`tests/test_reports.py`、`tests/test_fork_redirect.py`。
- `setup.py` 以外的独立 `import re` 改为 `import regex as re`，`requirements.txt` 声明 `regex`。译名大规模交替匹配依赖其 trie 优化。
- `replace.py`：`generate_summary` 用 callable 的 `take_summary_pairs()` 回读本页实际命中的（原文，目标）对并清空，摘要打印真实转换而非整条 pattern。逐页开始前丢弃因交互拒绝或无净改动遗留的命中，同页多轮替换之间不清空。跳页要识别各 fix 按自身正则选项编译的标题例外，任一规则可处理仍须进入正文处理。
- `bot.py`：`handle_args(init_site=False)` 只解析全局参数，不隐式构造默认 Site；自定义脚本通过 `src/wiki_cli.py` 先校验目标和脚本参数。`_save_page` 即使允许跳过单页拒编，也要向外传播被 `OtherPageSaveError` 包装的站点异常，不能把服务端失败计作成功。见 `tests/test_wiki_cli.py`、`tests/test_fork_maintenance.py`。
- `family.py`、`comms/http.py`、`site/_apisite.py`：`Family.isolate_anonymous_cookies` 默认关闭，主仓 `families/re0_family.py` 开启。无配置用户名的站点走独立的内存会话，初始化也不加载账号 Cookie 或切换保存文件。按 `site.username()` 分流，不能用登录中可能为空的 `site.user()`，也不能在线程间临时调换全局 Cookie。见 `tests/test_fork_sessions.py`、**wiki-access**「跨站任务报 `assertuserfailed`」。
- `scripts/template.py`：普通模板替换和 `-remove` 跳过与注释、`nowiki`、`pre`、`source` 或 `syntaxhighlight` 相交的调用，避免因同页真实引用而误改示例。`-subst` 和 `-assubst` 沿用各自的例外。见 `tests/test_fork_template.py`。
- `scripts/redirect.py`：`do` 沿多跳链遇到正文页的 `IsNotRedirectPageError` 是正常终点，需拉直原重定向并保留锚点及附文。`br -delete -always` 沿移动日志及现有跳转修复到同站同命名空间的有效终点；忽略章节判环。仅纯缺页移动链确认无可用目标、最后复核目标和源修订未变时自动删除；不因环、跨界、现存跳转失效或修复失败而删除。编辑同步确认、绑定基线并禁止重建。见 `tests/test_fork_redirect.py`。
- `data/api/_requests.py`：`upload` 的传输异常、超时或非 JSON 回包不在请求层直接重发；非 JSON 403 保留明确拒绝信号，由调用方核对目标文件和服务端版本后处理。有效 API 错误（如 badtoken）的既有处理和普通查询重试不变。见 `tests/test_fork_maintenance.py`、`tests/test_image_upload.py`。
- `scripts/interwiki.py`：`-async` 的串行写线程与取数并行；退出前逐笔核对保存结果。预建断点目录，逐行保存未处理和未确认的源标题，`-restore:all` 支持带数字的家族名。异常与中断保留断点（包括恢复时尚未读完的部分）并向外传播，只有正式成功才清理已恢复文件，模拟不改断点。见 `tests/test_fork_maintenance.py`。
- `site/_apisite.py`：`movepage` 以页面的规范标题判同名、提交目标（不能按 `Namespace` 真值拼接，主空间对象也为真）。`missingtitle`、`titleblacklist-forbidden` 分别映射到源页 `NoPageError` 和目标页 `TitleblacklistError`，使 `re0_move` 区分单页失败和站点故障。见 `tests/test_move.py`。
- `textlib.py`：`replaceExcept` 的快速路径（marker 为空且不 allowoverlap）合并排序异常区间，编辑后随 delta 平移，避免逐候选全文重扫。快慢路径都要拒绝与任一非空保护区部分重叠的匹配，即使起点在保护区外；跳过时不调用替换函数、不占 count。行为锚点测试在主仓 `tests/test_fork_replaceexcept.py`。
- `textlib.py`、`fixes.py`：`keep` 识别成对的 `<!--as-is-->…<!--/as-is-->`，含行内整词。HTML、syntax、isbn、specialpages 的 exceptions 须启用 `keep`；标记不配对时保护会静默失效。
- `fixes.py`：HTML fix 把 `<br>` 归一到不闭合形式（MediaWiki 渲染等价，不闭合是本 wiki 惯例）。
- `fixes.py`：syntax fix 注释掉外链竖线规则（误报太多）。
- `textlib.py`：`replaceLanguageLinks` 在模板页及子页绕过 CategorySelect 分支，按 `<noinclude>` 边界整理，不能把内部分类挪到页尾。
- `_filepage.py`：下载时按有无查询串追加 `&format=original` 或 `?format=original`，避免取得 WebP。保留文件扩展名，不从以 `/revision/latest` 结尾的 URL 推断后缀。
- `noreferences.py`：`put_current` 显式传 `asynchronous=False`，防止 `-always` 隐式异步保存丢失站点失败。主仓 `cosmetic` 也须同步保存，见 `tests/test_fork_maintenance.py`。zh 参考资料段标题首选「注释」；预载 `pageprops`，保留 `isDisambig()` 判定而不逐页请求。
- `scripts/listpages.py`：`-notitle`（含 `-format:` 空值）抑制标题后 `treat()` 不再 pop 空 `output_list`——上游 bug：非 preloading 且无 `-tofile` 时逐页 `pop()`，首页即 IndexError 崩溃。
- `pagegenerators/_factory.py`：多个 `-start` 取并集，不能只扫首个命名空间；同时保留 `-start` 与 `-until` 的配对语义。主仓 `src/jobs/starts.py` 依赖此行为。
- `site/_decorators.py`：首次取 `userinfo` 就是匿名时，不能依赖已有登录态的自愈路径。`need_right` 检查失败、`user() is None` 且配置了账号时，调用 `_relogin()` 一次再复查；权限仍不足抛 `UserRightsError`，重登失败的 `NoUsernameError` 照常传播。

## 步骤

从主仓根目录开始，在同一 Bash 会话内分步执行。确认主仓 gitlink、`pwb` 的 `main` 与工作树状态，核对 `upstream` 指向和本次更新范围；先保存旧基点与变基前的分支。任何一步失败或备份重名都停下核实。

```bash
cd pwb
git fetch upstream
old_base=$(git merge-base upstream/master main)
backup=backup/pre-rebase-$(git rev-parse --short main)
git branch "$backup" main && git rebase upstream/master main
```

- `GIT_EDITOR=true git rebase --continue` 避免弹编辑器。
- 嵌套子模块 `scripts/i18n` 以 `git ls-tree upstream/master scripts/i18n` 的 gitlink 为准。直连 Gerrit 受阻时可用 `git -C scripts/i18n fetch https://github.com/wikimedia/pywikibot-i18n.git master` 取对象。确认子模块干净，检出并核对指定提交，不用镜像分支头代替。

## 验证

在 `pwb/` 核对旧补丁、新补丁和合并后的实际内容：

```bash
git range-diff "$old_base..$backup" upstream/master..main
git log upstream/master..main --oneline
git diff upstream/master...main --stat
git grep -n '^import re$' main -- '*.py' ':!scripts/i18n'
```

- 每个旧提交都要有去向，每项定制行为都要有证据。允许一项对应多个提交（如 regex 导入和依赖）。对照双方从旧基点起的改动，重点查重叠文件和相邻逻辑，逐项复核 `!`、新增和消失的提交。上游已等价实现时核实行为再去掉冗余补丁；不能仅凭无冲突或提交数相同验收。
- 对提交树而非工作树检查 `^import re$`，避免 CRLF 漏报；应只剩 `setup.py`。新增导入同样处理，并核对 `requirements.txt`。逐条确认其余定制点，`keep` 与快速路径用主仓 `tests/test_fork_keep.py` 和 `tests/test_fork_replaceexcept.py` 验证。

返回主仓根目录验证。凭据检查会登录并读取 wiki，按 **wiki-access** 执行：

```bash
cd ..
uv sync
uv run pytest tests/
uv run python src/tools/verify_wiki_access.py   # 期望 ALL CHECKS PASSED
```

用 `uv run python -c "import pywikibot"` 检查主仓配置的弃用警告，必要时同步适配 `user-config.py`。跳过配置加载不能验证兼容性。

## 变更总结

更新完成后向用户总结上游主要变更：

- 版本亮点：在主仓根用 `git -C pwb log "$old_base..upstream/master" --grep='publish Pywikibot'` 定位发布提交，按提交读取 `ROADMAP.rst` 的 Release 小节。
- 提交主题聚类：`git -C pwb log "$old_base..upstream/master" --format='%s'`，按 area 前缀归纳。
- 明确标注对本仓库有适配义务的项（配置弃用、API 改名、fork 补丁被上游覆盖等）。

## 收尾

```bash
# 主仓提交：核对 gitlink 及 uv.lock 的实际差异，必要的配置适配一并纳入。
git add pwb uv.lock
git commit -m "chore: update pywikibot"
```

将实际备份分支名和验证结果交给用户。以下推送与备份清理由用户从主仓根目录手动执行，agent 不执行：

```bash
git -C pwb push --force-with-lease origin main
git push
# 确认线上正常后，按交接的实际分支名清理备份，不依赖 agent 会话里的变量。
```
