"""src/media_protection.py 共享文件名保护区间单元测试（离线）。"""

from src.media_protection import overlaps_filename


def _occurrences(text: str, needle: str) -> list[tuple[int, int]]:
    out = []
    pos = 0
    while (idx := text.find(needle, pos)) != -1:
        out.append((idx, idx + len(needle)))
        pos = idx + len(needle)
    return out


def test_gallery_first_fields_protected_by_position_not_extension():
    text = (
        "<gallery>\n"
        "贝阿托莉丝.png|贝阿托莉丝\n"
        "无扩展名贝阿托莉丝|贝阿托莉丝\n"
        "File:无扩展名贝阿托莉丝\n"
        "</gallery>\n"
        "贝阿托莉丝\n"
    )
    hits = _occurrences(text, "贝阿托莉丝")
    # 依次为：首行文件名、首行图注、次行文件名、次行图注、File: 前缀文件名、末尾正文
    assert len(hits) == 6
    flags = [overlaps_filename(text, s, e) for s, e in hits]
    assert flags == [True, False, True, False, True, False]


def test_single_line_gallery_and_file_link_target_vs_caption():
    single = "<gallery>贝阿托莉丝.png|贝阿托莉丝</gallery>"
    first, second = _occurrences(single, "贝阿托莉丝")
    assert overlaps_filename(single, *first)
    assert not overlaps_filename(single, *second)

    link = "[[File:贝阿托莉丝.png|thumb|alt=贝阿托莉丝|贝阿托莉丝]]"
    target, alt, caption = _occurrences(link, "贝阿托莉丝")
    assert overlaps_filename(link, target[0], target[1])
    assert not overlaps_filename(link, alt[0], alt[1])
    assert not overlaps_filename(link, caption[0], caption[1])
    # 完整文件名右界不含 | 分隔符，但跨越边界相交仍判为相交
    _fn_s, fn_e = _occurrences(link, "贝阿托莉丝.png")[0]
    assert not overlaps_filename(link, fn_e, fn_e + 1)
    assert overlaps_filename(link, fn_e - 2, fn_e + 1)


def test_bare_image_and_cover_param_values_only():
    text = (
        "{{Infobox book\n"
        "| image = 贝阿托莉丝.png\n"
        "| cover = Monthly Comic Alive July 2026 Cover.png\n"
        "| name = 贝阿托莉丝\n"
        "}}\n"
    )
    img, name = _occurrences(text, "贝阿托莉丝")
    assert overlaps_filename(text, img[0], img[1])
    assert not overlaps_filename(text, name[0], name[1])
    year_s = text.index("July 2026")
    assert overlaps_filename(text, year_s, year_s + len("July 2026"))


def test_disabled_regions_and_plain_prose_filenames_not_protected():
    text = (
        "<!-- <gallery>贝阿托莉丝.png</gallery> -->\n"
        "<nowiki>[[File:贝阿托莉丝.png]]</nowiki>\n"
        "正文裸提 贝阿托莉丝.png 一次。\n"
    )
    for s, e in _occurrences(text, "贝阿托莉丝"):
        assert not overlaps_filename(text, s, e)
