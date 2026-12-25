"""语录回写跨文件发布的断点保护。"""

from pathlib import Path

import pytest

from src.atomic_json import write_json


def setup_data(root):
    stage = root / "stage"
    for folder, value in ((root, "旧"), (stage, "新")):
        write_json(folder / "zh.json", value)
        (folder / "lua_base").mkdir()
        (folder / "lua_base/2026-10.lua").write_text(value, encoding="utf-8")
    write_json(stage / "tweets.json", {})
    return stage


def test_publication_rollback_on_last_file_error(tmp_path, monkeypatch):
    from src.nekoquote.publication import publish

    stage = setup_data(tmp_path)
    original = Path.replace

    def fail(path, target):
        if path == stage / "zh.json":
            raise PermissionError("occupied")
        return original(path, target)

    monkeypatch.setattr(Path, "replace", fail)
    with pytest.raises(PermissionError, match="occupied"):
        publish(tmp_path, stage, ("lua_base", "tweets.json", "zh.json"))
    assert (tmp_path / "lua_base/2026-10.lua").read_text(encoding="utf-8") == "旧"
    assert (tmp_path / "zh.json").read_text(encoding="utf-8") == '"旧"'
    assert not (tmp_path / "tweets.json").exists()


def test_interrupted_publication_recovers_only_uncommitted_data(tmp_path):
    from src.nekoquote.publication import recover

    stage = setup_data(tmp_path)
    backup = tmp_path / ".pull-backup"
    write_json(
        backup / "manifest.json",
        {"lua_base": True, "tweets.json": False, "zh.json": True},
    )
    (tmp_path / "lua_base").rename(backup / "lua_base")
    (stage / "lua_base").rename(tmp_path / "lua_base")
    (stage / "tweets.json").rename(tmp_path / "tweets.json")
    from src.nekoquote.state import state_lock

    with state_lock(tmp_path):
        assert not backup.exists()
    recover(tmp_path)
    assert (tmp_path / "lua_base/2026-10.lua").read_text(encoding="utf-8") == "旧"
    assert not (tmp_path / "tweets.json").exists()
    assert (tmp_path / "zh.json").read_text(encoding="utf-8") == '"旧"'


@pytest.mark.parametrize("manual", [False, True])
def test_ingress_interrupted_between_marker_and_tweets_is_retryable(
    manual, tmp_path, monkeypatch
):
    import os

    from src.nekoquote import merge, state
    from src.scripts import re0_nekoquote as auto

    tw = tmp_path / "tweets.json"
    pending = tmp_path / "chain_pending.json"
    write_json(tw, {})
    mod = merge if manual else auto
    monkeypatch.setattr(mod, "DATA", tmp_path)
    monkeypatch.setattr(mod, "PENDING", pending)
    one = {"2105311705297846272": "正文"}

    def store():
        if manual:
            merge._store_new_tweets(tw, {}, one)
        else:
            auto._store_new_quotes(one)

    original = os.replace
    interrupted = False

    def interrupt(src, dst, **kwargs):
        nonlocal interrupted
        if Path(dst) == tw and not interrupted:
            assert state.pending_ids(pending) == set(one)
            interrupted = True
            raise PermissionError("tweets unavailable")
        return original(src, dst, **kwargs)

    monkeypatch.setattr(os, "replace", interrupt)
    with pytest.raises(PermissionError, match="tweets unavailable"):
        store()
    with state.state_lock(tmp_path):
        assert tw.read_text(encoding="utf-8") == "{}"
        assert not pending.exists()
        store()
        assert state.pending_ids(pending) == set(one)
        assert "正文" in tw.read_text(encoding="utf-8")
