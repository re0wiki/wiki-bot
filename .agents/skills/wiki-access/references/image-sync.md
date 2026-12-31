# 图片与外部视频同步

用 `src/scripts/re0_image.py` 做 en → zh 差量同步。`uv run python main.py image -s` 只列差量，跳过下载、上传和视频导入，不能据此确认 CDN 可达、视频 ID 无冲突或待核项已落库。正式投递前核实目标站和实际登录身份。页面里的图库正文另见 [图库回放](gallery-sync.md)。

## 原图下载

- 只读复验：用 en `FilePage` 列表和独占临时目录调用 `download_all(images, tmp_dir)`，核对返回的成功项、推迟数及文件 SHA-1。不要调用上传或导入函数。保留返回的 `(FilePage, 独占路径)` 配对；净化文件名或忽略大小写会合并不同原图。
- `download_original()` 通过 `src/image_cdn.py` 的独立无头浏览器访问 `images.wikia.com`，不用个人会话。保留 `format=original` 与 `cb=<文件修订时间戳>`。`FileInfo` 会剥掉查询串，缺 `cb` 可能拿到旧版。CDN 可能去掉 JPG 的 18 字节 JFIF APP0 段；补回合法候选后仍须与 API 原始 SHA-1 完全一致，否则失败。
- 只有下载收到 `403` 且 `CF-Mitigated: challenge` 才按验证页推迟。记录首个受阻标题、含该项的剩余数和 `CF-Ray`，停止后续下载。已校验的文件仍可上传，视频单独核对。普通 403、429、`Retry-After`、浏览器故障、校验或写入失败不能当作验证页。
- 仅无其他错误时返回 `src.jobs.IMAGE_CDN_CHALLENGE`。`main.py` 把受阻记入 `errors`，保留 `image_sync` 上次完整检查，下一轮重算差量。`Sleeping for 6.2 seconds` 也可能是下载前的 25 倍本地读间隔，不凭此认定服务端限流。

## 图片上传与核销

1. 用 `File:` 加原始裸名构造目标，保留文件名内的冒号。核对站点、文件命名空间及规范名；上传前将最新 `imageinfo` 与最初的 zh 清单快照对照。站点禁用 URL 服务端上传（`copyuploaddisabled`）。
2. `upload_one()` 上传后独立回读目标 SHA-1。响应丢失但原图已落库就核销；结果不明、限流或目标已变时不要重发。
3. 仅原图**上传**明确被拒（含非 JSON 403），且回读确认线上仍未变，才用 Pillow 无损重编码。只接受 IHDR 位深为 8 的静态 PNG；其他位深和 APNG 明确报错。输出到同目录独占临时文件，不覆盖原图或同名候选。重新解码核对 RGBA 像素及 sRGB/gAMA/DPI。兜底前再查线上版本，上传后按**重编码文件**的 SHA-1 回读，不与 en 压缩字节混比。

CDN、缓存与上传误报的对照见 [图片同步实测](../../../../docs/image-download.md)。进度条和分级日志用 `uv run pytest tests/test_image.py -k image_progress` 复验终端与重定向；保留 `pywiki` 分级处理器，`logging_redirect_tqdm` 合并会沿用首个处理器的级别上限，漏掉警告和错误。

## 外部视频（`video/youtube`）

**先查身份。** 无扩展名的视频文件页只有缩略图，不能当图片上传。用 `list=allimages&aiprop=mime` 筛选，`fetch_video_ids(site, titles)` 从 `prop=imageinfo&iiprop=metadata` 返回 `(ids, errors)`。同名也查 ID：同 ID（含异名页）跳过，不同 ID 或非视频占名记为冲突；不覆盖、不强投 `-2`。处置占位页另需授权。en 个别元数据缺失不阻止其他项；zh 清单有缺口则暂停新投递，只核销已确认项。

**再核对待办。** `import_videos` 按 `videoId` 去重，返回失败或待核数。常驻任务传入 zh 全量 `existing_ids`；独立调用省略时只对待核 ID 做只读补查，仍可能投递新候选。它不是只读检查入口。

- 正式导入用 `Special:NewFiles` 的内部 `wikia.php` 端点（`Fandom\Video\IngestionController` 的 `uploadVideo`）。`fresh_csrf()` 经 `simple_request` 取当前会话的 `meta=tokens&type=csrf`，不用 `site.tokens["csrf"]` 缓存。仅明确的 edit token 错误可重取后重试一次，再失败查日志与线上目标。
- POST 前将意图记入 `.cache/re0_image_pending_videos.json`。文件页标题由 YouTube 当前值决定，[同名冲突可能另建文件页](../../../../docs/wiki-api.md#外部视频导入)。即使返回 `success`，也须独立回读实际标题与 `imageinfo`，以同一 `videoId` 核销。
- 超时、中断或结果不明时先查 zh 文件清单和元数据。最近上传里没找到不证明未落库，可稍后再读；未确认前保留记录，不补投。只有明确失败才允许另次投递。
