"""NekoQuote round-trip 校验的退出状态（离线，不触 wiki）。"""

import runpy
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest

import pywikibot as pwb

sys.path.insert(0, str(Path(__file__).parents[1]))
import src.nekoquote as pkg
from src.nekoquote import build, verify_rt


def _table(*entries: Sequence[tuple[str, str, str]]) -> str:
    return build.emit_table([{"fields": list(fields)} for fields in entries])


ENTRY_A: tuple[tuple[str, str, str], ...] = (
    ("src", '"', "2026-01-01 https://twitter.com/nezumiironyanko/status/101"),
)
ENTRY_B: tuple[tuple[str, str, str], ...] = (
    ("src", '"', "2026-01-01 https://twitter.com/nezumiironyanko/status/102"),
)


def _run_verify(
    monkeypatch, tmp_path, base_text: str | None, lua_text: str | None
) -> int:
    (tmp_path / "lua_base").mkdir(exist_ok=True)
    (tmp_path / "lua").mkdir(exist_ok=True)
    if base_text is not None:
        (tmp_path / "lua_base" / "2026-01.lua").write_text(base_text, encoding="utf-8")
    if lua_text is not None:
        (tmp_path / "lua" / "2026-01.lua").write_text(lua_text, encoding="utf-8")
    monkeypatch.setattr(pkg, "DATA", tmp_path)

    class FakeSite:
        def login(self):
            return None

    monkeypatch.setattr(pwb, "Site", lambda *args, **kwargs: FakeSite())
    monkeypatch.delitem(sys.modules, "src.nekoquote.verify_rt", raising=False)
    monkeypatch.setattr(sys, "argv", ["verify_rt"])
    try:
        runpy.run_module("src.nekoquote.verify_rt", run_name="__main__")
    except SystemExit as exc:
        return int(exc.code or 0)
    return 0


def test_missing_baseline_entry_exits_nonzero(monkeypatch, tmp_path):
    base = _table(ENTRY_A)
    assert _run_verify(monkeypatch, tmp_path, base, build.emit_table([])) == 1


def test_complete_baseline_exits_zero(monkeypatch, tmp_path):
    entry = _table(ENTRY_A, ENTRY_B)
    assert _run_verify(monkeypatch, tmp_path, entry, entry) == 0


def test_empty_or_missing_baseline_is_rejected(monkeypatch, tmp_path):
    lua = _table(ENTRY_A)
    assert _run_verify(monkeypatch, tmp_path, build.emit_table([]), lua) == 1
    assert _run_verify(monkeypatch, tmp_path, None, lua) == 1

    (tmp_path / "lua_base" / "2026-01.lua").unlink()
    (tmp_path / "lua_base").rmdir()
    monkeypatch.setattr(verify_rt, "DATA", tmp_path)
    assert verify_rt.main() == 1


def test_verify_not_blind_to_single_line_entries(monkeypatch, tmp_path):
    # 单行无换行条目：旧 ENTRY_RE 要求 \n}，两端都会漏成 0 条而误报通过。
    base = (
        "local p = {} p.list = {"
        '{src="https://twitter.com/nezumiironyanko/status/101"},'
        '{src="https://twitter.com/nezumiironyanko/status/102"}'
        "} return p"
    )
    assert _run_verify(monkeypatch, tmp_path, base, build.emit_table([])) == 1

    # 跨月移动允许：全局 Counter 覆盖，不按单月文件隔离。
    (tmp_path / "lua" / "2026-01.lua").write_text(
        build.emit_table([]), encoding="utf-8"
    )
    moved = (
        "local p = {} p.list = {"
        '{src="https://twitter.com/nezumiironyanko/status/102"},'
        '{src="https://twitter.com/nezumiironyanko/status/101"}'
        "} return p"
    )
    (tmp_path / "lua" / "2026-02.lua").write_text(moved, encoding="utf-8")
    monkeypatch.setattr(verify_rt, "DATA", tmp_path)
    assert verify_rt.main() == 0


def test_missing_empty_month_also_fails_verification(monkeypatch, tmp_path):
    assert _run_verify(monkeypatch, tmp_path, _table(ENTRY_A), _table(ENTRY_A)) == 0
    (tmp_path / "lua_base" / "2026-02.lua").write_text(_table(), encoding="utf-8")
    monkeypatch.setattr(verify_rt, "DATA", tmp_path)
    assert verify_rt.main() == 1


def test_verify_preserves_counter_multiplicity(monkeypatch, tmp_path):
    base = _table(ENTRY_A, ENTRY_A)
    only_one = _table(ENTRY_A)
    assert _run_verify(monkeypatch, tmp_path, base, only_one) == 1

    monkeypatch.setattr(verify_rt, "DATA", tmp_path)
    (tmp_path / "lua" / "2026-01.lua").write_text(only_one, encoding="utf-8")
    assert verify_rt.main() == 1
    (tmp_path / "lua" / "2026-01.lua").write_text(base, encoding="utf-8")
    assert verify_rt.main() == 0


@pytest.mark.parametrize(
    "broken",
    [
        "local p = {}\np.list = {\n",
        (
            'local p = {}\\np.list = { {src="https://twitter.com/nezumiironyanko/status/101"} }\\n'
            "p.extra = 1\\nreturn p\\n"
        ),
    ],
)
def test_verify_rejects_partially_corrupt_base_and_lua(monkeypatch, tmp_path, broken):
    assert _run_verify(monkeypatch, tmp_path, broken, _table(ENTRY_A)) == 1
    assert _run_verify(monkeypatch, tmp_path, _table(ENTRY_A), broken) == 1
