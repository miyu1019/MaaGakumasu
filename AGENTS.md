# AGENTS.md

HIF 路线 AI 协作规则。使用与构建见 `docs/hif/使用与构建.md`，面板说明见 `extensions/hif/docs/`。

## 项目定位与边界

- MaaGakumasu Fork，聚焦 **HIF 本战培育**（`HIF本战` / `entry: ProduceHIF`、「HIF 策略」与「HIF 战绩」页、定制前台、独立发行包/更新器），保留日常与 `IdolRoad`。
- **不做**：非 HIF 剧本（初 / NIA / 上游 `开始培育` 与培育库）、HIF 预选拔、插件汉化（`zh_CN/`）、原版支援卡识别。
- 目标环境：Windows x64、MuMu、`1280×720 (240DPI)` 基准；不构建 Linux 包。自动培育属测试性质，勿描述为稳定功能。

## 分支与发布

- `hif-dev`：开发分支；每日 AutoBuild（`hif-autobuild.yml`，北京时间 04:00）构建并更新 `autobuild` 预发布与标签。
- `hif-independent`：默认/稳定分支；定时任务仅从默认分支触发，工作流改动须入此分支，稳定内容验证后由 `hif-dev` 合入。
- 正式版用 `vYYMMDD.序号` 标签（同 `hif-release.json` 的 `version`），由 `hif-release.yml` 构建 Windows 包；**严禁移动已发布版本标签**（`autobuild` 除外）。
- 更新器仅从 GitHub HIF Releases 增量/回退完整包更新：「正式版」跟稳定 Release，「测试版」跟 `autobuild`（凭 `autobuild.json` 按提交判新旧，仅 Win x64）；强制 `layout_version: 2` 拒绝旧双层包，无 Mirror 酱，不跟官方前台/MaaFramework。
- **本地实施不等于上传授权**：推送、触发远程工作流与发布须用户明确确认。

## 单层架构与固定版本

- **单层架构（`layout_version: 2`）**：`assets/` 与 `agent/` 为唯一运行时真源，构建直接落盘运行包根下；`tools/agent_entry.py` 单进程注册日常、`idol_road` 与 HIF 回调，并用 `Tasker.set_log_dir("")` 关闭 Agent 冗余原生日志（Python 走 `debug/custom/*.log`）。
- `frontend/` 为定制 MFAAvalonia `v2.17.0` 同仓编译（基线见 `hif-release.json`）；升级须单独评估、三方合并并独立提交。
- 固定版本：MaaFramework / maafw `5.16.1`、Python `3.12.9`（`requirements-hif.txt`）、.NET SDK `10`；运行需 .NET Desktop Runtime `10` 与 VC++ 2015–2022 x64（`v14.28+`，`MSVCP140_ATOMIC_WAIT.dll`）。

## 目录职责与测试约束

- `assets/`：`interface.json` 仅暴露 `官服`/`DMM`（无 `zh_CN` 及原版更新/镜像）；`resource/base/` 含流水线、图片（`image/hif/`，及 `image/produce/` 下 11 张新增中间事件/外出模板，固定源自 `upstream/main@fa3d421`、`720×1280` 基准，待 MuMu 实机验证）、OCR 模型与 `cards.onnx`；`lang/` 仅保留 `zh-CN.json`（`tools/validate.py` 校验仅暴露 `zh-CN` 且拒绝残留 `zh-Hant.json`）。
- `assets/tasks/`：`produce_hif.json` 与「HIF 策略」页维持**单一真源边界**——局级开关（次数/体力药/道具/跳过/本战重试与败退等）归任务设置，职业绑定配置归 `strategy_v2.json`（含日程第 3 天 `rest`/`supply`/`go_out` 外出、随机强化/换卡自动撤回 `revert_random_upgrade`/`revert_random_change`、重抽/换卡/商店、`battle.early_deck_compression` 含插入位 `priority`/先打安全再动卡 `prioritize_safe_extra_play`/单卡排除 `exclude_card_ids`、`battle.prefer_customized`、`battle.unconfigured_card_policy` 自动分层（兼容 `"smart"` 归一）与收尾阈值 `unconfigured_card_preference.remaining_turns_lte`、`battle.card_rules` 定制/手牌条件、`battle.play_sequences.pull_source` 与源/目标定制过滤（面板下拉暂未开放）、`acquisition.swap_out_upgrade_policy`/逐卡 `upgrade_preference`、`heal_reserve`/`drink_reserve`、单饮持有上限 `drink_limits`、`drinks.battle_rules` 单回合最多 `max_uses_per_turn`/手牌条件/`min_playable_cards`/`make_hand_room` 及 `22` 项战斗条件）；诊断联动「设置 → 运行设置 → 启用保存截图 (用于调试)」（保留节点 `ProduceHIF__ProduceHIFDebug`），同步落盘手牌诊断截图（`debug/custom/hif_cards/`）与结构化战报追踪（`debug/custom/hif_battle_trace/*.jsonl`）。
- `agent/`：日常与 `idol_road` 自定义动作/识别，同进程零回调重名。
- `extensions/hif/`：
  - `agent/hif/action/`：`produce.py` 注册导出；`common.py`（`end_hold` 抗惯性滚动、`_HIF_SAFE_SCENES` 含 `ProduceHIFCloseCardDetail`、`coerce_box4` 兼容 `maa.define.Rect`、`format_card_log_label` 统一 `[定制N]`/`[定制]` 徽标、`_TASK_CUSTOM_REGISTRY_CACHE`/`_LAST_GOOD_STRATEGY_CACHE`）、`ui_ops.py`（收口非战斗 OCR 读取与多帧稳定确认点击）、`battle.py`（拆分 `battle_recognition.py`/`battle_drink.py`/`battle_decision.py` 三 mixin；`useless` 亮牌 `battle_vision.is_bright_playable_hand_card` 名字条白底救回护栏对称接入 `_hif_card_boxes`/`_hif_no_playable_hand`/`_hif_fill_occluded` 及 `battle_engine/perception.py`，待 MuMu 实机验证）及 `drinks`/`deck`/`shop`（中场 0 点击图标预筛与刷新费门禁/连续未降停刷）/`schedule`（第 3/6 天分天日志）/`entry_recovery`/`mid_events`（领卡/强化/通用选项、外出比价、满体力弹窗、防 `戻す` 确认、卡片浮层避卡点击与随机强化/换卡自动撤回）分模块。`agent/hif/reco/` 放 HIF 识别（纯只读中间事件、卡详情关闭与中间纯 TAP 过场识别器）。
  - 根下纯 Python 辅助与 `battle_engine/`：根下含 `card_semantics.py`（卡效/定制语义库加载、压缩与未配置分层打分、8 项减消耗折减与配置提示体检，零 `maa`/`cv2`/`numpy`）、`ui_vision.py`（720×1280 非战斗视觉原语、平坦过渡帧拦截、橙钮检测与 `coerce_box4`/`coerce_coords`）、`card_fallback.py`/`battle_vision.py`/`drink_vision.py`/`drink_policy.py`（未配置 `初星スペシャル青汁` 全 6 职业 `-10` 垫底）/`drink_keep.py`（接入 `ui_vision` 与 `drink_vision.match_square_drink_icon`，右白边亮度参考滑块识别、`scrollbar_geometry` 行程窗口仲裁周期峰与回弹压缩弃用滑块 Fail-Open 守卫、勾选双帧确认）等；`battle_engine/` 含 10 模块（`models.py`/`perception.py` 进程内 `cv2.dnn` 加载 `cards.onnx`+`rec.onnx`、`gallery.py` 静态/活卡特征库、`hud_fast.py` 单帧 HUD 快读、`settle.py` 3D/2D 舞台标定与青蓝再动横幅/2.5s–5.5s 顶分稳态门禁、`state_machine.py` 5 态执行器与 6 条件防误双击、`trace.py` 战报追踪、`transport.py`/`types.py`、`__init__.py`）。
  - **零 `maa` 硬约束**：`common.py`、`battle_decision.py` 及 `extensions/hif/` 根下与 `extensions/hif/battle_engine/` 纯 Python 模块**严禁导入 `maa`**，可直接依赖 `cv2`（`requirements-hif.txt` 锁定 `opencv-python==5.0.0.93`），不再要求 `cv2=None` 降级；`tests/test_hif_decision_standalone.py` 自动扫描守护 `battle_decision.py`、`extensions/hif/*.py` 与 `extensions/hif/battle_engine/**/*.py`（`common.py` 未纳入该单测扫描，须同步遵守零 `maa` 约束）；跨模块共用调用写作 `common.X` / `drinks.X`，测试用 `hif_patch` 打补丁。
  - `catalog/`：8 份目录与清单文件——卡牌/定制/饮料目录、图源清单（`hif_card_icon_sources.json` 固定 gk-img 修订与 SHA-256）及 `hif_card_semantics.json`（490 张卡 + 111 项定制语义，由固定修订 `gakumas-tools` CSV 编译）。
  - `defaults/strategy_v2.json`：唯一公开默认策略（Schema v2，整数 `card_id`/`drink_id` 主键，可选 `battle.priority_values` 支持自定义基础优先级并在等于连号 `0..N-1` 时自动省略、保存按数值稳定升序重排；仅含集中，内置 `国民的アイドル+` 手牌含 `脚光+` 防截胡提前出牌 `card_rules` 与双向 `初星黒酢` `pull_source` 衔接，余 5 职业留空）。首次运行经 `tools/hif_app.py::initialize_defaults` 落盘 `config/hif/strategy_v2.json`（不覆盖）；遇旧 v1 自动原样归档至 `backup/legacy_v1_<时间戳>/` 并写 `config/hif/.legacy_v1_archived.json` 供前台提示，**不覆写 v2、不迁入旧微调**（手动迁移走 `tools/convert_legacy_config.py` / `convert_legacy_config_转换旧版配置.bat`，无损保留旧版 `cards_priority.json` 自定义优先级数值）。
  - `first-run/`：首次启动模板（界面、无设备信息 HIF 实例、`resource/mfa_layout.json`）。
- 用户私有区：`config/`、`resource/mfa_layout.json`、`appsettings.json`、`data/`（`data/hif/run_history.jsonl` 与完结截图；跨更新/同步保留，不随 `export_settings.ps1` 导出）。
- `frontend/MFAAvalonia/`：
  - `Views/Pages/Hif/`：「HIF 策略」页（共用 `HifStrategyPanel`，各页与选项长说明收纳至 `?` 悬停浮层 `TooltipBlock` 及顶栏「使用说明」抽屉；卡库 `HifCardPicker`/`HifCardLibraryView` 采用仿官方 P図鑑 分区排序：独立常用置顶分区（可选）→ 稀有度 `L/LR→SSR→SR→R→N` → 来源分区 `培育/基本→支援→偶像固有`（烦恼卡独立置底），默认组内 `培育/基本` 按 `类型 (A→M) → 计划 (不限→感性→理性→非凡) → ID` 升序、`支援/偶像` 按 `计划 → ID` 升序（不按 A/M 拆分），切换「最新优先」后各分区内按 `ID` 降序，默认按计划+不限筛选）与「HIF 战绩」页（`HifHistoryView`，挂机实时看，支持单条/批量/全部删除与未引用截图安全清理）。支持**运行中修改保存**：点「开始任务」`T=0` 锁快照经 `ProduceHIF__StrategySnapshotFlag` 透传 Agent，后端按 `task_id` 冻结整次运行配置，新保存策略下次启动生效。
  - `Helper/Hif*.cs`：布局、v2 读写校验、战绩、编排、分享、`HifDefaultStrategyDiff`（可选内置默认策略差异合入）、更新、`HifProduceCountControl`（经 `ProduceHIF__ProduceRoundProgress` 以 `DispatcherPriority.Send` 实时 `-1`）、`HifTaskLoopGuard`（`MaaProcessor` 接入的长挂机循环/静默看门狗，豁免选拔回忆暂停）、`HifDebugVisionGuard`（`debug/vision/` 2 GiB 自动滚动清理，启动/每局完结/停机单飞触发）及 `HifLocalControlServer.cs`（默认关闭，仅显式 `--local-control`/`--local-control-port` 启动 `127.0.0.1` 环回调试控制服务并写 `config/hif/.local_control.json`）；新增面板字段须同步 Agent 与导入校验。
  - 约定：单任务选项与策略页长说明统一用标题旁 `?` 悬停浮层（`TooltipBlock`）；`InstanceConfiguration.cs` 加载旧实例自动迁移 `HIF培育` → `HIF本战` 及旧培育次数无损迁移。
- `tools/`：`hif_build.py`（覆写 SDK 前清旧 `native/*.dll` 保 `native/plugins/`；拷贝 `frontend` 排除 `*.pdb`/`*.log`，拷贝 `extensions/` 排除 `debug` 目录与 `*.log`）、`hif_verify.py`/`hif_audit.py`/`validate.py`/`hif_vision_bench.py`/`PanelQa/`（含 `AvaloniaLogGuard` 零告警门禁、`CustomRulesUiQa.cs` 及 `CrossLangVectorsQa.cs` 目录卡数断言）、`agent_entry.py`、`hif_local_control.py`（配套本机控制 CLI 与可选 stdio MCP 封装，纯标准库，**不随运行包分发**）、`convert_legacy_config.py`（旧版 v1 配置迁移）、`sync_runtime.ps1`、更新器（`hif_update.py` + `hif_update_runner.ps1`，VC++ 预检、清扫空目录/`.dist-info`、保 `native/plugins/` 与 `data/`）、目录同步与加固备份/清理脚本（`export_settings.ps1`/`import_settings.ps1` 跳过 `.local_control.json*`/`.legacy_v1_archived.json`/`.write_probe`/`*.tmp`/迁移 `.bak` 且不含 `data/`；`clear_logs.ps1` 同步清理 `hif_battle_trace/*.jsonl` 并拒绝符号链接/目录联接）。
- `docs/hif/`：使用与构建、`发布说明.md`（正式 Release 正文）。

## 构建、验证与同步

```powershell
python -m unittest discover -s tests          # Python 回归（本机无 pytest/ruff）
dotnet build frontend/MFAAvalonia/MFAAvalonia.csproj -c Release
python tools/hif_build.py build               # 输出 build/MaaGakumasu-HIF（不覆盖已有目录）
python tools/hif_verify.py                    # 完整单层验证、回归、PanelQa 与更新回滚
python tools/hif_build.py package             # 生成 dist/MaaGakumasu-HIF-win-x64-<version>.zip/.sha256
```

- 本地运行包在 `..\MaaGakumasu-HIF`；用户说「同步运行包」时跑 `tools/sync_runtime.ps1`（或 `sync_runtime_同步运行包.bat`）：构建→验证→打包→安装（保版本号、导回配置、留 `data/` 并启动；有进程运行拒绝安装）。
- 改决策补/改 `tests/test_hif_*.py`；改面板验编译并按需跑 PanelQa；未做 MuMu 实机验证须在交付说明。

## 上游卡牌更新

详规与台账见 `extensions/hif/docs/hif_new_card_update.md`。用户说「更新新卡」即授权本地增量更新（推送/发布另确认）。

1. **固定 40 位 SHA**：取 `gakumas-tools/gakumas-tools`（`packages/gakumas-data/csv/skill_cards.csv`、`customizations.csv`，无 `json/`）、`gakumas-tools/gk-img`（`docs/skill_cards/icons/`）及可选 `vertesan/gakumasu-diff`（`ProduceCustomizeItem.yaml`）；修订写于 `sync_hif_customization_catalog.py`（`REVISION`）、`sync_hif_catalog.py`（`GK_IMG_REVISION`）、`hif_card_icon_sources.json`，禁用浮动分支。
2. **比对增量**：`python tools/sync_hif_catalog.py --skill-cards <csv> --customizations <csv> [--customize-item-yaml <yaml>]`；区分强化卡、无强化版 LR 卡与不可定制卡；预览/缺图卡暂不入库并记待补。
3. **更新目录**（`extensions/hif/catalog/`）：`hif_target_card_catalog.json`（按 `id` 升序，必填 `rarity`/`type`/`sourceType`/`plan`/`id`）；`hif_priority_card_catalog.json` & `hif_priority_card_images.json`（同名键、去末尾 `+` 完整卡名 OCR 词、`template` 留空，`--report-ocr-conflicts` 查冲突）；`hif_customization_catalog.json`（仅可定制强化卡，手工新增后跑 `sync_hif_customization_catalog.py` 或 `--sync-maxima` 写 `max`）；`hif_card_semantics.json`（跑 `python tools/sync_hif_catalog.py --build-semantics --skill-cards <csv> --customizations <csv>` 或搭配 `--fetch` 重新编译并同步 `sourceRevision`）；改名记 `hif_card_renames.json`。
4. **共享卡图**：优先 `icons/<id>.webp`，缺失才用 `<id>_8.webp`（不用其他人物变体或 `details/`），存单层路径 `assets/resource/base/image/hif/hif_card_icons/<id>.webp`（运行包 `resource/base/image/hif/hif_card_icons/<id>.webp`）并记 SHA-256；提修订前核对旧图逐字节一致；`_8` 卡更新 `hif_icons_without_plain_source.md`。
5. **不动策略**：`defaults/strategy_v2.json` 与用户 `config/hif/strategy_v2.json` 保持原样。
6. **验证记录**：卡数/定制卡数变动（现 489 目标卡 / 490 优先级·图源·语义卡 / 249 定制卡 / 28 饮）须同步更新 `tools/PanelQa/CrossLangVectorsQa.cs` 及硬编码卡数单测（`test_hif_card_semantics.py`、`test_hif_strategy_v2.py`、`test_hif_battle_v2_semantics.py`、`test_hif_card_ocr_matching.py`、`test_hif_hud_engine.py`、`test_hif_vision_bench.py`）；跑 `sync_hif_catalog.py --check`（同步校验 `hif_card_semantics.json`）、`test_hif_card_catalogs.py`、`test_hif_customization_catalog.py`、`test_hif_card_semantics.py`、`git diff --check`（保持 LF 换行）与 `hif_verify.py`；更新 `hif_new_card_update.md` 台账及 `hif_native_priority_panel.md`/`hif_custom_card_panel.md` 数量与修订，注明待 MuMu 实机验证。

## 协作与排查规则

- 严禁提交个人实例、连接信息、密钥、日志、截图、备份、非集中策略、嵌套 Git、构建产物（`build/`、`dist/`）或无关二进制（卡图 webp 与必要模型除外）。
- 不回退用户修改；无关改动保持原样，按主题提交；未确认不改发布、安装、更新器、固定依赖或许可证/免责声明。
- JSON/流水线与文档保持原排序、缩进、LF 换行与注释风格；Python 遵循 `pyproject.toml` Ruff（`py312`，行宽 144）。
- 用户可见文案用中文，游戏名留日文；6 职业为 好调、集中、好印象、元気、全力、強気（全力/強気含 全力/強気/温存 指针状态）；新增模板/卡图须注明固定提交与分辨率。
- 排查优先看运行包 `debug/maafw.log`、`debug/custom/*.log`、`debug/custom/hif_battle_trace/*.jsonl`、`debug/custom/hif_cards/`（后两项需开调试开关）、`logs/log-*.log`、模拟器/分辨率、游戏版本与 `hif-build-info.json`；`HIF跳过回合: 策略等待` 常见于默认集中衔接 `国民的アイドル+ → 脚光+`（已补齐双向 `pull_source` 取回起始卡，但已出起始卡且缺 `初星黒酢` 时 `wait_turns=3` 不自动解除、最多连空 3 回合），先查 `strategy_v2.json`「出牌编排」。
- 联网查外部信息优先官方来源并注明。
- 代码注释与日志保持精简克制（仅留非直观 ROI/并发/Fail-Safe 不变量注释与关键日志，不写显而易见的旁白与高频刷屏）。
