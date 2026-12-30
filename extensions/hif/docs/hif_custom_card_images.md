# HIF 共享卡图目录约定

「HIF 策略」各前台面板与战斗视觉感知引擎统一按卡牌 ID 读取共享卡图，新卡无需在此另行登记；面板说明见 [HIF 技能卡获取与定制面板](hif_custom_card_panel.md)。

- **共享卡图路径**：源码仓库 `assets/resource/base/image/hif/hif_card_icons/<id>.webp`（运行包 `resource/base/image/hif/hif_card_icons/<id>.webp`），来源与 SHA-256 登记于 `extensions/hif/catalog/hif_card_icon_sources.json`，由 `tools/sync_hif_catalog.py --check` 与 `tests/test_hif_card_catalogs.py` 校验。
- **用途与更新**：共享卡图同时用于两处——① 前台「HIF 策略」各面板按 ID 展示卡面缩略图；② 战斗视觉感知引擎 `extensions/hif/battle_engine/gallery.py`（`LiveDeckArtGallery`）预编译通用静态卡图安全内区特征库（静态矩阵预编译**仅排除 `_8` 角色变体图**；同图碰撞组含动态合入的 L 卡组保留在矩阵内作为竞争者，在 `match()` 命中碰撞组时拦截并转 `rec.onnx` 判定），与局内活卡库、进程内 `rec.onnx` 卡名识别协同加速本战手牌匹配（旧版手牌/定制图片模板已移除，技能卡定制执行端仍采用卡名 OCR；默认「集中」主流程已通过第 6 局 MuMu `1280×720 (240DPI)` 实机全流程 0 告警通关，但自动培育仍属测试性质，其余职业与更多卡面边界的静态卡图匹配仍待更多实机复验）；更新步骤见 [新卡更新流程](hif_new_card_update.md)。
