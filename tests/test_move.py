"""src/scripts/re0_move.py 的纯函数测试（不触碰 wiki）。"""

import re
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from repo_loader import load_module

from pywikibot.exceptions import APIError, Error, ServerError
from pywikibot.site import APISite, BaseSite
from src.wiki_read import resolve_title

mv = load_module("re0_move", "src/scripts/re0_move.py")


def test_no_change_returns_none():
    """标题已是标准名（含繁体标准名不动标题的规则差异不在此层）。"""
    assert mv.resolve_move("菜月昴") == (None, None)


def test_alias_normalizes_to_standard():
    assert mv.resolve_move("菜月·昴") == ("菜月昴", None)
    assert mv.resolve_move("貝阿托莉絲") == ("碧翠丝", None)


def test_traditional_title_presimplified_before_rules():
    """繁体标题先归一简体再套规则：日文原名同字的繁体写法也能走到标准名。"""
    assert mv.resolve_move("术语:王族誘拐案") == ("术语:王族诱拐事件", None)


def test_pure_variant_move_when_title_has_traditional():
    """含繁体字的标题做纯繁简移动（fixing-redirects 会解析到繁体存储标题，
    不移则与 fix:translation 来回拉锯）。"""
    assert mv.resolve_move("小说:劍鬼戰歌") == ("小说:剑鬼战歌", None)


def test_pure_variant_move_with_identity_rule_hit():
    """名字规则恒等命中 + 其余部分繁体：同样移动。"""
    assert mv.resolve_move("术语:費瑟蘭姐妹") == ("术语:费瑟兰姐妹", None)


def test_t2s_only_prefix_change_is_allowed():
    """前缀仅被 t2s 归一（術語→术语）不是伪命名空间变化。"""
    assert mv.resolve_move("術語:某某") == ("术语:某某", None)


def test_rules_exclude_template_producing_entries():
    """模板调用或参数分隔符都不能由标题规则生成。"""
    assert all("{{" not in name and "|" not in name for _, name in mv.RULES)


def test_prefix_change_is_skipped():
    rules = [(re.compile("术语"), "術語")]
    new, skip = mv.resolve_move("术语:魔女教", rules)
    assert new == "術語:魔女教"
    assert skip == "伪命名空间前缀变化"


def test_prefix_unchanged_is_allowed():
    """替换发生在词干而非前缀时正常归一。"""
    rules = [(re.compile("魔女"), "仙女")]
    new, skip = mv.resolve_move("术语:魔女教", rules)
    assert (new, skip) == ("术语:仙女教", None)


def test_illegal_chars_are_skipped():
    rules = [(re.compile("甲"), "乙#丙")]
    new, skip = mv.resolve_move("甲", rules)
    assert new == "乙#丙"
    assert skip == "新标题含非法字符"


# region TITLE_PATTERNS（整题模式规则）
def test_ln_volume():
    assert mv.resolve_move("Re:Zero Light Novel Volume 46") == ("小说:46卷", None)


def test_season_title_not_bd_or_episode():
    for title in ("Season 5", "动画:Season 5"):
        assert mv.resolve_move(title) == ("动画:第五季", None)
    for title in ("Season 5 BD", "Season 5 Episode 1", "游戏:Season 5", "Season 0"):
        assert mv.resolve_move(title) == (None, None)


def test_prefix_treats_source_punctuation_as_title_not_prefix_or_subpage():
    bot = SimpleNamespace(pending=[])
    for title, source in [
        ("Re:Zero Anecdotes", "Re:Zero Anecdotes"),
        ("A: ~B~", "A: ~B~"),
        ("A / B", "A / B"),
        ("Pooka/Game Canon", "Pooka/Game Canon"),
        ("小说:A / B", "A / B"),
        ("小说:A", "小说:A"),
        ("Re:从零开始的异世界生活", "Re:Zero"),
    ]:
        page = SimpleNamespace(text=f"[[en:{source}]]", namespace=lambda: 0)
        mv.MoveBot._queue_prefix_candidate(bot, page, title)
    assert [name for _, name in bot.pending] == ["Re:Zero Anecdotes", "A: ~B~", "A / B"]
    assert mv.classify_prefix({"Side Story", "Short Story", "Browse"}) == "小说"


def test_tanpenshuu_volume_synopsis_subpage():
    """系列题名规则与子页后缀规则组合生效。"""
    assert mv.resolve_move("Re:Zero Tanpenshuu Volume 14/Synopsis") == (
        "小说:短篇集第14卷/梗概",
        None,
    )


def test_manga_chapter_and_parts():
    assert mv.resolve_move("Manga Arc 4 Chapter 72") == ("漫画:第4章第72话", None)
    assert mv.resolve_move("Manga Arc 4 Chapter 70 Part 1") == (
        "漫画:第4章第70话前篇",
        None,
    )
    assert mv.resolve_move("Manga Arc 4 Chapter 70 Part 2") == (
        "漫画:第4章第70话后篇",
        None,
    )


def test_manga_part3_plus_not_moved():
    """Part 3+ 无 zh 先例，留人工。"""
    assert mv.resolve_move("Manga Arc 4 Chapter 70 Part 3") == (None, None)
    assert mv.resolve_move("Manga Arc 4 Chapter 70 Part 3/Synopsis") == (None, None)


def test_title_boundaries_and_expansion():
    assert mv.resolve_move("Re:Zero Light Novel Volume 1.5") == (None, None)
    assert mv.resolve_move("Manga Arc 4 Chapter 70a") == (None, None)
    assert mv.resolve_move("王族诱拐案、" * 13)[1]


@pytest.mark.parametrize("complete", [False, True])
def test_move_requires_completed_traversal_and_all_categories(monkeypatch, complete):
    site = Mock()
    monkeypatch.setattr(mv.pwb, "Site", Mock(return_value=site))
    page = Mock()
    page.title.return_value = "A"
    bot = SimpleNamespace(
        generator_completed=complete, pending=[(page, "A")], _do_move=Mock()
    )
    site.simple_request.return_value.submit.side_effect = [
        {
            "query": {
                "pages": [
                    {"title": "A", "categories": [{"title": "Category:Characters"}]}
                ]
            },
            "continue": {"clcontinue": "cursor", "continue": "||"},
        },
        {
            "query": {
                "pages": [
                    {
                        "title": "A",
                        "categories": [{"title": "Category:Disambiguations"}],
                    }
                ]
            }
        },
    ]
    mv.MoveBot.teardown(bot)
    bot._do_move.assert_not_called()
    assert site.simple_request.call_count == (2 if complete else 0)


def test_manga_volume():
    assert mv.resolve_move("Manga Arc 4 Volume 14") == ("漫画:第4章第14卷", None)


@pytest.mark.parametrize("revisions", [1, 2])
def test_only_single_revision_redirect_can_be_replaced(monkeypatch, revisions):
    site = object()
    page = Mock(title=lambda: "源", namespace=lambda: 0)
    target = Mock(site=site, title=lambda: "目标", namespace=lambda: 0)
    target.exists.return_value = True
    target.isRedirectPage.return_value = True
    target.getRedirectTarget.return_value = page
    target.revisions.return_value = iter(range(revisions))
    monkeypatch.setattr(mv.pwb, "Page", Mock(return_value=target))
    monkeypatch.setattr(mv.pwb.config, "simulate", False)
    bot = SimpleNamespace(site=site, moved_sources=[], planned_targets=set())
    from pywikibot import maintenance

    with maintenance.capture() as batch:
        mv.MoveBot._do_move(bot, page, "目标", "测试")
    assert bool(batch.events) == (revisions > 1)
    if revisions > 1:
        assert "[[:源]] → [[:目标]]：目标已存在" in batch.events[0][-1]
    assert page.move.call_count == int(revisions == 1)
    assert bot.moved_sources == (["源"] if revisions == 1 else [])


def test_subpage_suffix():
    assert mv.resolve_move("Arbalest/Image Gallery") == ("Arbalest/图库", None)
    assert mv.resolve_move("Hector/Relationships") == ("Hector/关系", None)


class MoveSite(BaseSite):
    """使用 fork 的实际移动错误映射，截在提交请求处。"""

    movepage = APISite.movepage
    _mv_errors = APISite._mv_errors

    def __init__(self, failure):
        super().__init__("zh", "re0")
        self.tokens = {"csrf": "unused"}
        self.submissions = Mock(side_effect=[failure, {"move": {}}])
        self.calls = []

    def has_right(self, right):
        return right == "move"

    def user(self):
        return "IchiSanNi"

    def interwiki(self, prefix):
        raise KeyError(prefix)

    def namespace(self, ns):
        return self.namespaces[ns].canonical_name

    def loadpageinfo(self, page):
        page._pageid = int(page.title() in {"A", "B"})

    def simple_request(self, **kwargs):
        assert kwargs["action"] == "move"
        self.calls.append(kwargs)

        class Request(dict):
            submit = self.submissions

        return Request()


@pytest.mark.parametrize(
    "code",
    [
        "protectedpage",
        "protectedtitle",
        "articleexists",
        "missingtitle",
        "titleblacklist-forbidden",
    ],
)
def test_page_move_error_finishes_batch_but_reports_failure(monkeypatch, code):
    site = MoveSite(APIError(code, "refused"))
    monkeypatch.setattr(mv.pwb.config, "simulate", False)
    monkeypatch.setattr(mv, "script_args", lambda factory: True)
    monkeypatch.setattr(mv, "zh_site", lambda: site)
    monkeypatch.setattr(mv, "GeneratorFactory", Mock())
    monkeypatch.setattr(mv.pwb, "Site", lambda *a: site)
    monkeypatch.setattr(mv, "fetch_categories", lambda *a: {"B": ["Characters"]})
    errors = Mock()
    monkeypatch.setattr(mv.pwb, "error", errors)

    def batch(bot):
        bot._do_move(mv.pwb.Page(site, "A"), "目标", "测试")
        bot.generator_completed = True
        bot.pending = [(mv.pwb.Page(site, "B"), "B")]
        bot.teardown()
        assert bot.moved_sources == ["B"]

    monkeypatch.setattr(mv.MoveBot, "run", batch)
    with pytest.raises(SystemExit) as exit_info:
        mv.main()
    assert exit_info.value.code
    assert [c["to"] for c in site.calls] == ["目标", "角色:B"]
    assert [c["reason"] for c in site.calls] == [
        "测试: A -> 目标",
        "en 分类前缀归位: B -> 角色:B",
    ]
    assert "A" in str(errors.call_args_list) and "目标" in str(errors.call_args_list)


def test_move_server_failure_aborts_immediately(monkeypatch):
    site = MoveSite(ServerError("outage"))
    monkeypatch.setattr(mv.pwb.config, "simulate", False)
    bot = mv.MoveBot(site=site, generator=[])
    with pytest.raises(ServerError):
        bot._do_move(mv.pwb.Page(site, "A"), "目标", "测试")
    assert not bot.moved_sources


def test_move_uses_normalized_title_for_identity_and_request():
    site = MoveSite({"move": {}})
    page = mv.pwb.Page(site, "A")
    with pytest.raises(Error, match="own title"):
        page.move("a", summary="测试")
    assert not site.calls
    page.move("Template:Test_name", summary="测试")
    assert site.calls[0]["to"] == "Template:Test name"


def test_pattern_move_bypasses_prefix_guard():
    """模式规则本身即前缀映射（Re:→小说:），不触发伪命名空间守卫。"""
    _, skip = mv.resolve_move("Re:Zero Light Novel Volume 46")
    assert skip is None


# endregion


# region is_external_video（File 空间无有效扩展名 = Fandom 外部视频）
EXTS = {"png", "jpg", "mp4", "webm"}


def test_normal_file_not_external_video():
    assert not mv.is_external_video("利格鲁头像.png", EXTS)
    assert not mv.is_external_video("大塚真一郎 Art Works P123.JPG", {"jpg"})


def test_no_extension_is_external_video():
    assert mv.is_external_video(
        "MF文庫J『Ｒｅ：ゼロから始める異世界生活Ex5 緋色姫譚』発売CM", EXTS
    )


def test_dot_in_name_without_extension_is_external_video():
    """标题含点但尾部不是有效扩展名（如 YouTube 标题里的日期）也算视频。"""
    assert mv.is_external_video(
        "TVアニメ『Re-ゼロから始める異世界生活』2nd season PV｜2020.7.8 ON AIR START",
        EXTS,
    )


# endregion


# region is_leftover（本轮移动遗留的重定向识别）
def test_leftover_exact_source():
    assert mv.is_leftover("Tornel", ["Tornel"])


def test_leftover_subpage_of_moved_source():
    """movesubpages 联动后，旧子页标题是遗留重定向。"""
    assert mv.is_leftover("Tornel/Image Gallery", ["Tornel"])
    assert mv.is_leftover(
        "Re:Zero Light Novel Volume 46/Synopsis",
        ["Re:Zero Light Novel Volume 46"],
    )


def test_not_leftover_for_mere_string_prefix():
    """仅共享字符串前缀、无子页关系的不算遗留。"""
    assert not mv.is_leftover("Tornel2", ["Tornel"])
    assert not mv.is_leftover("Tornel2/Image Gallery", ["Tornel"])


def test_not_leftover_for_unrelated_title():
    assert not mv.is_leftover("角色:Tornel/图库", ["Tornel"])
    assert not mv.is_leftover("Tornel", [])


# endregion


# region classify_prefix（en 分类集合 → zh 伪前缀）
def test_classify_character():
    assert mv.classify_prefix({"Characters", "Human", "Male"}) == "角色"


def test_classify_terminology():
    assert mv.classify_prefix({"Terminology"}) == "术语"
    assert mv.classify_prefix({"Battles", "Kingdom of Lugunica"}) == "术语"
    assert mv.classify_prefix({"Cities", "Locations"}) == "术语"
    assert mv.classify_prefix({"Organizations"}) == "术语"


def test_classify_character_beats_shared_cats():
    """种族/阵营等角色属性分类同时在 Terminology 树下：Characters 直接命中优先。"""
    assert mv.classify_prefix({"Characters", "Demi-Human", "Emilia Camp"}) == "角色"


def test_classify_novel():
    assert mv.classify_prefix({"Re:Zero Volumes", "Side Story"}) == "小说"
    assert mv.classify_prefix({"Story Arcs", "Arc 4"}) == "小说"


def test_classify_manga():
    assert mv.classify_prefix({"Arc 4 Manga Chapters"}) == "漫画"
    assert mv.classify_prefix({"Bonds of Ice Chapters"}) == "漫画"


def test_classify_anime():
    assert mv.classify_prefix({"Episodes", "Season 1"}) == "动画"
    assert mv.classify_prefix({"Season 2 BD Volumes", "Re:Zero BD"}) == "动画"


def test_classify_music_beats_anime():
    """歌曲页带季分类（动画树）：Music 优先（zh 歌曲全归 音乐:）。"""
    assert mv.classify_prefix({"Music", "Season 1"}) == "音乐"


def test_classify_game():
    assert mv.classify_prefix({"Re:Zero Games"}) == "游戏"


def test_classify_disambiguation_excluded():
    assert mv.classify_prefix({"Disambiguations"}) is None
    assert mv.classify_prefix({"Disambiguations", "Characters"}) is None


def test_classify_conflict_returns_none():
    """小说×漫画等多命中：跳过留人工（含 BD 圆盘的 动画×小说）。"""
    assert mv.classify_prefix({"Re:Zero Volumes", "Arc 4 Manga Chapters"}) is None
    assert (
        mv.classify_prefix({"Re:Zero BD", "Season 1 BD Volumes", "BD Volumes"}) is None
    )


def test_classify_unmapped_returns_none():
    assert mv.classify_prefix(set()) is None
    assert mv.classify_prefix({"Browse"}) is None
    # 角色属性分类但无 Characters 直接命中：差集净化，不误判术语
    assert mv.classify_prefix({"Human", "Male"}) is None


# endregion


# region _resolve_api_title（API normalized/redirects 链解析）
def test_resolve_api_title_plain():
    assert resolve_title("A", {}, {}) == "A"


def test_resolve_api_title_normalized_and_redirect_chain():
    norm = {"demi-human": "Demi-human"}
    red = {"Demi-human": "Demi-Human", "Demi-Human": "Half-Human"}
    assert resolve_title("demi-human", norm, red) == "Half-Human"


def test_resolve_api_title_redirect_loop_terminates():
    with pytest.raises(ValueError, match="成环"):
        resolve_title("A", {}, {"A": "B", "B": "A"})


# endregion


# region 同目标移动：simulate 预报冲突与正式一致
def _collision_bot_and_pages(monkeypatch, simulate, fail_first=False):
    from collections import Counter

    existing = set()
    moves = []
    logs = []

    class FakeTarget:
        def __init__(self, s, title):
            self.site = s
            self._title = title

        def title(self):
            return self._title.replace("_", " ")

        def namespace(self):
            return 0

        def exists(self):
            return self._title.replace("_", " ") in existing

        def isRedirectPage(self):
            return False

    def make_page(title):
        def do_move(new, **kw):
            if fail_first and title == "甲":
                from pywikibot.exceptions import LockedPageError

                raise LockedPageError(mv.pwb.Page(site, title), "locked")
            existing.add(new.replace("_", " "))
            moves.append((title, new))

        return SimpleNamespace(
            title=lambda: title,
            namespace=lambda: 0,
            isRedirectPage=lambda: False,
            move=do_move,
        )

    site = object()
    monkeypatch.setattr(mv.pwb, "Page", lambda s, t: FakeTarget(s, t))
    monkeypatch.setattr(mv.pwb.config, "simulate", simulate)
    monkeypatch.setattr(mv.pwb, "info", logs.append)
    monkeypatch.setattr(mv.pwb, "warning", logs.append)
    bot = SimpleNamespace(
        site=site,
        moved_sources=[],
        planned_targets=set(),
        counter=Counter(),
    )
    return bot, make_page, existing, moves, logs


@pytest.mark.parametrize("simulate", [True, False])
def test_move_collision_simulate_matches_formal(monkeypatch, simulate):
    """貝阿托莉絲 / 贝阿托莉丝 同指 碧翠丝：模拟与正式都只移第一项并预报第二项跳过。"""
    bot, make_page, existing, moves, logs = _collision_bot_and_pages(
        monkeypatch, simulate
    )

    # 目标页对象对两种输入返回相同 canonical title，模拟正式站点的规范名收敛
    class CanonicalTarget:
        def __init__(self, s, t):
            self.site = s
            self._t = "碧翠丝" if t in ("碧翠丝", "碧翠絲") else t

        def title(self):
            return self._t

        def namespace(self):
            return 0

        def exists(self):
            return self._t in existing

        def isRedirectPage(self):
            return False

    monkeypatch.setattr(mv.pwb, "Page", lambda s, t: CanonicalTarget(s, t))
    for src in ("貝阿托莉絲", "贝阿托莉丝"):
        name, reason = mv.resolve_move(src)
        assert (name, reason) == ("碧翠丝", None)
        mv.MoveBot._do_move(bot, make_page(src), name, "译名归一")
    assert bot.moved_sources == ["貝阿托莉絲"]
    assert bot.counter["failed"] == 0
    if simulate:
        assert moves == []  # 模拟不实际移动
        assert any("[SIMULATE] 貝阿托莉絲 -> 碧翠丝" in m for m in logs)
    else:
        assert moves == [("貝阿托莉絲", "碧翠丝")]
    assert sum("SKIP（目标已存在，需人工合并）" in m for m in logs) == 1
    assert any("贝阿托莉丝 -> 碧翠丝" in m for m in logs if "SKIP" in m)


def test_move_planned_target_canonical_spelling(monkeypatch):
    bot, _, _, _, logs = _collision_bot_and_pages(monkeypatch, True)

    def fake_page(title):
        return SimpleNamespace(
            title=lambda: title, namespace=lambda: 0, move=lambda n, **kw: None
        )

    monkeypatch.setattr(mv, "_resolve_subpage_target", lambda s, o, n: n)
    mv.MoveBot._do_move(bot, fake_page("源一"), "Foo Bar", "测试")
    mv.MoveBot._do_move(bot, fake_page("源二"), "Foo_Bar", "测试")
    assert bot.moved_sources == ["源一"]
    assert sum("SKIP" in m for m in logs) == 1


def test_move_failed_first_does_not_reserve_target_or_count_success(monkeypatch):
    bot, make_page, _, moves, _ = _collision_bot_and_pages(
        monkeypatch, False, fail_first=True
    )
    mv.MoveBot._do_move(bot, make_page("甲"), "共同目标", "测试")
    assert bot.moved_sources == [] and bot.counter["failed"] == 1
    # 第一次失败未占用目标，第二个不同源仍可移动到该目标
    mv.MoveBot._do_move(bot, make_page("乙"), "共同目标", "测试")
    assert bot.moved_sources == ["乙"]
    assert moves == [("乙", "共同目标")]


def test_move_simulate_keeps_subpages_and_distinct_targets(monkeypatch):
    bot, make_page, _, _, _ = _collision_bot_and_pages(monkeypatch, True)
    # 子页目标不同，不因父目标已计划占用而误判；被移动父页的遗留子页仍由 moved_sources 排除
    mv.MoveBot._do_move(bot, make_page("角色:甲"), "角色:乙", "测试")
    assert mv.is_leftover("角色:甲/梗概", bot.moved_sources)
    assert not mv.is_leftover("角色:乙/梗概", bot.moved_sources)
    mv.MoveBot._do_move(bot, make_page("丙/梗概"), "丙/新梗概", "测试")
    mv.MoveBot._do_move(bot, make_page("丁/梗概"), "丁/新梗概", "测试")
    assert bot.moved_sources == ["角色:甲", "丙/梗概", "丁/梗概"]


def test_move_simulation_uses_real_normalized_titles(monkeypatch):
    site = MoveSite(ServerError("模拟不能发请求"))
    monkeypatch.setattr(mv.pwb.config, "simulate", True)
    monkeypatch.setattr(mv.pwb, "Site", lambda *a: site)
    bot = mv.MoveBot(site=site, generator=[])
    bot._do_move(mv.pwb.Page(site, "A"), "Foo_Bar", "测试")
    bot._do_move(mv.pwb.Page(site, "B"), "Foo Bar", "测试")
    assert bot.moved_sources == ["A"]
    assert bot.planned_targets == {"Foo Bar"}
    site.submissions.assert_not_called()


# endregion
