"""图片差量同步（en → zh，只增不删）。

2026-08-13 重写：原实现两侧全量 FilePage + calc_diff 里 latest_file_info
逐页懒加载（history=True，每张共有图两侧各 1-2 次请求，总计 ~2N 次）。
现改为：两侧 list=allimages&aiprop=timestamp 各 500/批（时间戳随列表同批
返回，列表上限匿名即 500，不依赖登录——Fandom 会话不稳定，见 AGENTS.md
坑节），内存比对差量；缺失或过时才下载/上传（差量通常很小）。

2026-09-11：aiprop 加 mime。mime=video/youtube 的不是真实文件，是 Fandom
从 YouTube 导入的外部视频（无扩展名的伪文件：FilePage 构造直接 ValueError，
「下载」只能拿到缩略图）。按名称差量改用站内端点
wikia.php?controller=Fandom\\Video\\IngestionController&method=uploadVideo
从 YouTube 重新导入（videoId 取自 en 侧 imageinfo metadata；该端点即
Special:NewFiles「添加视频」按钮的前端调用，是 Nirvana 内部接口，不走
api.php 上传）。创建的文件页标题与正文自动取自 YouTube 当前值。
视频标题保持 en 侧原名（外语原文），不做译名归一——re0_move 对 File
空间无有效扩展名的标题有硬性跳过。

同步约束：
- 下载/上传按项绑定独占本地路径，不按标题重建路径：as_filename 会合并
  不同字符，且 Windows 文件名通常不区分大小写。
- 视频按 YouTube videoId 查重（zh 已有同 videoId 的轮换标题或 -2 页即跳过，
  同批同 videoId 只导入一次）；导入端点成功回执不等于落库标题，必须独立
  回读最近上传与 imageinfo metadata 核对实际创建标题与 videoId。
- POST 前在 .cache/re0_image_pending_videos.json 记投递意图；未确认不重发。
  只有明确的 edit token 错误才重取 fresh_csrf 重试一次。zh 视频身份清单不完整
  时不投新视频，其他单项错误记录标题和原因，批末汇总后非零退出。
"""

import hashlib
import json
import sys
import time
from http import HTTPStatus
from os import path
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlencode

from PIL import Image, PngImagePlugin
from tqdm import tqdm

import pywikibot as pwb
import pywikibot.config
from pywikibot.comms import http
from pywikibot.tools import compute_file_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.atomic_json import write_json

YOUTUBE_MIME = "video/youtube"
PENDING_VIDEOS = (
    Path(__file__).resolve().parents[2] / ".cache" / "re0_image_pending_videos.json"
)
VIDEO_METADATA_BATCH = 25
READBACK_ATTEMPTS = 4
READBACK_INTERVAL = 3.0


def list_images(site) -> dict[str, dict[str, str]]:
    """{图片名（无命名空间前缀）: {"ts": 最新版本时间戳, "mime": MIME 类型}}。

    时间戳与 mime 随列表同批返回。以 name 为键：en/zh 的 File 命名空间
    本地化名不同（File:/文件:），跨站比对必须避开标题形式。
    """
    out = {}
    cont = {}
    seen_cursors = set()
    while True:
        data = site.simple_request(
            action="query",
            list="allimages",
            aiprop="timestamp|mime",
            ailimit="max",
            formatversion="2",
            format="json",
            **cont,
        ).submit()
        for img in data["query"]["allimages"]:
            if img["name"] in out:
                raise ValueError(f"图片清单重复：{img['name']}")
            out[img["name"]] = {"ts": img["timestamp"], "mime": img["mime"]}
        if "continue" not in data:
            break
        cont = data["continue"]
        token = tuple(sorted(cont.items()))
        if not token or token in seen_cursors:
            raise ValueError("图片清单分页游标为空或重复")
        seen_cursors.add(token)
    return out


def calc_diff(
    en: dict[str, dict[str, str]], zh: dict[str, dict[str, str]]
) -> tuple[list[str], list[str]]:
    """(普通文件差量, 视频差量)：en 有而 zh 缺失或过时的标题。

    普通文件比时间戳（ISO 字典序即时间序）；视频只补缺失——导入端点
    不能更新已有视频。这里按 en 名称筛出候选缺失视频，导入前再由
    import_videos 按 videoId 对 zh 实际已有视频（含轮换标题与 -2 页）查重。
    只增不删：en 侧删除/改名的图片不会在 zh 侧清理——残留无害，删除还要
    同步更新引用，不值得（2026-07-31 已决策维持，见 docs/todo.md）。
    """
    normal = [
        t
        for t, i in en.items()
        if i["mime"] != YOUTUBE_MIME and (t not in zh or zh[t]["ts"] < i["ts"])
    ]
    videos = [t for t, i in en.items() if i["mime"] == YOUTUBE_MIME and t not in zh]
    return normal, videos


def _match_requested_title(page_title: str, batch: list[str]) -> str | None:
    bare = page_title.split(":", 1)[1] if ":" in page_title else page_title
    bare_norm = bare.replace("_", " ")
    for t in batch:
        if t == bare or t.replace("_", " ") == bare_norm:
            return t
    matches = [t for t in batch if t.replace("_", " ").lower() == bare_norm.lower()]
    return matches[0] if len(matches) == 1 else None


def _video_id_from_page(page: dict) -> str:
    if page.get("missing") or not isinstance(page.get("imageinfo"), list):
        raise ValueError("missing page or imageinfo")
    infos = page["imageinfo"]
    if not infos or not isinstance(infos[0], dict) or infos[0].get("filemissing"):
        raise ValueError("empty or missing file imageinfo")
    raw_md = infos[0].get("metadata")
    if isinstance(raw_md, dict):
        md = raw_md
    elif isinstance(raw_md, list):
        md = {
            m["name"]: m.get("value")
            for m in raw_md
            if isinstance(m, dict) and isinstance(m.get("name"), str)
        }
    else:
        md = {}
    vid = md.get("videoId")
    if not isinstance(vid, str) or not vid.strip():
        raise ValueError("missing or invalid videoId in metadata")
    return vid.strip()


def fetch_video_ids(site, titles: list[str]) -> tuple[dict[str, str], dict[str, str]]:
    """批量取视频名的 YouTube videoId（imageinfo metadata，匿名可读）。

    返回 (ids, errors)：两者键均为请求时传入的无前缀标题（保证每项可回溯）。
    单项坏 metadata（缺页、缺 imageinfo、缺/空 videoId）或单批请求异常只记入
    errors 并打 error 日志，不影响其余项与后续批次取得 videoId。
    """
    out: dict[str, str] = {}
    errors: dict[str, str] = {}
    for i in range(0, len(titles), VIDEO_METADATA_BATCH):
        batch = list(dict.fromkeys(titles[i : i + VIDEO_METADATA_BATCH]))
        if not batch:
            continue
        try:
            data = site.simple_request(
                action="query",
                titles="|".join(f"File:{t}" for t in batch),
                prop="imageinfo",
                iiprop="metadata",
                formatversion="2",
                format="json",
            ).submit()
            pages = data.get("query", {}).get("pages", []) or []
            if isinstance(pages, dict):
                pages = list(pages.values())
        except Exception as e:  # noqa: BLE001 - 本批失败逐项记录后继续后续批次
            for t in batch:
                errors[t] = f"metadata query failed: {e}"
                pwb.logging.error("Bad video metadata for %s: %s", t, errors[t])
            continue

        for page in pages:
            if not isinstance(page, dict) or not isinstance(page.get("title"), str):
                continue
            req = _match_requested_title(page["title"], batch)
            if req is None:
                continue
            try:
                out[req] = _video_id_from_page(page)
                errors.pop(req, None)
            except Exception as e:  # noqa: BLE001 - 坏 metadata 单项可追踪
                if req not in out:
                    errors[req] = str(e)
                    pwb.logging.error("Bad video metadata for %s: %s", req, e)
        for t in batch:
            if t not in out and t not in errors:
                errors[t] = "page not found in API response"
                pwb.logging.error("Bad video metadata for %s: %s", t, errors[t])
    return out, errors


def fresh_csrf(site) -> str:
    """裸取当前会话的 csrf token（不用 TokenWallet 缓存）。

    token 绑定会话；Fandom 跨站流量互踢后 pywikibot 自愈重登换新会话，
    TokenWallet 缓存不感知轮换会继续发旧 token（2026-09-11 实测：en 侧
    读图后 import 全批 400 "provide a valid edit token"）。simple_request
    的 api 请求内嵌 userinfo，会话已被作废时会先触发自愈重登，返回的
    就是新会话的 token。
    """
    return site.simple_request(
        action="query", meta="tokens", type="csrf", format="json"
    ).submit()["query"]["tokens"]["csrftoken"]


def readback_video(
    site,
    video_id: str,
    *,
    attempts: int = READBACK_ATTEMPTS,
    interval: float = READBACK_INTERVAL,
) -> str | None:
    """独立回读 zh 最近上传，返回 videoId 匹配的视频实际标题（无命名空间前缀）。

    导入端点创建标题取自 YouTube 当前值，冲突时还会加 -2 另建，不能按 en 名或
    POST 回执猜标题。找不到时稍作等待再查；只重读 API，绝不重发导入 POST。
    """
    for attempt in range(attempts):
        names: list[str] = []
        try:
            data = site.simple_request(
                action="query",
                list="allimages",
                aiprop="timestamp|mime",
                aisort="timestamp",
                aidir="descending",
                ailimit="50",
                formatversion="2",
                format="json",
            ).submit()
            for img in data.get("query", {}).get("allimages", []) or []:
                if (
                    isinstance(img, dict)
                    and img.get("mime") == YOUTUBE_MIME
                    and isinstance(img.get("name"), str)
                ):
                    names.append(img["name"])
        except Exception as e:  # noqa: BLE001 - 回读暂失败稍后再查
            pwb.logging.warning("Video readback list failed for %s: %s", video_id, e)
        if names:
            found, _ = fetch_video_ids(site, names)
            for name in names:
                if found.get(name) == video_id:
                    return name
        if attempt + 1 < attempts:
            time.sleep(interval)
    return None


def _classify_post_response(response) -> tuple[str, object]:
    """分类单次导入 POST 响应：token / success / definite_fail / unclear。"""
    try:
        status = int(response.status_code)
    except Exception:  # noqa: BLE001
        status = 0
    try:
        raw_text = response.text or ""
    except Exception:  # noqa: BLE001
        raw_text = ""
    try:
        result = response.json()
    except Exception:  # noqa: BLE001 - 非 JSON 正文按文本/状态码继续分类
        result = None

    if (
        200 <= status < 300
        and isinstance(result, dict)
        and result.get("success") is True
    ):
        return "success", result
    parts = [] if isinstance(result, dict) else [str(raw_text)]
    if isinstance(result, dict):
        for key in ("details", "error", "message", "msg"):
            value = result.get(key)
            if value is not None:
                parts.append(str(value))
    blob = " ".join(parts).lower()
    if status in (200, 400, 403) and ("edit token" in blob or "badtoken" in blob):
        return "token", result if result is not None else raw_text[:300]

    if 200 <= status < 300:
        if isinstance(result, dict) and result.get("success") is False:
            return "definite_fail", result
        return "unclear", f"unexpected HTTP {status} body: {raw_text[:200] or result}"
    if (
        status in (HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS)
        or status >= 500
        or status == 0
    ):
        return (
            "unclear",
            f"HTTP {status}: {result if result is not None else raw_text[:300]}",
        )
    return "definite_fail", f"HTTP {status}: {raw_text[:300] or result}"


def _load_pending(path: Path) -> dict[str, dict]:
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # 状态损坏时宁可非零停机也不盲发
        pwb.logging.error("Cannot read pending video state %s: %s", path, e)
        raise RuntimeError(f"Unreadable pending video state: {path}") from e
    if not isinstance(data, dict):
        raise TypeError(f"Invalid pending video state format: {path}")
    return {
        str(k): (v if isinstance(v, dict) else {"reason": str(v)})
        for k, v in data.items()
    }


def _save_pending(path: Path, pending: dict[str, dict]) -> None:
    if pending:
        write_json(path, pending, indent=2)
    else:
        path.unlink(missing_ok=True)


def import_videos(
    site,
    videos: dict[str, str],
    *,
    existing_ids: set[str] | None = None,
    state_path: Path | None = None,
) -> int:
    """把候选视频按 videoId 去重后经 Fandom 端点导入并独立回读核验。

    - existing_ids：zh 当前已有视频的 videoId 集合（由 main 全量取 zh 视频
      metadata 得到），同 videoId 已存在（含轮换标题、-2 另建页）即跳过。
    - 返回失败/未解决的视频数（0 表示全部核验成功或无待办）；单项失败不阻断
      其余项导入，由调用方在批尾汇总非零退出。
    - 结果不明先回读，仍未确认则持久化到待核 JSON；后续轮次只回读核对、不盲
      重发 POST，直到 zh 上出现同 videoId 才核销。只有明确 token 错误重取
      fresh_csrf 重试一次（POST 最多两次）。模拟模式不登录、不发 POST、不写状态。
    """
    if pwb.config.simulate:
        for title, video_id in videos.items():
            pwb.logging.info("SIMULATE: would import video %s (%s)", title, video_id)
        return 0

    path = state_path if state_path is not None else PENDING_VIDEOS
    pending = _load_pending(path)
    known_ids = set(existing_ids or ())

    changed = False
    for vid in list(pending):
        if vid in known_ids:
            del pending[vid]
            changed = True
            pwb.logging.info(
                "Pending video %s confirmed on zh; cleared from pending.", vid
            )
    if changed or (not pending and path.exists()):
        _save_pending(path, pending)

    failed_keys: set[str] = set()
    for vid, rec in pending.items():
        pwb.logging.error(
            "Pending video still unverified (not resending): videoId=%s title=%s reason=%s",
            vid,
            rec.get("title"),
            rec.get("reason"),
        )
        failed_keys.add(vid)

    queue: list[tuple[str, str]] = []
    seen_queued: set[str] = set()
    for title, video_id in videos.items():
        if not isinstance(video_id, str) or not video_id.strip():
            pwb.logging.error("Invalid videoId for %s: %r", title, video_id)
            failed_keys.add(f"invalid:{title}")
            continue
        if video_id in known_ids:
            pwb.logging.info(
                "Skip video %s (%s): videoId already exists on zh.", title, video_id
            )
            continue
        if video_id in pending:
            failed_keys.add(video_id)  # 待核未决，绝不盲重发
            continue
        if video_id in seen_queued:
            continue  # 同批多个 en 页指向同一 videoId 只导入一次
        seen_queued.add(video_id)
        queue.append((title, video_id))

    if not queue:
        return len(failed_keys)

    site.login()
    if site.user() != "IchiSanNi":
        raise RuntimeError("未登录预期的 zh 机器人账号")
    uri = (
        site.scriptpath()
        + "/wikia.php?"
        + urlencode(
            {"controller": r"Fandom\Video\IngestionController", "method": "uploadVideo"}
        )
    )
    token = fresh_csrf(site)
    ok = 0
    for title, video_id in tqdm(queue, "Importing videos"):
        if video_id in known_ids:
            continue
        if video_id in pending:
            failed_keys.add(video_id)
            continue
        yt_url = f"https://www.youtube.com/watch?v={video_id}"
        verified_title: str | None = None
        pend_reason = ""
        # POST 后进程可能在收到回执或回读前退出。先记意图，下一轮只能先核销。
        pending[video_id] = {"title": title, "reason": "已准备投递，结果待回读"}
        _save_pending(path, pending)
        for attempt in range(2):
            try:
                r = http.request(
                    site, uri, method="POST", data={"url": yt_url, "token": token}
                )
                kind, detail = _classify_post_response(r)
            except Exception as e:  # noqa: BLE001 - 超时/5xx 等按结果不明先回读
                kind, detail = "unclear", f"{type(e).__name__}: {e}"
            time.sleep(max(pwb.config.put_throttle, 2))

            if kind == "token" and attempt == 0:
                try:
                    token = fresh_csrf(site)
                except Exception as e:  # noqa: BLE001 - 取不到新 token 记明确失败
                    pwb.logging.error(
                        "Failed to refresh csrf token for %s (%s): %s",
                        title,
                        video_id,
                        e,
                    )
                    failed_keys.add(video_id)
                    break
                continue  # 仅明确 token 错误换新 token 重试一次

            if kind == "token":
                pwb.logging.error(
                    "FAILED to import %s (%s): token error persists after refresh: %s",
                    title,
                    video_id,
                    detail,
                )
                failed_keys.add(video_id)
                break
            if kind == "definite_fail":
                pwb.logging.error(
                    "FAILED to import %s (%s): %s", title, video_id, detail
                )
                failed_keys.add(video_id)
                break

            # success 与 unclear 都必须独立回读实际标题和 videoId；回读未果绝不重发 POST
            verified_title = readback_video(site, video_id)
            if verified_title is not None:
                break
            pend_reason = f"{kind}: {detail}"[:500]
            break

        if verified_title is not None or video_id in failed_keys:
            del pending[video_id]
            _save_pending(path, pending)
        if verified_title is not None:
            known_ids.add(video_id)
            ok += 1
            pwb.logging.info(
                "Verified video %s (%s) on zh as %s",
                title,
                video_id,
                verified_title,
            )
        elif video_id not in failed_keys:
            pending[video_id] = {
                "title": title,
                "reason": pend_reason or "unknown import outcome",
            }
            _save_pending(path, pending)
            failed_keys.add(video_id)
            pwb.logging.error(
                "UNVERIFIED video import %s (%s) saved to pending %s (will not resend): %s",
                title,
                video_id,
                path,
                pend_reason,
            )
    pwb.logging.info(
        "Imported %d/%d videos (%d failed or pending).",
        ok,
        len(videos),
        len(failed_keys),
    )
    return len(failed_keys)


def _restore_jfif_app0(
    data: bytes, expected_size: int, expected_sha1: str
) -> bytes | None:
    """还原 CDN 剥掉的 JFIF APP0；仅接受与 API 原始 SHA-1 一致的结果。"""
    if (
        not data.startswith(b"\xff\xd8")
        or data.startswith(b"\xff\xd8\xff\xe0")
        or len(data) + 18 != expected_size
    ):
        return None
    for minor in (0, 1, 2):
        for units in (0, 1, 2):
            for x_density in (1, 72, 96, 150, 300, 600):
                for y_density in (1, 72, 96, 150, 300, 600):
                    app0 = (
                        b"\xff\xe0\x00\x10JFIF\x00"
                        + bytes((1, minor, units))
                        + x_density.to_bytes(2, "big")
                        + y_density.to_bytes(2, "big")
                        + b"\x00\x00"
                    )
                    restored = data[:2] + app0 + data[2:]
                    if (
                        hashlib.sha1(restored, usedforsecurity=False).hexdigest()
                        == expected_sha1
                    ):
                        return restored
    return None


def download_original(image: pwb.FilePage, filename: str) -> bool:
    """经 images.wikia.com 下载原图并校验 SHA-1。

    static.wikia.nocookie.net 会对脚本客户端间歇返回 Cloudflare 403 challenge；
    images.wikia.com 提供相同内容，且接受 pywikibot 的默认 HTTP 客户端。
    pywikibot 会剥掉 URL 的 cb；必须按修订时间补回，否则 images 可能返回旧版。
    CDN 剥掉 JPG 的 JFIF APP0 时，只允许恢复后与 API SHA-1 完全一致的候选。
    """
    revision = image.latest_file_info
    url = revision.url.replace(
        "https://static.wikia.nocookie.net", "https://images.wikia.com", 1
    )
    url += (
        "&" if "?" in url else "?"
    ) + f"cb={revision.timestamp.totimestampformat()}&format=original"
    throttle = image.site.throttle
    throttle.set_delays(delay=25 * throttle.delay)
    throttle()
    throttle.set_delays()
    response = http.fetch(url, stream=True)
    if isinstance(response, Exception):
        raise response
    with response:
        if response.status_code != HTTPStatus.OK:
            pwb.logging.warning(
                "Unsuccessful request (%s): %s", response.status_code, url
            )
            return False
        with Path(filename).open("wb") as f:
            f.writelines(response.iter_content(chunk_size=100 * 1024))
    if compute_file_hash(filename) == revision.sha1:
        return True
    restored = _restore_jfif_app0(
        Path(filename).read_bytes(), revision.size, revision.sha1
    )
    if restored is None:
        return False
    Path(filename).write_bytes(restored)
    return True


def _local_filename(image: pwb.FilePage, directory: str) -> str:
    return path.join(directory, image.title(with_ns=False, as_filename=True))


def download_one(image: pwb.FilePage, tmp_dir: str) -> bool:
    """下载一张图片；失败时删除残留文件并返回 False。"""
    filename = _local_filename(image, tmp_dir)
    try:
        if download_original(image, filename):
            return True
        pwb.logging.error("FAILED to download %s", image.title())
    except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
        pwb.logging.error(e)
    Path(filename).unlink(missing_ok=True)
    return False


def _recompress_png(filename: str) -> str | None:
    """无损重编码 8 位静态 PNG；像素或关键元数据不一致时拒绝返回。"""
    source_path = Path(filename)
    with Image.open(source_path) as source:
        if source.format != "PNG" or getattr(source, "is_animated", False):
            return None
        # IHDR 的位深在第 24 字节；Pillow 会把 16 位真彩静默降为 8 位。
        with source_path.open("rb") as png_file:
            png_file.seek(24)
            if png_file.read(1) != b"\x08":
                return None
        source.load()
        info = dict(source.info)
        source_size = source.size
        source_rgba = source.convert("RGBA").tobytes()
        pnginfo = PngImagePlugin.PngInfo()
        if "gamma" in info:
            pnginfo.add(b"gAMA", round(info["gamma"] * 100000).to_bytes(4, "big"))
        if "srgb" in info:
            pnginfo.add(b"sRGB", bytes([info["srgb"]]))
        with NamedTemporaryFile(
            dir=source_path.parent,
            prefix=f"{source_path.stem}.",
            suffix=".recompressed.png",
            delete=False,
        ) as target_file:
            target_path = Path(target_file.name)
        keep_output = False
        try:
            source.save(
                target_path,
                format="PNG",
                pnginfo=pnginfo,
                compress_level=6,
                dpi=info.get("dpi"),
                icc_profile=info.get("icc_profile"),
                exif=info.get("exif"),
            )
            with Image.open(target_path) as target:
                target.load()
                valid = (
                    target.size == source_size
                    and target.convert("RGBA").tobytes() == source_rgba
                )
                for key in ("gamma", "srgb", "dpi"):
                    valid = valid and target.info.get(key) == info.get(key)
            if not valid:
                return None
            keep_output = True
            return str(target_path)
        finally:
            if not keep_output:
                target_path.unlink(missing_ok=True)


def _upload_file(image: pwb.FilePage, filename: str) -> bool:
    text = f"[[en:{image.title()}]]"
    target = pwb.FilePage(pwb.Site("zh", "re0"), image.title(with_ns=False))
    return target.upload(
        filename,
        comment=text,
        text=text,
        report_success=False,
        ignore_warnings=True,
    )


def upload_one(image: pwb.FilePage, filename: str) -> bool:
    """从绑定的 filename 上传 image；原图失败时以逐像素一致的 8 位静态 PNG 重编码文件重试。

    兜底保留像素与 sRGB/gAMA/DPI，但 zh 文件压缩字节和 SHA-1 可与 en 不同。
    """
    try:
        if _upload_file(image, filename):
            return True
    except Exception as e:  # noqa: BLE001 - 继续尝试下述无损重编码兜底
        pwb.logging.error(e)
    try:
        recompressed = _recompress_png(filename)
    except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
        pwb.logging.error(e)
        return False
    if recompressed is None:
        return False
    pwb.logging.info("Retrying upload of %s with recompressed PNG", image.title())
    try:
        return _upload_file(image, recompressed)
    except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
        pwb.logging.error(e)
        return False
    finally:
        Path(recompressed).unlink(missing_ok=True)


def download_all(
    images: list[pwb.FilePage], tmp_dir: str
) -> list[tuple[pwb.FilePage, str]]:
    """返回下载成功的 [(FilePage, 独占本地路径)]；失败文件绝不进入上传清单。

    每项写入独立序号子目录：Map.png/MAP.png（大小写不敏感文件系统）与
    Map A.png/Map?A.png（as_filename 同映射）不会互相覆盖或误删；返回的路径
    与下载时实际写入的路径一致，上传阶段不再按标题重算。
    """
    downloaded: list[tuple[pwb.FilePage, str]] = []
    for index, image in enumerate(tqdm(images, "Downloading images")):
        item_dir = Path(tmp_dir) / f"{index:05d}"
        item_dir.mkdir(parents=True, exist_ok=True)
        item_dir_str = str(item_dir)
        if download_one(image, item_dir_str):
            downloaded.append((image, _local_filename(image, item_dir_str)))
    return downloaded


def upload_all(items: list[tuple[pwb.FilePage, str]]) -> int:
    """按绑定的 (FilePage, 本地路径) 逐项上传并返回失败数；失败项不阻断后续项。"""
    pwb.Site("zh", "re0").login()
    failed = 0
    for image, filename in tqdm(items, "Uploading images"):
        if not upload_one(image, filename):
            failed += 1
    return failed


def main() -> None:
    # 必须消费 -simulate/-always 等全局参数：config.simulate 只在 handle_args
    # 里设置，不调用则 main.py -s 干跑对本脚本无效，会真实上传。
    pwb.handle_args()
    en = pwb.Site("en", "re0")
    zh = pwb.Site("zh", "re0")
    en_images = list_images(en)
    zh_images = list_images(zh)
    diff_titles, video_titles = calc_diff(en_images, zh_images)
    if pwb.config.simulate:
        # 干跑连下载都跳过（下载同样打 en 站），只报告差量
        pwb.logging.info(
            "SIMULATE: %d images and %d videos to sync, skip download/upload/import.",
            len(diff_titles),
            len(video_titles),
        )
        for title in diff_titles[:20]:
            pwb.logging.info("SIMULATE: would sync %s", title)
        if len(diff_titles) > 20:
            pwb.logging.info("SIMULATE: ... and %d more.", len(diff_titles) - 20)
        for title in video_titles:
            pwb.logging.info("SIMULATE: would import video %s", title)
        return
    failed = 0
    if diff_titles:
        diff = []
        for title in diff_titles:
            try:
                diff.append(pwb.FilePage(en, f"File:{title}"))
            except Exception as e:  # noqa: BLE001 - 单项构造失败可追踪，其余继续
                pwb.logging.error("FAILED to build FilePage for %s: %s", title, e)
                failed += 1
        with TemporaryDirectory() as tmp_dir:
            downloaded = download_all(diff, tmp_dir)
            failed += len(diff) - len(downloaded)
            failed += upload_all(downloaded)
    state_path = PENDING_VIDEOS
    if video_titles or state_path.exists():
        en_videos, en_md_errors = (
            fetch_video_ids(en, video_titles) if video_titles else ({}, {})
        )
        zh_video_names = [
            t for t, info in zh_images.items() if info["mime"] == YOUTUBE_MIME
        ]
        zh_videos, zh_md_errors = (
            fetch_video_ids(zh, zh_video_names) if zh_video_names else ({}, {})
        )
        failed += len(en_md_errors) + len(zh_md_errors)
        failed += import_videos(
            zh,
            # zh 清单有缺口时不能排除同 ID 在异名页，仍可核销已确认的待查项。
            {} if zh_md_errors else en_videos,
            existing_ids=set(zh_videos.values()),
            state_path=state_path,
        )
    if failed:
        raise RuntimeError(f"{failed} 项图片/视频同步失败")


if __name__ == "__main__":
    main()
