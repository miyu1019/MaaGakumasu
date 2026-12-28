# HIF 本战左侧 Buff 绿幕模板说明

本目录存放 HIF 惰性 HUD 观测使用的 9 张左侧 Buff 绿幕模板（`56×56` PNG，`green_mask=true`、`method=10001`）：8 张对应 6 个可配置 Buff 指标，`concentration_effect.png` 仅用于 `value_family: concentration` 互斥消歧。模板取自上游 `MaaGakumasu` 提交 `fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d` 的 `assets/resource/base/image/produce/buffs/`，基准分辨率为竖屏 `720×1280`（MuMu `1280×720 240DPI`）。模板与坐标源自上游基线，HIF 惰性采样与条件引擎尚待 MuMu 实机长流程验证（重点核对 7 个非 `good_impression` 模板的 `digits_roi_offset`）。

| 文件名 | 指标键 (`metric`) | 游戏内状态名 | 数值格式 | 阈值 | `ambiguity_margin` | `roi_offset` | `second_roi_offset` | `digits_roi_offset` | SHA-256 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `good_condition.png` | `buff:good_condition` | 好調 | `turns` | `0.94` | `0.015` | `[44, 23, 117, 45]` | `[48, 25, 113, 43]` | `[46, 25, 52, 34]` | `d0bb940f6071efcaf1d74fa67ce3c0d2d31a45302b4620f8675572a4624d4a9a` |
| `good_condition_inactive.png` | `buff:good_condition` | 好調（淡色） | `turns` | `0.94` | `0.015` | `[44, 23, 117, 45]` | `[48, 25, 113, 43]` | `[46, 25, 52, 34]` | `f76fbad20fd2d219b684fc793bd5fe67f4e03959f9f71211830c412c6d994d3e` |
| `perfect_condition.png` | `buff:great_condition` | 絶好調 | `turns` | `0.94` | `0.015` | `[44, 23, 117, 45]` | `[48, 25, 113, 43]` | `[46, 25, 52, 34]` | `5ef25b82bfeb2a33d4fbf0f40411a9b39e0188966035afa8d1c6312b6b41d50d` |
| `concentration.png` | `buff:concentration` | 集中 | `integer` | `0.94` | `0.025` | `[36, 29, 100, 42]` | `[42, 31, 94, 40]` | `[42, 33, 46, 24]` | `f8fbdbb68b539e19309334bc5ee65aaae3c3b1747efbe3714efb1855da26c0a7` |
| `concentration_effect.png` | （辅助消歧，`value_family: concentration`） | 集中効果上昇 | `percent` | `0.94` | `0.025` | `[36, 29, 125, 42]` | `[42, 31, 119, 40]` | — | `5b917b82d932cbfa957c234e0fe0d2a2888ae52203714d0458f31fef32e735d2` |
| `good_impression.png` | `buff:good_impression` | 好印象 | `integer` | `0.94` | `0.025` | `[36, 29, 100, 42]` | `[42, 31, 94, 40]` | `[42, 33, 46, 24]` | `25a10f7a5440f8819b115d927b3e1faa7614e8ad2db9445da38604607f8d3547` |
| `motivation.png` | `buff:enthusiasm` | やる気 | `integer` | `0.94` | `0.025` | `[36, 29, 100, 42]` | `[42, 31, 94, 40]` | `[42, 33, 46, 24]` | `d6ee7562195578293a5747d0ca33592038fe36f1c5ada48e26615b5c29a1c021` |
| `enthusiasm.png` | `buff:enthusiastic` | 熱意 | `integer` | `0.94` | `0.025` | `[36, 29, 100, 42]` | `[42, 31, 94, 40]` | `[42, 33, 46, 24]` | `7038c3634f8d40cafe8566615e221f9452d12d849a862727d982f182472faaa9` |
| `enthusiasm_inactive.png` | `buff:enthusiastic` | 熱意（淡色） | `integer` | `0.94` | `0.025` | `[36, 29, 100, 42]` | `[40, 31, 96, 40]` | `[42, 33, 46, 24]` | `63d4f46ff860b1d2a60e245594c89fc9023011546c9a526783d7e1fa8f586350` |
