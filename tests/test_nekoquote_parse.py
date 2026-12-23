"""Discord 导出三种消息格式解析（离线）。"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
from src.nekoquote import parse

TID = "123456789012345678"
URL_X = f"https://x.com/nezumiironyanko/status/{TID}"
URL_TW = f"https://twitter.com/nezumiironyanko/status/{TID}"


def test_content_format_strips_trailing_link_and_unescapes_hash():
    msgs = [
        {
            "content": f"本文第一行\n\\#リゼロ小話\n[Link]({URL_TW})",
            "embeds": [],
            "components": [],
        }
    ]
    assert parse.extract(msgs) == {TID: "本文第一行\n#リゼロ小話"}


def test_embeds_only_message_is_extracted_without_crash():
    msgs = [
        {
            "content": "",
            "embeds": [{"url": URL_X, "description": "长文正文\\#tag\n结尾"}],
            "components": [],
        }
    ]
    assert parse.extract(msgs) == {TID: "长文正文#tag\n结尾"}


def test_embeds_only_fields_and_post_translation_cutoff():
    msgs = [
        {
            "content": None,
            "embeds": [
                {
                    "url": URL_TW,
                    "fields": [
                        {"name": "Tweet", "value": "字段正文 **Post Translation** 机翻"}
                    ],
                }
            ],
            "components": None,
        }
    ]
    assert parse.extract(msgs) == {TID: "字段正文"}


def test_component_header_and_link_same_text_component_markdown_url():
    content = f"[长月]({URL_X})\n本文第一行\\#リゼロ\n本文第二行\n**Post Translation**\nMachine"
    msgs = [
        {
            "content": "",
            "embeds": [],
            "components": [
                {"type": 17, "components": [{"type": 10, "content": content}]}
            ],
        }
    ]
    assert parse.extract(msgs) == {TID: "本文第一行#リゼロ\n本文第二行"}


def test_component_standalone_body_component():
    msgs = [
        {
            "content": "",
            "embeds": [],
            "components": [
                {
                    "type": 17,
                    "components": [
                        {"type": 10, "content": f"Tappei Nagatsuki\n[Link]({URL_TW})"},
                        {"type": 10, "content": "独立组件正文"},
                        {"type": 10, "content": "**Post Translation**\ntranslated"},
                    ],
                }
            ],
        }
    ]
    assert parse.extract(msgs) == {TID: "独立组件正文"}


def test_component_tweet_body_containing_word_reposted_is_not_filtered():
    content = f"Tappei Nagatsuki {URL_X}\n本文 mentions reposted inside body"
    msgs = [
        {"content": "", "embeds": [], "components": [{"type": 10, "content": content}]}
    ]
    assert parse.extract(msgs) == {TID: "本文 mentions reposted inside body"}


def test_retweets_and_other_authors_are_skipped():
    msgs = [
        {"content": f"RT @nezumiironyanko 转发\n[Link]({URL_TW})"},
        {
            "content": "",
            "embeds": [],
            "components": [{"type": 10, "content": f"FBK reposted {URL_X}\n转推正文"}],
        },
        {
            "content": f"别人的推\n[Link](https://x.com/someone_else/status/{TID})",
            "embeds": [],
        },
        {
            "content": f"{URL_TW}\n[Link]({URL_TW})",
            "embeds": [{"url": URL_X, "description": "RT @nezumiironyanko 转推"}],
        },
    ]
    assert parse.extract(msgs) == {}


def test_embed_rt_filtered():
    msgs = [
        {
            "content": "",
            "embeds": [{"url": URL_X, "description": "RT @nezumiironyanko 转发内容"}],
        }
    ]
    assert parse.extract(msgs) == {}


def test_link_only_or_empty_body_is_not_recorded():
    msgs = [
        {"content": f"[Link]({URL_TW})", "embeds": []},
        {"content": "", "embeds": [{"url": URL_X, "description": ""}]},
        {"content": "", "components": [{"type": 10, "content": f"{URL_X}"}]},
    ]
    assert parse.extract(msgs) == {}


def test_first_foreign_link_does_not_hide_later_original_link():
    other_tid = "987654321098765432"
    msgs = [
        {
            "content": "",
            "embeds": [
                {
                    "url": f"https://x.com/someone/status/{other_tid}",
                    "description": "引用他人的内容",
                }
            ],
            "components": [
                {"type": 10, "content": f"长月转发头 {URL_X}\n长月本人正文"}
            ],
        }
    ]
    assert parse.extract(msgs) == {TID: "长月本人正文"}
