# HIF 本战左侧 Buff 绿幕模板来源说明

本目录存放 HIF 本战按需惰性 HUD 观测所使用的核心 6 职业左侧 Buff 绿幕图标模板（`green_mask=true`，`method=10001`）。

- **上游来源仓库**：`MaaGakumasu`（`upstream/main`）
- **固定来源提交**：`fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d`
- **上游原始路径**：`assets/resource/base/image/produce/buffs/<filename>`
- **基准分辨率**：竖屏游戏画面 `720×1280`（MuMu 模拟器 `1280×720 240DPI`），单张模板尺寸 `56×56` PNG（绿幕背景）
- **实机验证状态**：模板像素与坐标来自上游实机验证基线；HIF 惰性采样与条件策略引擎尚待集成后在 MuMu 实机做长流程回归验证。

| 文件名 | 指标键 (`metric`) | 游戏内状态名 | 数值格式 | 阈值 | `roi_offset` | `digits_roi_offset` | SHA-256 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `good_condition.png` | `buff:good_condition` | 好調 | `turns` | `0.94` | `[44, 23, 117, 45]` | `[46, 25, 52, 34]` | `d0bb940f6071efcaf1d74fa67ce3c0d2d31a45302b4620f8675572a4624d4a9a` |
| `good_condition_inactive.png` | `buff:good_condition` | 好調（淡色） | `turns` | `0.94` | `[44, 23, 117, 45]` | `[46, 25, 52, 34]` | `f76fbad20fd2d219b684fc793bd5fe67f4e03959f9f71211830c412c6d994d3e` |
| `perfect_condition.png` | `buff:great_condition` | 絶好調 | `turns` | `0.94` | `[44, 23, 117, 45]` | `[46, 25, 52, 34]` | `5ef25b82bfeb2a33d4fbf0f40411a9b39e0188966035afa8d1c6312b6b41d50d` |
| `concentration.png` | `buff:concentration` | 集中 | `integer` | `0.94` | `[36, 29, 100, 42]` | `[42, 33, 46, 24]` | `f8fbdbb68b539e19309334bc5ee65aaae3c3b1747efbe3714efb1855da26c0a7` |
| `concentration_effect.png` | （辅助消歧，`value_family: concentration`） | 集中効果上昇 | `percent` | `0.94` | `[36, 29, 125, 42]` | — | `5b917b82d932cbfa957c234e0fe0d2a2888ae52203714d0458f31fef32e735d2` |
| `good_impression.png` | `buff:good_impression` | 好印象 | `integer` | `0.94` | `[36, 29, 100, 42]` | `[42, 33, 46, 24]` | `25a10f7a5440f8819b115d927b3e1faa7614e8ad2db9445da38604607f8d3547` |
| `motivation.png` | `buff:enthusiasm` | やる気 | `integer` | `0.94` | `[36, 29, 100, 42]` | `[42, 33, 46, 24]` | `d6ee7562195578293a5747d0ca33592038fe36f1c5ada48e26615b5c29a1c021` |
| `enthusiasm.png` | `buff:enthusiastic` | 熱意 | `integer` | `0.94` | `[36, 29, 100, 42]` | `[42, 33, 46, 24]` | `7038c3634f8d40cafe8566615e221f9452d12d849a862727d982f182472faaa9` |
| `enthusiasm_inactive.png` | `buff:enthusiastic` | 熱意（淡色） | `integer` | `0.94` | `[36, 29, 100, 42]` | `[42, 33, 46, 24]` | `63d4f46ff860b1d2a60e245594c89fc9023011546c9a526783d7e1fa8f586350` |
