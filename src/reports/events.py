"""只允许已知的问题类型转成公开报告；不发布日志或异常原文。"""

from . import BLOCKED, EXCLUDED, MANUAL, link, literal

REDIRECT_REASONS = {
    "InterwikiRedirectPageError": "目标跨站",
    "CircularRedirectError": "重定向或移动链成环",
    "NoPageError": "重定向链中途失效",
    "SectionError": "目标章节不存在",
    "InvalidTitleError": "无效标题",
    "UnsupportedPageError": "跨命名空间或不支持的目标",
    "IsNotRedirectPageError": "重定向已改变",
    "ToolbarExample": "疑似误用工具栏示例",
    "NoDeleteRight": "无删除权限且缺少速删模板",
    "RuntimeError": "无法解析重定向",
    "ServerError": "无法获取目标页",
}


def format_issue(kind: str, *values: str) -> tuple[str, str]:
    if kind == "item":
        section, line = values
        if section not in (MANUAL, BLOCKED, EXCLUDED):
            raise ValueError(f"未知报告分区：{section}")
        return section, line
    source, *details = values
    page = link(source)
    if kind == "interwiki":
        lang, *candidates = details
        targets = "、".join(link(t, lang) for t in sorted(set(candidates)))
        return MANUAL, f"{page}：{lang} 有多个候选，已中止同步：{targets}"
    if kind == "autoformat":
        lang, title = details
        return MANUAL, f"{page}：自动日期条目冲突，已中止同步：{link(title, lang)}"
    if kind == "redirect":
        title, reason = details
        if title and title != source:
            page += " → " + link(title)
        return MANUAL, f"{page}：{REDIRECT_REASONS[reason]}"
    if kind == "cosmetic":
        method, error = details
        return BLOCKED, f"{page}：{literal(method)} 未执行（{literal(error)}）"
    if kind == "save":
        return BLOCKED, f"{page}：保存被拒（{literal(details[0])}）"
    if kind == "invalid":
        return BLOCKED, f"{page}：无法读取页面"
    if kind == "restricted":
        return BLOCKED, f"{page}：没有编辑权限，未检查替换结果"
    raise ValueError(f"未知报告事件：{kind}")
