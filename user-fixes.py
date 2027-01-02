import inspect
import sys
from functools import partial
from pathlib import Path

import regex as re
from opencc import OpenCC

# 本文件由 pwb/pywikibot/fixes.py exec 加载（无 __file__、仓库根不在 sys.path），
# 用编译时的 co_filename 自锚定后 import 同目录的数据模块。
_HERE = Path(inspect.currentframe().f_code.co_filename).resolve().parent  # ty: ignore[unresolved-attribute]
if str(_HERE) not in sys.path:
    sys.path.insert(0, str(_HERE))

import translations
from src.jobs.starts import MEDIAWIKI_JS
from src.jobs.starts import starts_base as generator_base
from src.jobs.starts import starts_more as generator_more
from src.media_protection import is_tabber_label_pos, overlaps_filename
from src.translation_protection import (
    LUA_JA_FIELD_EXCEPTION,
    in_structural_target,
    quote_lua_translation,
)
from src.wiki_text import active_text

# 伪命名空间登记前缀（唯一权威清单）：主空间文章页靠标题前缀分类，
# Module:Init 按这些简体前缀自动分类（繁体前缀不入分类）。
# AGENTS.md「伪命名空间」节的清单以此为准；审计工具经 pywikibot.fixes 取本常量。
PSEUDO_PREFIXES = [
    "角色",
    "术语",
    "小说",
    "漫画",
    "动画",
    "游戏",
    "音乐",
    "设定集、画集",
]

base: dict[str, bool | dict] = {
    "regex": True,
    "nocase": True,
    "exceptions": {
        "inside-tags": ["keep", "interwiki"],
        "title": [MEDIAWIKI_JS],
    },
}

user_fixes = {}

# region misc
nbsp = "\xa0"


class _FilenameProtectedSub:
    """匹配落在共享媒体文件名保护区时原样跳过；保留原替换文本供编辑摘要格式化。"""

    def __init__(self, replacement):
        self._replacement = replacement

    def __call__(self, m):
        if overlaps_filename(m.string, m.start(), m.end()):
            return m.group(0)
        if callable(self._replacement):
            return self._replacement(m)
        return m.expand(self._replacement)

    def __str__(self) -> str:
        return str(self._replacement)


def _protect_filenames(pairs):
    return [(old, _FilenameProtectedSub(new)) for old, new in pairs]


mid_dots_code = [
    721,
    903,
    1468,
    5867,
    8226,
    8231,
    8728,
    8729,
    8901,
    9210,
    9679,
    9702,
    9899,
    10625,
    11824,
    11825,
    11827,
    12539,
    42895,
    65381,
    65793,
]
mid_dots = "[" + "".join(chr(i) for i in mid_dots_code) + "]"
mid_dot = "\xb7"

user_fixes["misc"] = base | {
    "generator": generator_base,
    "replacements": _protect_filenames(
        [
            (nbsp, " "),
            (mid_dots, mid_dot),
            ("－－", "——"),
            (r"<!---->|￼", ""),
            ("其[他它她]", "其他"),  # 用字归一（非译名，不属 translation fix）
            ("“", "「"),
            ("”", "」"),
            (r"(?<!==)\s*\n==", r"\n\n=="),
            (r"==\n\s*", r"==\n"),
            (r"\n{3,}", r"\n\n"),
            ("</br>", "<br>"),
            (r"'''(\{\{R\|.*?\}\})'''", r"\1"),
            # en:Template:Topnote 本体就是 ''{{{1}}}''（纯斜体页首注），转换零信息损失
            (r"\{\{Topnote\|([^{}]*)\}\}", r"''\1''"),
            # 依据 GB/T 7714-2025：引文标注置于句号之前。
            # 连续多个引文一并前移，以终结编辑者在此细节上的反复争执。
            (r"。((?:<ref\b[^>]*?/>|<ref\b[^>]*?>[\s\S]*?</ref>)+)", r"\1。"),
        ]
    ),
}

# endregion


# region date
MONTHS = (
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)
MONTH_NUM = {m.lower(): i + 1 for i, m in enumerate(MONTHS)}


def match_to_yyyymmdd(month: int, match: re.Match) -> str:
    return f"{match.group(2)}-{str(month).zfill(2)}-{match.group(1).zfill(2)}"


def match_to_yyyymm(month: int, match: re.Match) -> str:
    return f"{match.group(1)}-{str(month).zfill(2)}"


def normalize_date_value(value: str) -> str:
    """单个日期值归一：Month D, YYYY → YYYY-MM-DD；Month YYYY → YYYY-MM；其余原样。"""
    m = re.fullmatch(
        rf"({'|'.join(MONTHS)})\s*(\d+)\s*[，,]\s*(\d+)", value, re.IGNORECASE
    )
    if m:
        return f"{m.group(3)}-{MONTH_NUM[m.group(1).lower()]:02d}-{int(m.group(2)):02d}"
    m = re.fullmatch(
        rf"({'|'.join(MONTHS)})\s*[，,]?\s*(\d{{4}})", value, re.IGNORECASE
    )
    if m:
        return f"{m.group(2)}-{MONTH_NUM[m.group(1).lower()]:02d}"
    return value


user_fixes["date"] = base | {
    "generator": generator_base,
    "exceptions": base["exceptions"]
    | {
        # gallery 块的裸文件名与 [[File:...]] 链接内的日期不是散文，不转换
        # （否则文件名与 wiki 上的实际文件错位，图片变红链）
        "inside-tags": ["keep", "interwiki", "gallery", "file"],
    },
    "replacements": _protect_filenames(
        [
            (
                rf"{month}\s*(\d+)\s*[，,]\s*(\d+)",
                # avoid late binding of i
                partial(match_to_yyyymmdd, i + 1),
            )
            for i, month in enumerate(MONTHS)
        ]
        + [
            # Month YYYY（无日）→ YYYY-MM；排在全日规则后，全日已先行归一
            (rf"{month}\s+(\d{{4}})", partial(match_to_yyyymm, i + 1))
            for i, month in enumerate(MONTHS)
        ]
    ),
}
# endregion

_HTML_COMMENT = re.compile(r"<!--[\s\S]*?(?:-->|$)")
_TABLE_DELIM = re.compile(r"(?m)^[ \t]*(\{\||\|\})")
_HTML_TABLE_DELIM = re.compile(r"(?i)<table\b[^>]*>|</table\s*>")


def _nested_table_depth(text: str) -> int:
    """前缀中的 wikitable 嵌套深度（忽略 HTML 注释里的假表格标记）。"""
    masked = _HTML_COMMENT.sub(lambda m: re.sub(r"[^\x0d\n]", " ", m.group()), text)
    depth = 0
    for m in _TABLE_DELIM.finditer(masked):
        if m.group(1) == "{|":
            depth += 1
        else:
            depth = max(0, depth - 1)
    return depth


def _html_table_depth(text: str) -> int:
    """前缀中的 HTML <table> 嵌套深度（忽略 HTML 注释里的假标签）。"""
    masked = _HTML_COMMENT.sub(lambda m: re.sub(r"[^\x0d\n]", " ", m.group()), text)
    depth = 0
    for m in _HTML_TABLE_DELIM.finditer(masked):
        if m.group().startswith("</"):
            depth = max(0, depth - 1)
        else:
            depth += 1
    return depth


def _outside_nested_tables(m: re.Match, replacement, *, html: bool = False):
    prefix = m.string[: m.start()]
    if _nested_table_depth(prefix) or (html and _html_table_depth(prefix)):
        return m.group(0)
    if callable(replacement):
        return replacement(m)
    # callable 的返回值是最终文本；字符串替换仍须按当前 match 展开捕获组。
    return m.expand(replacement)


# region anti-ve
user_fixes["anti-ve"] = {
    "regex": True,
    "nocase": True,
    "exceptions": {
        # wikitable（含嵌套）与 HTML <table> 由 _outside_nested_tables 保护。
        # 不用 textlib 的 table 正则，避免注释里的假 {| 跨到真实 |} 罩住表外文本。
        # gallery 内 <br> 属图注单行排版，展开成空行会拆散条目，保持行结构不动。
        "inside-tags": ["keep", "interwiki", "template", "gallery"],
    },
    "generator": generator_base,
    "replacements": [
        (
            "<br>",
            partial(_outside_nested_tables, replacement="\n\n", html=True),
        ),
    ],
}
# endregion

# region para
# 多语言堆积拆分的语言表：en 括注 → zh 参数后缀。
# 与 Module:Infobox book 的 languages 表同集（两个事实源，改动需同步）。
# 简写/笔写别名（JP/Japenese/Potuguese 均为 en 实测值）归并到对应语言；
# 版本标注只认附在语言后的 Physical / Digital，不据地区或介质猜语言。
CRAM_LANGS = {
    "Japanese": "ja",
    "JP": "ja",
    "Japenese": "ja",  # en 拼写笔误实测值
    "Simplified Chinese": "zh_hans",
    "Traditional Chinese": "zh_hant",
    "English": "en",
    "Korean": "ko",
    "Polish": "pl",
    "Portuguese": "pt",
    "Potuguese": "pt",  # en 拼写笔误实测值
    "Portuguese-BR": "pt_br",
    "French": "fr",
    "Italian": "it",
    "Vietnamese": "vi",
    "Russian": "ru",
    "Spanish": "es",
    "Indonesian": "id",
}
CRAM_LINE = re.compile(
    r"^\|[ \t]*(pages|date|isbn)_ja[ \t]*=[ \t]*(\S[^|]*?)[ \t]*$", re.IGNORECASE
)
CRAM_SEGMENT = re.compile(r"([^<>|\r\n]+?)[ \t]*\(([^()/]+?)(?:/(Physical|Digital))?\)")


def cram_segments(family, raw):
    """只按明确的语种分组，保留每个语种内原有的顺序、分册与介质。"""
    parts = re.split(r"<br[ \t]*/?>", raw, flags=re.IGNORECASE)
    groups = {}
    for part in parts:
        m = CRAM_SEGMENT.fullmatch(part.strip())
        if not m or not (lang := CRAM_LANGS.get(m[2].strip())):
            return {}
        value = m[1].strip()
        if family == "date":
            value = normalize_date_value(value)
        if m[3]:
            value += f" ({m[3]})"
        groups.setdefault(lang, []).append(value)
    if "ja" not in groups or (len(groups) == 1 and len(parts) > 1):
        return {}
    return groups


def split_cram_line(line, existing):
    """拆单行，返回 (输出行, 是否命中可拆形态)。"""
    pm = CRAM_LINE.match(line)
    if pm is None:
        return [line], False
    family = pm.group(1).lower()
    groups = cram_segments(family, pm[2])
    if not groups:
        return [line], False
    existing.discard(f"{family}_ja")
    out = []
    for lang, values in groups.items():
        param = f"{family}_{lang}"
        if param in existing:
            continue
        out.append(f"| {param} = {'<br>'.join(values)}")
        existing.add(param)
    return out, True


def split_crammed_params(m: re.Match) -> str:
    """信息框多语言堆积参数拆分：`值 (语言)<br>值 (语言)…` → per-语言参数行。

    保守判据（不满足即原样返回，留人工）：
    - 每段都带已知语言括注（排除 (Termination)/(BD)/(TV size) 等同形异义）；
    - 含 Japanese 段（拆分后基底参数 pages_ja 等的值来源）；
    - 单语种多分册不动，多语种按原序汇总，不能按语种覆盖前一册。
    目标参数在模板内已存在时跳过该段（保留人工值，防重复行）。
    含嵌套模板的模板体不被作用域正则匹配（保守跳过）。
    """
    head, body, tail_nl = m.group(1), m.group(2), m.group(3)
    # 只拆 Infobox book（唯一有多语言参数家族的模板，Module:Infobox book）；
    # game/bd/music 的同名参数无 per-语言渲染，拆了是死参数。
    # en 原名模板（新搬运页）本规则不匹配——template 任务先归一名，下轮收敛。
    if head[2:].split("|", 1)[0].strip().lower() != "infobox book":
        return m.group(0)
    if active_text(m.string)[m.start() : m.end()] != m[0]:
        return m[0]
    # 按参数而非物理行切开；只有 <br> 两侧的换行可被分段消化。
    lines = re.split(r"\n(?=\|)", body) if body else []
    # 包括首行、同行和缩进参数；链接的显示文字不算参数。
    from src.template_cleanup import _param_spans

    existing = {name for name, _, _, _ in _param_spans(m[0])}
    out, changed = [], False
    for line in lines:
        split_lines, line_changed = split_cram_line(line, existing)
        out.extend(split_lines)
        changed |= line_changed
    if not changed:
        return m.group(0)
    return head + ("\n" + "\n".join(out) if out else "") + tail_nl + "}}"


def _target_param_removal():
    from src.template_cleanup import PARAM_PATTERN, remove_para_param

    return PARAM_PATTERN, remove_para_param


user_fixes["para"] = base | {
    "generator": generator_more,
    "replacements": [
        # 行首锚定：信息框参数行以 | 开头。不锚定时 tabber 分隔行 `|-| Light Novel =`
        # 中的 `| Light Novel =` 子串会被打成 `|-| novel =`，产出的 novel/comic
        # 不在 gallery fix 表内、无人兜底（2026-10 实证 33 处残留）。
        (rf"(?m)^\|[ \t]*{o}[ \t]*=", f"| {n} =")
        for o, n in [
            ("Name", "name"),
            ("Image", "image"),
            # 2026-08-11 改名：字段实为日文名原文（en 把假名也填进 Kanji），
            # name_ja_kanji 名不副实 → name_ja；旧名自改名规则常驻
            # （transferbot 每次搬运重新带入 Kanji，loop 顺带收历史残留）。
            ("Kanji", "name_ja"),
            ("name_ja_kanji", "name_ja"),
            ("Romaji", "name_ja_romaji"),
            ("Alias", "alias"),
            ("Nickname", "nickname"),
            # 台版译名（全站唯一带空格的参数名，2026-08-03 归一）
            ("another translation", "name_zh_tw"),
            # 图片说明（en 搬运旧名，2026-08-03 取消大写例外）
            ("Caption", "caption"),
            # voice 系连字符 → 下划线（2026-08-03 归一）
            ("voice_zh-cn", "voice_zh_cn"),
            ("voice_zh-tw", "voice_zh_tw"),
            ("voice_zh-hk", "voice_zh_hk"),
            ("Race", "race"),
            ("Gender", "gender"),
            ("Birthday", "birthday"),
            ("Age", "age"),
            ("Hair Color", "hair"),
            ("Eye Color", "eyes"),
            ("Height", "height"),
            ("Weight", "weight"),
            ("Affiliation", "affiliation"),
            ("Previous Affiliation", "previous_affiliation"),
            ("Occupation", "occupation"),
            ("Previous Occupation", "previous_occupation"),
            ("Status", "status"),
            ("Relatives", "relatives"),
            ("Magic", "magic"),
            ("Affinity", "affinity"),  # en 后加的属性适性字段（zh 2026-08-22 同步）
            ("Divine Protection", "divine_protection"),
            ("Authority", "authority"),
            ("Weapon", "weapon"),
            ("Equipment", "equipment"),
            ("Anime", "anime"),
            ("Light Novel", "novel"),
            ("Game", "game"),
            ("Manga", "comic"),
            ("Japanese Voice", "voice_ja"),
            ("English Voice", "voice_en"),
            ("Pages", "pages_ja"),
            ("ISBN", "isbn_ja"),
            ("Release Date", "date_ja"),
            ("Painter", "painter"),
            ("Cover", "cover"),
            # 信息框参数名归一（2026-08-02）：en/es 搬运的旧名 → 全站统一小写蛇形。
            # 与上表同为长期条目——transferbot 每次搬运都会重新带入 en 侧旧名。
            # anime
            ("Volume", "volume"),
            ("Air Date", "air_date"),
            ("Opening", "opening"),
            ("Ending", "ending"),
            # bd
            ("Number", "number"),
            # music
            ("Singer", "singer"),
            ("Composition", "composition"),
            ("Arrangement", "arrangement"),
            ("Lyric", "lyric"),
            ("Length", "length"),
            # game
            ("Developers", "developers"),
            ("Publishers", "publishers"),
            ("Platform", "platform"),
            ("Genre", "genre"),
            ("Modes", "modes"),
            # battle + event（nocase 同时命中 Rōmaji/Also known as 大写写法）
            ("rōmaji", "name_ja_romaji"),
            ("also known as", "also_known_as"),
            ("Date", "date"),
            ("Place", "place"),
            ("Result", "result"),
            # seiyu/staff（es 搬运旧名，兜底保险）
            ("nombre", "name_en"),
            ("nacimiento", "birth"),
            ("personaje", "role"),
            ("guión", "script"),
            ("diseño", "design"),
            ("compositor", "composer"),
            ("image1", "image"),
            ("title1", "name"),
            ("caption1", "caption"),
        ]
    ]
    + [
        # 结构删参（src/template_cleanup.py）：在 active_text 活动源码上识别所属信息框
        # 与顶层参数区间，按原文区间删除 previous/next（信息框内）及 name_ja_romaji
        # （仅 Infobox character，含上方 Romaji 刚归一来的行）。多行嵌套模板/链接值
        # 整体删除；未闭合或片段上下文不足、非顶层/非所属模板、nowiki/注释/keep 内均留原样。
        _target_param_removal(),
        # 多语言堆积参数拆分（放列表最后，在上方参数名归一之后跑）：
        # en 把各语言塞在单行参数里（值 (语言)<br>值 (语言)…），
        # zh 用 per-语言参数家族（pages_*/date_*/isbn_*，Module:Infobox book）。
        (
            r"(?ms)^(\{\{[^\n{}]*?)\n((?:(?!\{\{|\}\}).)*?)(\n?)\}\}$",
            split_crammed_params,
        ),
    ],
}

# 所有 para 替换都按匹配点判断表格深度；textlib 的 table 例外不支持嵌套表格
user_fixes["para"]["replacements"] = [
    (pattern, partial(_outside_nested_tables, replacement=repl))
    for pattern, repl in user_fixes["para"]["replacements"]  # ty: ignore[not-iterable]
]
# endregion


# region gallery
SEASONS = {f"Season {i}": f"第{n}季" for i, n in enumerate("一二三四五六七八九", 1)}


class _TabberLabelSub(_FilenameProtectedSub):
    """只翻译活动 tabber 分栏名，不改文件名、图注或正文。"""

    def __call__(self, m):
        if not is_tabber_label_pos(m.string, m.start()):
            return m.group(0)
        return super().__call__(m)


user_fixes["gallery"] = base | {
    "generator": "-catr:图库",
    "replacements": [
        (rf"(?:{o})(?=[ \t]*=)", _TabberLabelSub(n))
        for o, n in [
            ("Anime", "动画"),
            *SEASONS.items(),
            ("Memory Snow OVA", "OVA1"),
            ("Bonds of Ice OVA", "OVA2"),
            ("Light Novels?", "小说"),
            ("Main Series", "正传"),
            ("Tanpenshuu", "月刊CA短篇"),
            ("Side Content", "特典SS"),
            ("Re:Zero Ex", "EX外传"),
            ("Bonds of Ice", "冰结之绊"),
            ("Comic Alive Covers", "月刊CA封面"),
            ("Manga", "漫画"),
            (r"Arc (\d+)", r"第\1章"),
            ("Love Song", "剑鬼恋歌"),
            ("Daisanshou", "第3章"),
            ("Anthology", "官方同人精选集"),
            ("Games?", "游戏"),
            ("Infinity", "INFINITY"),
            ("Death or Kiss", "DEATH OR KISS"),
            ("Witch's Re:surrection", "Re:Zero Witch’s Re:surrection"),
            ("Game CG", "游戏CG"),
            ("Story", "剧情CG"),
            ("Character Designs", "角色设计"),
            ("The Prophecy of the Throne", "虚假的王选候补"),
            ("Forbidden Book and the Mysterious Spirit", "禁书与谜之精灵"),
            ("Others", "其他"),
            (r"Misc(ellaneous|\.)?", "其他"),
        ]
    ],
}
# endregion


# region navbox
def _target_navbox_removal():
    from src.template_cleanup import NAVBOX_PATTERN, remove_navbox_match

    return NAVBOX_PATTERN, remove_navbox_match


# 本站不维护 Navbox 系模板（角色/系列导航集中于 MediaWiki:Wiki-navigation 与
# Tab/*），en 搬运带入的 *Navbox*/*Navigation* 转置一律删除——zh 模板命名空间
# 实测零 Navbox 系模板（docs/templates.md 盘点），误判由构造排除。清空后遗留的
# 空标题由 cosmetic_changes 的 removeEmptySections 收敛（同周期后续任务）。
user_fixes["navbox"] = base | {
    "generator": generator_base,
    "replacements": [_target_navbox_removal()],
}
# endregion


# region heading
# References 改名后只合并紧邻且各自仅有引用列表的两节，其他并存情况留人工。
_NOTE_ABSENT = r"(?:(?!^== *注释 *==[ \t]*$)[\s\S])*"


def _merge_reference_lists(m):
    if active_text(m.string)[m.start() : m.end()] != m[0]:
        return m[0]
    return f"== 注释 ==\n{m[1]}\n{m[2]}"


user_fixes["heading"] = base | {
    "generator": generator_more,
    "replacements": [
        ("(?<== )" + o + "(?= =)", n)
        for o, n in [
            ("Relationships", "关系"),
            ("Synopsis", "梗概"),
            ("Summary", "梗概"),
            ("Gallery", "图库"),
            ("Image Gallery", "图库"),
            ("Appearance", "外貌"),
            ("Personality", "性格"),
            ("Abilities", "能力"),
            ("Trivia", "你知道吗"),
            ("Lyrics?", "歌词"),
            ("Characters", "登场人物"),
            ("References?", "注释"),
            # 有 zh 先例（小说:45卷/术语:魔女教/术语:圣域 用 简介，术语:魔女教 用
            # 成员，术语:大灾厄 用 背景）
            ("Information", "简介"),
            ("Members", "成员"),
            ("Background", "背景"),
            # 章节名映射以本表为唯一权威（wiki 不再另存清单）。故事情节节按
            # 攻略指南的导言/简介/梗概体系统一为 梗概；Chapters/Anime Differences/
            # Locations 均有大量存量与 zh 先例（章节/动画差异/地点）
            ("Chapters", "章节"),
            ("Events?", "梗概"),
            ("Plot", "梗概"),
            (r"Misc(ellaneous|\.)?", "其他"),
            ("Locations?", "地点"),
            ("Formations?", "建立"),
            ("Anime Differences", "动画差异"),
            ("External links?", "外部链接"),
        ]
    ]
    + [
        (
            (
                r'(?m)^== *Notes? *==[ \t]*\n(<references +group="Note" */>)[ \t]*\n+'
                r"== *注释 *==[ \t]*\n(<references */>)[ \t]*$"
            ),
            _merge_reference_lists,
        ),
        (
            rf"(?ms)\A({_NOTE_ABSENT}?)^== *Notes? *==[ \t]*$(?={_NOTE_ABSENT}\Z)",
            r"\1== 注释 ==",
        ),
    ],
}
# endregion

# region heading_history
# History 章节名按页面类型分译：角色页→经历，术语页→历史（en 的 History 在角色
# 条目是生平、在术语条目是沿革）。作用域由 generator 的 -cat 按分类限定（分类由
# Module:Init 按标题前缀自动打，角色主页面入 分类:角色、术语主页面入 分类:术语，
# 子页入 分类:角色梗概 等不受影响）；llm_translate 离线转换无 API 可取分类，
# 按 zh 标题前缀分派同一对规则（两处手工同步）。
user_fixes["heading_char"] = base | {
    "generator": ["-cat:角色"],
    "replacements": [(r"(?<== )History(?= =)", "经历")],
}
user_fixes["heading_term"] = base | {
    "generator": ["-cat:术语"],
    "replacements": [(r"(?<== )History(?= =)", "历史")],
}

# endregion

# region translation
s2t = OpenCC("s2t.json").convert
t2s = OpenCC("t2s.json").convert


def p2st(pattern: str):
    """简繁展开：正则中每个字面字符展开为 [简繁] 字符类。

    名字规则与别名规则统一走此窄展开；相似组宽展开（会把普通词卷进来）已随
    历史变体全部显式登记为别名而废弃删除。手写 [...] 字符类只写简体即可：
    类内每个字符自动补 s2t 繁体（利格鲁 的宽组、梅莉 的选择性展开靠手写类表达）。
    """
    out = []
    in_class = False
    seen = set()  # 当前类内已输出字符（补繁体后去重）
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "\\" and i + 1 < len(pattern):
            out.append(pattern[i : i + 2])
            i += 2
            continue
        if c == "[":
            in_class = True
            seen.clear()
            out.append(c)
        elif c == "]":
            in_class = False
            out.append(c)
        elif in_class:
            for ch in dict.fromkeys((c, s2t(c))):
                if ch not in seen:
                    seen.add(ch)
                    out.append(ch)
        else:
            t = s2t(c)
            out.append(f"[{c}{t}]" if t != c else c)
        i += 1
    return "".join(out)


def expand_class_pattern(pattern):
    """pattern 的全组合展开：剥离零宽 lookaround 后，纯「字面+字符类」核心返回成员集。

    lookaround 是零宽断言，不贡献消费字符，剥离不影响成员集（guard 对的核心即
    其覆盖的写法集合）；核心含其他正则构造（组/量词等）时返回 None（不可枚举）。
    """
    pattern = re.sub(r"\(\?<?[=!][^)]*\)", "", pattern)
    options = []
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if c == "[":
            j = pattern.index("]", i)
            body = pattern[i + 1 : j]
            if not body or any(ch in body for ch in "^-\\"):
                return None
            options.append(list(body))
            i = j + 1
        elif c in "\\?*+|(){}^$.=":
            return None
        else:
            options.append([c])
            i += 1
    out = [""]
    for chars in options:
        out = [prefix + c for prefix in out for c in chars]
    return set(out)


# 别名机制：Entry.aliases 统一走 p2st 简繁展开（纯文本先 re.escape 再 p2st），
# 混合简繁写法与纯简体/纯繁体同样命中；纯繁简差异由 _AltSub 判等不改写。
# 正则形式的别名（含字符类或 lookaround）直接 p2st（手写字符类内补繁），
# 别名位于更长他名内部时防子串误伤。
def _regex_form(s):
    """别名写法是否为正则形式（含字符类或 lookaround）。"""
    return "[" in s or "(?" in s


def _match_len(s):
    """别名匹配的排序长度：可枚举形式用展开成员长，否则按字面长。"""
    if members := expand_class_pattern(s):
        return len(next(iter(members)))
    return len(s)


def _build_translation_rules(entries):
    """构建名字规则、单趟替换项与标题别名对；结果与条目顺序无关。"""
    # std 需转义后才可作 pattern（罗兹瓦尔·L.梅札斯 的句点不能退化成通配符）；
    # p2st 对 \X 原样透传，简繁展开不受影响。模板条目不生成名字规则。
    # 英文标准名不借全局 nocase 改写英文原文或长名的一部分；异写须显式登记。
    name_rules = [
        (f"(?-i:{re.escape(e.std)})" if e.std.isascii() else re.escape(e.std), e.std)
        for e in entries
        if "{{" not in e.std
    ]
    # 长匹配优先；等长按规则与目标排序，不让数据顺序成为隐式优先级。
    name_rules.sort(key=lambda r: (-len(r[1]), r[0], r[1]))
    name_items = [(len(n), p2st(pat), n) for pat, n in name_rules]
    pair_items = [
        (len(a), p2st(re.escape(a)), e.std)
        for e in entries
        for a in e.aliases
        if not _regex_form(a)
    ] + [
        (_match_len(a), p2st(a), e.std)
        for e in entries
        for a in e.aliases
        if _regex_form(a)
    ]

    # 全部替换规则合成单趟 alternation：同一位置只提交一次 = 真长匹配优先
    # （短规则无法再命中长名/长别名内部）；单趟语义下恒等转换也消耗文本。
    # 大 alternation 靠 regex 模块的 trie 优化（stdlib re 逐位置顺序试探会慢三个数量级）。
    # 等长时先试带上下文的异写，再由标准名兜底；否则「米尔德」会吃掉
    # 「米尔德·阿拉姆」里指向村长的名段。两组各自有序，稳定排序保留优先级。
    pair_items.sort(key=lambda x: (-x[0], x[1], x[2]))
    alt_items = sorted(pair_items + name_items, key=lambda x: -x[0])
    pairs = [(p, n) for _, p, n in pair_items]
    return name_rules, alt_items, pairs


translation_name_rules, _alt_items, translation_pairs = _build_translation_rules(
    translations.ENTRIES
)
# 以外层组名分发，不改写转义括号、字符类或别名自带的捕获组。
_alt_targets = {f"term{i}": n for i, (_, _, n) in enumerate(_alt_items)}
_alt_pattern = "|".join(f"(?P<term{i}>{p})" for i, (_, p, _) in enumerate(_alt_items))


class _AltSub:
    """alternation 命中分发 + 摘要协议（pwb generate_summary 读 take_summary_pairs）。"""

    def __init__(self, targets):
        self._targets = targets
        self._template_groups = frozenset(
            group for group, target in targets.items() if "{{" in target
        )
        self._pairs = set()

    def __call__(self, m):
        target = self._targets[m.lastgroup]
        # 媒体文件名保护区内的命中跳过（文件名身份不改写，也不计摘要）。
        if overlaps_filename(m.string, m.start(), m.end()):
            return m.group()
        # 模板型目标不改写普通内链目标或模板名；跳过的命中不计入摘要词对。
        if m.lastgroup in self._template_groups and in_structural_target(
            m.string, m.start(), m.end()
        ):
            return m.group()
        # 仅繁简差异的写法不改写：MediaWiki 简繁转换已能把繁体写法显示为标准名、
        # 把繁体链接解析到简体页，源码层归一毫无收益，只会误伤与繁体同形的日文
        # （聖域/神龍/加護/王選 等整类）。恒等命中也走此分支（只消耗文本保长匹配）。
        if t2s(m.group()) == target:
            return m.group()
        target = quote_lua_translation(m.string, m.start(), target)
        self._pairs.add((m.group(), target))
        return target

    def take_summary_pairs(self):
        """replace.py 摘要协议：回读本页实际命中对并清空（编辑摘要 -原文 +目标）。"""
        pairs, self._pairs = self._pairs, set()
        return pairs


class _TemplateTargetSub:
    """模板结构替换：链接目标/模板名位置跳过，其余位置照常替换。"""

    def __init__(self, target):
        self._target = target
        self._pairs = set()

    def __call__(self, m):
        if overlaps_filename(m.string, m.start(), m.end()) or in_structural_target(
            m.string, m.start(), m.end()
        ):
            return m.group()
        value = m.expand(self._target)
        if value != m.group():
            self._pairs.add((m.group(), value))
        return value

    def take_summary_pairs(self):
        pairs, self._pairs = self._pairs, set()
        return pairs


_alt_sub = _AltSub(_alt_targets)


translation_manual = [  # 手动添加的替换组（模板替换；译名规则全部在 translations.py）
    (
        p2st(
            "(?<!禁书与谜之)(?<!术语:)(?<!人工)(?<!自然)(?<!契约)(?<![大邪微准])"
            "精[灵靈]"
            "(?!骑士|[术使])"
        ),
        "{{Seirei or Elf}}",
    ),
    ("妖精", "{{Yousei or Elf}}"),
    (r"(?<=半)\{\{(Seirei|Yousei) or Elf\}\}", "{{Elf}}"),
    # 中文版直接用英文时，{{R}} 只清空同名英文上标，保留日文和罗马字的参数位置。
    *[
        (
            r"(?<=\{\{R\|)"
            + re.escape(e.std)
            + r"\|"
            + "[ ·]".join(map(re.escape, e.en.split()))
            + r"(?=\||\}\})",
            e.std + "|",
        )
        for e in translations.ENTRIES
        if e.std.isascii() and e.std.casefold() == e.en.casefold()
    ],
]

user_fixes["translation"] = base | {
    "generator": generator_more,
    # 实质别名一律归一到官方简中标准名；仅繁简差异的写法由 _AltSub 判等不改写
    "exceptions": base["exceptions"]
    | {
        # nowiki 示例内的字面模板/花括号不参与译名替换；外部正文结构索引已按 active_text 遮罩。
        "inside-tags": ["keep", "interwiki", "nowiki"],
        "inside": [
            # NekoQuote 月表的日文原文字段（jt/jq 的短字符串及任意等号长括号字符串）
            # 不归一；保护区止于本字符串真实闭合定界符，中文 t/q 照常转换。
            LUA_JA_FIELD_EXCEPTION,
            # 信息框日文原名字段只保护值本身（含内联形态）：值内链接/模板整体消耗，
            # 顶层 | 或 }} 或换行即值末，不吞同行后续参数。
            (
                r"(?m)\|[ \t]*name_ja[ \t]*=[ \t]*"
                r"(?:"
                r"(?P<njblk>\{(?:[^{}\[\]\x0d\n]|(?P>njblk))*+\}"
                r"|\[(?:[^\[\]{}\x0d\n]|(?P>njblk))*+\])"
                r"|(?!\}\})[^\x0d\n|]"
                r")*+"
            ),
            # 含假名的 CJK 连段 = 日文语境，整段不归一：兜住「实质别名出现在日文里」
            # 的情况（アナスタシアの最優紀行、王選前日譚 等书名/曲名/{{R}} 日文参数/
            # 日文引文；实测主空间命中全日文、零中文误挡）。仅繁简差异的写法已由
            # _AltSub 的 t2s 判等覆盖，本正则对它们是冗余保护。汉字区间只为扩展连段；
            # 顿号入集连通日文名内部枚举（水門都市残留組、プリステラ復興日誌 类）；
            # 。「」等句读/引号不进字符集，否则中日两段会被连成一段。
            # 盲区：纯汉字日文引用无假名可探测，仍靠 as-is 注释。
            r"[㐀-䶿一-鿿豈-﫿぀-ヿｦ-ﾝ々〆〇、]*[぀-ヿｦ-ﾝ][㐀-䶿一-鿿豈-﫿぀-ヿｦ-ﾝ々〆〇、]*",
            # 文件链接仅保护目标文件名；说明文字照常归一
            r"\[\[[ \t]*:?[ \t]*(?:File|Image|文件|檔案)[ \t]*:[^|\]\n]+",
            # gallery 每行仅保护文件名（含常见媒体扩展名）；| 后的说明文字照常归一
            r"(?m)^[ \t]*[^<>\n|]+?\.(?:png|jpe?g|gif|svg|webp|avif|bmp|tiff?|mp4|webm|ogv|ogg|mp3|wav|flac|pdf)(?=[ \t]*(?:\||$))",
            # 分类名位置只保护到本链接/本模板第一个完整闭合边界，不跨到同行下一
            # 分类或模板后的正文；内层模板/链接整体消耗，其 }} / ]] 不提前截断。
            # 在此改写会与 re0_category 同步互相覆盖（见 category sync 循环实证）。
            (
                r"\[\[[ \t]*:?[ \t]*(?:Category|分类|分類)[ \t]*:"
                r"(?:"
                r"(?P<catblk>\{(?:[^{}\[\]\x0d\n]|(?P>catblk))*+\}"
                r"|\[(?:[^\[\]{}\x0d\n]|(?P>catblk))*+\])"
                r"|(?!\]\])[^\x0d\n]"
                r")*+\]\]"
            ),
            (
                r"\{\{\s*Category[ _]redirect\s*\|"
                r"(?:"
                r"(?P<crblk>\{(?:[^{}\[\]\x0d\n]|(?P>crblk))*+\}"
                r"|\[(?:[^\[\]{}\x0d\n]|(?P>crblk))*+\])"
                r"|(?!\}\})[^\x0d\n]"
                r")*+\}\}"
            ),
        ],
    },
    "replacements": [(_alt_pattern, _alt_sub)]
    + [(old, _TemplateTargetSub(new)) for old, new in translation_manual],
}
# endregion

fixes: dict
# 内置 isbn / HTML / specialpages 不修改媒体文件名身份（图库首字段、文件链接目标、
# image/cover 参数值）；图注与散文仍按原规则归一，与图库前置图注回放共用同一规则。
_builtin_fixes = globals().get("fixes")
if isinstance(_builtin_fixes, dict):
    for _builtin_name in ("isbn", "HTML", "specialpages"):
        _builtin_fix = _builtin_fixes.get(_builtin_name)
        if isinstance(_builtin_fix, dict) and isinstance(
            _builtin_fix.get("replacements"), list
        ):
            _protected_builtin = dict(_builtin_fix)
            _protected_builtin["replacements"] = _protect_filenames(
                _builtin_fix["replacements"]
            )
            user_fixes[_builtin_name] = _protected_builtin
# noinspection PyUnboundLocalVariable
fixes.update(user_fixes)  # ty: ignore[unresolved-reference]  # fixes 由 pwb/pywikibot/fixes.py exec 本文件时注入
