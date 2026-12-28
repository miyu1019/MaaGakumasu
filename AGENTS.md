# AGENTS.md

本文件为在本仓库工作的 AI/自动化代理提供 HIF 路线的项目上下文与协作规则。用户使用与构建细节见 `docs/hif/使用与构建.md`，各面板与功能说明见 `extensions/hif/docs/`。

## 项目定位

本仓库是 MaaGakumasu（《学園アイドルマスター》MaaFramework 自动化助手）的 Fork，聚焦 **HIF 本战培育路线**（「HIF本战」任务，内部键 `HIF本战` / `entry: ProduceHIF`、「HIF 策略」页、「HIF 战绩」页、定制前台与独立 HIF 发行包/更新器），同时保留日常任务与「偶像之路（`IdolRoad`）」。本 Fork **不做**非 HIF 培育剧本（初 / NIA / 上游 `开始培育` 及培育数据库）、HIF 预选拔、插件版汉化（`zh_CN/`）及原版支援卡识别。

目标环境为 Windows x64、MuMu 模拟器、`1280x720 (240DPI)` 基准；不再构建或发布 Linux 包。自动培育属测试性质，不要描述为稳定功能。

## 分支与发布

- `hif-dev`：开发分支，日常提交推送到这里。每日 AutoBuild（`.github/workflows/hif-autobuild.yml`，北京时间 04:00）构建该分支并更新 `autobuild` 预发布与同名标签。
- `hif-independent`：默认分支与稳定发行分支。GitHub 定时任务只从默认分支触发，因此工作流文件的改动须进入 `hif-independent`；稳定内容验证后再从 `hif-dev` 合入。
- 正式发布用 `vYYMMDD.序号` 标签（与 `hif-release.json` 的 `version` 一致，同日递增序号），由 `hif-release.yml` 构建 Windows 包。不要移动已发布的版本标签（`autobuild` 标签由 AutoBuild 工作流每日移动，不属于此列）。
- 客户端只从 GitHub 更新本 Fork 的 HIF Releases（自动检查与更新：从完整包里按文件增量下载，不可用时改下完整包）：更新渠道「正式版」跟随稳定 Release，「测试版」跟随 `autobuild` 预发布（身份只读附件 `autobuild.json`，按源码提交判断新旧，仅 Windows x64）；更新器不兼容旧版（单层布局使用 `layout_version: 2`，拒绝旧双层包），改动更新流程时不保留旧格式；不提供 Mirror 酱下载源，不跟踪官方前台或 MaaFramework。
- 本地实施不等于上传授权：推送、触发远程工作流和发布须由用户明确确认。

## 单层架构与固定输入

- **单层架构（`layout_version: 2`）**：已彻底拆除旧 `upstream/` 双层隔离壳、`upstream_commit`、`upstream-provenance.json` 与 `tools/sync_upstream.py`。`assets/` 与 `agent/` 为仓库直接维护的唯一真源，构建时直接落盘到运行包根下（`interface.json`、`resource/`、`tasks/`、`lang/`、`agent/`）；单进程 `tools/agent_entry.py` 统一注册日常、`idol_road` 与 HIF 全部回调（无 `--hif-only` 分叉）。
- `frontend/` 是已定制的 MFAAvalonia v2.17.0 源码，与 HIF 一起提交、直接编译；基线提交与归档校验记录在 `hif-release.json`。前台升级须单独评估、三方合并并单独提交。
- 固定输入：MaaFramework / maafw 5.16.1、Python 3.12.9（`requirements-hif.txt`）、.NET SDK 10；Windows 运行环境须具备 .NET Desktop Runtime 10 与 VC++ 2015–2022 x64 (v14.28+，`MSVCP140_ATOMIC_WAIT.dll`)。

## 目录职责

- `assets/`：唯一运行时资源、任务、双语与界面真源（构建时直接复制到运行包根下）：
  - `assets/interface.json`：仅暴露 `官服`（`./resource/base`）与 `DMM`（`./resource/base`、`./resource/DMM`），无 `zh_CN`、无原版更新/镜像字段；
  - `assets/resource/base/`：合并后的日常 + `IdolRoad.json` + `HIF*.json` 流水线、去重后的基础图与 `image/hif/`、OCR 模型与唯一 `model/detect/cards.onnx`（无 `choose.onnx`）；
  - `assets/tasks/`：`produce_hif.json`（已精简至 12 项局级开关，与「HIF 策略」页保持单一真源边界——培育次数/体力药/道具/跳过准备/选拔回忆/SKIP本战1&2/本战1再挑战与分数线/本战2败退处理仅归任务设置，职业强绑定的授业/SP/第3&6天/授业与支给再抽选/老师事件/二次换卡/商店开关及 `heal_reserve`/`drink_reserve` 保留 P 点数下限统一归入 `strategy_v2.json`；HIF 手牌诊断截图已改为联动「设置 → 启用保存截图 (用于调试)」并保留内部节点 `ProduceHIF__ProduceHIFDebug`）、保留日常任务与 `idol_road.json`；
  - `assets/lang/`：单层合并后的 `zh-CN.json`、`zh-Hant.json`，新增或精简选项时两种语言保持 100% 键镜像一致（由 `tools/validate.py` 校验）。
- `agent/`：日常任务与独立抽离的 `idol_road` 自定义动作/识别，与 `extensions/hif/agent/hif` 在同一 Agent 进程中注册（零回调重名）。
- `extensions/hif/agent/hif/action/`：HIF 自定义动作，按职责分模块。`produce.py` 负责导入各模块完成注册并保留导出名；`common.py` 放路径解析（`hif_resource_root()` 等）、可中断交互原语、Schema v2 投影加载与共用工具；`battle.py` 的 `ProduceCardsAuto` 由 `battle_recognition.py`、`battle_drink.py`、`battle_decision.py` 三个 mixin 组成；`drinks.py`、`deck.py`、`shop.py`、`schedule.py`、`entry_recovery.py` 分别对应饮料页、换卡删卡、相谈与定制、日程行动、日期/入口恢复与战绩落盘。`common.py` 与 `battle_decision.py` 不得导入 maa（由 `tests/test_hif_decision_standalone.py` 守护）；跨模块调用共用函数写作 `common.X` / `drinks.X`，测试用 `hif_patch` 打补丁。
- `extensions/hif/agent/hif/reco/`：HIF 自定义识别。`extensions/hif/` 根下的 `strategy_v2.py`、`hud_vision.py`、`run_history.py`、`card_scoring.py`、`card_fallback.py`、`drink_vision.py`、`drink_policy.py`、`followups.py`、`drink_keep.py`、`recovery.py` 等纯 Python（零 `maa`）辅助模块供动作模块调用。
- `extensions/hif/catalog/`：卡牌、定制、饮料目录与卡图来源清单（`hif_card_icon_sources.json` 固定 gk-img 修订与 SHA-256）。新卡更新见下文「上游卡牌更新」。
- `extensions/hif/defaults/`：唯一公开默认策略模板 `strategy_v2.json`（Schema v2，统一整数 `card_id`/`drink_id` 主键，仅含集中职业策略，其他 5 职业保持空白模板）；首次运行经 `tools/hif_app.py::initialize_defaults`（调用 `strategy_v2.ensure_strategy_v2`）安装到 `config/hif/strategy_v2.json`，已存在不覆盖；无论 `strategy_v2.json` 是否已存在，只要在 `config/hif/` 下检测到旧版 v1 配置文件均自动原样归档至 `backup/legacy_v1_<ts>/` 并写入 `config/hif/.legacy_v1_archived.json` 供前台横幅提示（不覆写已有 `strategy_v2.json`）。
- `extensions/hif/first-run/`：新运行包的首次启动模板（界面设置、不含设备信息的 HIF 实例、布局 `resource/mfa_layout.json`）。
- 运行时用户私有区：`config/`（`config/hif/strategy_v2.json` 与实例配置）、`resource/mfa_layout.json`（界面布局）、`appsettings.json` 及 `data/`（用户运行数据区，如单局战绩 `data/hif/run_history.jsonl` 与完结截图；跨更新与本地同步保留，不随 `export_settings.ps1` 打包进设置备份）。
- `frontend/MFAAvalonia/Views/Pages/Hif/`：左侧导航「HIF 策略」页（`HifStrategyView.cs` 及含「本战流程」`HifSchedulePanel.cs`（聚焦 3 张职业流派卡片，不含与任务设置重复或未接线控件）与 HUD 条件编辑器的嵌入面板，共用 `HifStrategyPanel` 基类；支持任务运行中正常修改、导入与保存，前台在点击「开始任务」的 `T=0` 瞬间锁定策略快照并经 `ProduceHIF__StrategySnapshotFlag` 透传给 Agent，后端按 `task_id` 冻结整次运行的内存配置副本，新保存策略于下次重新开始任务时生效）与独立侧栏「HIF 战绩」页（`HifHistoryView.cs`，挂机期间可实时查看/刷新）；`frontend/MFAAvalonia/Helper/Hif*.cs`：单层路径布局（`HifLayout.cs`）、Schema v2 存储与校验（`HifStrategyV2Store.cs`）、战绩读取（`HifRunHistoryStore.cs`）、出牌编排校验、模块化职业配置分享（`HifPriorityShare.cs`）与 HIF 更新服务。面板新增字段时同步 Agent 端校验和导入校验。
- `tools/`：`hif_build.py`（build/package，覆盖 SDK DLL 前先清旧 `native/*.dll` 并保留 `native/plugins/`）、`hif_verify.py`（完整单层验证）、`hif_audit.py`（发行包审计）、`validate.py`（单层图与原生加载校验）、`agent_entry.py`（统一 Agent 入口）、`sync_runtime.ps1`（本地同步运行包）、`hif_update.py` + `hif_update_runner.ps1`（含 VC++ 预检、空目录/空 `.dist-info` 清扫与 `native/plugins/`、`data/` 保护）、`sync_hif_catalog.py`（三源固定 SHA 校验/同步）与 `sync_hif_customization_catalog.py`、设置导出/导入与清理脚本；`tools/PanelQa/` 为前台原生面板验证。
- `docs/hif/`：使用与构建、发布说明（`发布说明.md` 为当前版本说明，作为正式 Release 正文）。

## 构建、验证与同步

```powershell
python -m unittest discover -s tests          # Python 回归（本机 Python 无 pytest/ruff，使用 unittest）
dotnet build frontend/MFAAvalonia/MFAAvalonia.csproj -c Release
python tools/hif_build.py build               # 新运行目录 build/MaaGakumasu-HIF，不覆盖已有目录
python tools/hif_verify.py                    # 完整验证（单层校验、Python 回归、原生面板、单层更新回滚等）
python tools/hif_build.py package             # dist/MaaGakumasu-HIF-win-x64-<version>.zip 与 .sha256
```

- 本地运行包位于相邻目录 `..\MaaGakumasu-HIF`。用户要求「同步运行包」时运行 `tools/sync_runtime.ps1`（或根目录 `sync_runtime_同步运行包.bat`）：构建 → 验证 → 打包 → 安装，保持版本号，安装前备份配置并导回设置（`data/` 保留），完成后自动启动新版。运行包有进程在运行时脚本会拒绝安装。
- 改动 Python 决策逻辑时补充或更新 `tests/test_hif_*.py`；改动面板时确认前台编译通过，必要时运行 PanelQa。
- 游戏内效果需要 MuMu 实机长流程验证；未做实机验证时须在交付说明中明确。

## 上游卡牌更新

完整流程与历次增量记录见 `extensions/hif/docs/hif_new_card_update.md`。目录 JSON 位于 `extensions/hif/catalog/`，卡图与模板在源码仓库位于 `assets/resource/base/image/hif/`（构建运行包位于 `resource/base/image/hif/`）。用户说「更新新卡」即授权完成本地增量更新，无需先提供卡名或 ID；推送与发布仍需另行确认。

1. **查来源并固定修订**：卡牌与定制数据取 `gakumas-tools/gakumas-tools` 的 `packages/gakumas-data/csv/skill_cards.csv`、`customizations.csv`（2026-10-21 起上游不再提交 `json/`）；缩略图取 `gakumas-tools/gk-img` 的 `docs/skill_cards/icons/`；定制上限交叉核对可选取 `vertesan/gakumasu-diff` 的 `ProduceCustomizeItem.yaml`。当前固定修订记录在 `tools/sync_hif_customization_catalog.py`（`REVISION`）、`tools/sync_hif_catalog.py` 与 `extensions/hif/catalog/hif_card_icon_sources.json`（`revision`）。用上游最新提交的完整 40 位 SHA 取数据，不依赖浮动的 `master`/`main`。
2. **比对增量**：可用 `python tools/sync_hif_catalog.py --skill-cards <csv> --customizations <csv> [--customize-item-yaml <yaml>]` 离线比对新卡、改名与字段差异；区分强化卡、无强化版 LR 卡和不可定制卡。上游仍为预览数据或缺同 ID 图的卡暂不加入，在文档中记录待补。
3. **更新目录**：
   - `hif_target_card_catalog.json`：卡库可加入的强化卡与无强化版 LR 卡（按 `id` 升序），核对 `rarity`、`type`、`sourceType`、`plan`、`id`（前台卡库按这些字段筛选和排序，不能留空）。
   - `hif_priority_card_catalog.json` 与 `hif_priority_card_images.json`：同名键、去掉末尾 `+` 的完整卡名 OCR 词、准确卡牌 ID；`template` 字段留空（战斗手牌识别已改用卡名 OCR 与详情补认，不再制作或读取手牌图片模板），并用 `--report-ocr-conflicts` 检查 OCR 前缀冲突。
   - `hif_customization_catalog.json`：只收录有定制项目的强化卡（按 `id` 升序）。新卡条目按上游 `customizations.csv` 手工加入；随后更新 `REVISION` 并运行 `python tools/sync_hif_customization_catalog.py`（或 `tools/sync_hif_catalog.py --sync-maxima`）写入逐项 `max`。
   - 修正已收录卡的名称时，在 `hif_card_renames.json` 登记「旧名 → 正式名」，供目录查名与历史兼容路径解析（Schema v2 个人配置已统一采用整数 `card_id`/`drink_id` 主键，不受卡名修正影响）。
4. **卡图**：优先同 ID 无后缀 `icons/<id>.webp`，不存在时才用 `<id>_8.webp`，不用其他人物变体或 `details/` 图；本地存为 `assets/resource/base/image/hif/hif_card_icons/<id>.webp`，在 `hif_card_icon_sources.json` 记录源文件名与 SHA-256。提升图源修订前核对原有本地图与新修订逐字节一致；使用 `_8` 的卡更新到 `extensions/hif/docs/hif_icons_without_plain_source.md`。
5. **不动个人配置**：`defaults/strategy_v2.json` 与用户 `config/hif/strategy_v2.json` 中的职业策略保持原样，新卡由用户在「卡库」中自行加入。Schema v2 以稳定整数 `card_id`/`drink_id` 为存储主键，卡名修正不再影响已保存策略。
6. **验证与记录**：运行 `python tools/sync_hif_catalog.py --check`、`tests/test_hif_card_catalogs.py`、`tests/test_hif_customization_catalog.py`、`git diff --check` 及完整验证；在 `hif_new_card_update.md` 追加本次增量（修订、新卡表、目录数量、OCR 冲突、待补卡），同步更新 `hif_native_priority_panel.md`、`hif_custom_card_panel.md` 中的目录数量与修订。交付时说明新卡识别与定制菜单尚待 MuMu 实机验证。

## 协作规则

- 不得提交个人实例、连接信息、密钥、日志、截图、备份或非集中职业的个人策略；不提交嵌套 Git 仓库、构建产物（`build/`、`dist/`）或二进制（卡图 webp 与必要模型等资源除外）。
- 不要回退用户已有修改；工作区有不相关改动时保持原样，提交时按主题拆分。
- 不要在未确认时调整发布、安装、更新器、依赖固定版本或许可证/免责声明。
- 修改 JSON 与流水线时保持原有排序、缩进和注释风格，不做无关格式化。Python 遵循 `pyproject.toml` 的 Ruff 配置（`py312`，行宽 144）。
- 用户可见文案用中文，游戏内名称保留日文原名；HIF 战斗职业为 好调、集中、好印象、元気、全力、強気，全力与強気有当前指针状态（全力/強気/温存）。
- 新增识别模板或卡图须说明来源与分辨率；卡图来源固定到具体上游提交，不依赖浮动分支。
- 排查运行问题时优先查看运行包的 `debug/` 日志、模拟器类型、分辨率、游戏版本与 HIF 版本（`hif-build-info.json`）。
- 需要联网查询 MaaFramework、MFAAvalonia、Gakumas Tools 等外部信息时优先官方来源，并在回复中注明。
