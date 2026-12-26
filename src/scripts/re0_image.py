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
- 上传目标以显式 File: + 原始裸名构造，上传前核对目标站点、File 命名空间与
  规范名；写前用最初 zh 清单快照与最新 imageinfo 比对，线上已变动则保留线上版本。
- 上传结果以独立 imageinfo 回读真实 SHA-1 为准（重编码版本核对重编码字节 SHA-1）：
  已落库即成功；回读失败不盲重传；确认未落库后仅明确拒绝或 WAF（含异常形式）
  才用无损 PNG 重编码兜底，且兜底前再次核对线上未变、兜底后也回读 SHA-1。
- 视频按 YouTube videoId 查重（zh 已有同 videoId 的轮换标题或 -2 页即跳过，
  同批同 videoId 只导入一次）；同名占位区分同 ID（去重跳过）、不同 videoId 与
  非视频占名（记冲突并计入失败，不覆盖、不重投、不自动建 -2）。导入端点成功回执
  不等于落库标题，必须独立回读最近上传与 imageinfo metadata 核对实际创建标题与 videoId。
- POST 前在 .cache/re0_image_pending_videos.json 记投递意图；未确认不重发。
  只有明确的 edit token 错误才重取 fresh_csrf 重试一次。zh 视频身份清单不完整
  时不投新视频，其他单项错误记录标题和原因，批末汇总后非零退出。
"""

import hashlib
import json
import sys
import time
from collections.abc import Generator, Iterable
from contextlib import contextmanager, redirect_stderr
from http import HTTPStatus
from os import path
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryDirectory
from urllib.parse import urlencode

from PIL import Image, PngImagePlugin
from tqdm import tqdm
from tqdm.contrib import DummyTqdmFile

import pywikibot as pwb
import pywikibot.config
from pywikibot import maintenance
from pywikibot.comms import http
from pywikibot.exceptions import APIError, ClientError, UploadError
from pywikibot.tools import compute_file_hash

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src import image_cdn, reports
from src.atomic_json import write_json
from src.jobs import IMAGE_CDN_CHALLENGE
from src.wiki_cli import BOT, check_zh_site, script_args

YOUTUBE_MIME = "video/youtube"
PENDING_VIDEOS = (
    Path(__file__).resolve().parents[2] / ".cache" / "re0_image_pending_videos.json"
)
VIDEO_METADATA_BATCH = 25
READBACK_ATTEMPTS = 4
READBACK_INTERVAL = 3.0
IMAGE_READBACK_ATTEMPTS = 3
IMAGE_READBACK_INTERVAL = 1.0
_UNSET = object()


@contextmanager
def _progress[T](items: Iterable[T], desc: str) -> Generator[Iterable[T]]:
    """仅在终端显示进度条，让 Pywikibot 日志独占整行。"""
    if not sys.stderr.isatty():
        yield items
        return
    # 进度条先绑定原始 stderr，再让日志经过 tqdm 清行、输出和重绘。
    with (
        tqdm(items, desc, dynamic_ncols=True) as bar,
        # DummyTqdmFile.write 不返回字符数，Pywikibot 不使用这个返回值。
        redirect_stderr(DummyTqdmFile(sys.stderr)),  # ty: ignore[invalid-argument-type]
    ):
        yield bar


def list_images(site) -> dict[str, dict[str, str]]:
    """{图片名（无命名空间前缀）: {"ts": 最新版本时间戳, "mime": MIME 类型}}。

    时间戳、mime 与可用的 SHA-1 随列表同批返回。以 name 为键：en/zh 的 File 命名空间
    本地化名不同（File:/文件:），跨站比对必须避开标题形式。
    """
    out = {}
    cont = {}
    seen_cursors = set()
    while True:
        data = site.simple_request(
            action="query",
            list="allimages",
            aiprop="timestamp|mime|sha1",
            ailimit="max",
            formatversion="2",
            format="json",
            **cont,
        ).submit()
        for img in data["query"]["allimages"]:
            if img["name"] in out:
                raise ValueError(f"图片清单重复：{img['name']}")
            info = {"ts": img["timestamp"], "mime": img["mime"]}
            if img.get("sha1"):
                info["sha1"] = img["sha1"]
            out[img["name"]] = info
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


def fetch_video_ids(
    site, titles: list[str], *, inventory: bool = True
) -> tuple[dict[str, str], dict[str, str]]:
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
            if inventory:
                maintenance.incomplete()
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
                if inventory:
                    maintenance.incomplete()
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
            found, _ = fetch_video_ids(site, names, inventory=False)
            for name in names:
                if found.get(name) == video_id:
                    return name
        if attempt + 1 < attempts:
            time.sleep(interval)
    return None


def _video_response_data(response):
    """非法状态码、非 JSON 响应等都要交给结果判定，不能据此直接重发。"""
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
    return status, raw_text, result


def _token_rejected(status, raw_text, result):
    if status not in (200, 400, 403):
        return False
    if isinstance(result, dict):
        # 只读错误字段，标题或视频介绍中也可能包含 edit token。
        raw_text = " ".join(
            str(result[key])
            for key in ("details", "error", "message", "msg")
            if result.get(key) is not None
        )
    blob = str(raw_text).lower()
    return "edit token" in blob or "badtoken" in blob


def _classify_post_response(response) -> tuple[str, object]:
    """分类单次导入 POST 响应：token / success / definite_fail / unclear。"""
    status, raw_text, result = _video_response_data(response)
    if (
        200 <= status < 300
        and isinstance(result, dict)
        and result.get("success") is True
    ):
        return "success", result
    if _token_rejected(status, raw_text, result):
        return "token", result if result is not None else raw_text[:300]
    if 200 <= status < 300:
        if isinstance(result, dict) and result.get("success") is False:
            return "definite_fail", result
        return "unclear", f"unexpected HTTP {status} body: {raw_text[:200] or result}"
    if (
        status in (0, HTTPStatus.REQUEST_TIMEOUT, HTTPStatus.TOO_MANY_REQUESTS)
        or status >= 500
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


def _file_issue(title, reason, section=reports.BLOCKED):
    if maintenance.active():
        label = f"File:{title}"
        reports.add(
            f"{reports.link(label, 'en')} → {reports.link(label)}：{reason}", section
        )


def _pending_issue(title, video_id):
    source = reports.link(f"File:{title}", "en") if title else "视频"
    reports.add(
        f"{source}（{reports.literal(video_id)}）：未确认是否已导入，核销前不重投"
    )


def _reconcile_pending(path, known_ids):
    pending = _load_pending(path)
    confirmed = pending.keys() & known_ids
    for vid in confirmed:
        del pending[vid]
        pwb.logging.info("Pending video %s confirmed on zh; cleared from pending.", vid)
    if confirmed or (not pending and path.exists()):
        _save_pending(path, pending)
    for vid, rec in pending.items():
        _pending_issue(rec.get("title"), vid)
        pwb.logging.error(
            "Pending video still unverified (not resending): videoId=%s title=%s reason=%s",
            vid,
            rec.get("title"),
            rec.get("reason"),
        )
    return pending


def _video_queue(videos, known_ids, pending):
    """每个 ID 只投递第一个标题；未核销的 ID 即使本批没再出现也计入失败。"""
    queue = {}
    failed = set(pending)
    for title, video_id in videos.items():
        if not isinstance(video_id, str) or not video_id.strip():
            _file_issue(title, "视频 ID 无效")
            pwb.logging.error("Invalid videoId for %s: %r", title, video_id)
            failed.add(f"invalid:{title}")
        elif video_id in known_ids:
            pwb.logging.info(
                "Skip video %s (%s): videoId already exists on zh.", title, video_id
            )
        elif video_id not in pending:
            queue.setdefault(video_id, title)
    return queue, failed


def _post_video(site, uri, video_id, token):
    url = f"https://www.youtube.com/watch?v={video_id}"
    try:
        response = http.request(
            site, uri, method="POST", data={"url": url, "token": token}
        )
        outcome = _classify_post_response(response)
    except Exception as exc:  # noqa: BLE001 - 超时等结果不明，转入回读而非重发
        outcome = "unclear", f"{type(exc).__name__}: {exc}"
    time.sleep(max(pwb.config.put_throttle, 2))
    return outcome


def _submit_video(site, uri, video_id, token):
    """只有明确的 token 错误才允许重取后重试一次；保留刷新后的会话 token。"""
    kind, detail = _post_video(site, uri, video_id, token)
    if kind == "token":
        try:
            token = fresh_csrf(site)
        except Exception as exc:  # noqa: BLE001 - 明确未投递，继续下一项
            return token, "definite_fail", f"Failed to refresh csrf token: {exc}"
        kind, detail = _post_video(site, uri, video_id, token)
    return token, kind, detail


def _confirm_video(site, title, video_id, kind, detail, pending):
    """明确失败可下轮重试；只有独立回读确认或明确失败时才解除待核。"""
    if kind in ("token", "definite_fail"):
        del pending[video_id]
        _file_issue(title, "视频导入被拒")
        pwb.logging.error("FAILED to import %s (%s): %s", title, video_id, detail)
        return False
    verified_title = readback_video(site, video_id)
    if verified_title is None:
        _pending_issue(title, video_id)
        reason = f"{kind}: {detail}"[:500]
        pending[video_id]["reason"] = reason
        pwb.logging.error(
            "UNVERIFIED video import %s (%s), will not resend: %s",
            title,
            video_id,
            reason,
        )
        return False
    del pending[video_id]
    pwb.logging.info(
        "Verified video %s (%s) on zh as %s", title, video_id, verified_title
    )
    return True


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
      缺省 None 时先对本地待核项做只读回读核对再核销，仍未见的不重发；
      显式传入全量集合时直接复用，不再逐项额外回读。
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

    check_zh_site(site, login=False)  # 不能拿其他站的同一 ID 核销 zh 待办。
    path = state_path if state_path is not None else PENDING_VIDEOS
    known_ids = set(existing_ids or ())
    if existing_ids is None:
        # 缺省未给 zh 全量身份清单：对待核项逐一独立只读回读（不登录、不取
        # token、不 POST），已落库的 ID 并入 known_ids 供核销与候选去重。
        for vid in _load_pending(path):
            if readback_video(site, vid) is not None:
                known_ids.add(vid)
    pending = _reconcile_pending(path, known_ids)
    queue, failed_keys = _video_queue(videos, known_ids, pending)
    if not queue:
        return len(failed_keys)

    check_zh_site(site)
    uri = (
        site.scriptpath()
        + "/wikia.php?"
        + urlencode(
            {"controller": r"Fandom\Video\IngestionController", "method": "uploadVideo"}
        )
    )
    token = fresh_csrf(site)
    ok = 0
    with _progress(queue.items(), "Importing videos") as progress:
        for video_id, title in progress:
            # 在 POST 前持久化意图。若回执、回读或核销阶段被打断，下轮不得重发。
            pending[video_id] = {"title": title, "reason": "已准备投递，结果待回读"}
            _save_pending(path, pending)
            token, kind, detail = _submit_video(site, uri, video_id, token)
            if _confirm_video(site, title, video_id, kind, detail, pending):
                ok += 1
            else:
                failed_keys.add(video_id)
            _save_pending(path, pending)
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


def download_original(image: pwb.FilePage, filename: str, *, page=None) -> bool:
    """用无头浏览器经 images.wikia.com 下载原图并校验 SHA-1。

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
    try:
        throttle()
    finally:
        throttle.set_delays()
    data = image_cdn.fetch_original(url, page=page)
    if hashlib.sha1(data, usedforsecurity=False).hexdigest() != revision.sha1:
        restored = _restore_jfif_app0(data, revision.size, revision.sha1)
        if restored is None:
            return False
        data = restored
    Path(filename).write_bytes(data)
    return compute_file_hash(filename) == revision.sha1


def _local_filename(image: pwb.FilePage, directory: str) -> str:
    return path.join(directory, image.title(with_ns=False, as_filename=True))


def download_one(image: pwb.FilePage, tmp_dir: str, *, page=None) -> bool:
    """下载单图。单项失败清理残留；整批停止信号在写文件前向上传递。"""
    filename = _local_filename(image, tmp_dir)
    try:
        if download_original(image, filename, page=page):
            return True
        pwb.logging.error("FAILED to download %s: SHA-1 不匹配", image.title())
    except image_cdn.StopDownloads:
        raise
    except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
        pwb.logging.error("FAILED to download %s: %s", image.title(), e)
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


def _target_filepage(site, bare: str):
    """用显式 File: 构造目标并核对实际站点、文件命名空间与规范名。"""
    check_zh_site(site, login=False)
    target = pwb.FilePage(site, f"File:{bare}")
    if target.site != site:
        raise ValueError(f"上传目标站点不符：解析到 {target.site}，预期 {site}")
    if target.namespace() != 6:
        raise ValueError(
            f"上传目标不在文件命名空间：{target.title(with_section=False)}"
        )
    full_title = target.title(with_section=False)
    if not site.sametitle(f"File:{bare}", full_title):
        raise ValueError(f"上传目标规范名不符：{full_title}，预期 File:{bare}")
    return target


def _upload_file(image: pwb.FilePage, filename: str, *, site) -> bool:
    bare = image.title(with_ns=False)
    if not bare:
        raise ValueError(f"图片缺少目标文件名：{image.title()}")
    target = _target_filepage(site, bare)
    text = f"[[en:File:{bare}]]"
    return target.upload(
        filename,
        summary=text,
        text=text,
        report_success=False,
        ignore_warnings=True,
    )


def _query_imageinfo(site, bare: str) -> dict | None:
    """独立查询目标最新 imageinfo（不经 FilePage 缓存）；确认缺文件返回 None。"""
    data = site.simple_request(
        action="query",
        titles=f"File:{bare}",
        prop="imageinfo",
        iiprop="timestamp|sha1",
        formatversion="2",
        format="json",
    ).submit()
    pages = data.get("query", {}).get("pages", [])
    if isinstance(pages, dict):
        pages = list(pages.values())
    if not isinstance(pages, list):
        raise TypeError(f"imageinfo 响应格式异常：{bare}")
    matched = [
        p
        for p in pages
        if isinstance(p, dict)
        and isinstance(p.get("title"), str)
        and site.sametitle(p["title"], f"File:{bare}")
    ]
    if len(matched) != 1:
        raise ValueError(f"imageinfo 未唯一匹配目标 File:{bare}（{len(matched)} 项）")
    page = matched[0]
    if "missing" in page and page["missing"] is not False:
        return None
    infos = page.get("imageinfo")
    if not isinstance(infos, list) or not infos or not isinstance(infos[0], dict):
        raise ValueError(f"imageinfo 缺文件信息：File:{bare}")
    info = infos[0]
    if "filemissing" in info:
        return None
    if not isinstance(info.get("sha1"), str) or not isinstance(
        info.get("timestamp"), str
    ):
        raise TypeError(f"imageinfo 缺 sha1/timestamp：File:{bare}")
    return {"sha1": info["sha1"], "ts": info["timestamp"]}


def _verify_remote_sha1(site, bare: str, expected_sha1: str, *, retry_mismatch: bool):
    """回读真实 SHA-1：返回 (landed / not_landed / unknown, 最近远端状态)。"""
    last_info = None
    query_failed = False
    for attempt in range(IMAGE_READBACK_ATTEMPTS):
        try:
            info = _query_imageinfo(site, bare)
            last_info = info
            query_failed = False
            if info is not None and info["sha1"] == expected_sha1:
                return "landed", info
            if not retry_mismatch:
                return "not_landed", info
        except Exception as e:  # noqa: BLE001 - 回读失败不能当作未落库
            query_failed = True
            pwb.logging.warning("Imageinfo readback failed for %s: %s", bare, e)
        if attempt + 1 < IMAGE_READBACK_ATTEMPTS:
            time.sleep(IMAGE_READBACK_INTERVAL)
    return ("unknown", None) if query_failed else ("not_landed", last_info)


def _is_rejection_or_waf(exc: Exception) -> bool:
    """明确拒绝或 WAF 拒绝（含以异常形式出现的 403/Cloudflare 拦截）。"""
    if isinstance(exc, UploadError):
        return True
    if isinstance(exc, APIError):
        # 限流、认证和站点错误不是更改文件内容的理由。
        return exc.code in {
            "verification-error",
            "badfiletype",
            "filetype-mime-mismatch",
        }
    if isinstance(exc, ClientError):
        return str(exc).startswith("HTTP 403:")
    text = str(exc).lower()
    return "cloudflare" in text and (
        "challenge" in text or "attention required" in text
    )


def _baseline_action(current, baseline, orig_sha1: str) -> tuple[str, str]:
    """按最初 zh 快照与最新 imageinfo 判定 upload / done / abort。"""
    baseline_ts = baseline["ts"] if baseline is not None else None
    if baseline_ts is None:
        if current is None:
            return "upload", ""
        if current["sha1"] == orig_sha1:
            return "done", "zh 已存在相同内容（SHA-1 一致）"
        return "abort", "zh 在初始清单后被新建同名文件"
    if current is None:
        return "abort", "zh 同名文件在初始清单后被删除"
    if current["ts"] != baseline_ts or (
        baseline.get("sha1") and current["sha1"] != baseline["sha1"]
    ):
        if current["sha1"] == orig_sha1:
            return "done", "zh 已被并发更新为相同内容（SHA-1 一致）"
        return (
            "abort",
            f"zh 在初始清单后已更新（快照 ts={baseline_ts}，当前 ts={current['ts']}）",
        )
    if current["sha1"] == orig_sha1:
        return "done", "zh 当前版本 SHA-1 已与目标内容一致"
    return "upload", ""


def _verified_upload_site(site):
    """独立上传自行登录，批量上传复用已登录且身份正确的站点。"""
    if site is None:
        site = pwb.Site("zh", "re0")
        check_zh_site(site)
    else:
        check_zh_site(site, login=False)
        if site.user() != BOT:
            raise RuntimeError("re0:zh 登录账号不符")
    return site


def _upload_failed(bare: str, reason: str) -> bool:
    _file_issue(bare, reason)
    return False


def _upload_recompressed(
    image: pwb.FilePage,
    filename: str,
    *,
    site,
    bare: str,
    orig_sha1: str,
    current: dict | None,
    original_reason: str,
) -> bool:
    """明确拒绝后才尝试无损重编码；再次核实并发版本并清理临时文件。"""
    label = f"File:{bare}"
    try:
        recompressed = _recompress_png(filename)
    except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
        pwb.logging.error(
            "FAILED to upload %s: %s; recompression raised %s: %s",
            label,
            original_reason,
            type(e).__name__,
            e,
        )
        return _upload_failed(bare, "图片上传被拒，重编码失败")
    if recompressed is None:
        pwb.logging.error(
            "FAILED to upload %s: %s; recompression unavailable",
            label,
            original_reason,
        )
        return _upload_failed(bare, "图片上传被拒，无法重编码")
    try:
        recomp_sha1 = compute_file_hash(recompressed)
        # 兜底前与首次上传前的已核实版本比较，避免把并发更新当成新基线。
        try:
            latest = _query_imageinfo(site, bare)
        except Exception as e:  # noqa: BLE001
            pwb.logging.error(
                "FAILED to upload %s: pre-fallback imageinfo failed %s: %s",
                label,
                type(e).__name__,
                e,
            )
            return _upload_failed(bare, "重编码前无法核实目标版本")
        if latest is not None and latest["sha1"] == orig_sha1:
            pwb.logging.info(
                "Original upload of %s landed late; SHA-1 verified.", label
            )
            return True
        if latest is not None and latest["sha1"] == recomp_sha1:
            return True
        if latest != current:
            pwb.logging.error(
                "CONFLICT abort fallback for %s: zh 在核实后又被改动，保留线上版本",
                label,
            )
            return _upload_failed(bare, "目标已变动，保留线上版本")

        pwb.logging.info("Retrying upload of %s with recompressed PNG", label)
        try:
            fallback_false = not _upload_file(image, recompressed, site=site)
            fallback_reason = (
                "recompressed upload returned False"
                if fallback_false
                else "recompressed upload receipt unverified"
            )
        except Exception as e:  # noqa: BLE001 - 整批完成后统一非零报告
            fallback_false = False
            fallback_reason = f"recompressed upload raised {type(e).__name__}: {e}"
        fstatus, _ = _verify_remote_sha1(
            site, bare, recomp_sha1, retry_mismatch=not fallback_false
        )
        if fstatus == "landed":
            return True
        if fstatus == "unknown":
            fallback_reason += "; fallback imageinfo readback unverified"
        else:
            fallback_reason += "; fallback sha1 not found on zh"
    finally:
        Path(recompressed).unlink(missing_ok=True)
    pwb.logging.error(
        "FAILED to upload %s: %s; %s", label, original_reason, fallback_reason
    )
    return _upload_failed(bare, "原图和重编码版本均未确认上传成功")


def upload_one(
    image: pwb.FilePage,
    filename: str,
    *,
    site=None,
    zh_baseline=_UNSET,
) -> bool:
    """上传并独立回读 SHA-1 核实；原图结果不明先核实，仅明确拒绝/WAF 才兜底重编码。

    zh_baseline 为最初 zh 清单中该文件的 {"ts": ...} 项（None 表示清单时缺失）。
    直接调用未给基线时以调用时读到的版本为基线，仍避免兜底覆盖并发变化。
    """
    site = _verified_upload_site(site)
    bare = image.title(with_ns=False)
    label = f"File:{bare}"
    try:
        orig_sha1 = compute_file_hash(filename)
    except OSError as e:
        pwb.logging.error("FAILED to upload %s: cannot read local file %s", label, e)
        return _upload_failed(bare, "无法读取已下载的图片")

    try:
        current = _query_imageinfo(site, bare)
    except Exception as e:  # noqa: BLE001 - 无法核对基线时不写入
        pwb.logging.error(
            "FAILED to upload %s: pre-upload imageinfo failed %s: %s",
            label,
            type(e).__name__,
            e,
        )
        return _upload_failed(bare, "上传前无法核实目标版本")
    baseline = current if zh_baseline is _UNSET else zh_baseline
    action, note = _baseline_action(current, baseline, orig_sha1)
    if action == "done":
        pwb.logging.info("Skip upload of %s: %s", label, note)
        return True
    if action == "abort":
        pwb.logging.error("CONFLICT skip upload of %s: %s；保留线上版本", label, note)
        return _upload_failed(bare, "目标已变动，保留线上版本")

    orig_exc = None
    try:
        accepted = bool(_upload_file(image, filename, site=site))
    except Exception as e:  # noqa: BLE001 - 超时等异常可能是已落库后的丢响应
        accepted = None
        orig_exc = e
        original_reason = f"original upload raised {type(e).__name__}: {e}"
    else:
        original_reason = f"original upload returned {accepted}"

    status, after_info = _verify_remote_sha1(
        site, bare, orig_sha1, retry_mismatch=accepted is not False
    )
    if status == "landed":
        if not accepted:
            pwb.logging.info(
                "Original upload of %s confirmed on zh by SHA-1 despite %s; no fallback.",
                label,
                original_reason,
            )
        return True
    if status == "unknown":
        pwb.logging.error(
            "FAILED to upload %s: %s；独立回读 imageinfo 失败，结果不明不重传也不重编码",
            label,
            original_reason,
        )
        return _upload_failed(bare, "上传后无法核实目标版本，未重传")

    if after_info != current:
        pwb.logging.error("CONFLICT: %s 在原图上传期间变动，保留线上版本", label)
        return _upload_failed(bare, "目标已变动，保留线上版本")
    eligible = accepted is False or (
        orig_exc is not None and _is_rejection_or_waf(orig_exc)
    )
    if not eligible:
        pwb.logging.error(
            "FAILED to upload %s: %s；尚未查到目标版本，且非明确拒绝，不重编码兜底",
            label,
            original_reason,
        )
        return _upload_failed(bare, "尚未查到目标版本，未重传")
    return _upload_recompressed(
        image,
        filename,
        site=site,
        bare=bare,
        orig_sha1=orig_sha1,
        current=current,
        original_reason=original_reason,
    )


def download_all(
    images: list[pwb.FilePage], tmp_dir: str
) -> tuple[list[tuple[pwb.FilePage, str]], int]:
    """返回下载成功的 [(FilePage, 独占本地路径)] 和因 CDN 验证推迟的图片数。

    每项写入独立序号子目录：Map.png/MAP.png（大小写不敏感文件系统）与
    Map A.png/Map?A.png（as_filename 同映射）不会互相覆盖或误删；返回的路径
    与下载时实际写入的路径一致，上传阶段不再按标题重算。
    """
    downloaded: list[tuple[pwb.FilePage, str]] = []
    if not images:
        return downloaded, 0
    with (
        image_cdn.open_page() as page,
        _progress(images, "Downloading images") as progress,
    ):
        for index, image in enumerate(progress):
            item_dir = Path(tmp_dir) / f"{index:05d}"
            item_dir.mkdir(parents=True, exist_ok=True)
            try:
                if download_one(image, str(item_dir), page=page):
                    downloaded.append((image, _local_filename(image, str(item_dir))))
                else:
                    _file_issue(image.title(with_ns=False), "图片下载或校验失败")
            except image_cdn.CDNChallenge as exc:
                deferred = len(images) - index
                pwb.logging.warning(
                    "图片 CDN 要求验证，从 %s 起 %d 张未完成：%s",
                    image.title(),
                    deferred,
                    exc,
                )
                return downloaded, deferred
    return downloaded, 0


def upload_all(
    items: list[tuple[pwb.FilePage, str]],
    *,
    site=None,
    zh_snapshot: dict | None = None,
) -> int:
    """按绑定的 (FilePage, 本地路径) 逐项上传并返回失败数；失败项不阻断后续项。

    上传前统一登录并核验预期账号（批内只登录一次）；zh_snapshot 为任务最初的
    zh list_images 快照，用于上传前与最新 imageinfo 比对避免覆盖并发更新。
    """
    if site is None:
        site = pwb.Site("zh", "re0")
    check_zh_site(site)
    if not items:
        return 0
    if zh_snapshot is None:
        zh_snapshot = list_images(site)
    failed = 0
    with _progress(items, "Uploading images") as progress:
        for image, filename in progress:
            try:
                bare = image.title(with_ns=False)
                ok = upload_one(
                    image,
                    filename,
                    site=site,
                    zh_baseline=zh_snapshot.get(bare),
                )
            except Exception as e:  # noqa: BLE001 - 单项未预期异常不阻断其余图片
                pwb.logging.error(
                    "FAILED to upload %s: unexpected error %s: %s",
                    image.title(),
                    type(e).__name__,
                    e,
                )
                reports.add(
                    f"{reports.link(image.title(), 'en')}：图片上传异常",
                    reports.BLOCKED,
                )
                ok = False
            if not ok:
                failed += 1
    return failed


def _count_video_conflicts(
    occupied_video_titles, zh_images, en_videos, zh_videos, en_md_errors
) -> int:
    """只计入未被 metadata 错误覆盖的同名冲突，不覆盖也不强投 -2。"""
    failed = 0
    for title in occupied_video_titles:
        occ_mime = zh_images[title]["mime"]
        en_vid = en_videos.get(title)
        if occ_mime != YOUTUBE_MIME:
            _file_issue(title, "同名位置已被非视频文件占用", reports.MANUAL)
            pwb.logging.error(
                "同名视频冲突（非视频占名）：File:%s en videoId=%s 被 zh mime=%s 占用；保留现状，不覆盖也不自动导入",
                title,
                en_vid or "unknown",
                occ_mime,
            )
            if title not in en_md_errors:
                failed += 1
            continue
        zh_vid = zh_videos.get(title)
        if en_vid is None or zh_vid is None:
            # metadata 缺口已计入 en_md_errors / zh_md_errors
            continue
        if zh_vid == en_vid:
            pwb.logging.info(
                "同名视频 videoId 相同，按去重跳过：File:%s videoId=%s",
                title,
                en_vid,
            )
        else:
            _file_issue(title, "同名视频的 ID 不同，不自动覆盖", reports.MANUAL)
            pwb.logging.error(
                "同名视频冲突（不同 videoId）：File:%s en videoId=%s，zh videoId=%s；不覆盖、不重投也不自动建 -2",
                title,
                en_vid,
                zh_vid,
            )
            failed += 1
    return failed


def _sync_videos(en, zh, en_images, zh_images, video_titles: list[str]) -> int:
    """核对同名视频和待查项，仅导入缺失视频；返回本轮失败项数。"""
    state_path = PENDING_VIDEOS
    occupied_video_titles = [
        t
        for t, info in en_images.items()
        if info["mime"] == YOUTUBE_MIME and t in zh_images
    ]
    if not (video_titles or occupied_video_titles or state_path.exists()):
        return 0
    en_query_titles = list(dict.fromkeys([*video_titles, *occupied_video_titles]))
    en_videos, en_md_errors = (
        fetch_video_ids(en, en_query_titles) if en_query_titles else ({}, {})
    )
    zh_video_names = [
        t for t, info in zh_images.items() if info["mime"] == YOUTUBE_MIME
    ]
    zh_videos, zh_md_errors = (
        fetch_video_ids(zh, zh_video_names) if zh_video_names else ({}, {})
    )
    failed = len(en_md_errors) + len(zh_md_errors)
    for lang, errors in (("en", en_md_errors), ("zh", zh_md_errors)):
        for title in errors:
            source = reports.link(f"File:{title}", lang)
            reports.add(f"{source}：{lang} 视频元数据缺少有效 ID", reports.BLOCKED)
    failed += _count_video_conflicts(
        occupied_video_titles, zh_images, en_videos, zh_videos, en_md_errors
    )

    missing_video_candidates = {t: en_videos[t] for t in video_titles if t in en_videos}
    failed += import_videos(
        zh,
        # zh 清单有缺口时不能排除同 ID 在异名页，仍可核销已确认的待查项。
        {} if zh_md_errors else missing_video_candidates,
        existing_ids=set(zh_videos.values()),
        state_path=state_path,
    )
    return failed


def main() -> None:
    script_args()
    en = pwb.Site("en", "re0")
    zh = pwb.Site("zh", "re0")
    en_images = list_images(en)
    zh_images = list_images(zh)
    if not en_images and not zh_images:
        maintenance.incomplete()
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
    deferred = 0
    if diff_titles:
        diff = []
        for title in diff_titles:
            try:
                diff.append(pwb.FilePage(en, f"File:{title}"))
            except Exception as e:  # noqa: BLE001 - 单项构造失败可追踪，其余继续
                pwb.logging.error("FAILED to build FilePage for %s: %s", title, e)
                _file_issue(title, "无法解析文件标题")
                failed += 1
        with TemporaryDirectory() as tmp_dir:
            downloaded, deferred = download_all(diff, tmp_dir)
            failed += len(diff) - len(downloaded) - deferred
            failed += upload_all(downloaded, site=zh, zh_snapshot=zh_images)
    failed += _sync_videos(en, zh, en_images, zh_images, video_titles)
    if not deferred:
        maintenance.complete()
    if failed:
        raise RuntimeError(f"{failed} 项图片/视频同步失败")
    if deferred:
        # 仅在上传回读和视频核对也没有其他失败时，才可让常驻调度继续。
        raise SystemExit(IMAGE_CDN_CHALLENGE)


if __name__ == "__main__":
    main()
