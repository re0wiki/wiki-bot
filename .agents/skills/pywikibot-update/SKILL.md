---
name: pywikibot-update
description: "Use when 更新 pwb 子模块或变基 pywikibot 定制补丁。"
version: 1.0.0
---

# pywikibot submodule 更新流程

将 `re0wiki/pywikibot` 的 `main` 变基到 upstream。变基前读[定制行为清单](../../../docs/pywikibot-fork.md)，按行为逐项核销，不按清单行数推算提交数。

**仅限获准的 fork 更新**：变基重写本地历史，保留上游到定制终态的最短路径。去掉无意义的中间态，保留各项定制的作用和原因。推送（含 force push）及清理备份由用户执行。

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
- 核对[页面生成器](../../../docs/pywikibot-scripts.md#页面生成器)时用 `tests/test_fork_pagegenerators.py` 检查实际输出、预载范围和轮询停止位置。`tests/test_wiki_cli.py` 的任务参数测试在枚举前就停止，不能证明遍历范围。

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
# 先核对 gitlink 和 uv.lock 的实际差异。定制行为有变时，同步更新并暂存 docs/pywikibot-fork.md；必要的配置适配一并纳入。
git add pwb uv.lock
git commit -m "chore: update pywikibot"
```

将实际备份分支名和验证结果交给用户。以下推送与备份清理由用户从主仓根目录手动执行，agent 不执行：

```bash
git -C pwb push --force-with-lease origin main
git push
# 确认线上正常后，按交接的实际分支名清理备份，不依赖 agent 会话里的变量。
```
