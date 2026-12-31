# 长月原创推文的来源与覆盖

增量收录以 `nezumiironyanko` 的原创为准，含长文，不含转推和官推。采集、补漏与导出合流见 [nekoquote-incremental](../.agents/skills/nekoquote-incremental/SKILL.md)。以下是特定样本的观测，不是接口保证。

## FxTwitter 时间线

[API 文档](https://docs.fxembed.com/api/introduction) · [OpenAPI](https://api.fxtwitter.com/2/openapi.json)

- 时间线混有转推，页内顺序不严格，可能重复。请求 `count=100` 曾只返回 20 条；`since` 在带游标的后续页未继续过滤，不能代替按 `cursor.bottom` 翻页和核对边界。`is_note_tweet=true` 的样本中 `text` 含完整长文。`/2/search` 的 `from:` 查询曾返回 404。
- 2026-12-16 同一路径约两分钟内先后返回 404、500、200；[上游问题记录](https://github.com/FxEmbed/FxEmbed/issues/2303)也有时间线间歇 404 的报告。错误响应里的空 `results` 不能证明时间线结束。

## 漏收对照

2026-10-26 对照 [X 原创时间线](https://x.com/nezumiironyanko?filter=posts)与本地库，发现 10 月 12 日的 `2109591572061020504`、`2109607854743400823` 和 10 月 18 日的 `2111733988796899816` 三条 `#リゼロ小話` 长文漏收。同期中文 FBK 频道的 400 条消息中没有这些 ID，普通短推和转推仍在到达。中英文 FBK 转发共用上游，不能互作独立兜底。

- [teapaw HTML](https://teapaw.org/nezumiironyanko?filter=posts) 首页样本可从 `.timeline-item` 关联 ID、从 `.tweet-content` 取得这三条的全文；RSS（含 `?filter=posts`）没有它们。HTML 结构可能变化，RSS 空缺不能证明停更。
- [X 用户时间线](https://docs.x.com/x-api/users/get-posts)提供分页和过滤参数，项目未做凭据实测；使用前核对[计费](https://docs.x.com/x-api/getting-started/pricing)与授权。[ReZeroDB 作者推存档](https://rezerodb.com/series_meta/author_tweets)适合按作品补查，不作为实时同步依据。
