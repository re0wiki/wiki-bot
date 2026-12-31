# 会话与限速诊断

## 先区分故障

- 凭据：`uv run python src/tools/verify_wiki_access.py` 验证 pywikibot 和独立 API 会话的 zh 登录、沙盒读取，不编辑 wiki。凭据交给 `LoginManager`；预期末行 `ALL CHECKS PASSED`。独立会话的登录 POST 不自动重试，失败后先核对状态和服务端退避。
- `assertuserfailed`：区分首次取 `userinfo` 已匿名、缓存会话失效和跨站请求交错。[`Forcing re-login` 不能证明重新提交了凭据或服务器已作废会话](../../../../docs/wiki-api.md#登录断言与编辑冲突)。
- 日志异常：先建站再调用 `handle_args` 会触发警告，文件日志格式化也可能报错。先核实退出码和线上修订，不直接重跑。

## 限速诊断与恢复

1. 核对失败请求的主机、HTTP 方法、状态码、`Retry-After` 和响应类型，区分 Cloudflare 拦截页（HTTP 429、页面错误码 1015 等）、MediaWiki JSON 的 `ratelimited` 和本地 throttle 等待。不要记录 Cookie、令牌或登录表单。日志含义、动作限额和负载实测见[限速机制](../../../../docs/cloudflare-429.md)。
2. 核对 `user-config.py`、并发进程、单轮请求量与连续运行时间。常驻循环和临时全站扫描可能叠加。减少请求、错开任务，遵守服务端退避，不以重启或删文件代替等待。
3. 允许请求后，用**同一通路的只读请求**验证。若失败的是 POST，先用最小 POST 查询 `siteinfo`，再核对原业务的只读路径；GET 成功不能证明 POST 恢复。写操作是否成功另查目标修订，不能盲重发。

复验节流配置用 `uv run python src/tools/test_pwb_throttle.py`，默认只预载最多 100 页。仅获准测试写入时加 `--apply`，向 zh 沙盒追加一次并独立回读。`ALL CHECKS PASSED` 不能替代检查 429、退避日志和持续负载。

## 跨站任务复验

1. 对照 [fork 的会话与请求约定](../../../../docs/pywikibot-fork.md#会话与请求)，核对 `families/re0_family.py` 的匿名 Cookie 隔离和 `tests/test_fork_sessions.py`。
2. `interwiki -async` 会让外站读取与 zh 保存交错。用 zh 只读 POST `action=query&meta=userinfo&assert=user` 代替编辑，在每次发送前（含重试）插入 en `preloadpages`。逐次检查响应，第一次就应返回 zh 账号且不重登。不要只看 `submit()` 最终结果，也不要记录 Cookie 或令牌。`-simulate` 跳过编辑请求，覆盖不到这个窗口。
3. 有断点时，在仓库根模拟回放：`uv run python pwb/pwb.py interwiki -async -localonly -restore -auto -force -simulate`。按标题核对差异及 `Aborted processing`；正常退出也可能跳过跨语言冲突页。用 `python -c` 插桩时，在导入 pywikibot 前将 `pwb/` 放到 `sys.path` 首位，否则可能找不到 `scripts.i18n` 编辑摘要。

## 编辑冲突复验

只用获准的 zh 测试页。确认 `latest_revision.user` 是**另一个账号**，用旧 `baserevid` 和 `basetimestamp` 验证 `EditConflictError`。同账号连存不能模拟并发用户。即使预期冲突也须独立回读。
