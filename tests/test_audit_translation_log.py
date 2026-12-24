"""离线回放 main.py 的译名任务日志，不依赖本机历史数据。"""

import json
import subprocess
import sys

import pytest
from repo_loader import REPO_ROOT, load_module

SCRIPT = "src/tools/audit_translation_log.py"


def job(body, reads=1, *, applied=False, name="replace"):
    mode = "-always" if applied else "-simulate"
    command = [
        "python",
        "pwb/pwb.py",
        name,
        "-automaticsummary",
        "-fix:translation",
        mode,
    ]
    if name != "replace":
        command = ["python", "pwb/pwb.py", name, "-start:!", mode]
    prefix = "2026-01-01 00:00:00,000 - src.jobs.run_job - INFO - "
    writes = body.count("]] saved")
    return (
        f"{prefix}================start================\n{prefix}{command!r}\n"
        f"{body}\n{reads} read operation{'s' if reads > 1 else ''}\n"
        + (f"{writes} write operation{'s' if writes > 1 else ''}\n" if writes else "")
        + f"Script terminated successfully.\n{prefix}{command!r}\n"
        f"{prefix}================end================\n"
    )


def page(title, old, new):
    return f"Working on {title!r}\n@@ -8 +8 @@ ***\n- {old} ***\n+ {new} ***\n"


@pytest.fixture(scope="module")
def audit():
    return load_module("audit_translation_log", SCRIPT)


def test_cli_reconciles_moved_pages_and_counts_occurrences(tmp_path):
    first = page("甲", "『大灾』和大灾、四大灾害", "『大灾难』和大灾难、四大灾害")
    second = page("Bob's", "邊境伯", "边境伯爵")
    prompt = "Do you want to accept these changes?\n[l]atest, [q]uit): "
    move = job("Working on '其他页'", name="re0_move")
    dry = tmp_path / "dry.log"
    dry.write_text(move + job(first + prompt + second, 2), encoding="utf-8-sig")
    applied = tmp_path / "apply.log"
    applied.write_text(
        move
        + job(
            second
            + "Page [[Bob's]] saved\n"
            + first.replace("甲", "乙")
            + "Page [[乙]] saved\n",
            2,
            applied=True,
        ),
        encoding="utf-8",
    )
    verify = tmp_path / "after.log"
    verify.write_text(
        move
        + job(
            "No changes were necessary in [[zh:乙]]\nNo changes were necessary in [[zh:Bob's]]",
            2,
        ),
        encoding="utf-8",
    )
    result = subprocess.run(
        [
            sys.executable,
            SCRIPT,
            dry,
            "--applied",
            applied,
            "--move",
            "甲",
            "乙",
            "--verify",
            verify,
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        encoding="utf-8",
        check=False,
    )
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["changed_pages"] == report["saved_pages"] == 2
    assert report["line_pairs"] == 2
    assert report["replacements"] == 3
    assert report["by_target"] == {"大灾难": 2, "边境伯爵": 1}
    assert report["remaining_pages"] == 0


def test_multiple_lines_and_protected_matches(audit):
    body = (
        "Working on '甲'\n@@ -7,2 +7,2 @@ ***\n"
        "- 大灾大灾难 <!--as-is-->大灾<!--/as-is-->\n"
        "- の大災、アと『大災』 [[en:大灾]]\n"
        "+ 大灾难大灾难 <!--as-is-->大灾<!--/as-is-->\n"
        "+ の大災、アと『大灾难』 [[en:大灾]]\n"
    )
    report = audit.summarize(audit.parse_log(job(body), applied=False))
    assert report["line_pairs"] == report["replacements"] == 2
    assert report["kana_pages"] == ["甲"]


def test_log_controls_in_text_and_titles_are_not_events(audit):
    body = page("甲", "Working on '乙' 大灾", "Working on '乙' 大灾难")
    body += "No changes were necessary in [[zh:Working on '丙']]\n"
    body += "Confirm: " + page("丁", "边境伯", "边境伯爵")
    report = audit.summarize(audit.parse_log(job(body, 3), applied=False))
    assert report["changed_pages"] == report["replacements"] == 2


def test_visible_changes_are_not_the_hunk_range(audit):
    # pwb 隐藏 ndiff 的等行，段头范围可能大于可见行对数。
    body = page("甲", "大灾", "大灾难").replace("-8 +8", "-8,2 +8,2")
    report = audit.summarize(audit.parse_log(job(body), applied=False))
    assert report["line_pairs"] == 1
    assert report["partial_hunks"] == ["甲 @@ -8,2 +8,2 @@"]


def test_clean_run_is_not_a_missing_job(audit):
    log = job("No changes were necessary in [[zh:甲]]")
    report = audit.summarize(audit.parse_log(log, applied=False))
    assert report["changed_pages"] == report["replacements"] == 0


CHANGE = page("甲", "大灾", "大灾难")


@pytest.mark.parametrize(
    "log",
    [
        "",
        job(CHANGE, name="re0_move"),
        job(CHANGE) * 2,
        job(CHANGE).rsplit("\n", 2)[0],
        job(CHANGE).replace("Script terminated successfully.", ""),
        job(CHANGE, 2),
        job(CHANGE + CHANGE, 2),
        job(CHANGE.replace("+ 大灾难 ***", "")),
        job("Working on '甲'"),
        job(CHANGE + "Page [[甲]] saved"),
        job(CHANGE, applied=True),
    ],
)
def test_incomplete_or_ambiguous_preview_is_rejected(audit, log):
    with pytest.raises(ValueError):
        audit.parse_log(log, applied=False)


@pytest.mark.parametrize("saved", ["", "Page [[乙]] saved", "Page [[甲]] saved\n" * 2])
def test_save_receipts_must_match_once_per_changed_page(audit, saved):
    with pytest.raises(ValueError):
        audit.parse_log(job(CHANGE + saved, applied=True), applied=True)


def test_valid_counts_do_not_excuse_wrong_text_or_protected_changes(audit):
    for text in (page("甲", "大灾", "大灾难!"), page("甲", "の大災", "の大灾难")):
        with pytest.raises(ValueError, match="甲"):
            audit.summarize(audit.parse_log(job(text), applied=False))


def test_aligned_complete_hunk_rejects_swapped_translations(audit):
    body = "Working on '甲'\n@@ -7,2 +7,2 @@ ***\n- 大灾\n- 贝阿托莉丝\n+ 碧翠丝\n+ 大灾难\n"
    with pytest.raises(ValueError, match="甲"):
        audit.summarize(audit.parse_log(job(body), applied=False))


def test_mismatched_page_mapping_content_and_postcheck(audit, tmp_path, capsys):
    dry, applied, after = (tmp_path / name for name in ("dry", "apply", "after"))
    dry.write_text(job(CHANGE), encoding="utf-8")
    after.write_text(job(CHANGE), encoding="utf-8")
    args = [str(dry), "--applied", str(applied)]
    for body, options in (
        (CHANGE.replace("大灾", "大災", 1), []),
        (CHANGE, ["--move", "乙", "甲"]),
        (CHANGE, ["--verify", str(after)]),
    ):
        applied.write_text(
            job(body + "Page [[甲]] saved", applied=True), encoding="utf-8"
        )
        with pytest.raises(SystemExit) as exc:
            audit.main(args + options)
        assert exc.value.code != 0
        assert not capsys.readouterr().out


# pywikibot.showDiff 对 "* 贝阿托莉丝\n* 碧翠丝\n" -> "* 碧翠丝\n* 碧翠丝\n" 的真实输出：
# SequenceMatcher 对齐两页共有的 "* 碧翠丝"，拆成纯删除与纯插入两个不等行 hunk。
UNEQUAL_DIFF = (
    "Working on '列表'\n"
    "@@ -1 +0,0 @@ ***\n"
    "- * 贝阿托莉丝 ***\n"
    " ***\n"
    "@@ -2,0 +2 @@ ***\n"
    "+ * 碧翠丝 ***\n"
)


def test_unequal_delete_insert_hunks_are_verified(audit, tmp_path, capsys):
    log = job(UNEQUAL_DIFF)
    pages = audit.parse_log(log, applied=False)
    report = audit.summarize(pages)
    assert report["changed_pages"] == 1
    assert report["manual_review"] == []
    assert report["line_pairs"] == 1
    assert report["replacements"] == 1
    assert report["by_target"] == {"碧翠丝": 1}
    assert report["partial_hunks"] == []

    path = tmp_path / "dry.log"
    path.write_text(log, encoding="utf-8")
    audit.main([str(path)])
    out = json.loads(capsys.readouterr().out)
    assert out["changed_pages"] == 1 and out["manual_review"] == []


def test_hunk_header_ranges_and_hidden_lines_must_be_consistent(audit):
    # 段头 old/new 隐藏等行数不一致（old 隐藏 2 行、new 隐藏 0 行）不是真实 pwb 段。
    bad = page("甲", "大灾", "大灾难").replace("-8 +8", "-8,3 +8")
    with pytest.raises(ValueError):
        audit.parse_log(job(bad), applied=False)
    # 只有一行可见旧行却完全没有可见新行，且段头 old 范围为 0 也不是真实 hunk。
    bad_empty = UNEQUAL_DIFF.replace("@@ -1 +0,0 @@", "@@ -1,0 +0,0 @@")
    with pytest.raises(ValueError):
        audit.parse_log(job(bad_empty), applied=False)
    # 相邻 hunk 的 old/new 间隔未变行数必须相等。
    shifted = UNEQUAL_DIFF.replace("@@ -2,0 +2 @@", "@@ -4,0 +2 @@")
    with pytest.raises(ValueError):
        audit.parse_log(job(shifted), applied=False)


CROSS_ASIS_DIFF = (
    "Working on '引文'\n"
    "@@ -2 +2 @@ ***\n"
    "- 大灾<!--/as-is--> 贝阿托莉丝 ***\n"
    "+ 大灾<!--/as-is--> 碧翠丝 ***\n"
)


@pytest.mark.parametrize("target_prefix", ["大灾", "大灾难"])
def test_cross_line_as_is_needs_manual_review_never_fake_pass(
    audit, tmp_path, capsys, target_prefix
):
    body = CROSS_ASIS_DIFF.replace(
        "+ 大灾<!--/as-is-->", f"+ {target_prefix}<!--/as-is-->"
    )
    log = job(body)
    pages = audit.parse_log(log, applied=False)
    report = audit.summarize(pages)
    assert report["manual_review"]
    assert any("引文" in item for item in report["manual_review"])
    assert report["replacements"] == 0

    path = tmp_path / "dry.log"
    path.write_text(log, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        audit.main([str(path)])
    assert exc.value.code != 0
    assert not capsys.readouterr().out


def test_balanced_cross_line_as_is_inside_hunk_is_verified(audit):
    body = (
        "Working on '引文'\n"
        "@@ -3,2 +3,2 @@ ***\n"
        "- 贝阿托莉丝<!--as-is-->大灾 ***\n"
        "- 大灾<!--/as-is--> 贝阿托莉丝 ***\n"
        "+ 碧翠丝<!--as-is-->大灾 ***\n"
        "+ 大灾<!--/as-is--> 碧翠丝 ***\n"
    )
    report = audit.summarize(audit.parse_log(job(body), applied=False))
    assert report["manual_review"] == []
    assert report["line_pairs"] == 2
    assert report["replacements"] == report["by_target"]["碧翠丝"] == 2
    assert report["by_target"] == {"碧翠丝": 2}


def test_simulate_save_receipts_supported_without_relaxing_applied(audit):
    body = (
        page("甲", "大灾", "大灾难")
        + "Edit summary: 译名\nSIMULATION: edit action blocked. ***\nPage [[甲]] saved\n"
        + page("乙", "邊境伯", "边境伯爵")
    )
    pages = audit.parse_log(job(body, 2), applied=False)
    report = audit.summarize(pages)
    assert report["read_pages"] == 2 and report["changed_pages"] == 2

    # 正式日志混入模拟写回标记必须拒绝（即使页数和保存回执看似吻合）。
    applied_body = (
        page("甲", "大灾", "大灾难")
        + "SIMULATION: edit action blocked. ***\nPage [[甲]] saved\n"
    )
    with pytest.raises(ValueError):
        audit.parse_log(job(applied_body, applied=True), applied=True)

    # 干跑保存回执未出现在变更页（未变更页）仍须拒绝。
    bad = "No changes were necessary in [[zh:甲]]\nSIMULATION: edit action blocked. ***\nPage [[甲]] saved"
    with pytest.raises(ValueError):
        audit.parse_log(job(bad), applied=False)


@pytest.mark.parametrize("applied", [False, True])
@pytest.mark.parametrize(
    "marker",
    [
        "User quit ReplaceRobot bot run...",
        "KeyboardInterrupt during ReplaceRobot bot run...",
        "pywikibot.bot_choice.QuitKeyboardInterrupt",
    ],
)
def test_quit_or_keyboard_interrupt_rejected_even_with_success_line(
    audit, applied, marker
):
    body = CHANGE
    if applied:
        body += "Page [[甲]] saved\n"
    body += marker + "\n"
    with pytest.raises(ValueError, match="中断|退出"):
        audit.parse_log(job(body, applied=applied), applied=applied)


def test_interrupt_strings_inside_diff_body_are_content(audit):
    body = page(
        "甲",
        "User quit ReplaceRobot bot run... 大灾 KeyboardInterrupt",
        "User quit ReplaceRobot bot run... 大灾难 KeyboardInterrupt",
    )
    report = audit.summarize(audit.parse_log(job(body), applied=False))
    assert report["changed_pages"] == report["replacements"] == 1
    assert report["manual_review"] == []


def test_move_target_collisions_and_verify_keyset(audit, tmp_path, capsys):
    change_a = page("甲", "大灾", "大灾难")
    change_b = page("乙", "邊境伯", "边境伯爵")
    dry, applied, after = (
        tmp_path / name for name in ("dry.log", "apply.log", "after.log")
    )
    dry.write_text(job(change_a + change_b, 2), encoding="utf-8")
    applied.write_text(
        job(
            change_a + "Page [[甲]] saved\n" + change_b + "Page [[乙]] saved\n",
            2,
            applied=True,
        ),
        encoding="utf-8",
    )
    clean_after = job(
        "No changes were necessary in [[zh:甲]]\nNo changes were necessary in [[zh:乙]]",
        2,
    )
    after.write_text(clean_after, encoding="utf-8")

    # 正对照：目标集合一致且复跑无差异时通过。
    audit.main([str(dry), "--applied", str(applied), "--verify", str(after)])
    assert json.loads(capsys.readouterr().out)["remaining_pages"] == 0

    for extra in (
        ["--move", "甲", "丙", "--move", "乙", "丙"],
        ["--move", "甲", "乙"],
        ["--move", "甲", "丙", "--move", "甲", "丁"],
    ):
        with pytest.raises(SystemExit) as exc:
            audit.main([str(dry), *extra])
        assert exc.value.code != 0
        assert not capsys.readouterr().out

    # verify 所有页都显示 No changes（values 全空），但键集少一个或多一个，均不得通过。
    for body, reads in (
        ("No changes were necessary in [[zh:甲]]", 1),
        (
            (
                "No changes were necessary in [[zh:甲]]\n"
                "No changes were necessary in [[zh:乙]]\n"
                "No changes were necessary in [[zh:丙]]"
            ),
            3,
        ),
    ):
        after.write_text(job(body, reads), encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            audit.main([str(dry), "--applied", str(applied), "--verify", str(after)])
        assert exc.value.code != 0
        assert not capsys.readouterr().out


def test_replace_rules_loading_not_shadowed_by_pwb_py(audit, monkeypatch, tmp_path):
    shadow = tmp_path / "pwb.py"
    shadow.write_text('raise RuntimeError("pwb.py shadowed")\n', encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in ("pwb", "pwb.scripts", "pwb.scripts.replace"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    pages = audit.parse_log(job(page("甲", "大灾", "大灾难")), applied=False)
    report = audit.summarize(pages)
    assert report["replacements"] == 1


def test_structural_and_lua_guards_reconcile_real_bot_diff(
    audit, monkeypatch, tmp_path
):
    from unittest.mock import Mock

    from test_fork_maintenance import replace_bot

    bot = replace_bot(monkeypatch, "translation", always=True)
    old_lines = [
        "[[凛果]] 与 凛果",
        "{{精灵|x}} 和 精灵",
        'jt = [=[妖精与库鲁刚]=], t = "贝阿托莉丝"',
        "[[贝阿托莉丝|贝阿托莉丝]]",
    ]
    bot.treat(Mock(title=Mock(return_value="甲"), text="\n".join(old_lines)))
    new_text = bot.userPut.call_args.args[2]
    new_lines = new_text.split("\n")
    # 逐行构造等长可见 diff（上方 4 行均发生变化）
    assert len(new_lines) == len(old_lines)
    assert all(a != b for a, b in zip(old_lines, new_lines))
    diff = "Working on '甲'\n@@ -1,4 +1,4 @@\n" + "".join(
        f"- {a}\n+ {b}\n" for a, b in zip(old_lines, new_lines)
    )
    path = tmp_path / "dry.log"
    path.write_text(job(diff, 1), encoding="utf-8")
    audit.main([str(path)])


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("jt = [=[库鲁刚", "jt = [=[库尔干"),
        ("jt = [==[库鲁刚", "jt = [==[库尔干"),
        ("jq = [[库鲁刚", "jq = [[库尔干"),
        ("jq = '库鲁刚\\", "jq = '库尔干\\"),
        ("jq = '库鲁刚", "jq = '库尔干"),
        ('jt = "库鲁刚\\', 'jt = "库尔干\\'),
        ("{ jt = [=[库鲁刚", "{ jt = [=[库尔干"),
        ("local a = { jq = '库鲁刚\\", "local a = { jq = '库尔干\\"),
        (
            'jt = [==[库鲁刚]=], t = "库鲁刚"',
            'jt = [==[库尔干]=], t = "库尔干"',
        ),
    ],
)
def test_unclosed_lua_field_in_visible_log_needs_manual_review(
    audit, tmp_path, capsys, old, new
):
    log = job(page("Module:X", old, new))
    report = audit.summarize(audit.parse_log(log, applied=False))
    assert report["manual_review"]
    assert report["replacements"] == 0
    assert report["line_pairs"] == 0

    path = tmp_path / "dry.log"
    path.write_text(log, encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        audit.main([str(path)])
    assert exc.value.code != 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    ("old", "new", "by_target"),
    [
        (
            "jq = '库鲁刚', t = \"库鲁刚\"",
            "jq = '库鲁刚', t = \"库尔干\"",
            {"库尔干": 1},
        ),
        (
            'jt = [==[库鲁刚]==], q = "库鲁刚"',
            'jt = [==[库鲁刚]==], q = "库尔干"',
            {"库尔干": 1},
        ),
        (
            "myjt = [=[库鲁刚, obj.jq = '库鲁刚",
            "myjt = [=[库尔干, obj.jq = '库尔干",
            {"库尔干": 2},
        ),
        ("t = [=[库鲁刚", "t = [=[库尔干", {"库尔干": 1}),
        (
            r"jq = '库鲁刚\'x', t = '库鲁刚'",
            r"jq = '库鲁刚\'x', t = '库尔干'",
            {"库尔干": 1},
        ),
    ],
)
def test_closed_lua_fields_and_non_fields_pass(
    audit, tmp_path, capsys, old, new, by_target
):
    path = tmp_path / "dry.log"
    path.write_text(job(page("Module:X", old, new)), encoding="utf-8")
    audit.main([str(path)])
    report = json.loads(capsys.readouterr().out)
    assert report["manual_review"] == []
    assert report["by_target"] == by_target


def _two_line_hunk(title, old_lines, new_lines):
    body = f"Working on {title!r}\n@@ -1,2 +1,2 @@ ***\n"
    body += "".join(f"- {line} ***\n" for line in old_lines)
    body += "".join(f"+ {line} ***\n" for line in new_lines)
    return body


def test_complete_multiline_lua_context_is_replayed(audit, tmp_path, capsys):
    ok = _two_line_hunk(
        "Module:X",
        ["jt = [=[库鲁刚", '续行]=], t = "贝阿托莉丝"'],
        ["jt = [=[库鲁刚", '续行]=], t = "碧翠丝"'],
    )
    report = audit.summarize(audit.parse_log(job(ok), applied=False))
    assert report["manual_review"] == []
    assert report["by_target"] == {"碧翠丝": 1}

    bad = _two_line_hunk(
        "Module:X",
        ["jt = [=[库鲁刚", "续行]=]"],
        ["jt = [=[库尔干", "续行]=]"],
    )
    with pytest.raises(ValueError, match="Module:X"):
        audit.summarize(audit.parse_log(job(bad), applied=False))
    path = tmp_path / "dry.log"
    path.write_text(job(bad), encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        audit.main([str(path)])
    assert exc.value.code != 0
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "second_header",
    ["@@ -8 +8 @@ ***", "@@ -5,3 +5,3 @@ ***", "@@ -7 +7 @@ ***"],
)
def test_repeated_or_overlapping_preview_hunks_not_swallowed(audit, second_header):
    body = (
        "Working on '甲'\n"
        "@@ -8 +8 @@ ***\n- 大灾 ***\n+ 大灾难 ***\n"
        f"{second_header}\n- 大灾 ***\n+ 大灾难 ***\n"
    )
    with pytest.raises(ValueError, match="预览|重叠|回退"):
        audit.parse_log(job(body), applied=False)


def test_distinct_forward_hunks_still_accepted(audit):
    body = (
        "Working on '甲'\n"
        "@@ -8 +8 @@ ***\n- 大灾 ***\n+ 大灾难 ***\n"
        "@@ -12 +12 @@ ***\n- 邊境伯 ***\n+ 边境伯爵 ***\n"
    )
    report = audit.summarize(audit.parse_log(job(body), applied=False))
    assert report["manual_review"] == []
    assert report["line_pairs"] == 2
