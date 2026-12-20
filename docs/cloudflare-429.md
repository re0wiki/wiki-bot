# Fandom 的 HTTP 429：诊断与限速

运行约束见 `AGENTS.md`「读写 wiki」，实际读写间隔见 `user-config.py`，轮间休眠见 `main.py` 的 `CYCLE_SLEEP`。下列数据来自 rezero.fandom.com 的特定负载，不是 Cloudflare 公布的配额或稳定阈值。

## 先确认哪一层在等待

1. 看失败请求的主机、HTTP 方法、状态码、`Retry-After` 和响应类型。Cloudflare 拦截页（HTTP 429、页面错误码 1015 等）、MediaWiki JSON 的 `ratelimited` 和本地 throttle 等待不是同一件事。不要记录 cookie、令牌或登录表单。
2. 核对 `user-config.py`、并发进程、单轮请求量与连续运行时间。常驻循环和临时全站扫描可能叠加。减小请求量、避免任务重叠，尊重服务端退避，不以重启或删文件代替等待。
3. 恢复时用**同一通路的只读请求**验证。若失败的是 POST，先在允许请求后用最小 POST 查询 `siteinfo`，再核对原业务的只读路径；GET 成功不能证明 POST 恢复。写操作是否成功另查目标修订，不能盲重发。

## 客户端机制

- `pwb/pywikibot/comms/http.py` 的 `request()` 从响应头更新 `site.throttle.retry_after`，无该头时按 0 处理。`throttle.py` 的 `Throttle.get_delay()` 将 `retry_after` 与常规延迟取较大值；`maxthrottle` 只钳制常规延迟。`waittime()` 再扣除已经过去的时间。
- `Waiting … before retrying` 属于 API 重试退避；`Sleeping for …` 表示 throttle 等待，需结合响应头判断是否由 `Retry-After` 引起。默认值按所用 fork 的 `pwb/pywikibot/config.py` 核对，读写的 `read_maxlag`、`write_maxlag` 分开。
- `retry_after` 是进程内状态。`throttle.ctrl` 用于协调并发进程，不持久化服务端处罚。2026-08-10 实测新进程首发仍可收到 429；删除 `throttle.ctrl` 不能解除服务端限流。

## 客户端差异与归因边界

2026-08-10，同一 IP 下 curl 带 Pywikibot UA 的 GET 返回 200，Python requests/pywikibot 收到 429，curl 的编辑 POST 命中错误码 1015 的拦截页。观测到的 `Retry-After` 最长达 6896 秒。客户端、请求方法、参数和负载都有可能不同，不能由这组对照确定 TLS 指纹独立计数、跨天处罚记忆或固定的递增规律。

## 短时负载实测（2026-07）

这些结果只描述当次环境，不能用来降低项目节流底线，也不保证常驻负载安全。

- 读：50 页一批的 `prop=revisions` GET，间隔 ~0.5–1s → 28228 页零 429（2026-07）。
- 写：间隔 ~5s，BotPassword 登录会话 → 293 次编辑零 429（2026-07）。
- pywikibot UA / 浏览器 UA / curl UA 对照测试均返回 200；改 UA 不是已验证的恢复手段。
- 事故前配置 `minthrottle=0, put_throttle=0`：~7-8 req/s 读，约 4500 次请求 / 10 分钟后触发 429。
- 复测（2026-07，探测脚本 `src/oneoff/probe_read_rate.py` / `probe_write_rate.py`）：
  - 读：`list=allpages` GET，间隔 0.35s / 0.25s / 0.20s 各 300 请求（~3.8 req/s 持续 4.5 分钟）→ 零 429。
  - 写：沙盒连续小编辑，间隔 2s×10 + 1s×10 → 零 429（样本小，故配置取 2s 而非 1s）。
- 边界探测（2026-07，`src/oneoff/probe_read_boundary.py` / `probe_write_boundary.py`）：
  - 读：间隔 0.15s → 0.10s → 0.05s → 0.02s → **全速** 逐级加压，共 3000 请求 / 14 分钟
    → **零 429**。当时单连接受 RTT（约 0.26s）限制，吞吐约 3.8 req/s；继续减小间隔未见提速。
  - 写：0.5s×20 + 0.25s×20 通过后，全速档在第 40+ 次编辑被拦——但不是 Cloudflare 429，
    是 **MediaWiki 自身编辑限速**（见下文）。

## 持续负载与恢复验证（2026-08-13）

- 当时配置为读 0.25s、写 2s，无并发进程，循环轮间没有休眠。被拦的 `fixing_redirects` 轮次只读，按分钟统计未见明显尖峰。
- 当天首轮 09:03 开始，其中 `fixing_redirects` 在 09:55–11:25 发出约 1.5 万次请求。第二轮 11:53 开始，该任务 12:39 启动，记录到 2221 次请求后于 13:02 首遇 429。全天累计约 1.8 万次请求。
- 这次 429 发生在长时间连续运行后。累计请求量是需要控制的风险，不能据此推算配额窗口、固定触发量或剩余百分比。批量获取并本地解析重定向表与链接的方案（`src/scripts/re0_fixing_redirects.py`）当次单轮约 210 次请求，明显少于逐链接查询。
- 受限期间最小 POST `siteinfo` 也返回 429，GET 返回 200。`Retry-After` 采样为 3600@13:02、1345@13:39、790@13:48、663@13:50、407@13:55，指向同一约 14:02 的解禁时间；期间探测未见解禁点移动。只测 GET 曾两次误判恢复。

## MediaWiki 动作限额

2026-07 的 `action=query&meta=userinfo&uiprop=ratelimits` 观测如下。按较严的适用窗口估算连续操作间隔；实际限额以当前账号与站点返回为准。触发时是 API 错误 `ratelimited`，不是 HTTP 429。

| 动作 | 当时的窗口 | 调度依据 |
|---|---|---|
| edit | user 40/60s，bot 80/60s | 写间隔至少遵守项目配置，不取理论极限 |
| move | bot 80/60s，sysop 20/60s | 当时较严窗口折合 3s/次，密集移动还要考虑动作限额 |

## `-async` 与请求叠加

- `-async` = `page.save(asynchronous=True)` → 请求进 `page_put_queue`，
  由**单个**后台守护线程（`_putthread`，`pywikibot.async_manager`）串行取出执行。
  不是多线程并发写，写仍然排队逐个发。
- 后台保存仍走 `site.throttle`。读写锁分离，写只等 `last_write`，读参考 `last_read` 和 `last_write` 中较晚者，所以写可以紧接着读发出。不同站点的 Throttle 和其他进程还会影响同一主机的合计负载。
- `src/oneoff/probe_async_concurrency.py` 的样本中，主线程预载 2000 页与 80 次异步沙盒写交叠，结束时 `retry_after=0`。这个终值不能排除中途出现过退避。

## 执行与验证

- 优先使用 pywikibot、`site.simple_request` 和批量预取。减少单轮请求数、保留轮间休眠，不能靠缩短 `retry_after` 治理限流；不为此给 fork 加钳制补丁。
- 只有库无法覆盖时才用裸 requests。显式设置 UA，读写间隔不低于项目配置，并遵守各动作更严格的限额和 `Retry-After`。登录 POST 也需退避；认证诊断 `src/tools/verify_wiki_access.py` 不提供通用重试封装。
- `src/tools/test_pwb_throttle.py` 预载最多 100 页并实际追加一次 zh 沙盒编辑。只在获准测试写入时运行并回读；`ALL CHECKS PASSED` 不包含 `get_delay()` 断言，也不能代替检查 429、退避日志和持续负载。
