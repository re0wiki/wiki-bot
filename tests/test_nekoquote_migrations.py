"""按归属、重数和实际保存顺序验证语录跨月发布；API 边界使用内存站。"""

from collections import Counter
from pathlib import Path

import pytest
from test_nekoquote_pull_wiki import OCT_TITLE, SEP_TITLE, TID, make_world

from src.nekoquote import (
    bootstrap,
    build,
    deploy,
    migrations,
    pull_wiki,
    receipts,
    state,
    verify_rt,
)
from src.nekoquote.lua_table import field_value, parse_table


def table(*rows):
    return build.emit_table(
        [{"fields": [("src", '"', date), ("jt", '"', text)]} for date, text in rows]
    ).rstrip("\n")


def members(wiki, title):
    return Counter(field_value(fields, "jt") for fields, _ in parse_table(wiki[title]))


def start(monkeypatch, tmp_path, months):
    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    wiki.update(months)
    harness.revisions.update(dict.fromkeys(months, 1))
    bootstrap.main()
    build.main(data)
    assert verify_rt.main(data) == 0
    return data, harness, wiki


@pytest.mark.parametrize("forward", [False, True])
@pytest.mark.parametrize("keep", [False, True])
@pytest.mark.parametrize("fail_at", [None, "copy", "remove"])
def test_cross_month_copy_before_release_and_retry(
    monkeypatch, tmp_path, forward, keep, fail_at
):
    src, dst = (SEP_TITLE, OCT_TITLE) if forward else (OCT_TITLE, SEP_TITLE)
    move = (dst[-7:] + "-03", "跨月")
    rest = [(src[-7:] + "-07", "留存")] if keep else []
    months = {src: table(move, move, *rest)}
    if dst == SEP_TITLE:
        months[dst] = table(("2026-09-01", "已有"))
    data, harness, wiki = start(monkeypatch, tmp_path, months)
    if fail_at:
        failed = dst if fail_at == "copy" else src
        harness.behavior["fail_titles_once"] = {failed: ConnectionError("interrupted")}
        with pytest.raises(ConnectionError, match="interrupted"):
            deploy.main()
        assert members(wiki, src)["跨月"] == 2
        if fail_at == "remove":
            assert members(wiki, dst)["跨月"] == 2
        build.main(data)
        assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    assert harness.saved.index(dst) < harness.saved.index(src)
    assert harness.saved.count(dst) == harness.saved.count(src) == 1
    assert members(wiki, src) == ({"留存": 1} if keep else {})
    assert members(wiki, dst)["跨月"] == 2
    if dst == SEP_TITLE:
        assert members(wiki, dst)["已有"] == 1
    assert not receipts.load(data)
    harness.saved.clear()
    build.main(data)
    assert verify_rt.main(data) == deploy.main() == 0
    assert not harness.saved
    for name in (src, dst):
        filename = name[-7:] + ".lua"
        assert (data / "lua_live" / filename).read_bytes() == (
            data / "lua" / filename
        ).read_bytes()


@pytest.mark.parametrize("cut", [1, 2, 3, 4])
def test_swap_months_recovers_even_if_ack_is_lost(monkeypatch, tmp_path, cut):
    data, harness, wiki = start(
        monkeypatch,
        tmp_path,
        {
            SEP_TITLE: table(("2026-10-03", "甲")),
            OCT_TITLE: table(("2026-09-05", "乙")),
        },
    )
    original = deploy._readback

    def readback(site, title):
        if title in (SEP_TITLE, OCT_TITLE):
            combined = members(wiki, SEP_TITLE) + members(wiki, OCT_TITLE)
            assert combined["甲"] and combined["乙"]
            if len(harness.saved) == cut:
                raise ConnectionError("lost ack")
        return original(site, title)

    with monkeypatch.context() as m:
        m.setattr(deploy, "_readback", readback)
        with pytest.raises(ConnectionError, match="lost ack"):
            deploy.main()
    build.main(data)
    assert verify_rt.main(data) == deploy.main() == 0
    assert members(wiki, SEP_TITLE) == {"乙": 1}
    assert members(wiki, OCT_TITLE) == {"甲": 1}
    assert Counter(harness.saved) == {SEP_TITLE: 2, OCT_TITLE: 2}
    assert verify_rt.main(data) == 0


def test_changed_source_refuses_even_the_first_copy(monkeypatch, tmp_path):
    data, harness, wiki = start(
        monkeypatch, tmp_path, {SEP_TITLE: table(("2026-10-03", "跨月"))}
    )
    wiki[SEP_TITLE] = table(("2026-10-03", "人工订正"))
    assert deploy.main() == 1
    assert not harness.saved and OCT_TITLE not in wiki
    assert not migrations.path(data).exists()


def test_changed_destination_cannot_authorize_source_removal(monkeypatch, tmp_path):
    data, harness, wiki = start(
        monkeypatch, tmp_path, {SEP_TITLE: table(("2026-10-03", "跨月"))}
    )
    harness.behavior["fail_titles_once"] = {SEP_TITLE: ConnectionError("cut")}
    with pytest.raises(ConnectionError, match="cut"):
        deploy.main()
    wiki[OCT_TITLE] = table(("2026-10-04", "人工修改"))
    harness.saved.clear()
    assert deploy.main() == 1
    assert not harness.saved and members(wiki, SEP_TITLE) == {"跨月": 1}
    assert members(wiki, OCT_TITLE) == {"人工修改": 1}
    assert migrations.path(data).is_file()


@pytest.mark.parametrize("cut", [False, True])
def test_move_rebases_only_original_entries_for_next_pull(monkeypatch, tmp_path, cut):
    data, harness, wiki = start(
        monkeypatch, tmp_path, {SEP_TITLE: table(("2026-10-03", "跨月"))}
    )
    state.write_json(
        data / "tweets.json", {TID: {"author": "nezumiironyanko", "text": "新推"}}
    )
    build.main(data)
    if cut:
        original = Path.replace

        def fail(path, target):
            if (
                target == data / "lua_base.complete"
                and path.parent.name != ".pull-backup"
            ):
                raise PermissionError("manifest unavailable")
            return original(path, target)

        with monkeypatch.context() as m:
            m.setattr(Path, "replace", fail)
            with pytest.raises(PermissionError, match="manifest unavailable"):
                deploy.main()
        assert migrations.path(data).is_file()
        assert not bootstrap.needed()
        assert verify_rt.main(data) == 0
    assert deploy.main() == 0
    assert not migrations.path(data).exists()
    assert not bootstrap.needed()
    assert not parse_table((data / "lua_base/2026-09.lua").read_text(encoding="utf-8"))
    new_base = (data / "lua_base/2026-10.lua").read_text(encoding="utf-8")
    assert (
        len(parse_table(new_base)) == 1 and "跨月" in new_base and TID not in new_base
    )
    assert members(wiki, OCT_TITLE) == {"跨月": 1, "新推": 1}
    assert harness.saved == [OCT_TITLE, SEP_TITLE]
    wiki[OCT_TITLE] = wiki[OCT_TITLE].replace("跨月", "校订")
    assert pull_wiki.main() == 0
    assert verify_rt.main(data) == deploy.main() == 0
    assert harness.saved == [OCT_TITLE, SEP_TITLE]
    assert members(wiki, OCT_TITLE) == {"校订": 1, "新推": 1}


def test_bootstrap_cannot_promote_incomplete_month_moves(monkeypatch, tmp_path):
    data, harness, _ = start(
        monkeypatch, tmp_path, {SEP_TITLE: table(("2026-10-03", "跨月"))}
    )
    harness.behavior["fail_titles_once"] = {SEP_TITLE: ConnectionError("cut")}
    with pytest.raises(ConnectionError, match="cut"):
        deploy.main()
    manifest = (data / "lua_base.complete").read_bytes()
    with monkeypatch.context() as m:
        m.setattr(pull_wiki.pywikibot, "Site", lambda *_: pytest.fail("不能读取中间稿"))
        assert pull_wiki.main() == 1
        with pytest.raises(ValueError, match="跨月"):
            bootstrap.main()
    assert (data / "lua_base.complete").read_bytes() == manifest
    assert deploy.main() == 0


@pytest.mark.parametrize(
    "damage", ["empty-main", "stale-main", "wrong-month", "extra", "missing-id"]
)
def test_malformed_artifacts_rejected_before_first_edit(monkeypatch, tmp_path, damage):
    data, harness, wiki = make_world(monkeypatch, tmp_path, {}, {})
    if damage.endswith("-main"):
        (data / "main.lua").write_text(
            "" if damage == "empty-main" else "return {}", encoding="utf-8"
        )
    elif damage == "wrong-month":
        src = data / "lua/2026-09.lua"
        (data / "lua/2026-10.lua").write_bytes(src.read_bytes())
        src.write_text(build.emit_table([]), encoding="utf-8")
    elif damage == "extra":
        (data / "lua/2026-10.lua").write_text(build.emit_table([]), encoding="utf-8")
    else:
        state.mark_pending(data / "chain_pending.json", {"ids": [TID]})
    wiki["Module:NekoQuote"] = "旧版主模块"
    assert deploy.main() == 1
    assert not harness.saved
    assert verify_rt.main(data) == 1
