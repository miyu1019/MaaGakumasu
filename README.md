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

- **「HIF本战」**：沿用游戏内已选偶像，按局控制次数、体力药/道具、跳过准备、选拔回忆、职业、SKIP 与再挑战/败退处理（悬停 `?` 看说明）。
- **「HIF 策略」页**：按职业保存至 `config/hif/strategy_v2.json`（流程/出牌/定制/换出/编排/卡库/饮料与 HUD 条件），支持[按职业分享配置](extensions/hif/docs/hif_native_priority_panel.md#按职业分享配置)；运行中可改，下次启动生效。仅预置「集中」（含 `国民的アイドル+ → 脚光+` 等待，缺 `初星黒酢` 最多空过 3 回合，可在「出牌编排」调小或移除）。
- **「HIF 战绩」页**：记录得分、评级、结局与截图至 `data/hif/run_history.jsonl`，挂机期间可实时刷新与导出 CSV/JSON。
- **日常与偶像之路**：保留常用日常、商店兑换与 `IdolRoad`。
- **更新与备份**：应用内增量更新（失败回滚）、一键备份/导入设置脚本与旧版配置转换脚本。

## 运行环境

- Windows x64 + MuMu `1280x720 (240DPI)`；官服已测试，DMM 未完整验证，不支持汉化插件。
- 运行库：[VC++ 2015–2022 (x64, v14.28+)](https://aka.ms/vs/17/release/vc_redist.x64.exe)、[.NET 桌面运行时 10](https://dotnet.microsoft.com/zh-cn/download/dotnet/10.0)。

## 快速开始

1. 从 [Releases](https://github.com/miyu1019/MaaGakumasu/releases/latest) 下载 `MaaGakumasu-HIF-win-x64-<版本>.zip` 解压到新目录。
2. 启动 `MaaGakumasu.exe` 连接模拟器，选好偶像并开启跳过剧情/弹窗，建议**关闭实时预览**。
3. 在「HIF 策略」页保存配置，回到主界面启动「HIF本战」；续跑勾选「跳过准备阶段」在培育画面启动。

## 更新与配置

- **更新**：「设置 → 更新设置」可切「正式版」（`vYYMMDD.序号`）或「测试版 (AutoBuild)」，仅从本 Fork 更新。旧双层版请解压完整包后用 `export_settings_导出设置.bat` / `import_settings_导入设置.bat` 迁移（见[一键备份与导入](docs/hif/使用与构建.md#一键备份与导入设置和个人策略)）。
- **数据**：策略存 `config/hif/strategy_v2.json`，实例存 `config/instances/`，战绩存 `data/`（更新保留，备份不打包）。旧 v1 策略自动原样归档至 `backup/legacy_v1_<时间戳>/`，**不自动迁入个人微调**。如需迁移旧配置，可退出前台后运行 `convert_legacy_config_转换旧版配置.bat`（支持旧目录、`maa-settings-*.zip`、`backup/legacy_v1_*` 或单职业分享 JSON，写入前自动备份至 `backup/pre_convert_*`，详见[旧版配置转换](docs/hif/使用与构建.md#旧版配置转换)）。

## 问题反馈

在 [Issues](https://github.com/miyu1019/MaaGakumasu/issues) 附上 `debug/maafw.log`、`debug/custom/*.log`、`logs/log-*.log`、截图、`hif-build-info.json` 及模拟器/游戏版本。手牌诊断图在「设置 → 运行设置 → 启用保存截图 (用于调试)」开启；清日志用 `clear_logs_清除日志.bat`。

## 从源码构建

需 Windows x64、Git、Python 3.12.9、.NET SDK 10（`layout_version: 2`、MaaFramework 5.16.1、MFAAvalonia v2.17.0），详见[使用与构建](docs/hif/使用与构建.md)：

```powershell
python tools/hif_build.py build
python tools/hif_verify.py
python tools/hif_build.py package
```

## 文档

- [使用与构建](docs/hif/使用与构建.md) · [出牌优先级/换出/编排/卡库](extensions/hif/docs/hif_native_priority_panel.md) · [获取与定制](extensions/hif/docs/hif_custom_card_panel.md) · [饮料](extensions/hif/docs/hif_drink_panel.md) · [新卡更新](extensions/hif/docs/hif_new_card_update.md) · [战斗识别与跳过回合](extensions/hif/docs/hif_battle_card_recognition.md)

## 与上游的关系

Fork 自 [SuperWaterGod/MaaGakumasu](https://github.com/SuperWaterGod/MaaGakumasu)，聚焦 HIF 本战并保留常用日常与偶像之路，不含初/NIA、汉化插件及支援卡识别；原版下载与交流群不对应本 Fork。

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
