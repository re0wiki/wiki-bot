---
name: nekoquote-incremental
description: "Use when 维护 NekoQuote 语录月表、增量收录或排查回潮。"
version: 1.0.0
---

# NekoQuote 增量收录

读写站点前加载 **wiki-access**。`uv run python main.py nekoquote -s` **跳过整项，不预览新推**。正式同步、手工合流和独立全链都可能产生翻译费用并写入 zh 正式页；先确认授权、基线和未完成批次。缺少翻译配置只跳过翻译，新推仍可按日文部署。

## 选择入口

在仓库根执行。状态在 `.cache/nekoquote/`，由 `state.lock` 串行保护，不清缓存重试。

- **正常增量**：获准后运行 `uv run python main.py nekoquote`。FxTwitter v2 采集长月原创，含长文，不收转推。新环境自动从 wiki 建立基线，首次播种到最新合法原创 ID，不补历史存量。
- **怀疑漏收、Discord 合流或更新动画实况标记**：见[采集与手工合流](references/collection.md)。Discord 仅作备份；「无库外新推」不证明作者停更。
- **人工改过月表、基线受损、部署中断或跨月归位**：先看[回写与恢复](references/recovery.md)。有 `month_moves.json` 时不要运行 `pull_wiki` 或 `bootstrap`。人工改表后须完整重放成功才继续同步。
- **补译、署名、隔离或请求失败**：见[翻译与计费](references/translation.md)。不要清空断点或全局替换 `zh.json`。付费自检须另获授权。

## 常规验收

1. **核对本批 ID**。自动与手工入口先恢复 `chain_pending.json` 指示的旧批次，再接纳新推。标记即使为空也会触发恢复，但不能证明具体哪些推文未发布。无新增且无待恢复批次时不进全链，更改配置本身也不触发补译。
2. **核对构建和部署**。`verify_rt` 和独立 `deploy` 按基线与增量重建核验。检查本批 ID、基线条目重数、原文、译文和署名；差异从源数据追查，不手改派生文件。独立回读变更月表及 `/doc`、主模块，对照 `lua_live`，确认本批待办和回执已核销。月份和文档规则见[模块约定](../../../docs/modules.md#nekoquote-月表与文档)。
3. **核对水位与缺口**。自动入口以 `lua_live` 月表 `src` 中的推文 ID 确认发布，仅入库、生成文件或出现在引文中都不算。对照 `sync_state.json` 的 `last_original_id`，另列 `empty_ids` 与 `unresolved_ids`，不把水位推进当作补齐。手工合流不推进水位。

**线上没变化时**，先确认是否进入全链、在哪个阶段停止，再查是否有构建差异或待补文档，最后按[部署回执与回读](references/recovery.md#部署结果不明)区分未写入、线上已一致和写后未确认。
