"""NekoQuote bootstrap 的完整性与失败恢复（离线）。"""

import sys
from pathlib import Path
from typing import ClassVar

import pytest

import pywikibot as pwb

sys.path.insert(0, str(Path(__file__).parents[1]))
from src.nekoquote import bootstrap, build

VALID = build.emit_table(
    [
        {
            "fields": [
                ("src", '"', "https://twitter.com/nezumiironyanko/status/100"),
                ("jt", '"', "原文"),
            ]
        }
    ]
)
OLD_TABLE = build.emit_table(
    [
        {
            "fields": [
                ("src", '"', "https://twitter.com/nezumiironyanko/status/99"),
            ]
        }
    ]
)
EMPTY_MONTH = build.emit_table([])


def test_partial_directory_is_not_complete(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, set())
    base = tmp_path / "lua_base"
    live = tmp_path / "lua_live"
    base.mkdir(exist_ok=True)
    live.mkdir(exist_ok=True)
    (base / "2026-01.lua").write_text("partial", encoding="utf-8")
    (live / "2026-01.lua").write_text("partial", encoding="utf-8")
    complete = tmp_path / "lua_base.complete"
    complete.write_text("{}", encoding="utf-8")
    assert bootstrap.needed()

    (base / "2026-01.lua").write_text(VALID, encoding="utf-8")
    (live / "2026-01.lua").write_text(VALID, encoding="utf-8")
    assert not bootstrap.needed()


class FakePage:
    existing: ClassVar[set[str]] = set()
    fail_on: ClassVar[str | None] = None
    texts: ClassVar[dict[str, str]] = {}

    def __init__(self, site, title):
        self.month = title.rsplit("/", 1)[-1]
        self.text = self.texts.get(self.month, VALID)

    def exists(self):
        if self.month == self.fail_on:
            raise RuntimeError("injected read failure")
        return self.month in self.existing


def _setup(monkeypatch, tmp_path, existing, fail_on=None, texts=None):
    monkeypatch.setattr(bootstrap, "DATA", tmp_path)
    monkeypatch.setattr(bootstrap, "BASE", tmp_path / "lua_base")
    monkeypatch.setattr(
        bootstrap, "COMPLETE", tmp_path / "lua_base.complete", raising=False
    )
    FakePage.existing = set(existing)
    FakePage.fail_on = fail_on
    FakePage.texts = dict(texts or {})
    monkeypatch.setattr(pwb, "Site", lambda *args: object())
    monkeypatch.setattr(pwb, "Page", FakePage)


def _write_valid_pair(tmp_path, text=VALID):
    base = tmp_path / "lua_base"
    live = tmp_path / "lua_live"
    base.mkdir(exist_ok=True)
    live.mkdir(exist_ok=True)
    (base / "2026-01.lua").write_text(text, encoding="utf-8")
    (live / "2026-01.lua").write_text(text, encoding="utf-8")


@pytest.mark.parametrize(
    "kind",
    [
        "base_missing",
        "base_empty_dir",
        "base_only_empty_month",
        "base_partial_corrupt",
        "live_missing",
        "live_corrupt",
        "marker_is_dir",
    ],
)
def test_complete_with_missing_or_damaged_entity_blocked(monkeypatch, tmp_path, kind):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _write_valid_pair(tmp_path)
    complete = tmp_path / "lua_base.complete"
    complete.write_text("{}", encoding="utf-8")
    assert not bootstrap.needed()

    base = tmp_path / "lua_base"
    live = tmp_path / "lua_live"
    if kind == "base_missing":
        (base / "2026-01.lua").unlink()
        base.rmdir()
    elif kind == "base_empty_dir":
        (base / "2026-01.lua").unlink()
    elif kind == "base_only_empty_month":
        (base / "2026-01.lua").write_text(EMPTY_MONTH, encoding="utf-8")
    elif kind == "base_partial_corrupt":
        (base / "2026-02.lua").write_text(
            "local p = {}\np.list = {\n", encoding="utf-8"
        )
    elif kind == "live_missing":
        (live / "2026-01.lua").unlink()
        live.rmdir()
    elif kind == "live_corrupt":
        (live / "2026-01.lua").write_text("corrupted", encoding="utf-8")
    elif kind == "marker_is_dir":
        complete.unlink()
        complete.mkdir()
    assert bootstrap.needed()


def test_legacy_valid_baseline_without_marker_is_kept(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _write_valid_pair(tmp_path)
    assert not (tmp_path / "lua_base.complete").exists()
    assert not bootstrap.needed()


def test_month_manifest_tracks_files_and_hashes(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01", "2026-02"})
    _write_valid_pair(tmp_path)
    (tmp_path / "lua_base" / "2026-02.lua").write_text(VALID, encoding="utf-8")
    (tmp_path / "lua_live" / "2026-02.lua").write_text(VALID, encoding="utf-8")
    bootstrap.write_complete()
    assert not bootstrap.needed()

    # 改写成另一张语法合法的月表：哈希不一致即拦。
    (tmp_path / "lua_base" / "2026-01.lua").write_text(OLD_TABLE, encoding="utf-8")
    assert bootstrap.needed()

    bootstrap.write_complete()
    assert not bootstrap.needed()

    # 删掉两个月中较完整的一张之外的另一张，剩余目录仍能解析，清单也必须发现缺月。
    (tmp_path / "lua_base" / "2026-02.lua").unlink()
    assert bootstrap.needed()

    bootstrap.write_complete()
    (tmp_path / "lua_base" / "2026-03.lua").write_text(VALID, encoding="utf-8")
    assert bootstrap.needed()


def test_corrupt_marker_json_blocks_even_with_valid_dirs(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _write_valid_pair(tmp_path)
    (tmp_path / "lua_base.complete").write_text("{broken", encoding="utf-8")
    assert bootstrap.needed()


def test_uncommitted_backup_blocks_chain_until_recovery(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _write_valid_pair(tmp_path)
    backup = tmp_path / "lua_base.backup"
    backup.mkdir()
    (backup / "2025-12.lua").write_text(OLD_TABLE, encoding="utf-8")
    assert bootstrap.needed()


def test_complete_with_missing_entity_restores_backup_not_delete_cache(
    monkeypatch, tmp_path
):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _write_valid_pair(tmp_path, OLD_TABLE)
    (tmp_path / "lua_base.complete").write_text("{}", encoding="utf-8")
    base = tmp_path / "lua_base"
    backup = tmp_path / "lua_base.backup"
    base.rename(backup)

    bootstrap._recover_or_cleanup()

    assert (base / "2026-01.lua").read_text(encoding="utf-8") == OLD_TABLE
    assert not backup.exists()
    assert not bootstrap.needed()


def _seed_complete_old_version(tmp_path):
    base = tmp_path / "lua_base"
    live = tmp_path / "lua_live"
    base.mkdir(exist_ok=True)
    live.mkdir(exist_ok=True)
    (base / "2025-12.lua").write_text(OLD_TABLE, encoding="utf-8")
    (live / "2025-12.lua").write_text(OLD_TABLE, encoding="utf-8")
    (tmp_path / "lua_base.complete").write_text("{}", encoding="utf-8")
    assert not bootstrap.needed()


def _assert_old_version_restored(tmp_path):
    assert (tmp_path / "lua_base" / "2025-12.lua").read_text(encoding="utf-8") == (
        OLD_TABLE
    )
    assert (tmp_path / "lua_live" / "2025-12.lua").read_text(encoding="utf-8") == (
        OLD_TABLE
    )
    assert (tmp_path / "lua_base.complete").exists()
    assert not bootstrap.needed()


@pytest.mark.parametrize("case", ["non_lua", "truncated", "only_empty", "no_pages"])
def test_bootstrap_validates_before_publish(monkeypatch, tmp_path, case):
    existing = set() if case == "no_pages" else {"2026-01"}
    texts = {}
    if case == "non_lua":
        texts = {"2026-01": "BASE"}
    elif case == "truncated":
        texts = {"2026-01": "local p = {}\np.list = {\n"}
    elif case == "only_empty":
        texts = {"2026-01": EMPTY_MONTH}
    _setup(monkeypatch, tmp_path, existing, texts=texts)
    _seed_complete_old_version(tmp_path)

    with pytest.raises(ValueError):
        bootstrap.run()

    _assert_old_version_restored(tmp_path)


def test_failure_does_not_publish_partial_baseline(monkeypatch, tmp_path):
    base = tmp_path / "lua_base"
    live = tmp_path / "lua_live"
    base.mkdir()
    live.mkdir()
    (base / "old.lua").write_text("OLD", encoding="utf-8")
    (live / "old.lua").write_text("OLD", encoding="utf-8")
    _setup(monkeypatch, tmp_path, {"2026-01", "2026-02"}, fail_on="2026-02")
    with pytest.raises(RuntimeError, match="injected"):
        bootstrap.run()
    assert not (base / "2026-01.lua").exists()
    assert (base / "old.lua").read_text(encoding="utf-8") == "OLD"
    assert (live / "old.lua").read_text(encoding="utf-8") == "OLD"
    assert bootstrap.needed()


@pytest.mark.parametrize("failed_stage", ["lua_base.staging", "lua_live.staging"])
def test_publish_failure_restores_old_complete_version(
    monkeypatch, tmp_path, failed_stage
):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _seed_complete_old_version(tmp_path)
    original_rename = Path.rename

    def injected_rename(self, target):
        if self.name == failed_stage:
            raise OSError("injected publish failure")
        return original_rename(self, target)

    monkeypatch.setattr(Path, "rename", injected_rename)
    with pytest.raises(OSError, match="injected publish failure"):
        bootstrap.run()
    _assert_old_version_restored(tmp_path)


def test_completion_marker_failure_restores_old_complete_version(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    _seed_complete_old_version(tmp_path)
    original_write_json = bootstrap.write_json

    def injected_write_json(path, data):
        if path == bootstrap.COMPLETE:
            raise OSError("injected marker failure")
        return original_write_json(path, data)

    monkeypatch.setattr(bootstrap, "write_json", injected_write_json)
    with pytest.raises(OSError, match="injected marker failure"):
        bootstrap.run()
    _assert_old_version_restored(tmp_path)


def test_success_publishes_complete_baseline(monkeypatch, tmp_path):
    _setup(monkeypatch, tmp_path, {"2026-01"})
    bootstrap.run()
    expected = VALID
    assert (tmp_path / "lua_base" / "2026-01.lua").read_text(
        encoding="utf-8"
    ) == expected
    assert (tmp_path / "lua_live" / "2026-01.lua").read_text(
        encoding="utf-8"
    ) == expected
    assert (tmp_path / "lua_base.complete").exists()
    assert not bootstrap.needed()
    assert not list(tmp_path.glob("*.staging"))
    assert not list(tmp_path.glob("*.backup"))
