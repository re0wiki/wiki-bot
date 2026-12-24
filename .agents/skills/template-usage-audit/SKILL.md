---
name: template-usage-audit
description: "Use when 审计 Fandom 模板引用或评估删除范围。"
version: 1.0.0
---

# 零引用模板审计（Fandom 模板删除前检查）

用于复核 `embeddedin()` 为零的模板。审计只产出候选与依赖证据，删除、改导航和清索引都要核对授权范围。先按 `AGENTS.md` 加载 **wiki-access**；盘点数据和结构约定见 `docs/templates.md`。

## 为什么要交叉验证

`embeddedin` 反映登记的转置关系，不是源码依赖清单。2026-07-28 复核：143 个图库页在 `#tag:tabber` 中写了 `{{!}}`，同名模板却是零引用。这里 `{{!}}` 由 MediaWiki 的 magic word 处理（`{{=}}` 同理），不是 `#tag` 漏报的证据，也不能仅凭这类语法命中断定同名模板有用或无用。

未使用模板体内的 `<includeonly>{{SomeOther}}</includeonly>` 在自身页面上不展开。`SomeOther` 显示 0 引用，源码里仍有依赖。

对每个候选名交叉检查 `embeddedin`、源码和实际展开。识别字面调用时区分 `{{Template:Name}}`、`{{{Name|}}}`、禁用区和文档示例。magic word 会误报，别名、动态调用和 Lua 依赖可能漏报。拿不准时检查调用页 `action=parse&prop=templates`；未展开的依赖另查源码。

## grep 的三个坑（2026-07-28 复核实测，曾造成漏判/误判）

1. **必须排除模板自身与自身 `/doc`**：模板文档里的示例调用（`{{StructuredQuote|...}}` 之类）
   会被 grep 算作「使用」——2026-07-26 首轮复核因此把 `StructuredQuote`、未用 Infobox 系、
   `Tocright` 误判为 used 而漏删，2026-07-28 排除自身后才暴露。
2. **重定向别名的用量记在目标上**：页面写 `{{R}}` 时按本名 grep `Auto ruby` 是 0，
   但 `embeddedin(Auto ruby)`=151——templatelinks 会把经重定向的引用归到目标页。
   先查目标的 `embeddedin`，并按重定向别名补扫源码；两者都没有发现调用才进入依赖复核。
3. **别漏命名空间**：授权模板（`Fairuse`/`PD` 等）可能只在 File 页使用，维护模板可能在 User/Project 页。列出实际扫描范围和缺口，不把部分范围叫全站。

## 取候选与补查

在仓库根运行 `uv run python src/tools/recheck_template_usage.py`。候选及命名空间范围见脚本。自身和自身 `/doc` 示例不计外部调用，功能子页的调用计入。脚本核对标题和修订正文，但不替代 `embeddedin`、展开和链入检查。零命中仅表示**该扫描未命中**。主报告 `logs/template_usage_recheck_<日期>.json` 列非文档调用者；仅其他 `/doc` 命中的模板另列于 `logs/template_usage_doc_only_<日期>.json`，两份须配套查看。

- 按目标核实应查的命名空间，补查讨论页等未扫范围、候选的功能子页与别名。排除文档示例不等于排除真实子页依赖。
- 按 **wiki-access**「批量取内容」逐命名空间对账。独立枚举标题，确认每个应查标题都取得源码；缺页、缺正文、截断或证据冲突先查清，不据此删页。
- 使用 `src.wiki_read.read_namespace(site, nsid)`，按 `page["revisions"][0]["slots"]["main"]["content"]` 取 `formatversion=2` 正文。`QueryGenerator` 会自行设置每批上限，不能只靠构造参数 `gaplimit` 限制实际请求数。
- `gapnamespace="*"` 会被拒（`badvalue`）——显式迭代命名空间 id。
- 多页 generator 查询禁止 `rvlimit`/`rvdir=newer`（`invalidparammix`）——省略即可，
  `prop=revisions` 本来就只返回每页最新版本。（单页查首版本另发 `simple_request`
  带 `rvdir=newer, rvlimit=1`。）

## 按依赖和用途分类

- **Tier A — 真实使用或明确结构依赖**：有实际调用，或仍须保留的调用方在源码中依赖它。magic word 的同名模板不因语法命中归入此类。Ruby 族也逐名按设计和使用情况判断，
  不以「同族、保留成本低」为由保留零引用成员。
- **Tier B — 死依赖链**：未使用模板，grep 命中只来自**其他未使用模板**
  （如 `Navbar` ← `Navbox Advanced`；`Transclude` ← `Navbar`；`Assert eq` ← `Assert empty`；
  `Auto link` ← `角色分类`）。整链列入候选，检查链删除后的二级孤儿（Lua 模块、Tab 子页、gadget、链引用过的 MediaWiki CSS 页）。
- **Tier C — 历史遗留 / 到站即坏 / 测试页**：2015 建站导入的 starter-kit 模板
  （`Border-radius`、`Cc-by-sa-3.0`、`Permission`、`Mainpage right`、`Poll`…）、
  引用缺失模板/模块而坏的、被清空的、个人测试页。以「坏」为由删除前，
  先核实被引用的模板/模块确实不存在。
- **重定向单列**：`Tl` → `T`、`Character` → `Infobox character` 等别名在 2026-07 的清理中与零引用模板一起删除。优先同批列出，但该次批准不适用于其他批次。
- 分类工具坑：`Page.isRedirectPage()` 对 `#重定向 [[...]]` 的页面可能返回 `False`——
  分类时信 wikitext 不信标志位。

## 执行与验收

1. **查链入与连带影响**：用 `page.backlinks(follow_redirects=False)` 补查经 `{{T|Name}}` 等辅助模板产生的索引链接、导航和菜单；另查信息框参数、模块、CSS 引用等源码依赖。导航源是 `Project:Wiki-navigation`，由模块读取，见 `docs/wiki-structure.md`。线上仍有入口就先处理依赖，不能删成红链。
2. **确认清单**：逐页列出候选、保留理由、需修改的入口、孤立的 `/doc`、模块、gadget 与空分类。未获准的连带项只报告。授权后按 `AGENTS.md` 的站点边界及 **wiki-access** 的账号和节流规则执行；删除前复核目标、版本和引用。管理员可 undelete，无需另存本地内容归档。
3. **删除与回读**：先确认 `site.has_right("delete")`，无权限时不要走交互挂删分支。仅对批准项用 `page.delete(summary=..., prompt=False)`。核对返回值（1 才是已删除），再以新读取的目标逐项确认不存在。遇到范围变化或失败，先对账已完成项。
4. **复核残留**：重查链入、孤儿和空分类，回读获准修改的导航与索引，确认渲染无意外红链。手工编辑指定页面显式关闭 bot/minor。长期结论归 `docs/templates.md` 或 `docs/modules.md`，未决项才进 `docs/todo.md`。
