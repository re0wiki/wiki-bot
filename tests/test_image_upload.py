"""re0_image 上传目标、并发复核、SHA-1 回读确认与同名视频冲突回归测试。"""

import hashlib
import io
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image
from test_image import (
    PNG,
    PNG_NEW,
    PNG_OLD,
    FakeDownloadImage,
    FakeEnFilePage,
    FakeWikiSite,
    FakeZhFilePage,
    _bytes_response,
    fake_browser,
    img,
    log_texts,
    make_en_image,
    setup_main_env,
)

from pywikibot import maintenance
from pywikibot.site import BaseSite
from src.reports import render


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


def sha1_of(data: bytes) -> str:
    return hashlib.sha1(data, usedforsecurity=False).hexdigest()


class MemorySite(BaseSite):
    """BaseSite 子类：用真实 Link/FilePage 解析，upload 与 imageinfo 在内存闭环。"""

    file_extensions = ("png", "jpg")

    def __init__(self, code="zh", interwikis=None):
        super().__init__(code, "re0")
        self.interwikis = {k.lower(): v for k, v in (interwikis or {}).items()}
        self.remote = {}  # bare -> {"sha1": ..., "ts": ...}
        self.upload_calls = []
        self.simple_requests = []
        self.login_calls = 0
        self.upload_handler = None
        self._clock = 0

    def interwiki(self, prefix):
        return self.interwikis[prefix.lower()]

    def login(self):
        self.login_calls += 1

    def user(self):
        return "IchiSanNi" if self.code == "zh" else None

    def namespace(self, num):
        return self.namespaces[num].canonical_name

    def next_ts(self):
        self._clock += 1
        return f"2026-12-20T00:00:{self._clock:02d}Z"

    def put_remote(self, bare, data: bytes, ts=None):
        self.remote[bare] = {
            "sha1": sha1_of(data),
            "ts": ts or self.next_ts(),
        }

    def simple_request(self, **kwargs):
        self.simple_requests.append(kwargs)

        def submit():
            if kwargs.get("prop") == "imageinfo":
                pages = []
                for full in kwargs.get("titles", "").split("|"):
                    bare = full.split(":", 1)[1]
                    info = self.remote.get(bare)
                    if info is None:
                        pages.append({"title": f"File:{bare}", "missing": True})
                    else:
                        pages.append(
                            {
                                "title": f"File:{bare}",
                                "imageinfo": [
                                    {
                                        "timestamp": info["ts"],
                                        "sha1": info["sha1"],
                                    }
                                ],
                            }
                        )
                return {"query": {"pages": pages}}
            if kwargs.get("list") == "allimages":
                return {
                    "query": {
                        "allimages": [
                            {"name": bare, "timestamp": i["ts"], "mime": "image/png"}
                            for bare, i in self.remote.items()
                        ]
                    }
                }
            raise AssertionError(f"unexpected request: {kwargs}")

        return SimpleNamespace(submit=submit)

    def upload(self, fp, **kwargs):
        entry = {
            "fp": fp,
            "site": self,
            "fp_site": fp.site,
            "title": fp.title(),
            "bare": fp.title(with_ns=False),
            "kwargs": kwargs,
        }
        self.upload_calls.append(entry)
        if self.upload_handler is not None:
            return self.upload_handler(self, fp, entry)
        data = Path(kwargs["source_filename"]).read_bytes()
        self.put_remote(entry["bare"], data)
        return True


@pytest.mark.parametrize(
    "bare",
    [
        "Plain.png",
        "En:Example.png",
        "File:Example.png",
        "Other:Example.png",
        "User:Example.png",
    ],
)
def test_target_preserves_explicit_file_and_colon_names(bare, tmp_path, monkeypatch):
    en_site = MemorySite("en")
    zh_site = MemorySite("zh")
    en_site.interwikis = {"en": en_site}
    zh_site.interwikis = {"en": en_site, "zh": zh_site}
    monkeypatch.setattr(img.pwb.config, "simulate", False)

    source = img.pwb.FilePage(en_site, f"File:{bare}")
    assert source.site is en_site and source.namespace() == 6
    assert source.title(with_ns=False) == bare

    payload = b"exact upload payload for " + bare.encode()
    f = tmp_path / "local.png"
    f.write_bytes(payload)

    assert img._upload_file(source, str(f), site=zh_site) is True
    assert en_site.upload_calls == []
    assert len(zh_site.upload_calls) == 1
    call = zh_site.upload_calls[0]
    assert call["site"] is zh_site and call["fp_site"] is zh_site
    assert call["fp"].namespace() == 6
    assert zh_site.sametitle(call["title"], f"File:{bare}")
    assert call["bare"] == source.title(with_ns=False)
    assert call["kwargs"]["ignore_warnings"] is True
    assert zh_site.remote[call["bare"]]["sha1"] == sha1_of(payload)


@pytest.mark.parametrize("bad_kind", ["wrong_site", "wrong_namespace", "renamed"])
def test_upload_file_verifies_parsed_target_before_dispatch(
    bad_kind, tmp_path, monkeypatch
):
    zh_site = MemorySite("zh")
    en_site = MemorySite("en")
    uploads = []

    class WrongTarget:
        def __init__(self):
            self.site = en_site if bad_kind == "wrong_site" else zh_site
            self._ns = 0 if bad_kind == "wrong_namespace" else 6

        def namespace(self):
            return self._ns

        def title(self, with_ns=True, with_section=False, **kw):
            bare = "Other.png" if bad_kind == "renamed" else "Plain.png"
            return f"File:{bare}" if with_ns else bare

        def upload(self, filename, **kwargs):
            uploads.append((self.site, self.title()))
            return True

    monkeypatch.setattr(img.pwb, "FilePage", lambda *a, **kw: WrongTarget())
    source = FakeDownloadImage("Plain.png", True)
    f = tmp_path / "local.png"
    f.write_bytes(b"payload")
    with pytest.raises((ValueError, RuntimeError)):
        img._upload_file(source, str(f), site=zh_site)
    assert uploads == []


def png_bytes(tmp_path):
    p = tmp_path / "orig.png"
    image = Image.new("RGB", (4, 4))
    image.putdata([(255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 255)] * 4)
    image.save(p, format="PNG", compress_level=0, dpi=(120, 120))
    return p, p.read_bytes()


def test_upload_all_verifies_remote_sha1_and_logs_in_once(tmp_path, monkeypatch):
    zh_site = MemorySite("zh")
    monkeypatch.setattr(img.pwb.config, "simulate", False)
    source = FakeDownloadImage("Plain.png", True)
    p1, b1 = png_bytes(tmp_path)
    assert img.upload_all([(source, str(p1))], site=zh_site) == 0
    assert zh_site.login_calls == 1
    assert zh_site.remote["Plain.png"]["sha1"] == sha1_of(b1)
    # 独立 imageinfo 回读真实 SHA-1（不只看 upload 回执）
    assert any(q.get("prop") == "imageinfo" for q in zh_site.simple_requests)

    zh_site.upload_handler = lambda *a: True  # 只写回执、不落库
    zh_site.simple_requests.clear()
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    source2 = FakeDownloadImage("Plain2.png", True)
    assert img.upload_all([(source2, str(p1))], site=zh_site) == 1


@pytest.mark.parametrize("initial_kind", ["missing", "older"])
def test_main_rechecks_initial_zh_snapshot_and_preserves_late_edit(
    initial_kind, tmp_path, monkeypatch, capture_logs
):
    en_site, zh_site = FakeWikiSite("en"), FakeWikiSite("zh")
    name = "Orig.png"
    buf = io.BytesIO()
    Image.new("RGB", (16, 16), "red").save(buf, format="PNG", compress_level=0)
    raw = buf.getvalue()
    en_site.add_image(name, PNG["mime"], ts=PNG["ts"])
    make_en_image(en_site, name, raw)
    if initial_kind == "older":
        zh_site.add_image(name, PNG["mime"], ts=PNG_OLD["ts"])
        zh_site.files[name] = b"old-zh-bytes"

    def fetch(*a, **kw):
        # 清单已取完、下载进行中：zh 被其他编辑者写入更新版本
        zh_site.store_file(name, b"later-zh-edit", ts=PNG_NEW["ts"])
        return _bytes_response(200, raw)

    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)
    fake_browser(monkeypatch, fetch)
    uploads = []
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeEnFilePage(site, title)
            if site is en_site
            else FakeZhFilePage(site, title, uploads, {})
        ),
    )

    with maintenance.capture() as batch, pytest.raises(RuntimeError, match="同步失败"):
        img.main()
    assert uploads == []
    assert zh_site.files[name] == b"later-zh-edit"
    assert batch.completed and len(batch.events) == 1
    assert name in render("image_sync", batch.events) and "变动" in str(batch.events)
    assert zh_site.images[name]["ts"] == PNG_NEW["ts"]
    # 负向控制确认夹具本身允许上传：无并发改动时能上传同一 payload
    zh2 = FakeWikiSite("zh")
    setup_main_env(monkeypatch, tmp_path, en_site, zh2)
    fake_browser(monkeypatch, lambda *a, **kw: _bytes_response(200, raw))
    monkeypatch.setattr(
        img.pwb,
        "FilePage",
        lambda site, title: (
            FakeEnFilePage(site, title)
            if site is en_site
            else FakeZhFilePage(site, title, uploads, {})
        ),
    )
    img.main()
    assert [u["bytes"] for u in uploads] == [raw]


@pytest.mark.parametrize("receipt", ["timeout", "false"])
def test_committed_original_is_confirmed_by_sha1_not_reuploaded(
    receipt, tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, raw = png_bytes(tmp_path)
    attempts = []

    def fake_upload(image, filename, *, site):
        data = Path(filename).read_bytes()
        attempts.append(data)
        site.store_file("Orig.png", data)
        if receipt == "timeout":
            raise TimeoutError("response lost after commit")
        return False  # 回执为 False 但服务端已落库，也必须先按 SHA-1 核实

    monkeypatch.setattr(img, "_upload_file", fake_upload)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is True
    assert attempts == [raw]  # 未重传原图、未上传重编码版本
    assert site.files["Orig.png"] == raw
    assert site.imageinfo_queries


def test_unconfirmed_success_receipt_is_not_treated_as_saved(
    tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, _ = png_bytes(tmp_path)
    attempts = []

    def lying_upload(image, filename, *, site):
        attempts.append(filename)
        return True

    monkeypatch.setattr(img, "_upload_file", lying_upload)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is False
    assert len(attempts) == 1  # 回执与线上不符且无法核实落库时不盲重传/重编码


def test_timeout_with_unreadable_readback_does_not_blindly_fallback(
    tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, _ = png_bytes(tmp_path)
    attempts = []

    def timeout_upload(image, filename, *, site):
        attempts.append(filename)
        site.imageinfo_error = RuntimeError("imageinfo readback unavailable")
        raise TimeoutError("connection timed out")

    monkeypatch.setattr(img, "_upload_file", timeout_upload)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is False
    assert len(attempts) == 1


@pytest.mark.parametrize(
    "waf_mode", ["false", "waf_exception", "api_upload_error", "non_json_403"]
)
def test_confirmed_rejection_or_waf_exception_still_falls_back_to_png(
    waf_mode, tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, raw = png_bytes(tmp_path)
    attempts = []

    def waf_upload(image, filename, *, site):
        data = Path(filename).read_bytes()
        attempts.append(data)
        if len(attempts) == 1:
            if waf_mode == "false":
                return False
            if waf_mode == "non_json_403":
                raise img.pwb.exceptions.ClientError(
                    "HTTP 403: non-JSON upload response"
                )
            if waf_mode == "api_upload_error":
                raise img.pwb.exceptions.UploadError(
                    "badfiletype", "explicit MW rejection"
                )
            raise RuntimeError("HTTP 503 Cloudflare challenge (Attention Required)")
        site.store_file("Orig.png", data)
        return True

    monkeypatch.setattr(img, "_upload_file", waf_upload)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is True
    assert len(attempts) == 2 and attempts[0] == raw
    assert attempts[1] != raw
    with Image.open(io.BytesIO(raw)) as a, Image.open(io.BytesIO(attempts[1])) as b:
        assert a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()
    # 独立回读的是实际上传的兜底字节 SHA-1，而不是 en 原图 SHA-1
    assert sha1_of(site.files["Orig.png"]) == sha1_of(attempts[1])
    assert len(site.imageinfo_queries) >= 3  # 写前基线 + 原图后核实 + 兜底后核实


def test_fallback_receipt_also_requires_remote_sha1(
    tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, _ = png_bytes(tmp_path)
    attempts = []

    def unlanded_fallback(image, filename, *, site):
        attempts.append(filename)
        return len(attempts) > 1  # 兜底回执成功但线上没有对应字节

    monkeypatch.setattr(img, "_upload_file", unlanded_fallback)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is False
    assert len(attempts) == 2


def test_intervening_edit_between_readback_and_fallback_aborts_without_overwrite(
    tmp_path, monkeypatch, capture_logs
):
    monkeypatch.setattr(img.time, "sleep", lambda s: None)
    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0, raising=False)
    site = FakeWikiSite("zh")
    source_file, _ = png_bytes(tmp_path)
    attempts = []
    real_query = img._query_imageinfo

    def fake_upload(image, filename, *, site):
        attempts.append(filename)
        return False

    queries = {"n": 0}

    def query_with_race(s, bare):
        info = real_query(s, bare)
        queries["n"] += 1
        # 第 3 次查询为兜底前复核：模拟核实未落后他人写入新文件
        if queries["n"] == 3:
            s.store_file(bare, b"concurrent-editor-bytes", ts="2026-12-25T00:00:00Z")
            return {
                "sha1": sha1_of(b"concurrent-editor-bytes"),
                "ts": "2026-12-25T00:00:00Z",
            }
        return info

    monkeypatch.setattr(img, "_upload_file", fake_upload)
    monkeypatch.setattr(img, "_query_imageinfo", query_with_race)
    image = FakeDownloadImage("Orig.png", True)
    assert img.upload_one(image, str(source_file), site=site) is False
    assert attempts == [str(source_file)]  # 兜底未投递
    assert site.files["Orig.png"] == b"concurrent-editor-bytes"
    errors = "\n".join(log_texts(capture_logs["error"]))
    assert "CONFLICT" in errors


@pytest.mark.parametrize("variant", ["same", "different", "ordinary"])
def test_same_name_video_conflict_diagnostics(
    variant, monkeypatch, tmp_path, capture_logs
):
    en_site, zh_site = FakeWikiSite("en"), FakeWikiSite("zh")
    en_site.add_youtube_video("Movie", "vid-A")
    if variant == "ordinary":
        zh_site.add_image("Movie", "image/png", ts=PNG["ts"])
        zh_site.files["Movie"] = b"zh-ordinary-image"
    else:
        zh_site.add_youtube_video("Movie", "vid-A" if variant == "same" else "vid-B")
    # 另有一个真正缺失的视频（冲突变体下），验证冲突项不拖累其他可导入项
    if variant != "same":
        en_site.add_youtube_video("Fresh PV", "vid-new")
    setup_main_env(monkeypatch, tmp_path, en_site, zh_site)

    real_fetch_ids = img.fetch_video_ids
    fetch_ids = Mock(side_effect=real_fetch_ids)
    monkeypatch.setattr(img, "fetch_video_ids", fetch_ids)
    posts = []

    def fake_post(s, uri, *, method, data, **kw):
        posts.append(data)
        vid = data["url"].rsplit("=", 1)[1]
        zh_site.add_youtube_video(f"Created {vid}", vid, ts=PNG_NEW["ts"])
        from test_image import FakeHttpResponse

        return FakeHttpResponse(200, {"success": True})

    monkeypatch.setattr(img.http, "request", fake_post)

    if variant == "same":
        with maintenance.capture() as batch:
            img.main()
        assert batch.completed and not batch.events
        assert posts == []
        assert zh_site.video_ids["Movie"] == "vid-A"
        errors = "\n".join(log_texts(capture_logs["error"]))
        assert "同名" not in errors or "冲突" not in errors
    else:
        for _ in range(2):  # 连续两轮也不覆盖、不重投
            with (
                maintenance.capture() as batch,
                pytest.raises(RuntimeError, match="同步失败"),
            ):
                img.main()
            assert batch.completed and len(batch.events) == 1
            text = render("image_sync", batch.events)
            assert "[[:File:Movie]]" in text and "[[:en:File:Movie]]" in text
            assert ("不同" if variant == "different" else "非视频") in text
            assert posts and all(p["url"].endswith("vid-new") for p in posts)
            assert len(posts) == 1  # 独立新视频首轮导入成功，冲突项两轮均零投递
            assert "Movie-2" not in zh_site.images
            errors = "\n".join(log_texts(capture_logs["error"]))
            assert "Movie" in errors and "冲突" in errors
            if variant == "different":
                assert "vid-A" in errors and "vid-B" in errors
                assert zh_site.video_ids["Movie"] == "vid-B"
            else:
                assert "image/png" in errors
                assert zh_site.files["Movie"] == b"zh-ordinary-image"
                assert zh_site.images["Movie"]["mime"] == "image/png"
            capture_logs["error"].clear()

    # 诊断必须实际查询过同名候选的 metadata，而不是同名占名直接零读盲跳
    assert any(
        len(call.args) >= 2 and call.args[0] is en_site and "Movie" in call.args[1]
        for call in fetch_ids.call_args_list
    )


@pytest.mark.parametrize("failure", ["conflict", "rate-limit", "unknown"])
def test_no_fallback_over_concurrent_edit_or_after_ambiguous_response(
    tmp_path, monkeypatch, failure
):
    site = FakeWikiSite("zh")
    source, _ = png_bytes(tmp_path)
    attempts = []

    def fail(image, filename, *, site):
        attempts.append(filename)
        if failure == "conflict":
            site.store_file("Orig.png", b"other editor")
            return False
        if failure == "rate-limit":
            raise RuntimeError("HTTP 429 Too Many Requests")
        raise img.pwb.exceptions.ServerError("503 Server Error: Service Unavailable")

    monkeypatch.setattr(img, "IMAGE_READBACK_INTERVAL", 0)
    monkeypatch.setattr(img, "_upload_file", fail)
    assert not img.upload_one(
        FakeDownloadImage("Orig.png", True), str(source), site=site
    )
    assert attempts == [str(source)]


def test_supplied_site_cannot_send_upload_to_another_wiki(tmp_path):
    site = MemorySite("en")
    source, _ = png_bytes(tmp_path)
    with pytest.raises(RuntimeError, match="re0:zh"):
        img.upload_one(FakeDownloadImage("Orig.png", True), str(source), site=site)
    assert not site.upload_calls and not site.simple_requests


def test_same_second_version_change_preserves_new_zh_file(tmp_path):
    site = MemorySite()
    source, _ = png_bytes(tmp_path)
    site.put_remote("Orig.png", b"changed", ts=PNG_OLD["ts"])
    baseline = {"ts": PNG_OLD["ts"], "sha1": sha1_of(b"old")}
    assert not img.upload_one(
        FakeDownloadImage("Orig.png", True),
        str(source),
        site=site,
        zh_baseline=baseline,
    )
    assert not site.upload_calls
