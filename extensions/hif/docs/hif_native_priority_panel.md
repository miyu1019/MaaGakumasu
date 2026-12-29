# HIF 战斗出牌优先级与策略页说明

「HIF 策略」页与左侧独立「HIF 战绩」页在 `frontend/`（MFAAvalonia `v2.17.0`）直接维护，由 `tools/hif_build.py build` 构建单层运行包（`layout_version: 2`）。自动培育属测试性质，实际效果须在 MuMu 验证。

## 面板结构与保存

从「HIF本战」任务设置的「HIF 策略」按钮或左侧导航进入，默认打开任务所选职业，顶部可切换 6 职业（好调、集中、好印象、元気、全力、強気，不改主界面职业）；页顶「使用说明」抽屉随标签切换。页面共 7 个标签：**本战流程、出牌优先级、获取与定制、授业换出卡、出牌编排、卡库、饮料**。

- **存储与运行中可改**：全部标签共用 `config/hif/strategy_v2.json`（Schema v2，顶层 `schema_version: 2`，`professions.<职业>` 分 `schedule`/`battle`/`acquisition`/`drinks`，整数 `card_id`/`drink_id` 主键），顶部「保存」原子写入（并发修改时拒绝覆盖）。**任务运行中可正常修改、导入并保存**：点击「开始任务」的 `T=0` 锁定快照，运行中任务沿用旧快照，新策略于下次启动任务生效。
- **默认模板与归档**：`extensions/hif/defaults/strategy_v2.json` 仅预置集中策略，其余 5 职业空白，不覆盖已有文件；检测到旧版 v1 配置时自动原样归档至 `backup/legacy_v1_<时间戳>/`（不自动迁入微调），可用 `convert_legacy_config_转换旧版配置.bat` 手动迁移（先备份至 `backup/pre_convert_*`）。
- **任务边界**：培育次数、体力药、道具（`HIF.使用道具`）、跳过准备、选拔回忆、SKIP 本战 1/2、本战 1 再挑战与分数线、本战 2 败退归属「HIF本战」任务设置（`assets/tasks/produce_hif.json`，12 项按局控制）；职业流程、卡表与饮料归本页。

## 出牌优先级与未配置卡

- **卡表与兜底**：顺位 `#1、#2…` 对应基础优先级 `0、1…`（越小越优先），移出仅改当前职业。每职业固定保留「兜底优先级」，用于未单配卡及补认后仍「暂未识别」卡。
- **未配置卡偏好**（`battle.unconfigured_card_preference`）：仅调未单配卡同级顺序，可选不偏好（默认）、全场 M、全场 A、按剩余回合切换（门槛 `1～99`，剩余回合 `<=` 门槛切收尾偏好，回合未确认时不应用）；原无效 `smart` 选项已移除（旧配置与分享包导入自动归一化为默认）。
- **优先使用强化卡**：默认关；无类型偏好时未配置卡同级优先强化，有偏好时先类型后强化；同名多张优先强化版（按实际末尾 `+`/`++`/`＋` 判断，截断不猜测）。
- **有额外回合 (+N) 时不使用**（`battle.no_extra_turn_card_ids`）：左上角有待兑现 `+N` 或未确认时不进候选，转倒计时后恢复；`ProduceHIF__ProduceExtraTurnNumber` 分读储备与倒计时环，倒计时 1 结束后两帧确认 `+N` 消失且环变 `N` 才计入转入。

### 全力 / 強気保留与移动页

全力、強気可配单卡「保留页优先保留」与顶部「按优先级顺序保留」（默认开），存于 `battle.hold_priority_ordered`、`hold_priority_card_ids`：

| 来源 | 名单为空 | 找到勾选卡 | 有勾选均未找到 |
|---|---|---|---|
| 「本領発揮+」（先看详情再选） | 选第一格 | 最多选 2 张移动 | 点取消 |
| 其他出牌、未知来源、「ほっと緑茶」 | 选第一格 | 选 1 张移动 | 选第一格 |

按优先级排序开启时全扫取最靠前者，关闭时先扫到即选。编排起始卡前/后置及缺后续卡用饮选卡按后续候选顺序；其他移动页找「脚光」，否则第一格。移动页自动区分新版滚动（`y≈569`/行距 `147`，共用 `common._hif_list_scroll_shift`）与旧版（`y≈457`），选中前复核卡名。

## 出牌编排与 `策略等待`

「出牌编排」（`battle.play_sequences`）以起始卡 `source_card_id` 配置前后用饮与有序后续候选 `target_card_ids`（不可成环，无候选禁设缺后续卡用饮，空条目保存清除）。

- **起手、衔接与参数**：出起始卡前按序喝「前置」饮料再重识打出（超时解锁，本场停用前置），同回合战斗页无条件再喝「后置」（无论后续卡是否在手）；打出后衔接首张在手可用候选即完成组合并使用候选独立前/后置饮料。参数 `wait_turns`（`0～6`）、`wait_after_success`、`target_policy`（可单独出 / `reserve_first` / 仅衔接）每场重置。28 种饮料可选，缺货/超限/关闭跳过照常出牌；仅饮料面板设「只在出牌编排中使用」时独占。
- **`策略等待` 与默认集中组合**：满等待期不出非候选/非起始卡，仅在后续卡均不在手、准备空过等待前喝一轮「缺后续卡用饮」（JSON 键仍为 `drinks.waiting`；后续卡已在手时不喝，与「后置」区分），候选未到时最多连空 `wait_turns` 回合（日志 `HIF跳过回合: 策略等待`）。**缺少该饮仅跳过用饮，不自动解除等待**。默认集中内置 `国民的アイドル+ → 脚光+`（`wait_turns=3`、`reserve_first`、缺后续卡用饮 `初星黒酢`）；缺 `初星黒酢` 且 `脚光+` 沉底会连空最多 3 回合，可在「出牌编排」调小 `wait_turns` 或移除。

## HUD 条件与 Fail-Safe 约束

单卡在 `battle.card_rules`（`extensions/hif/hud_vision.py`）可配多条规则：使用限制、覆写优先级、提/降权、单场限次，显式 `gate` 三态（提权值改 `0` 仍保持提权模式，不静默变为硬门控）。单条内条件全满足（`all`）生效，多条限制任一放行；未触发回退基础优先级。

| 类别 | 可用指标 | 适用 |
|---|---|---|
| 固定仪表 | `remaining_turns`、`stamina`/`stamina_max`/`stamina_pct`、`genki`、`extra_turn`、`multiplier_pct`、`attribute` | 全 6 职业 |
| 职业仪表 | `full_power`（全力值）、`pointer_state`（当前指针：全力/強気/温存，与下回合提示分读） | 全力、強気 |
| 左侧 Buff | `buff:good_condition`（好調）、`buff:great_condition`（絶好調）、`buff:concentration`（集中）、`buff:good_impression`（好印象）、`buff:enthusiasm`（やる気）、`buff:enthusiastic`（熱意） | 全 6 职业 |

- **惰性采样与判假**：决策前静态提取引用指标，未配零开销；固定仪表读不到（`None`）判 `False`。`stamina_max` / `stamina_pct` 依赖战前采集的最大体力，中途续跑直进战斗无上限记录时保守判 `False`。
- **左侧 Buff Fail-Safe 铁律**：左侧栏可被顶出视野，严禁配置「为 0 / 不存在」判断（`== 0`、`!= 0`、`<= 0`、`< 1`、`>= 0`），疑似满格截断绝不将未检出视作 0；`集中` 与 `集中効果上昇 (%)` 互斥消歧。截断采用方案 C：`slot 6/7` 占槽、匹配框 `y+h>=680` 或扣除已确认指针框后非忽略占槽满 6 格判截断（允许 `<6` 格非目标 Buff 共存），并对未命中目标补灰区 `[0.85, 阈值)` 缺失歧义拒判。全力/強気改用 4 张 `56×56` 绿幕指针竞争（含 `stance_neutral` 蓄力二次确认且仅排除实测框，槽 0 Buff 重叠按 `IoU>=0.45` 仲裁）；另有 2 张后端内用绿幕模板（`additional_card_uses` 非侧栏、`double_card_effect_inactive` 防重放组合起点卡，不计侧栏溢出、暂未开放为面板指标）。

## 本战流程 3 卡片与换出规则

「本战流程」（`professions.<职业>.schedule`）按职业聚焦 3 张卡片：

| 卡片 | 配置内容与规则 |
|---|---|
| 授业与 SP 训练 | 第 1/2 次授业属性（Vo/Da/Vi）与流派、SP 三维顺位；授业仅日期 6/3 且三列「授業」均识别时触发。 |
| 日程行动、事件与重抽 | 第 3 天行动（休息 `rest` / 支给 `supply` / 外出 `おでかけ` `go_out`，未识别外出按钮回退休息）与第 6 天行动（休息 `rest` / 相谈 `consult`，同步 `rest_days`）、老师事件、授业/支给再抽选、二次换卡模式（`second_swap_mode`：无联动 / 优先换出首换入卡 / 相谈删本次换入卡），以及 **随机强化事件自动撤回（`revert_random_upgrade`）** 与 **随机换卡事件自动撤回（`revert_random_change`）**（均默认关闭；开启后在对应随机事件结果页出现右上角「戻す」时自动点击撤回，后者不影响授业主动换卡）。 |
| 相谈与中场定制商店 | 中场定制、低体力回血、相谈购饮、定制后购饮、满槽留饮，及 **回血保留 P 点（`heal_reserve`）**、**买饮保留 P 点（`drink_reserve`）**（`0` 不限；正数时回血要求当前 P `> heal_reserve`，买饮要求购后 `>= drink_reserve`，读不到保守跳过）。 |

- **授业换出卡**（`acquisition.swap_out_card_ids`、`swap_out_options`）：顺位即优先级（空沿原规则）。首次「名单 → 基本卡」；二次联动「首次换入卡 `a` → 名单 → 基本卡」。逐格严格匹配，点「チェンジ」确认关闭才推进。每卡默认双开「优先换出未定制」「允许换出定制」（名单顺位优先于版本；关允许则定制版跳过；未确认标记按非定制处理）。获取与定制见 [HIF 技能卡定制面板](hif_custom_card_panel.md)。
- **中间事件与防误点覆盖**：支持事件必删卡与复合「删卡+获 R 卡」（4×4 全卡组滚动扫描、复用定制保护与换出规则，兼容免二次确认直跳领卡/结果浮层；随机事件换卡按 `task_id` 与授业 `a/b` 记录隔离并兼容 `セレクトチェンジ` 转场）、通用非 `差し入れ` 领卡（优先获取 → 推荐徽标 → 兜底选卡，排除饮料/道具页）、事件强化（单选与 0～2 多选，过滤已强化与 `眠気`/トラブル卡并按策略评分）、通用事件选项（过滤灰态与 `眠気` 并处理 `体力最大` 满体力弹窗）、`戻す` 确认页禁区防误点及中间纯 TAP 过场精确处理（礼让最终评价页、拒点 `戻す` 页）。
- **中间事件模板基线与实机状态**：新增 11 张事件/外出模板（`assets/resource/base/image/produce/{cards_get,choose,choose_Da,choose_Vi,choose_Vo,choose_null,delete,strengthen,strengthen_icon,strengthen_paid_confirm}.png` 与 `produce/NIA/go_out.png`）固定源自 `upstream/main@fa3d421`（`720x1280` 基准）；上述外出识别、中间事件界面与删卡页定制徽标等参数/ROI 仍待 MuMu 实机验证。

## 饮料配置与持有上限

「饮料」（`professions.<职业>.drinks`）除领取顺位、保留、购买、禁用与本战用饮规则外，支持在每张单独设置的饮料卡片上按种配置**单饮持有上限**（可选字段 `drinks.drink_limits["<drink_id>"]`）：

- **持有上限（`max`）**：可选 `1～4` 瓶（默认「不限」省略），限制日常、相谈、定制与领饮阶段的最高持有瓶数。
- **二战前上限（`pre_battle2_max`）**：可选 `0～4` 瓶（默认「同通用上限」省略），仅在本战 1 后中场商店及二战前补充时覆盖通用上限；设为 `0 瓶（不补）` 表示一战前照常拿/买、二战前不再补（与全局禁用正交）。
- **联动与清理**：双战均关闭时两项下拉同步禁用并保留配置；关闭「单独设置」或全部重置为默认时自动移除对应条目，全空时省略 `drink_limits` 键。

## 卡库目录与修订

「卡库」默认看当前职业计划与不限（感性=好调/集中，理性=好印象/元気，非凡=全力/強気），支持多选筛选并加入各名单（出牌编排共用 `HifCardPicker`）。

- **卡库目录**：`extensions/hif/catalog/hif_target_card_catalog.json`，固定 `gakumas-tools` `782be6fbd277bfa26357496c17f2acb8f3a1e4a5`，共 **488** 张（460 强化 + 28 无强化 LR）。
- **优先级目录**：`extensions/hif/catalog/hif_priority_card_catalog.json`，含「眠気」（ID 23）共 **489** 项。战斗仅用卡名 OCR 与详情补认，不用 `template` 模板；新增卡补目录（`template` 留空）与 `hif_priority_card_images.json`，经 `tests/test_hif_card_catalogs.py` 与 `tools/sync_hif_catalog.py --check` 校验。
- **共享卡图**：`assets/resource/base/image/hif/hif_card_icons/<id>.webp` 共 **489** 张（仅展示），固定 `gk-img` `3774fc13c07fc54b71fb68ee342610cbce1117e6`（391 无后缀 + 98 `_8`，见 [缺少无后缀图的 98 张卡](hif_icons_without_plain_source.md)，清单 `hif_card_icon_sources.json`）。

## 按职业分享配置

页顶「职业配置 → 导出当前职业策略 (v2)…」保存为 **Schema v2 模块化 JSON**（`format: "MaaGakumasu-HIF-strategy-v2"`，`version: 2`，整数 ID）：必选 `battle`、`sequences`；可选 `schedule`、`acquisition`、`drinks`。不含其他职业、设备、任务选项或个人数据，卡图复用本地目录。

接收方切至对应职业，「职业配置 → 导入职业策略 (v2)…」勾选替换模块后点「保存」生效（运行中可导，下次任务生效）。职业不匹配、旧版 v1、未知/重复 ID、空条件 `hud_condition` 或违背 HUD Fail-Safe 均拒绝导入；非全力/強気的保留卡字段校验放行但在运行时忽略。
