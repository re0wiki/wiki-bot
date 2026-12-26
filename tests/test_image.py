"""src/scripts/re0_image.py 的测试（外部 wiki/HTTP 全部用替身与临时路径）。"""

import hashlib
import io
import json
import os
import re
import sys
import tempfile
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.parse import quote

import pytest
from PIL import Image, PngImagePlugin
from playwright import sync_api
from repo_loader import load_module

from pywikibot import maintenance
from pywikibot.throttle import Throttle

img = load_module("re0_image", "src/scripts/re0_image.py")

PNG = {"ts": "2026-01-01T00:00:00Z", "mime": "image/png"}
PNG_OLD = {"ts": "2025-01-01T00:00:00Z", "mime": "image/png"}
PNG_NEW = {"ts": "2026-08-01T00:00:00Z", "mime": "image/png"}
YT = {"ts": "2026-01-01T00:00:00Z", "mime": "video/youtube"}
YT_NEW = {"ts": "2026-08-01T00:00:00Z", "mime": "video/youtube"}


# region calc_diff（键为无命名空间前缀的图片名；返回 (普通文件, 视频)）
def test_video_success_text_cannot_trigger_another_post():
    response = SimpleNamespace(
        status_code=200,
        text='{"success":true,"title":"Edit token"}',
        json=lambda: {"success": True, "title": "Edit token"},
    )
    assert img._classify_post_response(response)[0] == "success"


def test_repeated_image_cursor_aborts_inventory():
    batch = {"query": {"allimages": []}, "continue": {"aicontinue": "x"}}
    pages = iter((batch, batch, {"query": {"allimages": []}}))
    site = SimpleNamespace(
        simple_request=lambda **kw: SimpleNamespace(submit=lambda: next(pages))
    )
    with pytest.raises(ValueError, match="游标"):
        img.list_images(site)


def test_missing_is_diff():
    assert img.calc_diff({"A.png": PNG}, {}) == (["A.png"], [])


def test_older_zh_is_diff():
    assert img.calc_diff({"A.png": PNG}, {"A.png": PNG_OLD}) == (["A.png"], [])


def test_up_to_date_not_diff():
    assert img.calc_diff({"A.png": PNG}, {"A.png": PNG}) == ([], [])


def test_newer_zh_not_diff():
    """zh 更新（理论上不该发生）也不算差量——不会回退。"""
    assert img.calc_diff({"A.png": PNG_OLD}, {"A.png": PNG_NEW}) == ([], [])


def test_en_deleted_ignored():
    """只增不删：zh 多出的图片不在差量里。"""
    assert img.calc_diff({}, {"B.png": PNG}) == ([], [])


def test_timestamp_lexicographic_order():
    """ISO 时间戳字典序即时间序（跨年/跨月边界）。"""
    assert img.calc_diff({"A.png": PNG}, {"A.png": PNG_OLD}) == (["A.png"], [])


def test_video_missing_is_video_diff():
    """video/youtube 走视频差量，不进普通文件差量。"""
    assert img.calc_diff({"PV": YT}, {}) == ([], ["PV"])


def test_video_existing_not_diff():
    """视频只补缺失：zh 已有同名即不同步（导入端点不能更新已有视频）。"""
    assert img.calc_diff({"PV": YT}, {"PV": YT}) == ([], [])
    assert img.calc_diff({"PV": YT_NEW}, {"PV": YT}) == ([], [])


def test_video_zh_extra_ignored():
    """只增不删：zh 独有的视频（如 zh 原创）不在差量里。"""
    assert img.calc_diff({}, {"PV": YT}) == ([], [])


# endregion


@pytest.mark.parametrize(
    "app0",
    [
        bytes.fromhex("ffe000104a46494600010100000100010000"),
        bytes.fromhex("ffe000104a46494600010101006000600000"),
    ],
)
def test_restore_jfif_app0_recovers_exact_original(app0):
    stripped = b"\xff\xd8\xff\xdb\x00\x43" + bytes(range(64))
    original = stripped[:2] + app0 + stripped[2:]
    expected_sha1 = hashlib.sha1(original, usedforsecurity=False).hexdigest()
    assert img._restore_jfif_app0(stripped, len(original), expected_sha1) == original


class FakeDownloadImage:
    latest_file_info: SimpleNamespace
    site: SimpleNamespace

    def __init__(self, name: str, ok: bool):
        self.name = name
        self.ok = ok

    def title(self, with_ns=True, with_section=True, as_filename=False):
        bare = re.sub(r'[:*?/\\" ]', "_", self.name) if as_filename else self.name
        return f"File:{bare}" if with_ns else bare


STRIPPED_JPEG = b"\xff\xd8\xff\xdb\x00\x43" + bytes(range(64))
ORIGINAL_JPEG = (
    STRIPPED_JPEG[:2]
    + bytes.fromhex("ffe000104a46494600010100000100010000")
    + STRIPPED_JPEG[2:]
)


@pytest.mark.parametrize(
    ("content", "expected_content"),
    [
        pytest.param(b"complete image", b"complete image", id="plain"),
        pytest.param(STRIPPED_JPEG, ORIGINAL_JPEG, id="jfif-stripped"),
    ],
)
def test_download_one_uses_images_alias_and_verifies_original(
    monkeypatch, tmp_path, content, expected_content
):
    source_url = "https://static.wikia.nocookie.net/rezero/images/a/ab/good.png"
    image = FakeDownloadImage("good.png", True)
    image.latest_file_info = SimpleNamespace(
        url=source_url,
        sha1=hashlib.sha1(expected_content, usedforsecurity=False).hexdigest(),
        size=len(expected_content),
        timestamp=SimpleNamespace(totimestampformat=lambda: "20261215221257"),
    )

    class FakeThrottle:
        delay = 0.25

        def __init__(self):
            self.calls = []

        def set_delays(self, delay=None):
            self.calls.append(delay)

        def __call__(self):
            self.calls.append("wait")

    throttle = FakeThrottle()
    image.site = SimpleNamespace(throttle=throttle)
    calls = []

    def fake_fetch(url, **kwargs):
        calls.append((url, kwargs))
        return _bytes_response(200, content)

    browser = fake_browser(monkeypatch, fake_fetch)
    assert img.download_one(image, str(tmp_path)) is True
    assert (tmp_path / "good.png").read_bytes() == expected_content
    url, kwargs = calls[0]
    assert (
        url
        == source_url.replace("static.wikia.nocookie.net", "images.wikia.com")
        + "?cb=20261215221257&format=original"
    )
    assert kwargs["timeout"] > 0
    assert browser.launch.call_args.kwargs["headless"] is True
    browser.closed.assert_called_once()
    assert throttle.calls == [6.25, "wait", None]


@pytest.mark.parametrize(
    ("status_code", "content"), [(403, b"content"), (200, b"wrong")]
)
def test_download_one_rejects_invalid_downloads(
    monkeypatch, tmp_path, status_code, content
):
    image = FakeDownloadImage("bad.png", False)
    image.latest_file_info = SimpleNamespace(
        url="https://static.wikia.nocookie.net/rezero/images/a/ab/bad.png",
        sha1=hashlib.sha1(b"content", usedforsecurity=False).hexdigest(),
        size=len(b"content"),
        timestamp=SimpleNamespace(totimestampformat=lambda: "20261215221257"),
    )

    class FakeThrottle:
        delay = 0.25

        def set_delays(self, delay=None):
            pass

        def __call__(self):
            pass

    image.site = SimpleNamespace(throttle=FakeThrottle())

    response = _bytes_response(status_code, content)
    browser = fake_browser(monkeypatch, lambda url, **kwargs: response)
    assert img.download_one(image, str(tmp_path)) is False
    assert not (tmp_path / "bad.png").exists()
    browser.closed.assert_called_once()


def test_download_all_filters_failed_files(monkeypatch, tmp_path):
    good = FakeDownloadImage("good.png", True)
    bad = FakeDownloadImage("bad.png", False)
    fake_browser(monkeypatch, None)
    monkeypatch.setattr(
        img, "download_original", lambda image, filename, **kw: image.ok
    )
    result, deferred = img.download_all([good, bad], str(tmp_path))
    assert not deferred
    assert [item for item, _ in result] == [good]
    assert Path(result[0][1]).name == "good.png"
    assert not list(tmp_path.rglob("bad.png"))


def test_download_all_assigns_exclusive_paths_even_for_same_filename(
    monkeypatch, tmp_path
):
    a = FakeDownloadImage("Map A.png", True)
    b = FakeDownloadImage("Map?A.png", True)
    fake_browser(monkeypatch, None)
    monkeypatch.setattr(img, "download_original", lambda image, filename, **kw: True)
    result, deferred = img.download_all([a, b], str(tmp_path))
    assert not deferred
    assert [item for item, _ in result] == [a, b]
    paths = [os.path.normcase(os.path.abspath(fn)) for _, fn in result]
    assert paths[0] != paths[1]


def make_png(filename):
    image = Image.new("RGB", (2, 2))
    image.putdata([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)])
    pnginfo = PngImagePlugin.PngInfo()
    pnginfo.add(b"gAMA", round(0.45455 * 100000).to_bytes(4, "big"))
    pnginfo.add(b"sRGB", b"\x00")
    image.save(filename, format="PNG", pnginfo=pnginfo, dpi=(120, 120))


def make_16bit_png(filename, color_type):
    def chunk(kind, data):
        return (
            len(data).to_bytes(4, "big")
            + kind
            + data
            + zlib.crc32(kind + data).to_bytes(4, "big")
        )

    channels = {2: 3, 6: 4}[color_type]
    ihdr = b"\x00\x00\x00\x01" * 2 + bytes((16, color_type, 0, 0, 0))
    samples = bytes.fromhex("123456789abcdef0")[: channels * 2]
    filename.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(b"\x00" + samples))
        + chunk(b"IEND", b"")
    )


@pytest.mark.parametrize(
    "color_type", [pytest.param(2, id="rgb"), pytest.param(6, id="rgba")]
)
def test_recompress_png_rejects_16bit_truecolor(tmp_path, color_type):
    source = tmp_path / f"source-{color_type}.png"
    make_16bit_png(source, color_type)
    with Image.open(source) as image:
        image.load()

    assert img._recompress_png(str(source)) is None
    assert list(tmp_path.iterdir()) == [source]


def test_recompress_png_preserves_pixels_and_metadata(tmp_path):
    source = tmp_path / "source.png"
    make_png(source)
    original_bytes = source.read_bytes()
    result = img._recompress_png(str(source))
    assert result is not None
    assert result != str(source)
    assert source.read_bytes() == original_bytes
    with Image.open(source) as original, Image.open(result) as recompressed:
        original.load()
        recompressed.load()
        assert (recompressed.mode, recompressed.size, recompressed.tobytes()) == (
            original.mode,
            original.size,
            original.tobytes(),
        )
        for key in ("srgb", "gamma", "dpi"):
            assert recompressed.info[key] == original.info[key]


def test_recompress_png_preserves_predictable_collision(tmp_path):
    source = tmp_path / "foo.png"
    make_png(source)
    collision = tmp_path / "foo.recompressed.png"
    collision_bytes = b"another original image"
    collision.write_bytes(collision_bytes)

    result = img._recompress_png(str(source))

    assert result is not None
    assert collision.read_bytes() == collision_bytes
    assert result != str(collision)
    assert Path(result).parent == tmp_path


def test_recompress_png_rejects_non_png(tmp_path):
    source = tmp_path / "source.jpg"
    Image.new("RGB", (1, 1)).save(source, format="JPEG")
    assert img._recompress_png(str(source)) is None


def test_recompress_png_rejects_animated_png(tmp_path):
    source = tmp_path / "animated.png"
    frames = [
        Image.new("RGBA", (2, 2), (255, 0, 0, 255)),
        Image.new("RGBA", (2, 2), (0, 255, 0, 255)),
    ]
    frames[0].save(
        source,
        format="PNG",
        save_all=True,
        append_images=frames[1:],
        duration=100,
        loop=0,
    )
    with Image.open(source) as image:
        assert getattr(image, "is_animated", False)
    assert img._recompress_png(str(source)) is None


def test_upload_all_counts_failures(monkeypatch, tmp_path):
    site = FakeWikiSite("zh")
    monkeypatch.setattr(img.pwb, "Site", lambda *args: site)
    monkeypatch.setattr(
        img, "upload_one", lambda image, filename, **kw: image.name != "bad"
    )
    items = [
        (FakeDownloadImage(name, True), str(tmp_path / name))
        for name in ("good", "bad")
    ]
    assert img.upload_all(items) == 1


@pytest.mark.parametrize(
    "results",
    [
        pytest.param([True], id="original-success"),
        pytest.param([False, True], id="fallback"),
    ],
)
def test_upload_one_recompresses_only_after_original_failure(
    monkeypatch, tmp_path, results
):
    source = tmp_path / "image.png"
    make_png(source)
    original_bytes = source.read_bytes()
    calls = []

    site_box = FakeWikiSite("zh")

    class FakeUploader:
        def __init__(self, site, title):
            self.site = site
            self.name = title.removeprefix("File:")
            self.title_str = title

        def namespace(self):
            return 6

        def title(self, with_ns=True, with_section=False):
            return f"File:{self.name}" if with_ns else self.name

        def upload(self, filename, **kwargs):
            data = Path(filename).read_bytes()
            calls.append((filename, data, kwargs))
            ok = results[len(calls) - 1]
            if ok:
                self.site.store_file(self.name, data)
            return ok

    monkeypatch.setattr(img.pwb, "Site", lambda *args: site_box)
    monkeypatch.setattr(img.pwb, "FilePage", FakeUploader)
    image = FakeDownloadImage("image.png", True)
    assert img.upload_one(image, str(source)) is True
    assert len(calls) == len(results)
    assert calls[0][0] == str(source)
    assert calls[0][1] == original_bytes
    assert source.read_bytes() == original_bytes
    for _, _, kwargs in calls:
        assert kwargs == {
            "summary": "[[en:File:image.png]]",
            "text": "[[en:File:image.png]]",
            "report_success": False,
            "ignore_warnings": True,
        }
    if len(results) == 1:
        assert list(tmp_path.iterdir()) == [source]
    else:
        recompressed_path, recompressed_bytes, _ = calls[1]
        recompressed = Path(recompressed_path)
        assert recompressed != source
        assert recompressed.parent == tmp_path
        assert not recompressed.exists()  # 兜底临时文件已清理
        with (
            Image.open(source) as original,
            Image.open(io.BytesIO(recompressed_bytes)) as fallback,
        ):
            assert (
                fallback.convert("RGBA").tobytes() == original.convert("RGBA").tobytes()
            )


def test_upload_one_honors_false_result(monkeypatch, tmp_path):
    (tmp_path / "bad.png").write_bytes(b"bad")

    class FakeUploader:
        def __init__(self, site, title):
            self.site = site
            self.name = title.removeprefix("File:")

        def namespace(self):
            return 6

        def title(self, with_ns=True, with_section=False):
            return f"File:{self.name}" if with_ns else self.name

        def upload(self, filename, **kwargs):
            return False

    monkeypatch.setattr(img.pwb, "Site", lambda *args: FakeWikiSite("zh"))
    monkeypatch.setattr(img.pwb, "FilePage", FakeUploader)
    image = FakeDownloadImage("bad.png", True)
    assert img.upload_one(image, str(tmp_path / "bad.png")) is False


def test_main_uploads_only_downloaded_and_raises_on_failure(monkeypatch, tmp_path):
    monkeypatch.setattr(img, "script_args", lambda: False)
    monkeypatch.setattr(img.pwb.config, "simulate", False)
    monkeypatch.setattr(img.pwb, "Site", lambda *args: FakeWikiSite("zh"))
    # 两次 list_images 分别对应 en/zh。
    responses = iter([{"bad.png": PNG}, {}])
    monkeypatch.setattr(img, "list_images", lambda site: next(responses))
    monkeypatch.setattr(img.pwb, "FilePage", lambda site, title: title)
    monkeypatch.setattr(img, "download_all", lambda images, tmp_dir: ([], 0))
    uploaded = []
    monkeypatch.setattr(
        img, "upload_all", lambda items, **kw: uploaded.append(items) or 0
    )
    monkeypatch.setattr(img, "PENDING_VIDEOS", tmp_path / "pending.json", raising=False)
    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()
    assert uploaded == [[]]


# region 测试替身：模拟 en/zh 站点、API 读取、HTTP 下载/导入 POST 与上传
class FakeThrottle:
    delay = 0.25

    def set_delays(self, delay=None):
        pass

    def __call__(self):
        pass


class FakeHttpResponse:
    def __init__(self, status_code=200, payload=None, text="", bad_json=False):
        self.status_code = status_code
        self._payload = payload
        self._bad_json = bad_json or payload is None
        if text:
            self.text = text
        elif payload is not None:
            self.text = json.dumps(payload, ensure_ascii=False)
        else:
            self.text = ""

    def json(self):
        if self._bad_json:
            raise ValueError("not json")
        return self._payload


def video_info_page(bare_title, video_id):
    return {
        "title": f"File:{bare_title}",
        "imageinfo": [{"metadata": [{"name": "videoId", "value": video_id}]}],
    }


class FakeWikiSite:
    """内存中的 wiki 替身：list=allimages、imageinfo、上传存储共享同一份站点状态。"""

    def __init__(self, lang: str, images=None):
        self.lang = self.code = lang
        self.family = SimpleNamespace(name="re0", title_delimiter_and_aliases=" _")
        self.images = dict(images or {})  # name -> {"ts","mime"} 或原始 allimages dict
        self.video_ids = {}  # bare title -> videoId / page dict override
        self.csrf_tokens = ["csrf-1"]
        self.token_calls = 0
        self.logged_in = False
        self.login_calls = 0
        self.throttle = FakeThrottle()
        self.files = {}
        self._clock = 0
        self.imageinfo_queries = []
        self.imageinfo_error = None

    def login(self):
        self.login_calls += 1
        self.logged_in = True

    def user(self):
        return "IchiSanNi"

    def namespace(self, num):
        return "File" if num == 6 else ""

    def scriptpath(self):
        return f"/{self.lang}"

    def sametitle(self, t1, t2):
        def norm(t):
            t = re.sub(r"[\s_]+", " ", t.strip())
            ns = 0
            head, sep, rest = t.partition(":")
            if sep and head.lower() in ("file", "文件"):
                ns, t = 6, rest.strip()
            t = re.sub(r"\s+", " ", t.strip())
            if t:
                t = t[0].upper() + t[1:]
            return ns, t

        return norm(t1) == norm(t2)

    def next_ts(self):
        self._clock += 1
        n = self._clock
        return f"2026-12-20T{n // 3600:02d}:{(n // 60) % 60:02d}:{n % 60:02d}Z"

    def store_file(self, name, data, mime="image/png", ts=None):
        ts_val = ts or self.next_ts()
        self.files[name] = data
        self.images[name] = {
            "name": name,
            "ts": ts_val,
            "timestamp": ts_val,
            "mime": mime,
        }
        if mime != YT["mime"]:
            self.video_ids.pop(name, None)

    def add_image(self, name, mime, ts="2026-01-01T00:00:00Z", video_id=None):
        self.images[name] = {"name": name, "ts": ts, "timestamp": ts, "mime": mime}
        if video_id is not None:
            self.video_ids[name] = video_id

    def add_youtube_video(self, name, video_id, ts="2026-01-01T00:00:00Z"):
        self.add_image(name, YT["mime"], ts=ts, video_id=video_id)

    def _file_info_page(self, bare):
        if bare not in self.images:
            return {"title": f"File:{bare}", "missing": True}
        info = self.images[bare]
        ts = info.get("ts", info.get("timestamp"))
        raw = self.files.get(bare)
        if isinstance(raw, tuple):
            raw = raw[0]
        if not isinstance(raw, bytes):
            raw = f"{bare}:{ts}".encode()
        sha1 = hashlib.sha1(raw, usedforsecurity=False).hexdigest()
        return {
            "title": f"File:{bare}",
            "imageinfo": [{"timestamp": ts, "sha1": sha1}],
        }

    def _imageinfo(self, kwargs):
        iiprop = kwargs.get("iiprop", "")
        file_info = "sha1" in iiprop or "timestamp" in iiprop
        if file_info:
            self.imageinfo_queries.append(kwargs)
            if self.imageinfo_error is not None:
                raise self.imageinfo_error
        pages = []
        for full in kwargs.get("titles", "").split("|"):
            if not full:
                continue
            bare = full.split(":", 1)[1]
            if file_info:
                pages.append(self._file_info_page(bare))
                continue
            val = self.video_ids.get(bare)
            if isinstance(val, dict):
                pages.append(val)
            elif isinstance(val, str):
                pages.append(video_info_page(bare, val))
            else:
                pages.append({"title": f"File:{bare}", "missing": True})
        return {"query": {"pages": pages}}

    def simple_request(self, **kwargs):
        site = self

        class _Request:
            def submit(self):
                if kwargs.get("list") == "allimages":
                    items = []
                    for name, info in site.images.items():
                        items.append(
                            {
                                "name": info.get("name", name),
                                "timestamp": info.get("ts", info.get("timestamp")),
                                "mime": info.get("mime"),
                            }
                        )
                    return {"query": {"allimages": items}}
                if kwargs.get("meta") == "tokens":
                    idx = min(site.token_calls, len(site.csrf_tokens) - 1)
                    site.token_calls += 1
                    token = site.csrf_tokens[idx]
                    return {"query": {"tokens": {"csrftoken": token}}}
                if kwargs.get("prop") == "imageinfo":
                    return site._imageinfo(kwargs)
                raise AssertionError(f"unexpected simple_request: {kwargs}")

        return _Request()


class FakeEnFilePage:
    def __init__(self, site, title):
        self.site = site
        self._full = title if title.startswith("File:") else f"File:{title}"
        self.name = self._full.split(":", 1)[1]
        self.site.files.setdefault(self.name, b"")

    def title(self, with_ns=True, with_section=True, as_filename=False):
        bare = re.sub(r'[:*?/\\" ]', "_", self.name) if as_filename else self.name
        return f"File:{bare}" if with_ns else bare

    @property
    def latest_file_info(self):
        content, url = self.site.files[self.name]
        return SimpleNamespace(
            url=url,
            sha1=hashlib.sha1(content, usedforsecurity=False).hexdigest(),
            size=len(content),
            timestamp=SimpleNamespace(totimestampformat=lambda: "20261215000000"),
        )


class FakeZhFilePage:
    def __init__(self, site, title, uploads, behavior):
        self.site = site
        self.title_str = title.removeprefix("File:")
        self.uploads = uploads
        self.behavior = behavior

    def namespace(self):
        return 6

    def title(self, with_ns=True, with_section=False):
        return f"File:{self.title_str}" if with_ns else self.title_str

    def upload(self, filename, **kwargs):
        data = Path(filename).read_bytes()  # 与真实上传器一样在 upload 内读盘
        self.uploads.append(
            {
                "title": self.title_str,
                "filename": filename,
                "bytes": data,
                "kwargs": kwargs,
            }
        )
        action = self.behavior.get(self.title_str, True)
        if callable(action):
            return action(self.site, self.title_str, data, kwargs)
        if isinstance(action, Exception):
            raise action
        if action:
            self.site.store_file(self.title_str, data)
        return action


@pytest.fixture
def capture_logs(monkeypatch):
    logs = {"error": [], "info": [], "warning": []}

    def make_logger(level):
        def log(*args):
            logs[level].append(args)

        return log

    for level in logs:
        monkeypatch.setattr(img.pwb.logging, level, make_logger(level))
    return logs


def log_texts(entries):
    out = []
    for entry in entries:
        if len(entry) > 1 and isinstance(entry[0], str):
            try:
                out.append(entry[0] % entry[1:])
                continue
            except (TypeError, ValueError, KeyError) as e:
                out.append(f"{entry} (unformatted: {e})")
                continue
        out.append(str(entry))
    return out


def setup_main_env(monkeypatch, tmp_path, en_site, zh_site):
    monkeypatch.setattr(
        sync_api, "sync_playwright", lambda: pytest.fail("意外启动浏览器")
    )
    monkeypatch.setattr(img, "script_args", lambda: False)
    monkeypatch.setattr(img.pwb.config, "simulate", False)
    sites = {("en", "re0"): en_site, ("zh", "re0"): zh_site}
    monkeypatch.setattr(
        img.pwb,
        "Site",
        lambda lang, family="re0": sites[(lang, family)],
    )
    monkeypatch.setattr(img.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(
        img, "PENDING_VIDEOS", tmp_path / "pending_videos.json", raising=False
    )
    monkeypatch.setattr(
        img,
        "TemporaryDirectory",
        lambda: tempfile.TemporaryDirectory(dir=tmp_path),
    )


# endregion


# region 图片路径绑定、碰撞隔离与最终字节
def make_en_image(site, name, content, served=None):
    url = (
        f"https://static.wikia.nocookie.net/rezero/images/x/{len(site.files)}/"
        f"{quote(name, safe='')}"
    )
    site.files[name] = (content, url)
    return url, served if served is not None else content


def fake_browser(monkeypatch, fetch):
    """只替换浏览器边界，保留实际 URL 构造、限速、响应分类和校验。"""
    monkeypatch.setattr(
        img.http, "fetch", lambda *a, **kw: pytest.fail("原图不应用 http.fetch")
    )
    driver = MagicMock()
    monkeypatch.setattr(sync_api, "sync_playwright", driver)
    launch = driver.return_value.__enter__.return_value.chromium.launch
    browser = launch.return_value.__enter__.return_value

    def goto(url, **kwargs):
        if fetch is None:
            pytest.fail("意外下载图片")
        response = fetch(url, **kwargs)
        if response.url is None:
            response.url = url
        return response

    navigate = browser.new_page.return_value.goto
    navigate.side_effect = goto
    return SimpleNamespace(
        launch=launch, goto=navigate, closed=launch.return_value.__exit__
    )


def image_batch(monkeypatch, tmp_path):
    en = FakeWikiSite("en")
    zh = FakeWikiSite("zh")
    names = ["A.png", "B.png", "C.png"]
    for name in names:
        en.add_image(name, PNG["mime"], ts=PNG["ts"])
        make_en_image(en, name, name.encode())
    setup_main_env(monkeypatch, tmp_path, en, zh)
    uploads = []
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeEnFilePage(site, title)
            if site is en
            else FakeZhFilePage(site, title, uploads, {})
        ),
    )
    return uploads


@pytest.mark.parametrize("tty", [True, False])
def test_image_progress_keeps_pwb_logs_on_separate_lines(monkeypatch, tmp_path, tty):
    image_batch(monkeypatch, tmp_path)
    monkeypatch.setattr(FakeThrottle, "__call__", lambda self: Throttle.wait(6.2))
    responses = iter(
        [
            _bytes_response(200, b"A.png"),
            _bytes_response(403, b"", {"cf-mitigated": "challenge"}),
        ]
    )
    fake_browser(monkeypatch, lambda *a, **kw: next(responses))
    monkeypatch.setattr(img, "upload_one", MagicMock(side_effect=ValueError("test")))
    stream = io.StringIO()
    monkeypatch.setattr(stream, "isatty", lambda: tty)
    monkeypatch.setattr(sys, "stderr", stream)

    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()
    assert sys.stderr is stream
    text = stream.getvalue()
    # 回车重绘后，日志应从行首开始，不能接在上一帧进度条后面。
    lines = [line.rsplit("\r", 1)[-1] for line in text.split("\n")]
    assert sum(line.startswith("Sleeping for 6.2 seconds, ") for line in lines) == 2
    assert any(line.startswith("WARNING: 图片 CDN 要求验证") for line in lines)
    assert any(line.startswith("ERROR: FAILED to upload File:A.png:") for line in lines)
    if tty:
        assert any(line.startswith("Downloading images:") for line in lines)
        assert any(line.startswith("Uploading images:") for line in lines)
    else:
        assert "\r" not in text
        assert "images:" not in text


def test_challenge_stops_batch_and_next_inventory_recovers(
    monkeypatch, tmp_path, capture_logs
):
    uploads = image_batch(monkeypatch, tmp_path)
    responses = iter(
        [
            _bytes_response(200, b"A.png"),
            _bytes_response(
                403, b"html", {"cf-mitigated": "challenge", "cf-ray": "example"}
            ),
            _bytes_response(200, b"B.png"),
            _bytes_response(200, b"C.png"),
        ]
    )
    requests = []

    def fetch(url, **kwargs):
        requests.append(url.split("?")[0].rsplit("/", 1)[1])
        return next(responses)

    browser = fake_browser(monkeypatch, fetch)
    with maintenance.capture() as partial, pytest.raises(SystemExit) as exc:
        img.main()
    assert exc.value.code == 75
    assert not partial.completed
    assert requests == ["A.png", "B.png"]
    assert [u["bytes"] for u in uploads] == [b"A.png"]
    assert browser.launch.call_count == 1
    browser.closed.assert_called_once()
    assert any(
        "example" in msg and "B.png" in msg and "2 张未完成" in msg
        for msg in log_texts(capture_logs["warning"])
    )
    with maintenance.capture() as retry:
        img.main()
    assert retry.completed and not retry.events
    assert requests == ["A.png", "B.png", "B.png", "C.png"]
    assert [u["bytes"] for u in uploads] == [b"A.png", b"B.png", b"C.png"]
    assert browser.launch.call_count == 2
    img.main()
    assert browser.launch.call_count == 2  # 无差量时不启动浏览器


@pytest.mark.parametrize("error", ["hash", "upload", "video"])
def test_challenge_cannot_mask_hard_failure(monkeypatch, tmp_path, error):
    image_batch(monkeypatch, tmp_path)
    if error == "upload":
        monkeypatch.setattr(img, "upload_one", lambda *args, **kwargs: False)
    if error == "video":
        monkeypatch.setattr(img, "_sync_videos", lambda *args: 1)
    responses = iter(
        [
            _bytes_response(200, b"wrong" if error == "hash" else b"A.png"),
            _bytes_response(403, b"html", {"cf-mitigated": "challenge"}),
        ]
    )
    browser = fake_browser(monkeypatch, lambda *args, **kwargs: next(responses))
    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()
    assert browser.goto.call_count == 2


@pytest.mark.parametrize("status", [429, 503])
def test_cdn_backoff_stops_and_is_not_challenge(monkeypatch, tmp_path, status):
    uploads = image_batch(monkeypatch, tmp_path)
    headers = {"retry-after": "9000"} if status == 503 else {}
    browser = fake_browser(
        monkeypatch, lambda *a, **kw: _bytes_response(status, b"", headers)
    )
    with pytest.raises(RuntimeError, match=str(status)):
        img.main()
    browser.goto.assert_called_once()
    browser.closed.assert_called_once()
    assert not uploads


@pytest.mark.parametrize("variant", ["403", "html", "redirect", "timeout"])
def test_other_browser_errors_are_not_deferred(monkeypatch, tmp_path, variant):
    uploads = image_batch(monkeypatch, tmp_path)

    def fetch(url, **kwargs):
        if variant == "timeout":
            raise TimeoutError("timeout")
        if variant == "403":
            return _bytes_response(403, b"challenge")
        if variant == "html":
            return _bytes_response(200, b"A.png", {"content-type": "text/html"})
        response = _bytes_response(403, b"", {"cf-mitigated": "challenge"})
        response.url = "https://example.invalid/other"
        return response

    browser = fake_browser(monkeypatch, fetch)
    with pytest.raises(RuntimeError, match="3 项图片/视频同步失败"):
        img.main()
    assert browser.goto.call_count == 3
    assert not uploads


@pytest.mark.parametrize(
    "names",
    [
        pytest.param(("Map.png", "MAP.png"), id="case-collision"),
        pytest.param(("Map A.png", "Map?A.png"), id="as-filename-collision"),
    ],
)
def test_colliding_image_names_upload_own_final_bytes(monkeypatch, tmp_path, names):
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    contents = {name: f"bytes of {name} !".encode() for name in names}
    urls = {}
    for name in names:
        en_site.add_image(name, PNG["mime"], ts=PNG["ts"])
        url, body = make_en_image(en_site, name, contents[name])
        urls[url] = body
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)

    fake_browser(
        monkeypatch,
        lambda url, **kwargs: _bytes_response(
            200,
            urls[
                url.split("?", 1)[0].replace(
                    "images.wikia.com", "static.wikia.nocookie.net"
                )
            ],
        ),
    )
    uploads = []
    behavior = {}
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeZhFilePage(site, title, uploads, behavior)
            if site is zh_site
            else FakeEnFilePage(site, title)
        ),
    )

    img.main()

    assert [(u["title"], u["bytes"]) for u in uploads] == [
        (names[0], contents[names[0]]),
        (names[1], contents[names[1]]),
    ]


def _bytes_response(status_code, content, headers=None):
    return SimpleNamespace(
        status=status_code,
        url=None,
        headers={"content-type": "image/png" if status_code == 200 else "text/html"}
        | (headers or {}),
        body=lambda: content,
    )


def test_second_item_download_failure_still_uploads_first_final_bytes(
    monkeypatch, tmp_path
):
    """第 1 项恢复 JFIF 得到最终字节；与其本地名碰撞的第 2 项下载失败不破坏第 1 项。"""
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    names = ("Map A.jpg", "Map?A.jpg")
    for name in names:
        en_site.add_image(name, "image/jpeg", ts=PNG["ts"])
    url1, _ = make_en_image(en_site, names[0], ORIGINAL_JPEG, served=STRIPPED_JPEG)
    url2, _ = make_en_image(en_site, names[1], b"second good bytes")
    urls = {url1: (200, STRIPPED_JPEG), url2: (403, b"forbidden")}
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)

    def fake_fetch(url, **kwargs):
        key = url.split("?", 1)[0].replace(
            "images.wikia.com", "static.wikia.nocookie.net"
        )
        status, body = urls[key]
        return _bytes_response(status, body)

    fake_browser(monkeypatch, fake_fetch)
    uploads = []
    behavior = {}
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeZhFilePage(site, title, uploads, behavior)
            if site is zh_site
            else FakeEnFilePage(site, title)
        ),
    )

    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()

    assert [(u["title"], u["bytes"]) for u in uploads] == [
        (names[0], ORIGINAL_JPEG),
    ]


def test_failed_second_upload_keeps_first_final_bytes_and_processes_rest(
    monkeypatch, tmp_path
):
    """第 2 项上传（原图+兜底）都失败时，第 1、3 项仍上传各自最终字节，批尾非零。"""
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    names = ("A.png", "B.png", "C.png")
    contents = {name: f"unique content {name}".encode() * 20 for name in names}
    urls = {}
    for name in names:
        en_site.add_image(name, PNG["mime"], ts=PNG["ts"])
        url, _ = make_en_image(en_site, name, contents[name])
        urls[url] = (200, contents[name])
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)

    fake_browser(
        monkeypatch,
        lambda url, **kwargs: _bytes_response(
            *urls[
                url.split("?", 1)[0].replace(
                    "images.wikia.com", "static.wikia.nocookie.net"
                )
            ]
        ),
    )
    uploads = []
    # B.png 原图抛异常、非合法 PNG 兜底返回 False；C.png 原图成功
    behavior = {"B.png": RuntimeError("upload rejected")}
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeZhFilePage(site, title, uploads, behavior)
            if site is zh_site
            else FakeEnFilePage(site, title)
        ),
    )

    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()

    by_title = {}
    for u in uploads:
        by_title.setdefault(u["title"], []).append(u["bytes"])
    assert by_title["A.png"] == [contents["A.png"]]
    assert by_title["B.png"] == [contents["B.png"]]  # 原图尝试一次，非 PNG 不重编码
    assert by_title["C.png"] == [contents["C.png"]]


def test_upload_one_fallback_uploads_recompressed_final_bytes(monkeypatch, tmp_path):
    source = tmp_path / "00001" / "Map_A.png"
    source.parent.mkdir()
    make_png(source)
    calls = []

    site_box = FakeWikiSite("zh")

    class Uploader:
        def __init__(self, site, title):
            self.site = site
            self.name = title.removeprefix("File:")

        def namespace(self):
            return 6

        def title(self, with_ns=True, with_section=False):
            return f"File:{self.name}" if with_ns else self.name

        def upload(self, filename, **kwargs):
            data = Path(filename).read_bytes()
            calls.append((self.name, data))
            ok = len(calls) > 1
            if ok:
                self.site.store_file(self.name, data)
            return ok

    monkeypatch.setattr(img.pwb, "Site", lambda *args: site_box)
    monkeypatch.setattr(img.pwb, "FilePage", Uploader)
    image = FakeDownloadImage("Map?A.png", True)
    assert img.upload_one(image, str(source)) is True
    assert len(calls) == 2
    assert calls[0][0] == "Map?A.png"
    assert calls[1][0] == "Map?A.png"
    assert calls[0][1] == source.read_bytes()
    with Image.open(io.BytesIO(calls[1][1])) as im, Image.open(source) as orig:
        assert im.convert("RGBA").tobytes() == orig.convert("RGBA").tobytes()


# endregion


# region 视频 metadata、videoId 去重、回读核验与失败传播
def test_fetch_video_ids_bad_metadata_tracked_per_item(monkeypatch, tmp_path):
    en_site = FakeWikiSite("en")
    en_site.video_ids = {
        "Good": "vid-good",
        "NoImageInfo": {"title": "File:NoImageInfo", "missing": True},
        "NoMetadata": {"title": "File:NoMetadata", "imageinfo": [{}]},
        "NoVideoId": {
            "title": "File:NoVideoId",
            "imageinfo": [{"metadata": [{"name": "duration", "value": 12}]}],
        },
        "NullVideoId": {
            "title": "File:NullVideoId",
            "imageinfo": [{"metadata": [{"name": "videoId", "value": None}]}],
        },
    }
    monkeypatch.setattr(img.pwb.logging, "error", lambda *a: None)
    ids, errors = img.fetch_video_ids(
        en_site,
        ["Good", "NoImageInfo", "NoMetadata", "NoVideoId", "NullVideoId", "Absent"],
    )
    assert ids == {"Good": "vid-good"}
    assert set(errors) == {
        "NoImageInfo",
        "NoMetadata",
        "NoVideoId",
        "NullVideoId",
        "Absent",
    }
    assert all(reason for reason in errors.values())


def test_fetch_video_ids_batch_exception_does_not_drop_other_batches(monkeypatch):
    class FlakySite:
        def __init__(self):
            self.calls = 0

        def simple_request(self, **kwargs):
            self.calls += 1
            first = self.calls == 1

            class R:
                def submit(inner_self):
                    if first:
                        raise RuntimeError("batch http failure")
                    return {"query": {"pages": [video_info_page("Later", "vid-later")]}}

            return R()

    site = FlakySite()
    monkeypatch.setattr(img.pwb.logging, "error", lambda *a: None)
    titles = [f"T{i}" for i in range(25)] + ["Later"]
    with maintenance.capture() as batch:
        ids, errors = img.fetch_video_ids(site, titles)
        maintenance.complete()
    assert not batch.completed
    assert ids == {"Later": "vid-later"}
    assert set(errors) == set(titles[:-1])
    assert site.calls == 2


def test_main_video_dedup_by_id_across_rotated_titles_suffix_and_batch(
    monkeypatch, tmp_path
):
    """zh 已有轮换后标题及 -2 标题的同一 videoId 不重复导入；同批同 id 也只导一次。"""
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    en_site.add_youtube_video("En Old Name", "vid-rotated")
    en_site.add_youtube_video("En Alias Of Dash2", "vid-dash2")
    en_site.add_youtube_video("New PV En Name", "vid-new")
    en_site.add_youtube_video("New PV Second En Title", "vid-new")

    # zh 上已有 videoId 相同但标题不同（YouTube 标题轮换 / 先前 -2 另建）的视频
    zh_site.add_youtube_video("Current YouTube Title Rotated", "vid-rotated")
    zh_site.add_youtube_video("Some PV-2", "vid-dash2")

    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    posts = []

    def fake_post(
        site, uri, method="GET", data: dict[str, str] | None = None, **kwargs
    ):
        assert data is not None
        assert method == "POST"
        posts.append(data)
        vid = data["url"].rsplit("=", 1)[1]
        assert vid == "vid-new"
        # Fandom 创建标题取自 YouTube 当前值且冲突时另建 -2，与 en 名不同
        created_name = "YouTube Current Title New"
        zh_site.add_youtube_video(created_name, "vid-new", ts="2026-12-23T00:00:00Z")
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)
    img.main()

    assert len(posts) == 1
    assert posts[0]["url"] == "https://www.youtube.com/watch?v=vid-new"
    assert not (tmp_path / "pending_videos.json").exists()


def test_import_videos_readback_finds_actual_dash2_title_not_decoy(
    monkeypatch, tmp_path
):
    site = FakeWikiSite("zh")
    # 预置同名占位文件（不同 videoId），本次导入另建 -2
    site.add_youtube_video("Wanted Title", "other-video-id", ts="2026-01-01T00:00:00Z")
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        posts.append(data)
        site.add_youtube_video(
            "Wanted Title-2", "vid-target", ts="2026-12-23T00:00:00Z"
        )
        return FakeHttpResponse(200, {"success": True, "title": "Wanted Title"})

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "PENDING_VIDEOS", tmp_path / "pending.json", raising=False)
    failed = img.import_videos(site, {"en name": "vid-target"})
    assert failed == 0
    assert len(posts) == 1
    assert not (tmp_path / "pending.json").exists()


def test_import_videos_unclear_outcome_persists_pending_and_never_blindly_resends(
    monkeypatch, tmp_path
):
    site = FakeWikiSite("zh")
    posts = []
    mode = {"kind": "success_unseen"}  # 后续切换模拟下一次运行

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        posts.append(data)
        if mode["kind"] == "success_unseen":
            return FakeHttpResponse(200, {"success": True})
        if mode["kind"] == "timeout_created":
            # 服务端实际已建但客户端超时；下一轮由回读确认
            site.add_youtube_video("YouTube Chosen Name", "vid-unclear")
            raise RuntimeError("Read timed out")
        raise AssertionError("不应重发 POST")

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    state_file = tmp_path / "state" / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    videos = {"en uncertain": "vid-unclear"}

    # 第 1 轮：返回 success 但回读不到 -> 结果不明，持久化待核，非零失败
    assert img.import_videos(site, videos) == 1
    assert len(posts) == 1
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert "vid-unclear" in saved

    # 第 2 轮：仍未在 zh 看到 -> 不盲重发 POST，保持待核并报失败
    assert img.import_videos(site, videos, existing_ids=set()) == 1
    assert len(posts) == 1
    assert state_file.exists()

    # 第 3 轮：zh 已能按 videoId 查到 -> 自动核销待核且不重发
    assert img.import_videos(site, videos, existing_ids={"vid-unclear"}) == 0
    assert len(posts) == 1
    assert not state_file.exists()


def test_import_videos_timeout_then_readback_confirms_created(monkeypatch, tmp_path):
    """POST 抛超时但视频已在服务端创建：独立回读确认 videoId 即算成功且不持久化待核。"""
    site = FakeWikiSite("zh")
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        posts.append(data)
        site.add_youtube_video("Actual After Timeout", "vid-timeout")
        raise TimeoutError("connection timed out")

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    state_file = tmp_path / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    assert img.import_videos(site, {"en": "vid-timeout"}) == 0
    assert len(posts) == 1
    assert not state_file.exists()


def test_video_interruption_after_post_cannot_trigger_duplicate(monkeypatch, tmp_path):
    site = FakeWikiSite("zh")
    posts = []
    path = tmp_path / "pending.json"

    def interrupt(*a, **kw):
        posts.append(kw["data"])
        raise KeyboardInterrupt

    monkeypatch.setattr(img.http, "request", interrupt)
    with pytest.raises(KeyboardInterrupt):
        img.import_videos(site, {"en": "id"}, state_path=path)
    assert path.exists()
    assert img.import_videos(site, {"en": "id"}, state_path=path) == 1
    assert len(posts) == 1


def test_incomplete_zh_video_inventory_blocks_post(monkeypatch, tmp_path):
    en_site, zh_site = FakeWikiSite("en"), FakeWikiSite("zh")
    en_site.add_youtube_video("Original", "same")
    zh_site.add_youtube_video("Rotated", "same")
    zh_site.video_ids["Rotated"] = {"title": "File:Rotated"}
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    monkeypatch.setattr(
        img.http, "request", lambda *a, **kw: pytest.fail("已有视频身份不明，不得重投")
    )
    with maintenance.capture() as batch, pytest.raises(RuntimeError):
        img.main()
    assert batch.completed and "Rotated" in str(batch.events)


def test_import_videos_timeout_unseen_persists_pending(monkeypatch, tmp_path):
    site = FakeWikiSite("zh")
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        posts.append(data)
        raise TimeoutError("timeout before response")

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    state_file = tmp_path / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    assert img.import_videos(site, {"en": "vid-lost"}) == 1
    assert len(posts) == 1
    assert "vid-lost" in json.loads(state_file.read_text(encoding="utf-8"))


def test_import_videos_default_ids_reconciles_pending_readonly_and_imports_new(
    monkeypatch, tmp_path
):
    """缺省 existing_ids 时对待核项做只读回读核销：不重投 pending、不阻断新导入。"""
    site = FakeWikiSite("zh")
    # vid-done 已落库但标题轮换（en 原名查不到同名页），vid-missing 仍未落库
    site.add_youtube_video("Rotated YT Title", "vid-done")
    state_file = tmp_path / "pending.json"
    state_file.write_text(
        json.dumps(
            {
                "vid-done": {"title": "Old Name", "reason": "unclear"},
                "vid-missing": {"title": "Lost Name", "reason": "timeout"},
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)

    readback_ids = []
    real_readback = img.readback_video

    def spy_readback(s, video_id, **kwargs):
        readback_ids.append(video_id)
        return real_readback(s, video_id, **kwargs)

    monkeypatch.setattr(img, "readback_video", spy_readback)
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        vid = data["url"].rsplit("=", 1)[1]
        assert vid not in ("vid-done", "vid-missing"), "pending 不得重发 POST"
        posts.append(vid)
        site.add_youtube_video("New Video Created", vid)
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)
    videos = {
        "en old": "vid-done",
        "en lost": "vid-missing",
        "en new": "vid-new",
    }
    failed = img.import_videos(site, videos, state_path=state_file)

    assert failed == 1
    assert posts == ["vid-new"]
    assert {"vid-done", "vid-missing"} <= set(readback_ids)
    saved = json.loads(state_file.read_text(encoding="utf-8"))
    assert set(saved) == {"vid-missing"}


def test_import_videos_default_ids_all_pending_found_no_login_or_post(
    monkeypatch, tmp_path
):
    """缺省 existing_ids 时若 pending 经只读回读全部核销，直接清零返回且不登录/取 token。"""
    site = FakeWikiSite("zh")
    site.add_youtube_video("Found YT", "vid-found")
    state_file = tmp_path / "pending.json"
    state_file.write_text(
        json.dumps({"vid-found": {"title": "Found", "reason": "timeout"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(
        img.http, "request", lambda *a, **kw: pytest.fail("已核销待查项不得 POST")
    )

    assert img.import_videos(site, {}, state_path=state_file) == 0
    assert not state_file.exists()
    assert site.logged_in is False
    assert site.token_calls == 0


def test_import_videos_simulate_with_pending_neither_reads_back_nor_mutates(
    monkeypatch, tmp_path
):
    site = FakeWikiSite("zh")
    state_file = tmp_path / "pending.json"
    original = json.dumps({"vid-p": {"title": "P", "reason": "timeout"}})
    state_file.write_text(original, encoding="utf-8")
    monkeypatch.setattr(img.pwb.config, "simulate", True)
    monkeypatch.setattr(
        img, "readback_video", lambda *a, **kw: pytest.fail("模拟不应发起回读")
    )
    monkeypatch.setattr(
        img.http, "request", lambda *a, **kw: pytest.fail("模拟不应 POST")
    )
    assert img.import_videos(site, {"p": "vid-p"}, state_path=state_file) == 0
    assert state_file.read_text(encoding="utf-8") == original


@pytest.mark.parametrize(
    "first_response",
    [
        pytest.param(
            FakeHttpResponse(
                400, text="Request must be POSTed and provide a valid edit token"
            ),
            id="http-400-text",
        ),
        pytest.param(
            FakeHttpResponse(
                200, {"success": False, "details": "Please provide a valid edit token"}
            ),
            id="json-details-token",
        ),
    ],
)
def test_import_videos_token_error_retries_once_with_fresh_token(
    monkeypatch, tmp_path, first_response
):
    site = FakeWikiSite("zh")
    site.csrf_tokens = ["token-old", "token-new"]
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        posts.append(dict(data))
        if len(posts) == 1:
            return first_response
        assert data["token"] == "token-new"
        site.add_youtube_video("Created With New Token", "vid-token")
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "PENDING_VIDEOS", tmp_path / "pending.json", raising=False)
    failed = img.import_videos(site, {"en token": "vid-token"})
    assert failed == 0
    assert [p["token"] for p in posts] == ["token-old", "token-new"]
    assert site.token_calls == 2  # 初次取 token + 重试前重新裸取新 token


def test_import_videos_token_error_after_retry_fails_without_blocking_others(
    monkeypatch, tmp_path, capture_logs
):
    site = FakeWikiSite("zh")
    site.csrf_tokens = ["t0", "t1"]
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        posts.append(dict(data))
        vid = data["url"].rsplit("=", 1)[1]
        if vid == "vid-bad-token":
            return FakeHttpResponse(
                200, {"success": False, "details": "provide a valid edit token"}
            )
        site.add_youtube_video("Good One", "vid-good")
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    state_file = tmp_path / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    failed = img.import_videos(
        site, {"bad token title": "vid-bad-token", "good title": "vid-good"}
    )
    assert failed == 1
    # bad token 尝试 2 次后放弃（不再第 3 次重发），good 继续导入
    assert [p["url"].rsplit("=", 1)[1] for p in posts] == [
        "vid-bad-token",
        "vid-bad-token",
        "vid-good",
    ]
    assert not state_file.exists()
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "bad token title" in errors


def test_main_bad_metadata_and_failed_video_tracked_others_imported_and_nonzero(
    monkeypatch, tmp_path, capture_logs
):
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    en_site.add_youtube_video("V bad metadata", "vid-unused")
    en_site.video_ids["V bad metadata"] = {  # 坏 metadata：无 videoId
        "title": "File:V bad metadata",
        "imageinfo": [{"metadata": []}],
    }
    en_site.add_youtube_video("V fail import", "vid-fail")
    en_site.add_youtube_video("V good import", "vid-good")
    en_site.add_youtube_video("V also fail metadata", "vid-unused2")
    en_site.video_ids["V also fail metadata"] = {"title": "File:V also fail metadata"}

    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    posts = []

    def fake_post(
        site, uri, method="GET", data: dict[str, str] | None = None, **kwargs
    ):
        assert data is not None
        posts.append(data)
        vid = data["url"].rsplit("=", 1)[1]
        if vid == "vid-fail":
            return FakeHttpResponse(
                200, {"success": False, "details": "video is private"}
            )
        assert vid == "vid-good"
        zh_site.add_youtube_video("Good YouTube Video", vid)
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)

    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()

    posted_ids = [p["url"].rsplit("=", 1)[1] for p in posts]
    assert posted_ids == ["vid-fail", "vid-good"]  # 坏 metadata 的两项从未发起 POST
    assert "Good YouTube Video" in zh_site.video_ids
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "V bad metadata" in errors
    assert "V also fail metadata" in errors
    assert "V fail import" in errors and "vid-fail" in errors


def test_main_video_failure_alone_causes_nonzero_and_no_image_work(
    monkeypatch, tmp_path
):
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    en_site.add_youtube_video("Only Bad Video", "vid-only-bad")
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)

    def fake_post(
        site, uri, method="GET", data: dict[str, str] | None = None, **kwargs
    ):
        return FakeHttpResponse(
            200, {"success": False, "details": "not found on youtube"}
        )

    monkeypatch.setattr(img.http, "request", fake_post)
    with pytest.raises(RuntimeError, match="同步失败"):
        img.main()


def test_simulate_mode_delivers_nothing_and_keeps_state(monkeypatch, tmp_path):
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    en_site.add_image("Pic.png", PNG["mime"])
    en_site.add_youtube_video("Some PV", "vid-sim")
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    monkeypatch.setattr(img.pwb.config, "simulate", True)
    state_file = tmp_path / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    state_file.write_text(
        '{"vid-pending": {"title": "old", "reason": "prior"}}', encoding="utf-8"
    )
    before = state_file.read_bytes()

    def forbidden(*args, **kwargs):
        raise AssertionError("simulate mode must not deliver/login/fetch original")

    monkeypatch.setattr(img.http, "request", forbidden)
    monkeypatch.setattr(img.http, "fetch", forbidden)
    monkeypatch.setattr(zh_site, "login", forbidden)
    monkeypatch.setattr(en_site, "login", forbidden)

    # import_videos 即使被直接调用在模拟模式下也不投递、不改待核状态
    assert img.import_videos(zh_site, {"Some PV": "vid-sim"}) == 0
    # main 整体模拟干跑不触发任何下载/上传/导入
    img.main()
    assert state_file.read_bytes() == before
    assert not zh_site.logged_in and not en_site.logged_in


def test_corrupt_pending_state_blocks_post_and_fails_nonzero(
    monkeypatch, tmp_path, capture_logs
):
    site = FakeWikiSite("zh")
    state_file = tmp_path / "pending.json"
    state_file.write_text("{not valid json", encoding="utf-8")
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)

    def forbidden_post(*args, **kwargs):
        raise AssertionError("must not POST")

    monkeypatch.setattr(img.http, "request", forbidden_post)
    with pytest.raises(RuntimeError, match="pending"):
        img.import_videos(site, {"t": "vid-1"})


def test_empty_candidates_with_unresolved_pending_still_fail_nonzero(
    monkeypatch, tmp_path
):
    site = FakeWikiSite("zh")
    state_file = tmp_path / "pending.json"
    state_file.write_text(
        json.dumps({"vid-stuck": {"title": "old", "reason": "timeout"}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    with maintenance.capture() as batch:
        assert img.import_videos(site, {}, existing_ids=set()) == 1
    assert "不重投" in str(batch.events) and "old" in str(batch.events)
    assert "timeout" not in str(batch.events)
    assert state_file.exists()
    # 不登录、不发 POST
    assert site.logged_in is False
    assert site.token_calls == 0


def test_non_token_http_4xx_fails_definitely_without_resend_or_pending(
    monkeypatch, tmp_path, capture_logs
):
    site = FakeWikiSite("zh")
    site.csrf_tokens = ["tok-a", "tok-b"]
    posts = []

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        assert data is not None
        posts.append(dict(data))
        return FakeHttpResponse(403, text="Forbidden by Nirvana permission")

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    state_file = tmp_path / "pending.json"
    monkeypatch.setattr(img, "PENDING_VIDEOS", state_file, raising=False)
    assert img.import_videos(site, {"denied": "vid-403"}) == 1
    assert len(posts) == 1  # 非 token 错误不换 token 重试
    assert site.token_calls == 1  # 只取过一次初始 token
    assert not state_file.exists()
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "denied" in errors and "vid-403" in errors


def test_readback_verified_log_records_actual_created_title(
    monkeypatch, tmp_path, capture_logs
):
    site = FakeWikiSite("zh")

    def fake_post(s, uri, method="GET", data: dict[str, str] | None = None, **kwargs):
        site.add_youtube_video("Real YT Name -2", "vid-real")
        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "PENDING_VIDEOS", tmp_path / "pending.json", raising=False)
    assert img.import_videos(site, {"en label": "vid-real"}) == 0
    infos = "\n".join(log_texts(capture_logs["info"]))
    assert "Real YT Name -2" in infos and "vid-real" in infos


# region 上传失败逐项原因与登录账号校验
def test_upload_one_logs_title_and_original_false_when_recompress_unavailable(
    monkeypatch, tmp_path, capture_logs
):
    source = tmp_path / "photo.jpg"
    Image.new("RGB", (1, 1)).save(source, format="JPEG")
    monkeypatch.setattr(img, "_upload_file", lambda *a, **kw: False)

    image = FakeDownloadImage("photo.jpg", True)
    assert img.upload_one(image, str(source), site=FakeWikiSite("zh")) is False
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "photo.jpg" in errors
    assert "False" in errors
    assert "recompression unavailable" in errors


def test_upload_one_logs_original_and_recompress_exceptions(
    monkeypatch, tmp_path, capture_logs
):
    source = tmp_path / "broken.png"
    source.write_bytes(b"not a png")

    def raise_upload(*a, **kw):
        raise RuntimeError("403 Cloudflare challenge: orig upload boom")

    def raise_recompress(*a, **kw):
        raise ValueError("png decode boom")

    monkeypatch.setattr(img, "_upload_file", raise_upload)
    monkeypatch.setattr(img, "_recompress_png", raise_recompress)

    image = FakeDownloadImage("broken.png", True)
    assert img.upload_one(image, str(source), site=FakeWikiSite("zh")) is False
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "broken.png" in errors
    assert "orig upload boom" in errors
    assert "png decode boom" in errors


@pytest.mark.parametrize("fallback_exc", [None, "raises"])
def test_upload_one_logs_fallback_failure_reason_and_cleans_temp(
    monkeypatch, tmp_path, capture_logs, fallback_exc
):
    source = tmp_path / "retry.png"
    make_png(source)
    attempts = []

    fake_site = FakeWikiSite("zh")

    def fake_upload(image, filename, *, site=None):
        attempts.append(filename)
        if len(attempts) == 1:
            return False
        if fallback_exc == "raises":
            raise RuntimeError("fallback boom")
        return False

    monkeypatch.setattr(img, "_upload_file", fake_upload)
    image = FakeDownloadImage("retry.png", True)
    assert img.upload_one(image, str(source), site=fake_site) is False
    assert len(attempts) == 2
    assert not Path(attempts[1]).exists()  # 重编码临时文件已清理
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "retry.png" in errors
    if fallback_exc == "raises":
        assert "fallback boom" in errors
    else:
        assert "recompressed upload returned False" in errors


def test_upload_all_reuses_verified_site_and_logs_unexpected_errors(
    monkeypatch, tmp_path, capture_logs
):
    class FakeSite(FakeWikiSite):
        def __init__(self):
            super().__init__("zh")

        def user(self):
            assert self.logged_in
            return "IchiSanNi"

    site = FakeSite()
    site_calls = []

    def fake_site(*args):
        site_calls.append(args)
        return site

    monkeypatch.setattr(img.pwb, "Site", fake_site)
    seen_sites = []
    seen_files = []
    uploaded_titles = []

    class Uploader:
        def __init__(self, target_site, title):
            seen_sites.append(target_site)
            self.site = target_site
            self.name = title.removeprefix("File:")

        def namespace(self):
            return 6

        def title(self, with_ns=True, with_section=False):
            return f"File:{self.name}" if with_ns else self.name

        def upload(self, filename, **kwargs):
            uploaded_titles.append(self.name)
            seen_files.append(filename)
            ok = self.name != "bad.png"
            if ok:
                self.site.store_file(self.name, Path(filename).read_bytes())
            return ok

    monkeypatch.setattr(img.pwb, "FilePage", Uploader)
    real_upload_one = img.upload_one

    def guarded_upload_one(image, filename, *, site=None, **kw):
        if image.name == "crash.png":
            raise RuntimeError("unexpected upload crash")
        return real_upload_one(image, filename, site=site, **kw)

    monkeypatch.setattr(img, "upload_one", guarded_upload_one)
    p1, p2, p3, p4 = [
        str(tmp_path / n) for n in ("bad.png", "crash.png", "ok.png", "x.png")
    ]
    for p in (p1, p2, p3, p4):
        Path(p).write_bytes(b"data")
    items = [
        (FakeDownloadImage("bad.png", True), p1),
        (FakeDownloadImage("crash.png", True), p2),
        (FakeDownloadImage("ok.png", True), p3),
        (FakeDownloadImage("x.png", True), p4),
    ]
    assert img.upload_all(items) == 2
    assert site.logged_in is True
    assert len(site_calls) == 1  # 复用 upload_all 已验证的同一站点对象
    assert uploaded_titles == ["bad.png", "ok.png", "x.png"]
    assert seen_sites and all(s is site for s in seen_sites)
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "crash.png" in errors and "unexpected upload crash" in errors


def test_upload_all_wrong_account_never_uploads(monkeypatch, tmp_path):
    class WrongSite:
        code = "zh"
        family = SimpleNamespace(name="re0")

        def __init__(self):
            self.logged_in = False

        def login(self):
            self.logged_in = True

        def user(self):
            return "ImposterBot"

    site = WrongSite()
    monkeypatch.setattr(img.pwb, "Site", lambda *args: site)

    def forbidden(*a, **kw):
        raise AssertionError("错误账号不得触发任何上传")

    monkeypatch.setattr(img.pwb, "FilePage", forbidden)
    monkeypatch.setattr(img, "upload_one", forbidden)
    source = tmp_path / "a.png"
    source.write_bytes(b"x")
    with pytest.raises(RuntimeError, match="账号"):
        img.upload_all([(FakeDownloadImage("a.png", True), str(source))])
    assert site.logged_in is True


def test_import_videos_wrong_account_never_fetches_token_or_posts(
    monkeypatch, tmp_path
):
    site = FakeWikiSite("zh")
    monkeypatch.setattr(site, "user", lambda: "ImposterBot")
    state_file = tmp_path / "pending.json"

    def forbidden(*a, **kw):
        raise AssertionError("错误账号不得取 token 或裸 POST")

    monkeypatch.setattr(img.http, "request", forbidden)
    with pytest.raises(RuntimeError, match="账号"):
        img.import_videos(site, {"en pv": "vid-wrong-acct"}, state_path=state_file)
    assert site.logged_in is True
    assert site.token_calls == 0
    if state_file.exists():
        assert "vid-wrong-acct" not in json.loads(
            state_file.read_text(encoding="utf-8")
        )


def test_main_wrong_zh_account_blocks_image_upload_and_video_post(
    monkeypatch, tmp_path
):
    en_site = FakeWikiSite("en")
    zh_site = FakeWikiSite("zh")
    en_site.add_image("A.png", PNG["mime"])
    en_site.add_youtube_video("PV", "vid-blocked")
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    monkeypatch.setattr(zh_site, "user", lambda: "ImposterBot")
    uploads = []

    def forbidden(*a, **kw):
        raise AssertionError("错误账号下不得上传或裸 POST")

    monkeypatch.setattr(img.http, "request", forbidden)
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeZhFilePage(site, title, uploads, {})
            if site is zh_site
            else FakeEnFilePage(site, title)
        ),
    )
    monkeypatch.setattr(
        img,
        "download_all",
        lambda images, tmp_dir: ([(images[0], "unused.png")], 0),
    )
    with pytest.raises(RuntimeError, match="账号"):
        img.main()
    assert zh_site.logged_in is True
    assert uploads == []


# endregion


def test_media_rejects_other_site_even_with_expected_account(tmp_path):
    site = FakeWikiSite("en")
    with pytest.raises(RuntimeError, match="目标"):
        img.upload_all([], site=site)
    assert not site.logged_in
    with pytest.raises(RuntimeError, match="目标"):
        img.import_videos(site, {"title": "id"}, state_path=tmp_path / "pending.json")
    assert not site.logged_in and site.token_calls == 0


def test_video_pending_never_reconciles_against_a_different_site(tmp_path):
    site = FakeWikiSite("en")
    site.add_youtube_video("Original", "vid-p")
    state_file = tmp_path / "pending.json"
    original = json.dumps({"vid-p": {"title": "Original", "reason": "timeout"}})
    state_file.write_text(original, encoding="utf-8")
    with pytest.raises(RuntimeError, match="re0:zh"):
        img.import_videos(site, {}, state_path=state_file)
    assert state_file.read_text(encoding="utf-8") == original
    assert not site.logged_in and not site.token_calls
