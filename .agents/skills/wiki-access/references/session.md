# 登录、跨站会话与编辑冲突

## 先区分故障

- 凭据：`uv run python src/tools/verify_wiki_access.py` 验证 pywikibot 和独立 API 会话的 zh 登录、沙盒读取，不编辑 wiki。凭据交给 `LoginManager`；预期末行 `ALL CHECKS PASSED`。
- 节流：`uv run python src/tools/test_pwb_throttle.py` 默认只预载，获准加 `--apply` 才写一次 zh 沙盒并回读。成功不代表无退避或持续负载安全。429 和 `Retry-After` 见[限速文档](../../../../docs/cloudflare-429.md)。
- `assertuserfailed`：区分首次取 `userinfo` 已匿名、缓存会话失效和跨站请求交错。[`Forcing re-login` 不能证明重新提交了凭据或服务器已作废会话](../../../../docs/wiki-api.md#登录断言与编辑冲突)。
- 日志异常：先建站再调用 `handle_args` 会触发警告，文件日志格式化也可能报错。先核实退出码和线上修订，不直接重跑。

## 跨站任务复验

1. 按 **pywikibot-update** 核对 `families/re0_family.py` 的匿名 Cookie 隔离和 `tests/test_fork_sessions.py`。
2. `interwiki -async` 会让外站读取与 zh 保存交错。用 zh 只读 POST `action=query&meta=userinfo&assert=user` 代替编辑，在每次发送前（含重试）插入 en `preloadpages`。逐次检查响应，第一次就应返回 zh 账号且不重登。不要只看 `submit()` 最终结果，也不要记录 Cookie 或令牌。`-simulate` 跳过编辑请求，覆盖不到这个窗口。
3. 有断点时，在仓库根模拟回放：`uv run python pwb/pwb.py interwiki -async -localonly -restore -auto -force -simulate`。按标题核对差异及 `Aborted processing`；正常退出也可能跳过跨语言冲突页。用 `python -c` 插桩时，在导入 pywikibot 前将 `pwb/` 放到 `sys.path` 首位，否则可能找不到 `scripts.i18n` 编辑摘要。

## 编辑冲突复验

只用获准的 zh 测试页。确认 `latest_revision.user` 是**另一个账号**，用旧 `baserevid` 和 `basetimestamp` 验证 `EditConflictError`。同账号连存不能模拟并发用户。即使预期冲突也须独立回读。
