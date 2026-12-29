# HIF 饮料面板

「HIF 策略 → 饮料」按职业管理 28 种 P 饮料的领取、购买、保留与本战使用，存于 `config/hif/strategy_v2.json` 的 `professions.<职业>.drinks`（整数 `drink_id` 主键，可随分享包 `drinks` 模块导出导入；运行中可改，下次任务生效）。出牌编排用饮在「出牌编排」配置（见 [HIF 战斗出牌优先级配置](hif_native_priority_panel.md)）。自动培育属测试性质，实际效果须在 MuMu 验证。

## 面板配置项

| 分区 | 配置与规则 |
|---|---|
| 本战通用设置 | **一战总上限**（跨种合计瓶数，默认不限）；**默认使用时机**（`default_timing`，默认剩余 4 回合，仅支持 `first_turn` / `remaining_turn` / `never`，**不含 HUD 条件**，不可选 `combo_only`）。 |
| 未配置饮料 | 控制未单独设置的饮料在一战是否使用及其单种统一上限（默认使用且不限）。 |
| 单独设置的饮料 | 顺位即领取与购买优先级（`preferred_drink_ids`）。每瓶独立设**保留**（`keep_drink_ids`）、**购买**（`shop_buy_drink_ids`，默认关）、**一战/二战使用**（默认均开）、**一战单种上限**（`-1` 不限 / `0` 不用 / `1～4` 瓶）及**单项时机**（`battle_rules`）。 |
| 其他饮料 | 可切换**禁用**（`disabled_drink_ids`，本战不用）或开启**单独设置**（开启自动移出禁用并追加末尾；关闭时同步清除保留、购买与单项规则）。 |

- **上限与场次**：一战单种与总上限同时生效，普通时机与编排共享计数，每场清零；二战仅看「二战使用」与条件，不限瓶数（场次不明时沿用一战限制）。双战均关时暂停领取、购买与本战/编排使用，保留「购买」勾选，重开即恢复。
- **单项时机**：可选跟随默认、`first_turn`、`remaining_turn`、`combo_only`（仅出牌编排使用）、`never` 或 **HUD 条件触发**（至少 1 条条件，全部满足触发，复用 Fail-Safe 约束）。单瓶调整一/二战或限瓶时经 `follow_default` 保持跟随默认；纯默认「单独设置」饮料即使剪枝不落 `battle_rules` 仍按已配置计，不回退「未配置饮料」一战限制。

## 本战 4 槽识别与用饮时机

本战按剩余回合精确相等（错过不补喝，5 级 OCR 见 [HIF 战斗卡牌识别](hif_battle_card_recognition.md)）或 HUD 条件触发（按 `(rollover_epoch, turn, rule_id)` 去重，额外回合段不撞键）；其中定时「剩 1 回合」会等待至无待兑现 `+N` 额外回合时触发（若需在带 `+N` 的伪剩 1 回合使用，请改用 HUD 条件 `remaining_turns == 1` + `extra_turn >= 1`）。同回合从左到右扫描，面板顺位仅管领取与购买。

1. **空杯反证与弱槽补强**：汇总 4 固定物理槽多帧状态，用 `drink_empty_slot.png`（`ProduceHIF__ProduceDrinkEmptySlot`）反证空槽（0 瓶直接跳过免点击）；弱命中且无空杯（`weak` 槽）由 `drink_vision` 直查瓶身达标才升格。
2. **零点击非目标预筛**：展开前调用 `extensions/hif/drink_vision.py`（圆环稀有度分桶、5 组高相似碰撞对门禁、青汁暗罐保护与罐身「青汁」OCR 兜底），高置信命中非目标且拉开安全分差才跳过。凡本轮存在视觉预筛跳过（`any_visual_skipped`），**严禁**写入本场缺少名单（`_drink_absent_names`）。
3. **详情 OCR 终核与执行**：其余槽位依次展开，确认底部「使う／キャンセル」稳定后，在 `[20,560,680,430]` 定位「Pドリンク」标题并取下方 50～110 px 名称行严格匹配目录。**点「使う」前强制详情 OCR 终核**，未知不用；到期直接点「使う」，确认瓶数少 1 且补位稳定后继续（进选卡页则等返回稳定再校验）。取消连两帧未关则观察最多 10 秒补点一次。

## 领取、所持上限与商店买饮

- **普通领取与满栏舍弃**：读完 3 候选按顺位选最高未禁用项（无命中选首个可确认未禁用项，全不可确认则拒领）。满 4 瓶且待领有目标时逐瓶读手持，**仅保护开启「购买」且未禁用（非双战全关）的饮料**，舍弃非保护中最低优先级一瓶（禁用 < 名单外 < 名单内，同级取最右）；全受保护或无目标拒领。详情与废弃确认须三帧稳定。
- **勾选式所持上限页**：由「本战流程 → 饮料满槽按优先级留饮」（`schedule.custom_shop.keep_drink_by_priority`，默认关）控制。关闭时保留已选，按手持→收到顺序补缺不读名；开启时全扫（含短距滚动），按「保留」（`keep_drink_ids`，为空回退 `preferred_drink_ids`）重选（名单内 > 名单外 > 禁用，同级优先手持），先用方形图标模板初筛（含碰撞对门禁与青汁 OCR），有歧义点 `i` 读详情 OCR。剩选 0、三帧稳定且集合一致点「残す」；点击后等 `>=1.5s`，遇 `CONNECTING` 最多等 30 秒，跳过领取动画（上限 12 次），重扫补点累计最多 6 次点击，连续第二页重建事务。
- **商店买饮与 `drink_reserve`**：相谈比下排 4 格、定制后比右下 2 格，仅买开启「购买」且未双战禁用项，并受「本战流程」对应开关控制。确认选中橙框后仅 OCR 详情名（`[190,170,470,50]`），自动读余额（支持四位数/千分位）、`SALE` 右切现价与售罄状态（`交換済み`/`購入済`/`SOLD OUT`/`売り切れ`），以确认弹窗为准；定制后余额 `< 50 P` 停止。设置 **买饮保留 P 点（`drink_reserve`）** 时，当前 P `<= drink_reserve` 直接跳过，逐格与连买保证购后余额 `>= drink_reserve`，读不到余额或价格保守跳过。

## 28 瓶目录与固定 SHA

- **目录**：`extensions/hif/catalog/hif_drink_catalog.json`（**28** 瓶），固定 [Gakumas Tools](https://github.com/gakumas-tools/gakumas-tools/blob/9ff4610011feb395e363d86d7c961e4da68b6deb/packages/gakumas-data/json/p_drinks.json) 修订 `9ff4610011feb395e363d86d7c961e4da68b6deb`。
- **图标**：`assets/resource/base/image/hif/hif_drink_icons/<id>.webp`，固定 [gk-img](https://github.com/gakumas-tools/gk-img/tree/ac065b770d3d79bd8f01e179a88f613fcfbf24ae/docs/p_drinks/icons) 修订 `ac065b770d3d79bd8f01e179a88f613fcfbf24ae`，逐图 SHA-256 由 `tests/test_hif_card_catalogs.py` 校验，供前台展示及 `drink_vision` 预筛/上限页初筛。
