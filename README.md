<!-- markdownlint-disable MD033 MD041 -->

<p align="center">
  <img alt="LOGO" src="./logo.png" width="160" height="160" />
</p>

<div align="center">

# MaaGakumasu-HIF

**学園アイドルマスター** HIF 培育自动化助手，基于 [MaaGakumasu](https://github.com/SuperWaterGod/MaaGakumasu) 与 [MaaFramework](https://github.com/MaaXYZ/MaaFramework)。

[下载正式版](https://github.com/miyu1019/MaaGakumasu/releases/latest) · [AutoBuild 测试版](https://github.com/miyu1019/MaaGakumasu/releases/tag/autobuild) · [使用与构建](docs/hif/使用与构建.md) · [当前版本说明](docs/hif/发布说明.md)

</div>

> [!IMPORTANT]
> 本 Fork 只维护 **HIF 培育路线**。自动培育仍处于测试阶段，可能因弹窗、识别失败或游戏界面更新而卡住，请在可随时接管的情况下使用。

## 功能

- **「HIF本战」任务**：固定本战，沿用游戏中已选偶像，无需选择偶像、剧本或难度；任务面板精简保留 12 项按局控制开关（培育次数、体力药、培育道具、跳过准备阶段、三态选拔回忆手动更换、角色职业、策略面板快捷入口、SKIP本战1/2、本战1再挑战与重开分数线、本战2败退处理），上述按局项统一归属任务设置、不与策略页重复；HIF 手牌诊断截图改为联动「设置 → 启用保存截图 (用于调试)」。
- **HIF 策略页**（左侧导航，统一保存至 `config/hif/strategy_v2.json`，整数 `card_id`/`drink_id` 主键；任务运行中亦可正常修改、导入并保存，当前运行中任务沿用启动时配置，新配置在下次重新开始任务时生效）：
  - **本战流程**：聚焦 3 张职业流派卡片（授业与 SP 训练 / 日程行动、重抽与二次换卡 / 相谈与中场定制商店），按职业配置授业属性与卡类别、SP 优先顺位、第 3/6 天行动、授业/支给再抽选、老师事件、二次换卡、饮料满槽按优先级留饮、相谈与中场商店/回血/定制开关及回血/买饮保留 P 点数下限（`heal_reserve`/`drink_reserve`）；切换职业自动联动全套日程与战斗策略；
  - **出牌优先级**：按职业设置战斗出牌顺序、按需惰性 HUD 条件规则（含左侧 Buff Fail-Safe 守护）、未配置卡偏好与保留卡；
  - **获取与定制**：授业换入、支给领卡时优先获取的卡，以及技能卡定制项目与目标次数；
  - **授业换出卡**：授业换卡时优先换出的卡与保护规则；
  - **出牌编排**：起始卡打出前后用饮，并按顺序衔接后续卡（支持 HUD 条件触发）；
  - **卡库**：按职业筛选全部卡牌，点卡加入或移出各名单；
  - **饮料**：领取顺序、购买范围、一/二战使用限制与 HUD 条件时机。
- **HIF 战绩页**（左侧独立导航，挂机期间可实时刷新）：自动零点击采集每局本战得分、评级、胜负结局与紧凑事件流水至 `data/hif/run_history.jsonl`，支持多维筛选、KPI 汇总、完结截图直达与 CSV/JSON 导出。
- **职业配置分享**：以 Schema v2 模块化 JSON 导出、导入单个职业的策略（必选出牌与编排，可选本战流程、获取与定制、饮料），详见[按职业分享配置](extensions/hif/docs/hif_native_priority_panel.md#按职业分享配置)。
- **更新与备份**：应用内检查本 Fork 的 Releases，只下载变化的文件（必要时下载完整包）并安装，失败自动回滚；附带一键导出、导入设置脚本。

战斗职业：好调、集中、好印象、元気、全力、強気。发行包只预置「集中」策略，其他职业为空白模板，可在策略页中自行配置。

## 运行环境

| 项目 | 说明 |
| --- | --- |
| 系统 | Windows x64 |
| 模拟器 | MuMu 模拟器，分辨率 `1280x720 (240DPI)` |
| 游戏版本 | 官服已在 MuMu 完成育成测试；DMM 尚未完整验证；不支持插件版汉化 |
| 运行库 | 若无法启动，请安装 [VC++ 2015–2022 (x64, v14.28+) 可再发行程序包](https://aka.ms/vs/17/release/vc_redist.x64.exe) 与 [.NET 桌面运行时 10](https://dotnet.microsoft.com/zh-cn/download/dotnet/10.0) |

## 快速开始

1. 从 [Releases](https://github.com/miyu1019/MaaGakumasu/releases/latest) 下载 `MaaGakumasu-HIF-win-x64-<版本>.zip`（可用同名 `.sha256` 校验），解压到新目录。
2. 运行 `MaaGakumasu.exe`，连接模拟器。首次启动只有「HIF本战」任务，默认职业为「集中」、培育一次、不使用体力药。
3. 在游戏中选好偶像，并开启剧情、弹窗相关的跳过选项。
4. 按需在「HIF 策略」页调整策略并保存，检查任务选项后，让游戏停在主界面（ホーム）再启动；任务会从主界面进入培育。培育中途卡住、需要接着跑时，打开「跳过准备阶段」，在培育画面直接启动。

> [!TIP]
> 建议在自动培育时**关闭实时预览**，以减少演出横竖屏切换时截图失败对任务的干扰。

## 版本与更新

- **正式版**：标签为 `vYYMMDD.序号`，同日递增序号。
- **测试版（AutoBuild）**：每天北京时间 04:00 从 `hif-dev` 分支自动构建，仅保留最新一次通过验证的 Windows x64 包；请解压到独立目录测试。
- **应用内更新**：「设置 → 版本更新」可选择正式版或测试版渠道。更新会等待全部任务结束，备份后安装并重启；个人配置、连接、任务选项与布局保留。
- **手动升级**：退出旧版，运行 `export_settings_导出设置.bat` 备份；解压新版后运行 `import_settings_导入设置.bat` 导入。详见[一键备份与导入](docs/hif/使用与构建.md#一键备份与导入设置和个人策略)。

本客户端只从本 Fork 的 Releases 更新，不提供 Mirror 酱下载源，也不跟随原版 MaaGakumasu 更新。

## 配置文件与用户数据

- 个人策略：`config/hif/strategy_v2.json`（Schema v2 统一策略，按职业保存，策略页与脚本共用）；
- 实例、任务与连接：`config/instances/`；
- 运行数据：`data/`（含战绩记录 `data/hif/run_history.jsonl` 与完结截图；应用内更新与本地同步保留，不随设置导出脚本打包）。

唯一公开默认模板 `extensions/hif/defaults/strategy_v2.json` 只在文件不存在时初始化，不会覆盖已有配置。首次升级或导入旧备份时，无论 `strategy_v2.json` 是否已存在，只要检测到旧版 v1 策略文件（如 `cards_priority.json`、`hif_drink_profiles.json`、`hif_custom_card_selection.json`），都会自动原样归档至 `backup/legacy_v1_<时间戳>/` 并在「HIF 策略」页顶部展示归档路径提示，绝不静默丢弃旧配置，也不会覆写已有的 `strategy_v2.json`。

## 问题反馈

请在 [Issues](https://github.com/miyu1019/MaaGakumasu/issues) 中附上：

- `debug/` 下的日志（如 `maa.log`）及出问题时的截图；
- `hif-build-info.json` 中的 HIF 版本；
- 模拟器类型、分辨率与游戏版本（官服 / DMM）。

日志可用 `clear_logs_清除日志.bat` 清理。

## 从源码构建

需要 Windows x64、Git、Python 3.12.9 与 .NET SDK 10。

```powershell
python tools/hif_build.py build      # 生成运行目录 build/MaaGakumasu-HIF
python tools/hif_verify.py           # 完整验证
python tools/hif_build.py package    # 打包到 dist/
```

固定版本：单层布局 `layout_version: 2`、MaaFramework 5.16.1、MFAAvalonia v2.17.0（定制源码位于 `frontend/`）、Python 3.12.9。前台升级与发布流程见[使用与构建](docs/hif/使用与构建.md)。

| 目录 | 内容 |
| --- | --- |
| `assets/` | 单层资源与任务真源（`interface.json`、日常/`IdolRoad`/HIF 流水线与图片、唯一 `cards.onnx`、中繁双语） |
| `agent/` | 日常任务与独立 `idol_road` 自定义回调（与 HIF 同进程注册） |
| `extensions/hif/` | HIF 动作与识别、纯 Python 引擎、卡牌目录、默认策略与首次启动模板 |
| `frontend/` | 定制的 MFAAvalonia v2.17.0（Avalonia 12.2）前台，含「HIF 策略」与「HIF 战绩」页 |
| `tools/`、`tests/` | 构建、单层校验、更新器、三源目录同步工具；回归测试 |

## 文档

- [使用与构建](docs/hif/使用与构建.md)
- [出牌优先级、授业换出卡、出牌编排与卡库](extensions/hif/docs/hif_native_priority_panel.md)
- [获取与定制（技能卡定制）](extensions/hif/docs/hif_custom_card_panel.md)
- [饮料](extensions/hif/docs/hif_drink_panel.md)
- [新卡更新流程](extensions/hif/docs/hif_new_card_update.md)

## 与上游的关系

本项目 Fork 自 [SuperWaterGod/MaaGakumasu](https://github.com/SuperWaterGod/MaaGakumasu)，聚焦 HIF 本战培育路线，并保留常用日常任务与「偶像之路（`IdolRoad`）」。本 Fork 不包含初/NIA 培育、插件版汉化及原版支援卡识别；如需这些功能请使用原版。原版的下载、交流群与 Mirror 酱渠道均不对应本 Fork。

## 免责声明

本软件开源、免费，仅供学习交流，请勿用于商业用途；本项目只提供自动化脚本，不提供任何游戏资源。若有商家使用本软件代练收费，相关费用、问题及后果与本软件无关。

**使用过程中可能出现意想不到的问题。因软件漏洞、理解歧义或异常操作导致的账号问题，开发者不承担任何责任，请自行尝试运行效果后谨慎使用。**

## 许可证

[AGPL-3.0](LICENSE)

## 鸣谢

- [MaaGakumasu](https://github.com/SuperWaterGod/MaaGakumasu) 原作者及[全体贡献者](https://github.com/SuperWaterGod/MaaGakumasu/graphs/contributors)
- [MaaFramework](https://github.com/MaaXYZ/MaaFramework)：自动化框架
- [MFAAvalonia](https://github.com/MaaXYZ/MFAAvalonia)：前台界面
- [Gakumas Tools](https://github.com/gakumas-tools)：卡牌、定制数据与卡图来源
