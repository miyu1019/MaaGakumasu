# HIF 技能卡定制面板

「HIF 策略 → 获取与定制」按职业合并管理**优先获取卡**与**技能卡定制**（「スキルカードカスタマイズ」），存于 `config/hif/strategy_v2.json` 的 `professions.<职业>.acquisition`（整数 `card_id` 与定制项目 ID 主键，可随分享包 `acquisition` 模块导出导入；运行中可改，下次任务生效）。实机效果须在 MuMu 验证。

## 面板配置项

加卡统一在「卡库」选「获取与定制」点卡（可定制卡默认关优先获取，无定制卡直接开优先获取）；移出同时从两份名单删除，不动卡图与目录。

- **优先获取**（`preferred_card_ids`）：换卡与支给领卡名单；不排序，按候选出现顺序选首张命中（无定制项目的卡开关常开）。
- **换出时保护定制版**（`protect_from_swap_out`）：可定制卡默认开，防止授业换出已定制版。
- **定制目标次数**（`options`）：每项设累计目标 `0～上限`（`0` 不执行，包含已有定制，仅校单项上限）。全 0 卡留页不进执行队列。

## 执行逻辑与 P 点保留下限

`ProduceHIFCardCustomAuto` 按启动快照读取当前职业队列（最多前 6 张）；中场定制、回血、定制后购饮及保留下限开关由「本战流程」按职业控制。

- **完整卡名 OCR 匹配**：仅读标题卡名 OCR，统一空白/全半角并保留 `+` 作完整相等匹配（不用缩略图、子串或模糊匹配）。点选后须同时确认 4 个橙色选中角框、上方详情插画一致且卡名两帧一致（限时 5 秒、超时重试 1 次，未确认则跳过绝不误定制）；灰暗不可定制卡直接跳过。
- **通用格位与提交**：720×1280 下两/三项按钮位于 `y=890～990`，依次点三列中心 `(140,929)`、`(360,929)`、`(580,929)`。两帧读取「あとN回」/「カスタマイズ上限」算已有次数并按菜单顺序轮换提交；以完成提示（归一 `ヘ→へ`/`ー→一` 并校全名与 `+`）或「合計あとN回」减少确认成功。
- **余额与保留下限（`heal_reserve` / `drink_reserve`）**：定制中不逐项读价，仅名额为 0 刷新前两帧查余额，`< 40 P` 结束（刷新后余额减少才成功，否则停刷与购饮，按开关回血离店）。回血与定制后购饮分别受 `heal_reserve`、`drink_reserve` 约束：当前 P `<=` 下限、购后不足或无法读余额时保守跳过。
- **通信容错**：遇 `CONNECTING` 或通信弹窗暂停判定，每帧最多重试一次网络弹窗（不重放定制）；等待上限 30 秒，恢复后再给 10 秒确认（总上限 40 秒）。

## 249 张定制目录与固定 SHA

`extensions/hif/catalog/hif_customization_catalog.json` 收录 **249** 张可定制强化卡及其菜单顺序、项目 ID 与 `max` 上限，固定于 [Gakumas Tools](https://github.com/gakumas-tools/gakumas-tools/blob/782be6fbd277bfa26357496c17f2acb8f3a1e4a5/packages/gakumas-data/csv/customizations.csv) 修订 `782be6fbd277bfa26357496c17f2acb8f3a1e4a5`（`customizationRevision`）。用 `python tools/sync_hif_customization_catalog.py`（`--check` 仅检查）核对上限；共享卡图见 [HIF 共享卡图目录约定](hif_custom_card_images.md)。
