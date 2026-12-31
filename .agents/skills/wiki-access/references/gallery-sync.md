# 图库同步回放

同步范围与保留语法见[页首与图库](../../../../docs/wiki-structure.md#页首与图库)，文件上传见[图片同步](image-sync.md)。

1. 从 zh 同步前一版源码取 en 链接，按同步时间查 en 当时的最近修订。
2. 用 `src/scripts/re0_gallery.py` 的 `merge_galleries` 对比分栏、图片顺序和受保护块。`text=None` 时查 `message`，`is_tabber` 标明是否整段替换。用 `tests/test_gallery_pipeline.py` 离线核对保存正文与下游整理，串行干跑不会传递候选稿。
3. 零差异也可能是漏识别。在内存中给 en 的真实嵌套分栏加一张图，确认同步到对应位置，保留中文栏名和本地 `<Gallery>`。另测 en 改变块数时不会整段覆盖本地图。固定输入复跑，图库和下游都不应多存一版。
4. 恢复前核对后续修订，用恢复稿验证问题不再重现，再按授权范围写入和回读。
