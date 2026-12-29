# HIF 本战 HUD 绿幕模板说明

本目录存放 HIF 本战 HUD 观测使用的 15 张 `56×56` 绿幕 PNG 模板（`green_mask=true`、`method=10001`），基准分辨率均为竖屏 `720×1280`（MuMu `1280×720 240DPI`）。模板与坐标源自上游基线，HIF 惰性采样与条件引擎尚待 MuMu 实机长流程验证（重点核对 7 个非 `good_impression` 模板的 `digits_roi_offset` 及下述新增 6 张模板）。

## 左侧 Buff 模板（9 张，来源 `upstream/main@fa3d421934fc0aa73b0018c1c5b38f0e8892ed8d`）

取自 `assets/resource/base/image/produce/buffs/`：8 张对应 6 个可配置 Buff 指标，`concentration_effect.png` 仅用于 `value_family: concentration` 互斥消歧。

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

## 指针状态与后端内用 Buff 模板（6 张，来源 `upstream/gkmsuinet-battle-strategy@f23ef94465370294e12396abdffaab99e7788744`）

取自 `assets/resource/base/image/produce/buffs/`，基准分辨率竖屏 `720×1280`（MuMu `1280×720 240DPI`），当前阶段仅用于后端视觉仲裁与内部防重放。

| 文件名 | 用途 / 状态 | 游戏内状态名 | 搜索 ROI (`720×1280`) | 数值格式 | 阈值 | `roi_offset` / `charge_reading` | `second_roi_offset` | SHA-256 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `stance_neutral.png` | 指针状态（后端内用消歧） | 通常 | `[0, 210, 84, 90]` | `integer`（仅蓄力 `charge_reading`） | `0.93` | `reading: null` / `charge: [92, 6, 65, 40]` | `charge: [97, 8, 60, 38]` | `bfb3be05b3fc4e58537066f5dd35caaa302f6b7f9088840b0b0d288adca029f9` |
| `stance_strength.png` | 指针状态（強気） | 強気 | `[0, 232, 84, 68]` | `integer` | `0.94` | `[36, 29, 40, 35]` / `charge: [92, 6, 65, 40]` | `[42, 31, 34, 33]` | `d30ec1f6d5ad34617e69db39b71dd56b4f6450a0c0f58cf5b9436732cc90f5bb` |
| `stance_preservation.png` | 指针状态（温存） | 温存 | `[0, 232, 84, 68]` | `integer` | `0.98` | `[36, 29, 40, 35]` / `charge: [92, 6, 65, 40]` | `[42, 31, 34, 33]` | `17eaa9aa70ed992371c32f44a34cc3ea268c40aa45e5522947601a7a3778f25e` |
| `stance_full_power.png` | 指针状态（全力） | 全力 | `[0, 232, 84, 68]` | `integer`（仅蓄力 `charge_reading`） | `0.94` | `reading: null` / `charge: [92, 6, 65, 40]` | `charge: [97, 8, 60, 38]` | `5aa90c5beebb4f97b6f76564da80a9ca67fc784d4fdb2d9759b3de563105978d` |
| `additional_card_uses.png` | 技能卡追加使用（非侧栏） | スキルカード使用数追加 | `[0, 720, 95, 130]` | `integer` | `0.94` | `[36, 29, 70, 42]` | `[40, 31, 66, 40]` | `06e31dc0801e14a57165f832ad24f2a7e8b9fa008c61f3e9a717c7b25d1ffe5a` |
| `double_card_effect_inactive.png` | 技能卡追加发动（后端防重放） | スキルカード追加発動 | `[0, 232, 84, 538]` | `times` | `0.94` | `[36, 29, 125, 42]` | `[40, 31, 121, 40]` | `aee6926e94eae5769f9b5097afef607ff2bceaf2e1d0ae20e1285e5f531312a4` |
