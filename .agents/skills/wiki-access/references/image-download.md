# 图片同步实测记录

本文保存图片下载/上传方案的实测证据；当前执行规则见 `../SKILL.md` 的「图片下载与上传」节。

## static CDN 403 与客户端对照（2026-11-02）

- `static.wikia.nocookie.net` 间歇返回 **HTTP 403 + `Cf-Mitigated: challenge`**，
  正文是挑战 HTML，不是图片。同一 URL 可在三张连续失败后于稍后恢复 200；
  正式任务中 static + curl 浏览器头曾三张全部失败，后续密集及分时测试又全部成功，
  因此不能据单次成功认定方案稳定。
- 只换浏览器 UA、给 pywikibot `http.fetch` 补 `Sec-Fetch` 均无效；系统 curl 补浏览器头
  仍间歇失败。`curl_cffi` 0.17.0 一次返回 200 后连续返回 403，也不稳定。
- `images.wikia.com` 使用相同路径与 `format=original`。默认 curl 与默认 pywikibot
  在 10 轮密集 + 5 轮每分钟对照中均 **15/15** 返回正确原图；三张实际待同步 PNG
  亦逐张校验 SHA-1 一致。实现保留原 `FilePage.download()` 的 25×读限速与 SHA-1 校验。
- `vignette.wikia.nocookie.net` 的默认客户端表现与 static 相同，没有收益。
- 全新 headless Edge 等 30 秒仍未通过挑战；headful Edge 能取到原图且 SHA-1 一致，
  但需要可见浏览器，不适合作为当前常驻方案。

## 两个 CDN 主机都返回验证页（2026-12-26）

- 12 月 25、26 日两次任务的同一批 6 张图均在 `images.wikia.com` 下载时报 403。26 日用 pywikibot `http.fetch` 逐一复测，6 个 URL 均与日志一致，响应均为 `403`、`CF-Mitigated: challenge`、`text/html`，无 `Retry-After`。已在两站核实 SHA-1 相同的 47 卷封面也收到同样的验证页。
- `Green Room Spirit.png` 的 en `imageinfo` 查询正常。用同一客户端直接取 API 返回的 `static.wikia.nocookie.net` URL，原样和追加 `format=original` 都收到验证页；在 images 上改用 `src.wiki_http.UA` 也一样。单凭这些响应不能确定触发验证的具体规则或恢复时间。
- 在 `images.wikia.com` 用 Playwright 启动独立 Edge 会话，有窗口和无头模式各一批均通过 6/6；无头模式前后用 pywikibot 读同一张 `Green Room Spirit.png` 仍为 403。关闭页面脚本后用 `download_all()` 复验，6 张落盘文件大小与 SHA-1 均匹配 en，其中 JPG 需恢复 JFIF APP0。有窗口的 Edge 访问 static 曾成功也曾停在验证页，不能由一批成功推断长期可用。

## 其他入口

- `Special:FilePath` / `Special:Redirect/file` 最终返回 WebP，不是原图。
- 文件页 `?action=download` 跳至文章 HTML；`Special:Download` 返回 404。
- URL 服务端上传仍被站点禁用：账号虽有 `upload_by_url` 权限且 `action=upload`
  暴露 `url` 参数，实际提交仍返回 `copyuploaddisabled: Upload by URL disabled.`。
  权限与 API 参数存在不代表功能可用。

## 元数据边界

抽样 JPG 时 static/images/vignette 三处返回字节完全相同，但均与 API
`latest_file_info` 的大小/SHA-1 不同（2026-11-02 实测）。因此响应与元数据不一致不能
归因于 images 别名；既有 SHA-1 校验会拒绝此类内容，不应为绕过失败而删除校验。

### JPG 被剥除 JFIF APP0（2026-12-16）

- 两张持续失败的 JPG 在两个 CDN 入口均比 API 元数据少 **18 字节**，像素尺寸不变；
  下载体在 SOI 后直接出现量化表，缺失的是标准 18 字节 JFIF APP0 段。
- 按 JFIF 版本、单位与常见 DPI 候选补回 APP0，并逐个计算 SHA-1，两个文件都能与
  API 的原始 SHA-1 **精确匹配**：一例为 1×1，另一例为 96×96 DPI。
- 合规修复只能接受「补回候选段后 SHA-1 与 API 完全一致」的结果；不能放宽成
  尺寸一致、大小只差 18 字节就通过。候选未命中时仍应响亮失败。

### images 别名旧缓存与 `cb`（2026-12-16）

- pywikibot `FileInfo.update()` 会把 imageinfo URL 的查询串全部剥掉，连版本参数
  `cb=<上传时间戳>` 也不保留。
- 47 卷封面实测：en API 最新版为 1240×1760；`images.wikia.com` 无 `cb` 的
  `revision/latest?format=original` 返回旧版 1114×1600，且字节与 zh 现有旧版
  完全一致。static 同刻返回正确新版；images 补上 en API 的 `cb` 后也返回正确新版，
  SHA-1 匹配。
- 因此使用 images 别名时也必须按文件修订时间戳补 `cb`，不能把 host 替换等同于
  完整保留原 imageinfo URL 的版本语义。

## 上传的 Cloudflare 内容误报（2026-12-16）

- `Episode 23 Possessed Mokane No3.png` 原图约 1 MB，下载与 SHA-1 校验正常，但
  zh 上传持续出现连接重置或 Cloudflare 403「Attention Required!」。
- 使用**无效 CSRF token** 做无写入 multipart 对照（服务器只会返回 `badtoken`，
  不可能保存文件）后确认：同字节换 Sandbox 文件名仍被 403；68 字节 PNG 和
  同长度全零数据均正常返回 `badtoken`。误报针对文件内容，不是文件名、大小、
  登录态或 token。
- 二分定位到首个 IDAT 的 485 字节区间，再逐段对照确认触发序列是压缩流中偶然
  出现的 11 字节 `<?=;;{~||zt`：该序列单独发送被 403；原文件仅替换其中一个
  字节即通过 Cloudflare。第二处不带此上下文的 `<?=` 不触发，不能简化成对所有
  `<?=` 的过滤。
- 简单分成前后两块不能保证绕过：包含完整触发序列的前半块仍被 403。按已知
  序列特调分块边界属于个案补丁，不应作为常驻通用方案。
- 输出必须使用同目录独占临时文件，避免覆盖同批已有的 `.recompressed.png`
  原图；仅接受 IHDR 位深为 8 的静态 PNG，其他位深与 APNG 响亮失败。
- Pillow 无损解码/重编码后的 PNG 逐像素一致，sRGB/gAMA/DPI 保持不变，且通过
  同一无效 token 预检（正常返回 `badtoken`）。代价是文件压缩字节与 en 不再一致。
- 正式实跑已用该兜底成功上传上述 Episode 图片；zh 重编码文件为 724513 字节，
  与 en 逐像素及 sRGB/gAMA/DPI 一致。其余 7 张待同步图片的 en/zh SHA-1 均一致，
  最终差量为 0。
