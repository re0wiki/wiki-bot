# 维护报告验收

报告归属与刷新条件见[维护报告与状态页](../../../../docs/maintenance-reports.md)。处理报告里的条目用 **maintenance-review**，不手改自动报告。

## 发布与回读

1. 只读采集，核对遍历是否完整并审阅清单。只授权用户子页时，不能为刷新报告而运行会改内容页的正式任务。手工维护的 `jobs` 不参与自动覆盖。
2. 独立发布时持 `src.wiki_write.wiki_write_lock`，通过 `src.reports` 的受管页接口写入。先子页后总览。
3. 用 `query_pages` 回读每个目标的 `prop="revisions", rvprop="ids|content", rvslots="main"`，按原请求名取结果（API 可能把下划线换成空格）。核对正文及新修订的父修订；相同报告复跑不得增加修订。

## 线上渲染

总览是转置页，只读自身源码不能验收。对 `User:IchiSanNi/reports` 使用 `action=parse&page=…&prop=text|templates|categories|langlinks&formatversion=2`，并与各子页对照：

- 核对实际转置的用户子页集合（含嵌套子页）和每个非空区的代表项。单页的 `noinclude` 说明、已核项、空节、真实分类或语言链接不得带入总览。
- 检查全空提示、缺页警示、只有嵌套页非空三种情况。不能用父页自身的条目数决定是否显示子页。
- 看 `parse.text` 的 HTML 结构，不依赖源码或去标签后的换行。普通段落间空一行，同组 `*` 项间用单换行。分别检查单页和总览：说明与分组标题不共用 `<p>`，同组列表不拆成多个 `<ul>`，`</noinclude>`、`__NOEDITSECTION__` 附近没有多出的 `<p><br /></p>`。

## 离线复现

同时隔离子进程与父进程的写入。仅替换 `src.jobs.run_job` 中调用的 `run` 不会阻止调度器更新 `errors`；用内存站点或同时替换 `src.reports.errors.record`。本机代理也能转发外站请求，`tests/conftest.py` 既检查实际连接地址也检查 requests 的请求目标；新解释器不继承 pytest 拦截。
