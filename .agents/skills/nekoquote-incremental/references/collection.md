# 采集缺口与手工合流

## 先判定缺在哪一步

- 对照[长月原创时间线](https://x.com/nezumiironyanko?filter=posts)、`tweets.json` 和已确认月表的 `src`。区分上游没返回、正文为空、解析漏收、已入库未部署。中英文 FBK 转发共用上游，不能互证完整；[备用来源与实测](../../../../docs/nekoquote-sources.md)列出各自的覆盖限制。
- FxTwitter 采集见 `src/nekoquote/fxtwitter.py`。增量须读完水位所在页，不能因同页先见到旧推就截断。游标重复、请求失败或有界扫描未抵达边界都不是「无新增」；核对原水位和失败页，不手动推进。无自动水位时先区分全新播种与旧来源切换，见 `src/scripts/re0_nekoquote.py` 的 `_ensure_baseline` 和 `MIGRATION_SINCE`。
- 按规范十进制 ID 和日本时间的合法月份查 `unresolved_ids`。自动入口可以在有效项落账后因本轮未决项非零退出；未决项未再次出现也不算解决。被新水位越过的空文留在 `empty_ids`，后续有限回查，补到正文才收录；空文本身不触发翻译部署。

## Discord 导出

只处理获准范围的 Discrub JSON 分页，单独放一个目录。不要用 DiscordChatExporter 配用户 token（[账号风险](https://github.com/Tyrrrz/DiscordChatExporter/issues/1497)）。

先在本地用 `src.nekoquote.merge._read_export_messages` 和 `src.nekoquote.parse.extract` 核对消息数、长月原创 ID 和正文。旧式 `Tappei Nagatsuki` 消息看 `content` 尾部链接；FBK 还要看 `embeds` 和嵌套组件，正文可能紧跟同组件的头部链接。排除转推、官推和附加机翻段；疑似漏收时对照 `tests/test_nekoquote_parse.py` 和原消息。

## 合流前后

1. 确认基线完整且有 `tweets.json`。新环境或基线不完整先看[基线与恢复](recovery.md)。按 ID 与 `tweets.json` 查重，再对照 `lua_base`：库外新推不一定是月表新增。异常 ID 或月份越界须先核实。
2. **`merge` 不是预览。** 即使本次无新增，也可能先恢复旧批次，产生翻译费用并写入 zh 正式页。核对旧批次和新增范围、取得授权后，在仓库根将 Bash 变量 `export_dir` 设为核过的导出目录，再运行：

   ```bash
   uv run python -m src.nekoquote.merge "${export_dir:?请指定导出目录}"
   ```

3. 按[常规验收](../SKILL.md#常规验收)核对旧批次和新批次。手工合流不推进自动水位。重复导出按 ID 跳过已入库项，不能靠重跑导出改写已有原文。

## 动画实况标记

等 en 对应 `Episode N` 页补上 Air Date 后，在仓库根依次运行 `uv run python -m src.nekoquote.epcalendar`、`uv run python -m src.nekoquote.epmarks`。已有日期消失、字段冲突或解析失败时停止，保留旧日历，先核实是否改期或撤销。集数范围见 `epcalendar.py`。对照长月的 `#rezeroneko`、播出窗口与 `epmarks.py` 中的特殊场次核实映射，再构建、校验并按授权部署。新建 `动画:第n集/猫语` 时参照同季页首和 Tab，按实际季、集填写查询（如 `{{Q|S4第n集}}`）。
