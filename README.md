# Wiki Bot

[![GitHub license](https://img.shields.io/github/license/re0wiki/wiki-bot)](LICENSE)
[![GitHub last commit](https://img.shields.io/github/last-commit/re0wiki/wiki-bot)](https://github.com/re0wiki/wiki-bot/commits)
[![Conventional Commits](https://img.shields.io/badge/Conventional%20Commits-1.0.0-%23FE5196?logo=conventionalcommits&logoColor=white)](https://conventionalcommits.org)
[![Python](https://img.shields.io/badge/Python-3776AB?logo=python&logoColor=white)](https://www.python.org)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![CodeFactor](https://www.codefactor.io/repository/github/re0wiki/wiki-bot/badge)](https://www.codefactor.io/repository/github/re0wiki/wiki-bot)
[![Discord server](https://img.shields.io/discord/779185920670171136?label=discord&logo=discord&logoColor=white)](https://discord.gg/F554jbmEUd)
[![Telegram group](https://img.shields.io/badge/Telegram-re0wiki-26A5E4.svg?logo=telegram)](https://t.me/re0wiki)

用于 [Re:从零开始的异世界生活 Wiki | Fandom](https://rezero.fandom.com/zh) 的一些脚本。

核心功能：把英文站页面/图片/图库同步到中文站，并用自定义规则（译名表、格式规范）批量整理中文站内容。

## Deployment

- **本项目**：`git clone --recurse-submodules https://github.com/re0wiki/wiki-bot.git`（`pwb/` 是 submodule，指向 re0wiki 的[定制 fork](docs/pywikibot-fork.md)，必须拉下来）
- **Python**：最低 3.14；解释器版本由 `.python-version` 选定，用 [uv](https://docs.astral.sh/uv/) 安装依赖：`uv sync`
- **图片同步**：Windows 使用已安装的 Microsoft Edge；其他系统运行 `uv run playwright install chromium` 安装浏览器（Linux 缺系统依赖时加 `--with-deps`）。下载时自动使用独立无头会话，不需要打开浏览器或登录个人账号。
- [机器人密码 | Re:从零开始的异世界生活 Wiki | Fandom](https://rezero.fandom.com/zh/wiki/Special:BotPasswords)
- **用户配置文件**
    1. 在 [user-config.py](./user-config.py) 的 `usernames["re0"]` 中设置 `zh` 账号（默认 IchiSanNi），外站匿名读取。
    2. 同目录下创建 `user-password.py` 并填写，格式为 `('<UserName>', BotPassword('<BotName>', '<BotPassword>'))`
- **语录同步**（可选，循环任务 `nekoquote` 用）：FxTwitter v2 采集无需密钥。自动翻译直连 OpenAI Chat Completions，在根目录 `secrets.json` 配置 `{"llm": {"openai": {"api_key": "项目专用密钥", "model": "gpt-6.3-astra", "reasoning_effort": "low"}}}`。请在计费组织中为 wiki-bot 单建 API Project，按需设置支出限额，使用该项目的密钥和能原样返回所选模型 ID 的模型。不要提交密钥。
    - 缺少 `llm.openai` 时新推先以日文上线，不使用全局环境变量或其他服务。配置不完整或请求失败会停止本次部署。配置后，在有新推或有未完成任务、再次进入翻译阶段时补译本地缺项；仅更改配置不会触发全链或重译已有译文。
- **Hermes agent 使用本仓库时**：在仓库目录跑一次 `hermes skills trust`，启用 `.agents/skills/` 下的 project-local skills（读写配方、审计 SOP 等流程知识）。
- **Hermes 定时任务**（可选）：两项任务的 `--workdir` 均设为仓库根目录，`--interpreter` 设为项目 `.venv` 的 Python 绝对路径（在仓库根运行 `uv run python -c "import sys; print(sys.executable)"` 获取）。排期、启停和投递目标单独配置。
    - `--script` 指向当前 profile 的 `scripts/` 下的转发脚本。先核对 `Path(sys.prefix) == Path.cwd() / ".venv"`，不符即退出；再用 `runpy.run_path(入口路径, run_name="__main__")` 在当前进程运行，保留标准输出和退出码。两项任务均按脚本注入的规则执行。
    - [巡查](docs/recent-changes.md)：无参数运行 `src/tools/recent_changes_watchdog.py`，wiki 只读。
    - [翻译](docs/llm-translation.md)：在运行 `src/tools/llm_translate.py` 前用 `sys.argv.insert(1, "daily")` 指定子命令，会写正式页。

## Usage

- `uv run python main.py -h` 查看任务。`uv run python main.py <任务名或编号>...` 按指定顺序执行，失败时非零退出，不再执行后面的任务。任务名稳定，编号随列表调整。
- `uv run python main.py` 不指定任务时循环执行全部维护任务，包含正式写入。单个任务失败后继续其余任务，轮末照常休眠，下一轮再试。按 Ctrl+C 停止。
- 仅对支持模拟的任务加 `-s`，例如 `uv run python main.py move fix:translation -s`。模拟模式下 `nekoquote` 整项跳过，不采集、不改语录状态、不翻译或部署，也不预览新增内容。
- 所有 pywikibot 自带脚本也可直接用：`uv run python pwb/pwb.py <script> ...`，参见 [pywikibot/scripts at master · wikimedia/pywikibot](https://github.com/wikimedia/pywikibot/tree/master/scripts#readme)

## Status

[维护总览](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/reports) 只列待办，[执行失败的任务](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/errors) 排在最前。通过 `main.py` 正式重跑成功后，该任务会从失败清单移除。各子页保留最近一次完整检查的结果，包括[按规则跳过的页面](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/move)和[已核对的跨语言冲突](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/interwiki)。检查中断不清空旧结果，模拟不更新报告。详见[报告归属与刷新规则](docs/maintenance-reports.md)。任务说明见 [User:IchiSanNi/jobs](https://rezero.fandom.com/zh/wiki/User:IchiSanNi/jobs)。

## For AI agents

维护约束和工作流入口见 [AGENTS.md](./AGENTS.md)，项目技能位于 [.agents/skills/](./.agents/skills/)。
