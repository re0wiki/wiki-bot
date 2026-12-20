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
