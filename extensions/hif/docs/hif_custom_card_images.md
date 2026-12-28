# HIF 共享卡图目录约定

「HIF 策略」各前台面板统一按卡牌 ID 读取共享卡图，新卡无需在此另行登记；面板说明见 [HIF 技能卡定制面板](hif_custom_card_panel.md)。

- **共享卡图路径**：源码仓库 `assets/resource/base/image/hif/hif_card_icons/<id>.webp`（运行包 `resource/base/image/hif/hif_card_icons/<id>.webp`），来源与 SHA-256 登记于 `extensions/hif/catalog/hif_card_icon_sources.json`，由 `tools/sync_hif_catalog.py --check` 与 `tests/test_hif_card_catalogs.py` 校验。
- **用途与更新**：共享缩略图仅用于前台展示（手牌出牌与技能卡定制执行端均采用卡名 OCR，旧版手牌/定制图片模板已移除）；更新步骤见 [新卡更新流程](hif_new_card_update.md)。
