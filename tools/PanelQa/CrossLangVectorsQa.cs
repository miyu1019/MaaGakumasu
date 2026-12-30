using System.Globalization;
using System.Security.Cryptography;
using System.Text;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 跨语言契约向量导出与 C# 侧全量自检（零原生依赖、零 Avalonia 告警、确定性 JSON）。</summary>
internal static class CrossLangVectorsQa
{
    private const string VectorFormat = "hif-cross-lang-vectors-v1";
    private const int VectorVersion = 1;

    private static void Check(bool condition, string message)
    {
        if (!condition) throw new Exception(message);
    }

    private static string ParseOutputPath(string root, string[] args)
    {
        for (var i = 1; i < args.Length; i++)
        {
            if (args[i] is "--out" or "--output" or "--vectors-out")
            {
                if (i + 1 >= args.Length || string.IsNullOrWhiteSpace(args[i + 1]))
                    throw new ArgumentException($"Missing path value after {args[i]}");
                return Path.GetFullPath(args[i + 1]);
            }
            foreach (var prefix in new[] { "--out=", "--output=", "--vectors-out=" })
            {
                if (args[i].StartsWith(prefix, StringComparison.Ordinal))
                {
                    var val = args[i][prefix.Length..];
                    if (string.IsNullOrWhiteSpace(val))
                        throw new ArgumentException($"Missing path value after {prefix}");
                    return Path.GetFullPath(val);
                }
            }
        }
        return Path.Combine(root, "temp", "hif_cross_lang_vectors.json");
    }

    private static string CanonicalSha256(JToken token)
    {
        var raw = Encoding.UTF8.GetBytes(token.ToString(Formatting.None));
        return Convert.ToHexString(SHA256.HashData(raw)).ToLowerInvariant();
    }

    private static JArray SortedArray(IEnumerable<string> items) =>
        new(items.OrderBy(s => s, StringComparer.Ordinal));

    private static JObject BuildContractSnapshot(HifStrategyCatalog catalog)
    {
        var enumMetrics = new JObject();
        foreach (var kv in HifStrategyV2Store.FixedEnumMetrics.OrderBy(p => p.Key, StringComparer.Ordinal))
            enumMetrics[kv.Key] = SortedArray(kv.Value);

        return new JObject
        {
            ["schema_version"] = HifStrategyV2Store.SchemaVersion,
            ["professions"] = new JArray(HifStrategyV2Store.Professions),
            ["legacy_v1_filenames"] = new JArray(HifStrategyV2Store.LegacyV1Filenames),
            ["share_format"] = HifPriorityShare.Format,
            ["share_version"] = HifPriorityShare.Version,
            ["share_required_modules"] = new JArray(HifPriorityShare.RequiredModules),
            ["share_optional_modules"] = new JArray(HifPriorityShare.OptionalModules),
            ["share_all_modules"] = new JArray(HifPriorityShare.AllModules),
            ["play_sequence_policies"] = new JArray(HifPlaySequenceConfig.Policies),
            ["fixed_numeric_metrics"] = SortedArray(HifStrategyV2Store.FixedNumericMetrics),
            ["fixed_enum_metrics"] = enumMetrics,
            ["known_buff_metrics"] = SortedArray(HifStrategyV2Store.KnownBuffMetrics),
            ["numeric_ops"] = SortedArray(HifStrategyV2Store.NumericOps),
            ["enum_ops"] = SortedArray(HifStrategyV2Store.EnumOps),
            ["valid_attrs"] = SortedArray(HifStrategyV2Store.ValidAttrs),
            ["valid_categories"] = SortedArray(HifStrategyV2Store.ValidCategories),
            ["valid_day3_actions"] = SortedArray(HifStrategyV2Store.ValidDay3Actions),
            ["valid_day6_actions"] = SortedArray(HifStrategyV2Store.ValidDay6Actions),
            ["valid_second_swap_modes"] = SortedArray(HifStrategyV2Store.ValidSecondSwapModes),
            ["valid_exam2_fail_policies"] = SortedArray(HifStrategyV2Store.ValidExam2FailPolicies),
            ["valid_recall_swap_modes"] = SortedArray(HifStrategyV2Store.ValidRecallSwapModes),
            ["valid_unconfigured_policies"] = SortedArray(HifStrategyV2Store.ValidUnconfiguredPolicies),
            ["valid_drink_triggers"] = SortedArray(HifStrategyV2Store.ValidDrinkTriggers),
            ["valid_target_policies"] = SortedArray(HifStrategyV2Store.ValidTargetPolicies),
            ["catalog_counts"] = new JObject
            {
                ["cards"] = catalog.CardsById.Count,
                ["drinks"] = catalog.DrinksById.Count,
                ["customizable_cards"] = catalog.CustomOptionsByCardId.Count
            }
        };
    }

    private static JObject BuildSequence(
        string id,
        int sourceCardId,
        int[] targetCardIds,
        int waitTurns,
        bool waitAfterSuccess,
        string targetPolicy,
        int[] beforeDrinks,
        int[] afterDrinks,
        int[] waitingDrinks,
        Dictionary<int, (int[] Before, int[] After)>? perTargetDrinks,
        JArray? conditions,
        HifStrategyCatalog catalog)
    {
        var rule = HifPlaySequenceConfig.NewRule(sourceCardId, catalog);
        rule["id"] = id;
        rule["target_card_ids"] = new JArray(targetCardIds);
        rule["wait_turns"] = waitTurns;
        rule["wait_after_success"] = waitAfterSuccess;
        rule["target_policy"] = targetPolicy;
        rule["conditions"] = conditions != null ? (JArray)conditions.DeepClone() : new JArray();

        var targetsObj = new JObject();
        if (perTargetDrinks != null)
        {
            foreach (var (tid, slots) in perTargetDrinks)
            {
                targetsObj[tid.ToString(CultureInfo.InvariantCulture)] = new JObject
                {
                    ["before"] = new JArray(slots.Before),
                    ["after"] = new JArray(slots.After)
                };
            }
        }
        rule["drinks"] = new JObject
        {
            ["before"] = new JArray(beforeDrinks),
            ["after"] = new JArray(afterDrinks),
            ["waiting"] = new JArray(waitingDrinks),
            ["targets"] = targetsObj
        };
        return HifPlaySequenceConfig.Normalize(rule, catalog);
    }

    private static JObject BuildComplexStrategySeed(HifStrategyCatalog catalog, out int prunedEmptySourceId)
    {
        var doc = HifStrategyV2Store.BlankStrategyV2();
        var profs = (JObject)doc["professions"]!;

        // 1. 好调：day3_action="go_out" + rest_days 同步 + 定制多选项上限 + protect_from_swap_out 覆写 + follow_default 同步 + 多目标五槽编排
        var kouchou = (JObject)profs["好调"]!;
        kouchou["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Vo",
            ["lesson1_category"] = "好调",
            ["lesson2_attr"] = "Da",
            ["lesson2_category"] = "不限",
            ["sp_priority"] = new JArray("Vo", "Da", "Vi"),
            ["rest_days"] = new JArray(2, 3, 6),
            ["day3_action"] = "go_out",
            ["day6_action"] = "rest",
            ["teacher_event"] = true,
            ["lesson_redraw"] = true,
            ["supply_redraw"] = false,
            ["revert_random_upgrade"] = true,
            ["revert_random_change"] = false,
            ["second_swap_mode"] = "prefer_first_out",
            ["exam1_retry_threshold"] = 700000,
            ["exam2_fail_policy"] = "retry_then_continue",
            ["recall_swap_mode"] = "first",
            ["use_items"] = new JObject { ["support_point"] = true, ["note"] = false },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = true,
                ["interval_heal"] = true,
                ["consult_buy_drink"] = true,
                ["custom_end_buy_drink"] = false,
                ["keep_drink_by_priority"] = true,
                ["drink_fallback_buy"] = false,
                ["heal_reserve"] = 150,
                ["drink_reserve"] = 100
            }
        };
        kouchou["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(295, 25, 31, 27),
            ["unknown_priority"] = 10.5,
            ["unconfigured_card_policy"] = "remaining_turns",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "remaining_turns",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 4,
                ["prefer_upgraded"] = true
            },
            ["no_extra_turn_card_ids"] = new JArray(31),
            ["hold_priority_card_ids"] = new JArray(),
            ["hold_priority_ordered"] = true,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 25,
                    ["priority_boost"] = 4,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = 2,
                    ["gate"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "buff:good_condition", ["op"] = ">=", ["value"] = 3 },
                        new JObject { ["metric"] = "attribute", ["op"] = "in", ["value"] = new JArray("vocal", "dance") })
                },
                new JObject
                {
                    ["card_id"] = 27,
                    ["priority_boost"] = 0,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["gate"] = true,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 5 })
                }),
            ["play_sequences"] = new JArray(
                BuildSequence(
                    id: "seq_kouchou_spotlight",
                    sourceCardId: 295,
                    targetCardIds: [25, 31],
                    waitTurns: 2,
                    waitAfterSuccess: true,
                    targetPolicy: "combo_only",
                    beforeDrinks: [3],
                    afterDrinks: [1],
                    waitingDrinks: [21],
                    perTargetDrinks: new Dictionary<int, (int[] Before, int[] After)>
                    {
                        [25] = ([12], []),
                        [31] = ([], [14])
                    },
                    conditions: new JArray(new JObject { ["metric"] = "remaining_turns", ["op"] = ">=", ["value"] = 3 }),
                    catalog: catalog))
        };
        kouchou["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(295, 25),
            ["swap_out_card_ids"] = new JArray(25, 2),
            ["swap_out_options"] = new JObject
            {
                ["25"] = new JObject { ["prefer_uncustomized"] = false, ["allow_customized"] = true },
                ["2"] = new JObject { ["prefer_uncustomized"] = true, ["allow_customized"] = false }
            },
            ["auto_clear_trouble"] = true,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 25,
                    ["options"] = new JObject { ["65"] = 3, ["68"] = 2, ["18"] = 1 },
                    ["protect_from_swap_out"] = true
                })
        };
        kouchou["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(21, 12, 3, 14),
            ["keep_drink_ids"] = new JArray(21, 12),
            ["shop_buy_drink_ids"] = new JArray(21, 3),
            ["disabled_drink_ids"] = new JArray(19),
            ["drink_limits"] = new JObject
            {
                ["21"] = new JObject { ["max"] = 1, ["pre_battle2_max"] = JValue.CreateNull() },
                ["12"] = new JObject { ["max"] = JValue.CreateNull() }
            },
            ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = 2, ["unconfigured_max_uses"] = 1 },
            ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 5 },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_kouchou_21",
                    ["drink_id"] = 21,
                    ["trigger"] = "hud_condition",
                    ["first_battle_enabled"] = true,
                    ["second_battle_enabled"] = true,
                    ["first_battle_max_uses"] = 1,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "stamina_pct", ["op"] = "<=", ["value"] = 65.5 },
                        new JObject { ["metric"] = "buff:good_condition", ["op"] = ">=", ["value"] = 2 }),
                    ["retrieve_card_ids"] = new JArray()
                },
                new JObject
                {
                    ["id"] = "dr_kouchou_12",
                    ["drink_id"] = 12,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 4,
                    ["follow_default"] = true,
                    ["first_battle_enabled"] = true,
                    ["second_battle_enabled"] = true,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                })
        };

        // 2. 集中：day3_action="supply" + day6="consult" + 旧 smart 策略归一化 + 空编排裁剪 + 单卡用饮编排 + 双战均关饮料
        prunedEmptySourceId = 599;
        var emptySeq = HifPlaySequenceConfig.NewRule(prunedEmptySourceId, catalog);
        emptySeq["id"] = "seq_shuchu_empty_pruned";
        emptySeq["wait_turns"] = 0;

        var shuchu = (JObject)profs["集中"]!;
        shuchu["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Da",
            ["lesson1_category"] = "集中",
            ["lesson2_attr"] = "Vi",
            ["lesson2_category"] = "集中",
            ["sp_priority"] = new JArray("Da", "Vi", "Vo"),
            ["rest_days"] = new JArray(3, 6),
            ["day3_action"] = "supply",
            ["day6_action"] = "consult",
            ["teacher_event"] = false,
            ["lesson_redraw"] = false,
            ["supply_redraw"] = true,
            ["revert_random_upgrade"] = true,
            ["revert_random_change"] = true,
            ["second_swap_mode"] = "consult_delete",
            ["exam1_retry_threshold"] = 850000,
            ["exam2_fail_policy"] = "retry",
            ["recall_swap_mode"] = "always",
            ["use_items"] = new JObject { ["support_point"] = false, ["note"] = true },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = true,
                ["interval_heal"] = false,
                ["consult_buy_drink"] = true,
                ["custom_end_buy_drink"] = true,
                ["keep_drink_by_priority"] = true,
                ["drink_fallback_buy"] = true,
                ["heal_reserve"] = 80,
                ["drink_reserve"] = 120
            }
        };
        shuchu["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163, 111, 752),
            ["unknown_priority"] = 13.0,
            ["unconfigured_card_policy"] = "smart",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "none",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 3,
                ["prefer_upgraded"] = false
            },
            ["no_extra_turn_card_ids"] = new JArray(762),
            ["hold_priority_card_ids"] = new JArray(),
            ["hold_priority_ordered"] = true,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 762,
                    ["priority_boost"] = 0,
                    ["priority_override"] = 0.5,
                    ["max_uses_per_battle"] = 1,
                    ["gate"] = false,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "buff:concentration", ["op"] = ">=", ["value"] = 8 },
                        new JObject { ["metric"] = "multiplier_pct", ["op"] = ">=", ["value"] = 150 })
                }),
            ["play_sequences"] = new JArray(
                BuildSequence(
                    id: "seq_shuchu_163",
                    sourceCardId: 163,
                    targetCardIds: [762],
                    waitTurns: 3,
                    waitAfterSuccess: false,
                    targetPolicy: "reserve_first",
                    beforeDrinks: [],
                    afterDrinks: [14],
                    waitingDrinks: [22],
                    perTargetDrinks: new Dictionary<int, (int[] Before, int[] After)>
                    {
                        [762] = ([12], [])
                    },
                    conditions: new JArray(new JObject { ["metric"] = "buff:concentration", ["op"] = ">", ["value"] = 0 }),
                    catalog: catalog),
                BuildSequence(
                    id: "seq_shuchu_111_drink",
                    sourceCardId: 111,
                    targetCardIds: [],
                    waitTurns: 0,
                    waitAfterSuccess: false,
                    targetPolicy: "normal",
                    beforeDrinks: [4],
                    afterDrinks: [],
                    waitingDrinks: [],
                    perTargetDrinks: null,
                    conditions: new JArray(),
                    catalog: catalog),
                emptySeq)
        };
        shuchu["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(111, 752),
            ["swap_out_card_ids"] = new JArray(667, 111),
            ["swap_out_options"] = new JObject
            {
                ["667"] = new JObject { ["prefer_uncustomized"] = true, ["allow_customized"] = true }
            },
            ["auto_clear_trouble"] = false,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 111,
                    ["options"] = new JObject { ["28"] = 1, ["52"] = 2, ["54"] = 2 },
                    ["protect_from_swap_out"] = false
                })
        };
        shuchu["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(22, 12, 14, 4),
            ["keep_drink_ids"] = new JArray(22, 12),
            ["shop_buy_drink_ids"] = new JArray(22, 14),
            ["disabled_drink_ids"] = new JArray(19),
            ["drink_limits"] = new JObject
            {
                ["22"] = new JObject { ["max"] = 2, ["pre_battle2_max"] = 1 }
            },
            ["first_battle_policy"] = new JObject { ["enabled"] = false, ["max_uses"] = 0, ["unconfigured_max_uses"] = 0 },
            ["default_timing"] = new JObject { ["mode"] = "first_turn" },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_shuchu_22",
                    ["drink_id"] = 22,
                    ["trigger"] = "combo_only",
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray(762, 163)
                },
                new JObject
                {
                    ["id"] = "dr_shuchu_14",
                    ["drink_id"] = 14,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 6,
                    ["first_battle_enabled"] = false,
                    ["second_battle_enabled"] = false,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                })
        };

        // 3. 好印象：day3_action="rest" + day6="consult" + mental 偏好 + buff:good_impression / genki / stamina
        var kouinsho = (JObject)profs["好印象"]!;
        kouinsho["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Vi",
            ["lesson1_category"] = "不限",
            ["lesson2_attr"] = "Vo",
            ["lesson2_category"] = "好调",
            ["sp_priority"] = new JArray("Vi", "Vo", "Da"),
            ["rest_days"] = new JArray(6),
            ["day3_action"] = "rest",
            ["day6_action"] = "consult",
            ["teacher_event"] = false,
            ["lesson_redraw"] = false,
            ["supply_redraw"] = false,
            ["revert_random_upgrade"] = false,
            ["revert_random_change"] = false,
            ["second_swap_mode"] = "none",
            ["exam1_retry_threshold"] = 0,
            ["exam2_fail_policy"] = "continue",
            ["recall_swap_mode"] = "manual_first",
            ["use_items"] = new JObject { ["support_point"] = false, ["note"] = false },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = false,
                ["interval_heal"] = false,
                ["consult_buy_drink"] = false,
                ["custom_end_buy_drink"] = false,
                ["keep_drink_by_priority"] = false,
                ["drink_fallback_buy"] = false,
                ["heal_reserve"] = 0,
                ["drink_reserve"] = 0
            }
        };
        kouinsho["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(39, 41, 43),
            ["priority_values"] = new JObject
            {
                ["39"] = 0,
                ["41"] = 1.0,
                ["43"] = 2,
                ["295"] = 7
            },
            ["unknown_priority"] = 11.0,
            ["unconfigured_card_policy"] = "mental",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "mental",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 3,
                ["prefer_upgraded"] = false
            },
            ["no_extra_turn_card_ids"] = new JArray(),
            ["hold_priority_card_ids"] = new JArray(),
            ["hold_priority_ordered"] = true,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 41,
                    ["priority_boost"] = 2.5,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "buff:good_impression", ["op"] = ">=", ["value"] = 6 },
                        new JObject { ["metric"] = "genki", ["op"] = ">=", ["value"] = 0 })
                }),
            ["play_sequences"] = new JArray()
        };
        kouinsho["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(39),
            ["swap_out_card_ids"] = new JArray(2),
            ["swap_out_options"] = new JObject(),
            ["auto_clear_trouble"] = true,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 39,
                    ["options"] = new JObject { ["71"] = 3, ["7"] = 1 },
                    ["protect_from_swap_out"] = true
                })
        };
        kouinsho["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(23, 16, 5),
            ["keep_drink_ids"] = new JArray(23, 16),
            ["shop_buy_drink_ids"] = new JArray(23),
            ["disabled_drink_ids"] = new JArray(),
            ["drink_limits"] = new JObject
            {
                ["23"] = new JObject()
            },
            ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = -1, ["unconfigured_max_uses"] = -1 },
            ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 3 },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_kouinsho_23",
                    ["drink_id"] = 23,
                    ["trigger"] = "hud_condition",
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "buff:good_impression", ["op"] = ">=", ["value"] = 4 },
                        new JObject { ["metric"] = "stamina", ["op"] = ">=", ["value"] = 5 }),
                    ["retrieve_card_ids"] = new JArray()
                })
        };

        // 4. 元気：day3_action="go_out" + day6="consult" + 障碍卡 眠気(23) + 负向 priority_boost + default_timing="never"
        var genki = (JObject)profs["元気"]!;
        genki["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Vo",
            ["lesson1_category"] = "好调",
            ["lesson2_attr"] = "Da",
            ["lesson2_category"] = "集中",
            ["sp_priority"] = new JArray("Da", "Vo", "Vi"),
            ["rest_days"] = new JArray(1, 3, 6),
            ["day3_action"] = "go_out",
            ["day6_action"] = "consult",
            ["teacher_event"] = true,
            ["lesson_redraw"] = false,
            ["supply_redraw"] = false,
            ["second_swap_mode"] = "none",
            ["exam1_retry_threshold"] = 500000,
            ["exam2_fail_policy"] = "retry_then_stop",
            ["recall_swap_mode"] = "manual_every",
            ["use_items"] = new JObject { ["support_point"] = true, ["note"] = true },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = true,
                ["interval_heal"] = true,
                ["consult_buy_drink"] = false,
                ["custom_end_buy_drink"] = true,
                ["keep_drink_by_priority"] = false,
                ["drink_fallback_buy"] = false,
                ["heal_reserve"] = 200,
                ["drink_reserve"] = 50
            }
        };
        genki["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(49, 51, 71),
            ["unknown_priority"] = 12.0,
            ["unconfigured_card_policy"] = "active",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "active",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 2,
                ["prefer_upgraded"] = true
            },
            ["no_extra_turn_card_ids"] = new JArray(),
            ["hold_priority_card_ids"] = new JArray(),
            ["hold_priority_ordered"] = true,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 71,
                    ["priority_boost"] = -2,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "buff:enthusiasm", ["op"] = ">=", ["value"] = 5 },
                        new JObject { ["metric"] = "stamina_max", ["op"] = ">=", ["value"] = 30 })
                }),
            ["play_sequences"] = new JArray()
        };
        genki["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(71),
            ["swap_out_card_ids"] = new JArray(23),
            ["swap_out_options"] = new JObject(),
            ["auto_clear_trouble"] = true,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 71,
                    ["options"] = new JObject { ["59"] = 2, ["4"] = 1 },
                    ["protect_from_swap_out"] = true
                })
        };
        genki["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(24, 25, 6),
            ["keep_drink_ids"] = new JArray(24),
            ["shop_buy_drink_ids"] = new JArray(25),
            ["disabled_drink_ids"] = new JArray(2),
            ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = 4, ["unconfigured_max_uses"] = 2 },
            ["default_timing"] = new JObject { ["mode"] = "never" },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_genki_24",
                    ["drink_id"] = 24,
                    ["trigger"] = "first_turn",
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                })
        };

        // 5. 全力：hold_priority(有序) + pointer_state/full_power/extra_turn + 编排条件(pointer_state in) + 定制双卡(保护/不保护)
        var zenryoku = (JObject)profs["全力"]!;
        zenryoku["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Da",
            ["lesson1_category"] = "好调",
            ["lesson2_attr"] = "Vi",
            ["lesson2_category"] = "不限",
            ["sp_priority"] = new JArray("Vo", "Vi", "Da"),
            ["rest_days"] = new JArray(3, 6),
            ["day3_action"] = "supply",
            ["day6_action"] = "rest",
            ["teacher_event"] = false,
            ["lesson_redraw"] = true,
            ["supply_redraw"] = true,
            ["revert_random_change"] = true,
            ["second_swap_mode"] = "prefer_first_out",
            ["exam1_retry_threshold"] = 900000,
            ["exam2_fail_policy"] = "stop",
            ["recall_swap_mode"] = "skip",
            ["use_items"] = new JObject { ["support_point"] = false, ["note"] = false },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = true,
                ["interval_heal"] = false,
                ["consult_buy_drink"] = true,
                ["custom_end_buy_drink"] = false,
                ["keep_drink_by_priority"] = true,
                ["drink_fallback_buy"] = false,
                ["heal_reserve"] = 120,
                ["drink_reserve"] = 180
            }
        };
        zenryoku["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(780, 878, 754, 441, 381, 547),
            ["unknown_priority"] = 8.0,
            ["unconfigured_card_policy"] = "default",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "none",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 3,
                ["prefer_upgraded"] = false
            },
            ["no_extra_turn_card_ids"] = new JArray(780),
            ["hold_priority_card_ids"] = new JArray(547, 381),
            ["hold_priority_ordered"] = true,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 381,
                    ["priority_boost"] = 3,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "full_power" },
                        new JObject { ["metric"] = "full_power", ["op"] = ">=", ["value"] = 8 },
                        new JObject { ["metric"] = "extra_turn", ["op"] = "==", ["value"] = 0 })
                }),
            ["play_sequences"] = new JArray(
                BuildSequence(
                    id: "seq_zenryoku_441",
                    sourceCardId: 441,
                    targetCardIds: [780, 878],
                    waitTurns: 2,
                    waitAfterSuccess: false,
                    targetPolicy: "reserve_first",
                    beforeDrinks: [27],
                    afterDrinks: [],
                    waitingDrinks: [28],
                    perTargetDrinks: new Dictionary<int, (int[] Before, int[] After)>
                    {
                        [780] = ([], []),
                        [878] = ([7], [])
                    },
                    conditions: new JArray(
                        new JObject { ["metric"] = "pointer_state", ["op"] = "in", ["value"] = new JArray("strong", "preserve") }),
                    catalog: catalog))
        };
        zenryoku["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(547, 381),
            ["swap_out_card_ids"] = new JArray(2),
            ["swap_out_options"] = new JObject(),
            ["auto_clear_trouble"] = true,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 547,
                    ["options"] = new JObject { ["73"] = 3, ["43"] = 1 },
                    ["protect_from_swap_out"] = true
                },
                new JObject
                {
                    ["card_id"] = 381,
                    ["options"] = new JObject { ["65"] = 2, ["77"] = 1 },
                    ["protect_from_swap_out"] = false
                })
        };
        zenryoku["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(28, 27, 26, 7),
            ["keep_drink_ids"] = new JArray(28, 27),
            ["shop_buy_drink_ids"] = new JArray(28, 26),
            ["disabled_drink_ids"] = new JArray(8),
            ["drink_limits"] = new JObject
            {
                ["28"] = new JObject { ["pre_battle2_max"] = 0 }
            },
            ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = 3, ["unconfigured_max_uses"] = -1 },
            ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 4 },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_zenryoku_28",
                    ["drink_id"] = 28,
                    ["trigger"] = "hud_condition",
                    ["first_battle_enabled"] = false,
                    ["second_battle_enabled"] = true,
                    ["first_battle_max_uses"] = 1,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "full_power" },
                        new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 3 }),
                    ["retrieve_card_ids"] = new JArray()
                })
        };

        // 6. 強気：day3_action="go_out" + hold_priority(无序) + buff:enthusiastic/great_condition + attribute not_in + retrieve_card_ids
        var tsuyoki = (JObject)profs["強気"]!;
        tsuyoki["schedule"] = new JObject
        {
            ["lesson1_attr"] = "Vi",
            ["lesson1_category"] = "集中",
            ["lesson2_attr"] = "Vo",
            ["lesson2_category"] = "不限",
            ["sp_priority"] = new JArray("Vi", "Da", "Vo"),
            ["rest_days"] = new JArray(3, 6),
            ["day3_action"] = "go_out",
            ["day6_action"] = "rest",
            ["teacher_event"] = false,
            ["lesson_redraw"] = false,
            ["supply_redraw"] = false,
            ["second_swap_mode"] = "none",
            ["exam1_retry_threshold"] = 0,
            ["exam2_fail_policy"] = "stop",
            ["recall_swap_mode"] = "skip",
            ["use_items"] = new JObject { ["support_point"] = false, ["note"] = false },
            ["custom_shop"] = new JObject
            {
                ["enabled"] = true,
                ["interval_heal"] = false,
                ["consult_buy_drink"] = false,
                ["custom_end_buy_drink"] = false,
                ["keep_drink_by_priority"] = false,
                ["drink_fallback_buy"] = false,
                ["heal_reserve"] = 60,
                ["drink_reserve"] = 90
            }
        };
        tsuyoki["battle"] = new JObject
        {
            ["priority_card_ids"] = new JArray(381, 383, 385),
            ["priority_values"] = new JObject
            {
                ["381"] = 12.0,
                ["383"] = 0.5,
                ["385"] = 2.5,
                ["295"] = 99
            },
            ["unknown_priority"] = 9.5,
            ["unconfigured_card_policy"] = "default",
            ["unconfigured_card_preference"] = new JObject
            {
                ["mode"] = "none",
                ["early"] = "mental",
                ["late"] = "active",
                ["remaining_turns_lte"] = 3,
                ["prefer_upgraded"] = false
            },
            ["no_extra_turn_card_ids"] = new JArray(),
            ["hold_priority_card_ids"] = new JArray(385, 383),
            ["hold_priority_ordered"] = false,
            ["card_rules"] = new JArray(
                new JObject
                {
                    ["card_id"] = 383,
                    ["priority_boost"] = 0,
                    ["priority_override"] = 0,
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "pointer_state", ["op"] = "!=", ["value"] = "preserve" },
                        new JObject { ["metric"] = "buff:enthusiastic", ["op"] = ">=", ["value"] = 2 },
                        new JObject { ["metric"] = "buff:great_condition", ["op"] = ">=", ["value"] = 1 })
                }),
            ["play_sequences"] = new JArray()
        };
        tsuyoki["acquisition"] = new JObject
        {
            ["preferred_card_ids"] = new JArray(383),
            ["swap_out_card_ids"] = new JArray(2),
            ["swap_out_options"] = new JObject(),
            ["auto_clear_trouble"] = true,
            ["customizations"] = new JArray(
                new JObject
                {
                    ["card_id"] = 383,
                    ["options"] = new JObject { ["29"] = 1, ["65"] = 2, ["78"] = 3 },
                    ["protect_from_swap_out"] = true
                })
        };
        tsuyoki["drinks"] = new JObject
        {
            ["preferred_drink_ids"] = new JArray(26, 28, 7, 17),
            ["keep_drink_ids"] = new JArray(26, 28),
            ["shop_buy_drink_ids"] = new JArray(26),
            ["disabled_drink_ids"] = new JArray(19),
            ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = -1, ["unconfigured_max_uses"] = -1 },
            ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 5 },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_tsuyoki_17",
                    ["drink_id"] = 17,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 5,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "attribute", ["op"] = "not_in", ["value"] = new JArray("visual") }),
                    ["retrieve_card_ids"] = new JArray(383, 385)
                })
        };

        return doc;
    }

    private static JArray BuildShareRoundtrips(JObject complexDoc, HifStrategyCatalog catalog)
    {
        var results = new JArray();

        JObject BuildFullRoundtrip(
            string caseId,
            string profession,
            string expectedScheduleToken,
            string? expectedDrinksToken = null,
            string? expectedScheduleRevertToken = null)
        {
            var exported = HifPriorityShare.Export(complexDoc, profession, HifPriorityShare.AllModules, catalog);
            var validateErrors = HifPriorityShare.ValidateErrors(exported, profession, catalog);
            Check(validateErrors.Count == 0, $"{caseId}: export failed validation: {string.Join("; ", validateErrors)}");

            var summaries = new JObject();
            foreach (var mod in HifPriorityShare.AllModules)
            {
                var summary = HifPriorityShare.SummarizeModule(exported, mod, catalog);
                Check(!string.IsNullOrWhiteSpace(summary), $"{caseId}: empty summary for {mod}");
                summaries[mod] = summary;
            }
            var schedSummary = (string)summaries["schedule"]!;
            Check(schedSummary.Contains(expectedScheduleToken, StringComparison.Ordinal),
                $"{caseId}: schedule summary '{schedSummary}' missing '{expectedScheduleToken}'");
            if (expectedScheduleRevertToken != null)
                Check(schedSummary.EndsWith(expectedScheduleRevertToken, StringComparison.Ordinal),
                    $"{caseId}: schedule summary '{schedSummary}' missing suffix '{expectedScheduleRevertToken}'");
            else
                Check(!schedSummary.Contains("随机撤回", StringComparison.Ordinal),
                    $"{caseId}: schedule summary '{schedSummary}' unexpectedly contained '随机撤回'");
            var drinksSummary = (string)summaries["drinks"]!;
            if (expectedDrinksToken != null)
                Check(drinksSummary.Contains(expectedDrinksToken, StringComparison.Ordinal),
                    $"{caseId}: drinks summary '{drinksSummary}' missing '{expectedDrinksToken}'");
            else
                Check(!drinksSummary.Contains("持有上限", StringComparison.Ordinal),
                    $"{caseId}: drinks summary '{drinksSummary}' unexpectedly contained '持有上限'");

            var importedDoc = HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), exported, profession, HifPriorityShare.AllModules, catalog);
            var reExported = HifPriorityShare.Export(importedDoc, profession, HifPriorityShare.AllModules, catalog);
            var roundtripEqual = JToken.DeepEquals(exported, reExported);
            Check(roundtripEqual, $"{caseId}: share export -> import -> export roundtrip mismatch");

            return new JObject
            {
                ["case_id"] = caseId,
                ["profession"] = profession,
                ["modules"] = new JArray(HifPriorityShare.AllModules),
                ["package"] = exported,
                ["module_summaries"] = summaries,
                ["imported_profession"] = importedDoc["professions"]![profession]!.DeepClone(),
                ["roundtrip_equal"] = roundtripEqual
            };
        }

        results.Add(BuildFullRoundtrip("kouchou_full_go_out", "好调", "第3/6天=外出/休息", "，持有上限 1 种", "，随机撤回=强化"));
        results.Add(BuildFullRoundtrip("genki_full_go_out_consult", "元気", "第3/6天=外出/相谈"));
        results.Add(BuildFullRoundtrip("kouinsho_full_all_modules", "好印象", "第3/6天=休息/相谈"));
        results.Add(BuildFullRoundtrip("zenryoku_full_all_modules", "全力", "第3/6天=支给/休息", "，持有上限 1 种", "，随机撤回=换卡"));
        results.Add(BuildFullRoundtrip("tsuyoki_full_all_modules", "強気", "第3/6天=外出/休息"));

        // 必选模块（battle+sequences）导入隔离：未选 schedule/acquisition/drinks 保持原样
        var minPkg = HifPriorityShare.Export(complexDoc, "集中", HifPriorityShare.RequiredModules, catalog);
        Check(HifPriorityShare.ValidateErrors(minPkg, "集中", catalog).Count == 0, "shuchu_required_only_isolation: invalid share package");
        var dest = HifStrategyV2Store.BlankStrategyV2();
        dest["professions"]!["集中"]!["schedule"]!["day3_action"] = "go_out";
        dest["professions"]!["集中"]!["schedule"]!["rest_days"] = new JArray(6);
        dest["professions"]!["集中"]!["acquisition"]!["preferred_card_ids"] = new JArray(295);
        dest["professions"]!["集中"]!["drinks"]!["preferred_drink_ids"] = new JArray(3);

        var merged = HifPriorityShare.Import(dest, minPkg, "集中", HifPriorityShare.RequiredModules, catalog);
        var mergedProf = (JObject)merged["professions"]!["集中"]!;
        Check((string?)mergedProf["schedule"]!["day3_action"] == "go_out"
            && JToken.DeepEquals(mergedProf["acquisition"]!["preferred_card_ids"], new JArray(295))
            && JToken.DeepEquals(mergedProf["drinks"]!["preferred_drink_ids"], new JArray(3)),
            "shuchu_required_only_isolation: unselected modules mutated");
        var reMin = HifPriorityShare.Export(merged, "集中", HifPriorityShare.RequiredModules, catalog);
        Check(JToken.DeepEquals(minPkg, reMin), "shuchu_required_only_isolation: roundtrip mismatch");

        var minSummaries = new JObject();
        foreach (var mod in HifPriorityShare.RequiredModules)
            minSummaries[mod] = HifPriorityShare.SummarizeModule(minPkg, mod, catalog);

        results.Add(new JObject
        {
            ["case_id"] = "shuchu_required_only_isolation",
            ["profession"] = "集中",
            ["modules"] = new JArray(HifPriorityShare.RequiredModules),
            ["package"] = minPkg,
            ["module_summaries"] = minSummaries,
            ["imported_profession"] = mergedProf.DeepClone(),
            ["preserved_schedule_day3_action"] = "go_out",
            ["preserved_acquisition_preferred_card_ids"] = new JArray(295),
            ["preserved_drinks_preferred_drink_ids"] = new JArray(3),
            ["roundtrip_equal"] = true
        });

        return results;
    }

    private static JArray BuildNormalizationCases(HifStrategyCatalog catalog)
    {
        var cases = new JArray();

        void AddRestCase(string caseId, string day3, string day6, int[] inputRestDays, int[] expectedRestDays)
        {
            var input = new JObject
            {
                ["day3_action"] = day3,
                ["day6_action"] = day6,
                ["rest_days"] = new JArray(inputRestDays)
            };
            var normalized = (JObject)input.DeepClone();
            HifStrategyV2Store.SyncScheduleRestDays(normalized);
            Check(JToken.DeepEquals(normalized["rest_days"], new JArray(expectedRestDays)),
                $"{caseId}: unexpected synced rest_days={normalized["rest_days"]}");
            cases.Add(new JObject
            {
                ["case_id"] = caseId,
                ["kind"] = "schedule_rest_days",
                ["input"] = input,
                ["normalized"] = normalized
            });
        }

        AddRestCase("sync_rest_days_go_out", "go_out", "rest", [2, 3, 6], [2, 6]);
        AddRestCase("sync_rest_days_supply_consult", "supply", "consult", [1, 3, 6], [1]);
        AddRestCase("sync_rest_days_restore_rest", "rest", "rest", [2], [2, 3, 6]);

        // HifPlaySequenceConfig.Normalize：越界 wait_turns / 非法 target_policy / 自环目标卡规范化
        var rawSeq = new JObject
        {
            ["id"] = "seq_norm_bounds",
            ["source_card_id"] = 163,
            ["target_card_ids"] = new JArray(163, 762, 762),
            ["wait_turns"] = 99,
            ["wait_after_success"] = "invalid",
            ["target_policy"] = "bogus_policy",
            ["drinks"] = new JObject
            {
                ["before"] = new JArray(3),
                ["waiting"] = new JArray(22),
                ["targets"] = new JObject
                {
                    ["762"] = new JObject { ["before"] = new JArray(12) },
                    ["999"] = new JObject { ["before"] = new JArray(1) }
                }
            }
        };
        var normSeq = HifPlaySequenceConfig.Normalize((JObject)rawSeq.DeepClone(), catalog);
        Check((int?)normSeq["wait_turns"] == 3
            && (bool?)normSeq["wait_after_success"] == false
            && (string?)normSeq["target_policy"] == "normal"
            && JToken.DeepEquals(normSeq["target_card_ids"], new JArray(762))
            && ((JObject)normSeq["drinks"]!["targets"]!).Property("999") == null
            && HifStrategyV2Store.ValidatePlaySequences(new JArray(normSeq), catalog).Count == 0,
            "sequence_normalize_bounds_and_self_target failed C# normalization");
        cases.Add(new JObject
        {
            ["case_id"] = "sequence_normalize_bounds_and_self_target",
            ["kind"] = "play_sequence",
            ["input"] = rawSeq,
            ["normalized"] = normSeq
        });

        // SyncFollowDefaultDrinkRules：follow_default=true 同步 default_timing
        var rawDrinks = new JObject
        {
            ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 2 },
            ["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_follow_12",
                    ["drink_id"] = 12,
                    ["trigger"] = "first_turn",
                    ["follow_default"] = true,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                })
        };
        var normDrinks = (JObject)rawDrinks.DeepClone();
        HifStrategyV2Store.SyncFollowDefaultDrinkRules(normDrinks);
        var syncedRule = (JObject)normDrinks["battle_rules"]![0]!;
        Check((string?)syncedRule["trigger"] == "remaining_turn" && (int?)syncedRule["turn"] == 2,
            "follow_default_drink_sync failed");
        cases.Add(new JObject
        {
            ["case_id"] = "follow_default_drink_sync",
            ["kind"] = "drinks_follow_default",
            ["input"] = rawDrinks,
            ["normalized"] = normDrinks
        });

        // 旧版 "smart" 策略在分享导出与导入均自动归一为 "default"
        var smartDoc = HifStrategyV2Store.BlankStrategyV2();
        smartDoc["professions"]!["集中"]!["battle"]!["unconfigured_card_policy"] = "smart";
        var smartPkg = HifPriorityShare.Export(smartDoc, "集中", HifPriorityShare.RequiredModules, catalog);
        Check((string?)smartPkg["data"]!["battle"]!["unconfigured_card_policy"] == "default",
            "legacy_smart_policy_normalized_on_share export failed");
        cases.Add(new JObject
        {
            ["case_id"] = "legacy_smart_policy_normalized_on_share",
            ["kind"] = "smart_policy",
            ["input_policy"] = "smart",
            ["normalized_policy"] = (string)smartPkg["data"]!["battle"]!["unconfigured_card_policy"]!
        });

        // NormalizeDrinkLimits：清理 null 子字段与空条目，全空时省略 drink_limits 键
        var rawLimitsPrune = new JObject
        {
            ["drink_limits"] = new JObject
            {
                ["22"] = new JObject { ["max"] = 2, ["pre_battle2_max"] = JValue.CreateNull() },
                ["28"] = new JObject { ["max"] = JValue.CreateNull(), ["pre_battle2_max"] = 0 },
                ["21"] = new JObject { ["max"] = JValue.CreateNull(), ["pre_battle2_max"] = JValue.CreateNull() },
                ["12"] = new JObject()
            }
        };
        var normLimitsPrune = (JObject)rawLimitsPrune.DeepClone();
        HifStrategyV2Store.NormalizeDrinkLimits(normLimitsPrune);
        Check(JToken.DeepEquals(normLimitsPrune, new JObject
        {
            ["drink_limits"] = new JObject
            {
                ["22"] = new JObject { ["max"] = 2 },
                ["28"] = new JObject { ["pre_battle2_max"] = 0 }
            }
        }), "drink_limits_normalize_prune_null_and_empty failed");
        cases.Add(new JObject
        {
            ["case_id"] = "drink_limits_normalize_prune_null_and_empty",
            ["kind"] = "drink_limits",
            ["input"] = rawLimitsPrune,
            ["normalized"] = normLimitsPrune
        });

        var rawLimitsEmpty = new JObject
        {
            ["drink_limits"] = new JObject
            {
                ["21"] = new JObject { ["max"] = JValue.CreateNull() },
                ["12"] = new JObject()
            }
        };
        var normLimitsEmpty = (JObject)rawLimitsEmpty.DeepClone();
        HifStrategyV2Store.NormalizeDrinkLimits(normLimitsEmpty);
        Check(normLimitsEmpty["drink_limits"] == null && normLimitsEmpty.Count == 0,
            "drink_limits_normalize_omit_when_empty failed");
        cases.Add(new JObject
        {
            ["case_id"] = "drink_limits_normalize_omit_when_empty",
            ["kind"] = "drink_limits",
            ["input"] = rawLimitsEmpty,
            ["normalized"] = normLimitsEmpty
        });

        // NormalizeScheduleOptionalFlags：显式 false 省略，仅保留 true
        var rawScheduleFlags = new JObject
        {
            ["day3_action"] = "rest",
            ["day6_action"] = "rest",
            ["rest_days"] = new JArray(3, 6),
            ["revert_random_upgrade"] = true,
            ["revert_random_change"] = false
        };
        var normScheduleFlags = (JObject)rawScheduleFlags.DeepClone();
        HifStrategyV2Store.NormalizeScheduleOptionalFlags(normScheduleFlags);
        Check(normScheduleFlags["revert_random_upgrade"]?.Type == JTokenType.Boolean
            && (bool)normScheduleFlags["revert_random_upgrade"]!
            && normScheduleFlags["revert_random_change"] == null,
            "schedule_optional_flags_omit_false_keep_true failed");
        cases.Add(new JObject
        {
            ["case_id"] = "schedule_optional_flags_omit_false_keep_true",
            ["kind"] = "schedule_optional_flags",
            ["input"] = rawScheduleFlags,
            ["normalized"] = normScheduleFlags
        });

        // NormalizePriorityValues：清理孤儿键、物化全卡并规范整数/小数类型；全连号 0..N-1 省略
        var rawPrioPrune = new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163),
            ["priority_values"] = new JObject
            {
                ["762"] = 2.5,
                ["163"] = 5.0,
                ["111"] = 99
            }
        };
        var normPrioPrune = (JObject)rawPrioPrune.DeepClone();
        HifStrategyV2Store.NormalizePriorityValues(normPrioPrune);
        Check(JToken.DeepEquals(normPrioPrune, new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163),
            ["priority_values"] = new JObject
            {
                ["816"] = 0L,
                ["762"] = 2.5,
                ["163"] = 5L
            }
        }), "priority_values_normalize_prune_and_materialize failed");
        cases.Add(new JObject
        {
            ["case_id"] = "priority_values_normalize_prune_and_materialize",
            ["kind"] = "priority_values",
            ["input"] = rawPrioPrune,
            ["normalized"] = normPrioPrune
        });

        var rawPrioSeq = new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163),
            ["priority_values"] = new JObject
            {
                ["816"] = 0,
                ["762"] = 1.0,
                ["163"] = 2,
                ["111"] = 99
            }
        };
        var normPrioSeq = (JObject)rawPrioSeq.DeepClone();
        HifStrategyV2Store.NormalizePriorityValues(normPrioSeq);
        Check(normPrioSeq["priority_values"] == null
            && JToken.DeepEquals(normPrioSeq["priority_card_ids"], new JArray(816, 762, 163)),
            "priority_values_normalize_omit_when_sequential failed");
        cases.Add(new JObject
        {
            ["case_id"] = "priority_values_normalize_omit_when_sequential",
            ["kind"] = "priority_values",
            ["input"] = rawPrioSeq,
            ["normalized"] = normPrioSeq
        });

        // SortPriorityCardsByValues：稳定升序重排（并列保原序）、删孤儿键；排成 0..N-1 时省略
        var rawPrioSort = new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163, 111),
            ["priority_values"] = new JObject
            {
                ["816"] = 15.0,
                ["762"] = 2,
                ["163"] = 2.0,
                ["111"] = 0.5,
                ["752"] = 8
            }
        };
        var normPrioSort = (JObject)rawPrioSort.DeepClone();
        HifStrategyV2Store.SortPriorityCardsByValues(normPrioSort);
        Check(JToken.DeepEquals(normPrioSort, new JObject
        {
            ["priority_card_ids"] = new JArray(111, 762, 163, 816),
            ["priority_values"] = new JObject
            {
                ["111"] = 0.5,
                ["762"] = 2L,
                ["163"] = 2L,
                ["816"] = 15L
            }
        }), "priority_values_sort_stable_and_normalize failed");
        cases.Add(new JObject
        {
            ["case_id"] = "priority_values_sort_stable_and_normalize",
            ["kind"] = "priority_values_sort",
            ["input"] = rawPrioSort,
            ["normalized"] = normPrioSort
        });

        var rawPrioSortSeq = new JObject
        {
            ["priority_card_ids"] = new JArray(816, 762, 163),
            ["priority_values"] = new JObject
            {
                ["816"] = 2,
                ["762"] = 0.0,
                ["163"] = 1,
                ["111"] = 5
            }
        };
        var normPrioSortSeq = (JObject)rawPrioSortSeq.DeepClone();
        HifStrategyV2Store.SortPriorityCardsByValues(normPrioSortSeq);
        Check(normPrioSortSeq["priority_values"] == null
            && JToken.DeepEquals(normPrioSortSeq["priority_card_ids"], new JArray(762, 163, 816)),
            "priority_values_sort_omit_when_sorted_sequential failed");
        cases.Add(new JObject
        {
            ["case_id"] = "priority_values_sort_omit_when_sorted_sequential",
            ["kind"] = "priority_values_sort",
            ["input"] = rawPrioSortSeq,
            ["normalized"] = normPrioSortSeq
        });

        return cases;
    }

    private static JArray BuildInvalidCases(JObject validComplexDoc, HifStrategyCatalog catalog)
    {
        var cases = new JArray();

        void AddStrategyInvalid(string caseId, string expectedKeyword, Action<JObject> mutate)
        {
            var payload = HifStrategyV2Store.BlankStrategyV2();
            mutate(payload);
            var errs = HifStrategyV2Store.ValidateStrategyV2(payload, catalog);
            Check(errs.Count > 0, $"Invalid case '{caseId}' was unexpectedly accepted by C# ValidateStrategyV2");
            Check(errs.Any(e => e.Contains(expectedKeyword, StringComparison.Ordinal)),
                $"Invalid case '{caseId}' error '{errs[0]}' did not contain '{expectedKeyword}'");
            cases.Add(new JObject
            {
                ["case_id"] = caseId,
                ["target"] = "strategy_v2",
                ["expected_profession"] = JValue.CreateNull(),
                ["expected_error_keyword"] = expectedKeyword,
                ["csharp_rejected"] = true,
                ["csharp_error_count"] = errs.Count,
                ["csharp_first_error"] = errs[0],
                ["payload"] = payload
            });
        }

        void AddHudInvalid(string caseId, string expectedKeyword, JObject cond)
        {
            var errs = HifStrategyV2Store.ValidateHudCondition(cond);
            Check(errs.Count > 0, $"Invalid HUD case '{caseId}' was unexpectedly accepted by C# ValidateHudCondition");
            Check(errs.Any(e => e.Contains(expectedKeyword, StringComparison.Ordinal)),
                $"Invalid HUD case '{caseId}' error '{errs[0]}' did not contain '{expectedKeyword}'");
            cases.Add(new JObject
            {
                ["case_id"] = caseId,
                ["target"] = "hud_condition",
                ["expected_profession"] = JValue.CreateNull(),
                ["expected_error_keyword"] = expectedKeyword,
                ["csharp_rejected"] = true,
                ["csharp_error_count"] = errs.Count,
                ["csharp_first_error"] = errs[0],
                ["payload"] = cond
            });
        }

        var baseShare = HifPriorityShare.Export(validComplexDoc, "好调", HifPriorityShare.AllModules, catalog);

        void AddShareInvalid(string caseId, string? expectedProfession, string expectedKeyword, Action<JObject> mutate)
        {
            var payload = (JObject)baseShare.DeepClone();
            mutate(payload);
            var errs = HifPriorityShare.ValidateErrors(payload, expectedProfession, catalog);
            Check(errs.Count > 0, $"Invalid share case '{caseId}' was unexpectedly accepted by C# HifPriorityShare.ValidateErrors");
            Check(errs.Any(e => e.Contains(expectedKeyword, StringComparison.Ordinal)),
                $"Invalid share case '{caseId}' error '{errs[0]}' did not contain '{expectedKeyword}'");
            cases.Add(new JObject
            {
                ["case_id"] = caseId,
                ["target"] = "share_package",
                ["expected_profession"] = expectedProfession != null ? new JValue(expectedProfession) : JValue.CreateNull(),
                ["expected_error_keyword"] = expectedKeyword,
                ["csharp_rejected"] = true,
                ["csharp_error_count"] = errs.Count,
                ["csharp_first_error"] = errs[0],
                ["payload"] = payload
            });
        }

        AddStrategyInvalid("invalid_schema_version", "schema_version", d => d["schema_version"] = 1);
        AddStrategyInvalid("unknown_profession", "未知职业", d => ((JObject)d["professions"]!)["未知职业"] = HifStrategyV2Store.BlankProfessionStrategy());
        AddStrategyInvalid("missing_profession", "缺少必需职业", d => ((JObject)d["professions"]!).Remove("強気"));
        AddStrategyInvalid("invalid_day3_action_string", "day3_action", d => d["professions"]!["集中"]!["schedule"]!["day3_action"] = "invalid_out");
        AddStrategyInvalid("invalid_day3_action_bool", "day3_action", d => d["professions"]!["集中"]!["schedule"]!["day3_action"] = true);
        AddStrategyInvalid("invalid_revert_random_upgrade_int", "revert_random_upgrade", d => d["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = 1);
        AddStrategyInvalid("invalid_revert_random_upgrade_null", "revert_random_upgrade", d => d["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = JValue.CreateNull());
        AddStrategyInvalid("invalid_revert_random_change_string", "revert_random_change", d => d["professions"]!["集中"]!["schedule"]!["revert_random_change"] = "false");
        AddStrategyInvalid("invalid_revert_random_change_zero", "revert_random_change", d => d["professions"]!["集中"]!["schedule"]!["revert_random_change"] = 0);
        AddStrategyInvalid("negative_heal_reserve", "heal_reserve", d => d["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"] = -1);
        AddStrategyInvalid("negative_drink_reserve", "drink_reserve", d => d["professions"]!["集中"]!["schedule"]!["custom_shop"]!["drink_reserve"] = -10);
        AddStrategyInvalid("fractional_heal_reserve", "heal_reserve", d => d["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"] = 50.5);
        AddStrategyInvalid("unknown_card_id_priority", "999999", d => d["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(999999));
        AddStrategyInvalid("unknown_card_id_customization", "999999", d => d["professions"]!["好调"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 999999, ["options"] = new JObject(), ["protect_from_swap_out"] = true }));
        AddStrategyInvalid("string_card_id_priority", "card_id", d => d["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray("脚光+"));
        AddStrategyInvalid("duplicate_card_id_priority", "重复", d => d["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816, 816));
        AddStrategyInvalid("unknown_drink_id", "drink_id", d => d["professions"]!["集中"]!["drinks"]!["preferred_drink_ids"] = new JArray(999));
        AddStrategyInvalid("custom_option_over_max", "上限", d => d["professions"]!["好调"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 25, ["options"] = new JObject { ["65"] = 4 }, ["protect_from_swap_out"] = true }));
        AddStrategyInvalid("custom_option_unknown_id", "不存在定制项目", d => d["professions"]!["好调"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 25, ["options"] = new JObject { ["9999"] = 1 }, ["protect_from_swap_out"] = true }));
        AddStrategyInvalid("sequence_cycle", "循环", d => d["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            new JObject { ["id"] = "s1", ["source_card_id"] = 163, ["target_card_ids"] = new JArray(762), ["wait_turns"] = 2 },
            new JObject { ["id"] = "s2", ["source_card_id"] = 762, ["target_card_ids"] = new JArray(163), ["wait_turns"] = 2 }));
        AddStrategyInvalid("sequence_wait_turns_out_of_range", "wait_turns", d => d["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            new JObject { ["id"] = "s1", ["source_card_id"] = 163, ["target_card_ids"] = new JArray(762), ["wait_turns"] = 7 }));
        AddStrategyInvalid("sequence_empty_no_drinks", "空的出牌编排", d => d["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            new JObject
            {
                ["id"] = "s1",
                ["source_card_id"] = 163,
                ["target_card_ids"] = new JArray(),
                ["drinks"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray(), ["waiting"] = new JArray(), ["targets"] = new JObject() }
            }));
        AddStrategyInvalid("sequence_waiting_without_targets", "等待用饮", d => d["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            new JObject
            {
                ["id"] = "s1",
                ["source_card_id"] = 163,
                ["target_card_ids"] = new JArray(),
                ["drinks"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray(), ["waiting"] = new JArray(22), ["targets"] = new JObject() }
            }));
        AddStrategyInvalid("drink_first_battle_max_uses_over_max", "max_uses", d => d["professions"]!["集中"]!["drinks"]!["first_battle_policy"]!["max_uses"] = 5);
        AddStrategyInvalid("drink_first_battle_max_uses_below_min", "max_uses", d => d["professions"]!["集中"]!["drinks"]!["first_battle_policy"]!["max_uses"] = -2);
        AddStrategyInvalid("drink_hud_condition_empty", "hud_condition", d => d["professions"]!["集中"]!["drinks"]!["battle_rules"] = new JArray(
            new JObject { ["id"] = "dr_empty", ["drink_id"] = 22, ["trigger"] = "hud_condition", ["conditions"] = new JArray() }));
        AddStrategyInvalid("drink_limits_not_object", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JArray());
        AddStrategyInvalid("drink_limits_null", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = JValue.CreateNull());
        AddStrategyInvalid("drink_limits_entry_not_object", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject { ["22"] = 2 });
        AddStrategyInvalid("drink_limits_unknown_drink_id", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["999"] = new JObject { ["max"] = 1 }
        });
        AddStrategyInvalid("drink_limits_non_canonical_key", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["022"] = new JObject { ["max"] = 1 }
        });
        AddStrategyInvalid("drink_limits_non_canonical_key_plus", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["+22"] = new JObject { ["max"] = 1 }
        });
        AddStrategyInvalid("drink_limits_non_canonical_key_alpha", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["abc"] = new JObject { ["max"] = 1 }
        });
        AddStrategyInvalid("drink_limits_non_canonical_key_zero", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["0"] = new JObject { ["max"] = 1 }
        });
        AddStrategyInvalid("drink_limits_unknown_field", "drink_limits", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["foo"] = 1 }
        });
        AddStrategyInvalid("drink_limits_max_below_min", "max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 0 }
        });
        AddStrategyInvalid("drink_limits_max_over_max", "max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 5 }
        });
        AddStrategyInvalid("drink_limits_max_bool", "max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = true }
        });
        AddStrategyInvalid("drink_limits_max_float", "max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 2.5 }
        });
        AddStrategyInvalid("drink_limits_pre_battle2_max_below_min", "pre_battle2_max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["pre_battle2_max"] = -1 }
        });
        AddStrategyInvalid("drink_limits_pre_battle2_max_over_max", "pre_battle2_max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["pre_battle2_max"] = 5 }
        });
        AddStrategyInvalid("drink_limits_pre_battle2_max_bool", "pre_battle2_max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["pre_battle2_max"] = false }
        });
        AddStrategyInvalid("drink_limits_pre_battle2_max_float", "pre_battle2_max", d => d["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["pre_battle2_max"] = 1.5 }
        });
        AddStrategyInvalid("priority_values_not_object", "必须是对象", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JArray());
        AddStrategyInvalid("priority_values_null", "必须是对象", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = JValue.CreateNull());
        AddStrategyInvalid("priority_values_key_leading_zero", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["0816"] = 1
        });
        AddStrategyInvalid("priority_values_key_plus", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["+816"] = 1
        });
        AddStrategyInvalid("priority_values_key_space", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            [" 816"] = 1
        });
        AddStrategyInvalid("priority_values_key_negative", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["-1"] = 1
        });
        AddStrategyInvalid("priority_values_key_zero", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["0"] = 1
        });
        AddStrategyInvalid("priority_values_key_alpha", "键必须是整数 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["abc"] = 1
        });
        AddStrategyInvalid("priority_values_unknown_card_id", "无效 card_id", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["999999"] = 1
        });
        AddStrategyInvalid("priority_values_val_negative", "必须是非负数字", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["816"] = -0.5
        });
        AddStrategyInvalid("priority_values_val_bool", "必须是非负数字", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["816"] = true
        });
        AddStrategyInvalid("priority_values_val_null", "必须是非负数字", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["816"] = JValue.CreateNull()
        });
        AddStrategyInvalid("priority_values_val_string", "必须是非负数字", d => d["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject
        {
            ["816"] = "2"
        });

        AddHudInvalid("failsafe_left_buff_eq_zero", "Fail-Safe", new JObject { ["metric"] = "buff:concentration", ["op"] = "==", ["value"] = 0 });
        AddHudInvalid("failsafe_left_buff_neq_zero", "Fail-Safe", new JObject { ["metric"] = "buff:enthusiasm", ["op"] = "!=", ["value"] = 0 });
        AddHudInvalid("failsafe_left_buff_lte_zero", "Fail-Safe", new JObject { ["metric"] = "buff:good_condition", ["op"] = "<=", ["value"] = 0 });
        AddHudInvalid("failsafe_left_buff_lt_one", "Fail-Safe", new JObject { ["metric"] = "buff:great_condition", ["op"] = "<", ["value"] = 1 });
        AddHudInvalid("failsafe_left_buff_gte_zero", "无正向检出保护", new JObject { ["metric"] = "buff:good_impression", ["op"] = ">=", ["value"] = 0 });
        AddHudInvalid("stamina_pct_over_100", "stamina_pct", new JObject { ["metric"] = "stamina_pct", ["op"] = "<=", ["value"] = 105 });

        AddShareInvalid("share_missing_required_module", "好调", "必选模块", p => p["modules"] = new JArray("battle"));
        AddShareInvalid("share_invalid_day3_action", "好调", "day3_action", p => p["data"]!["schedule"]!["day3_action"] = "invalid_action");
        AddShareInvalid("share_invalid_revert_random_upgrade", "好调", "revert_random_upgrade", p => p["data"]!["schedule"]!["revert_random_upgrade"] = "true");
        AddShareInvalid("share_invalid_drink_limits", "好调", "max", p => p["data"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 0 }
        });
        AddShareInvalid("share_invalid_priority_values", "好调", "必须是非负数字", p => p["data"]!["battle"]!["priority_values"] = new JObject
        {
            ["295"] = -1
        });
        AddShareInvalid("share_profession_mismatch", "集中", "好调", _ => { });

        return cases;
    }

    public static void Run(string root, string[] args)
    {
        var outputPath = ParseOutputPath(root, args);
        var configDir = Path.Combine(root, "config");
        var hifConfigDir = Path.Combine(configDir, "hif");
        var configDirExisted = Directory.Exists(configDir);
        var hifConfigDirExisted = Directory.Exists(hifConfigDir);
        var originalFiles = hifConfigDirExisted
            ? Directory.GetFiles(hifConfigDir).ToDictionary(p => p, File.ReadAllBytes, StringComparer.OrdinalIgnoreCase)
            : new Dictionary<string, byte[]>(StringComparer.OrdinalIgnoreCase);

        try
        {
            var catalog = HifStrategyCatalog.Load();
            Check(catalog.CardsById.Count == 490 && catalog.DrinksById.Count == 28 && catalog.CustomOptionsByCardId.Count == 249,
                $"Unexpected catalog counts: cards={catalog.CardsById.Count}, drinks={catalog.DrinksById.Count}, custom={catalog.CustomOptionsByCardId.Count}");

            // 1. 公开默认策略经真实 HifStrategyV2Store 加载 -> 规范化保存 -> 重载往返自检
            Check(File.Exists(HifStrategyV2Store.DefaultStrategyPath), "Missing extensions/hif/defaults/strategy_v2.json");
            var rawDefaultsDoc = JObject.Parse(File.ReadAllText(HifStrategyV2Store.DefaultStrategyPath, Encoding.UTF8));
            Directory.CreateDirectory(hifConfigDir);
            HifStrategyV2Store.AtomicWriteJson(HifStrategyV2Store.StrategyPath, rawDefaultsDoc);

            var defaultStore = HifStrategyV2Store.Load();
            defaultStore.Save();
            var defaultReloaded = HifStrategyV2Store.Load();
            Check(JToken.DeepEquals(rawDefaultsDoc, defaultReloaded.Document),
                "Default strategy_v2.json changed after C# HifStrategyV2Store Load -> Save -> Load");
            defaultReloaded.Save();
            var defaultIdempotent = HifStrategyV2Store.Load();
            Check(JToken.DeepEquals(defaultReloaded.Document, defaultIdempotent.Document),
                "Default strategy_v2.json second Save was not idempotent");
            var defaultNormalized = (JObject)defaultReloaded.Document.DeepClone();

            // 2. 全字段 6 职业复杂策略经真实 HifStrategyV2Store 规范化保存 -> 重载往返自检
            var complexSeed = BuildComplexStrategySeed(catalog, out var prunedEmptySourceId);
            HifStrategyV2Store.AtomicWriteJson(HifStrategyV2Store.StrategyPath, HifStrategyV2Store.BlankStrategyV2());
            var complexStore = HifStrategyV2Store.Load();
            foreach (var prof in HifStrategyV2Store.Professions)
                complexStore.Document["professions"]![prof] = complexSeed["professions"]![prof]!.DeepClone();
            complexStore.Save();

            var complexReloaded = HifStrategyV2Store.Load();
            // 校验 Save() 规范化效果：空编排裁剪、smart -> default、rest_days 同步、follow_default 同步
            var shuchuSeqs = (JArray)complexReloaded.Battle("集中")["play_sequences"]!;
            Check(HifPlaySequenceConfig.FindBySource(shuchuSeqs, prunedEmptySourceId) == null && shuchuSeqs.Count == 2,
                $"Expected empty sequence {prunedEmptySourceId} to be pruned on Save, remaining={shuchuSeqs.Count}");
            Check((string?)complexReloaded.Battle("集中")["unconfigured_card_policy"] == "default",
                "Legacy 'smart' unconfigured_card_policy was not normalized to 'default' on Save");
            Check(JToken.DeepEquals(complexReloaded.Schedule("好调")["rest_days"], new JArray(2, 6))
                && JToken.DeepEquals(complexReloaded.Schedule("集中")["rest_days"], new JArray())
                && JToken.DeepEquals(complexReloaded.Schedule("好印象")["rest_days"], new JArray(3))
                && JToken.DeepEquals(complexReloaded.Schedule("元気")["rest_days"], new JArray(1))
                && JToken.DeepEquals(complexReloaded.Schedule("全力")["rest_days"], new JArray(6))
                && JToken.DeepEquals(complexReloaded.Schedule("強気")["rest_days"], new JArray(6)),
                "SyncScheduleRestDays mismatch across 6 professions after Save");
            var kouchouFollowDrink = ((JArray)complexReloaded.Drinks("好调")["battle_rules"]!).OfType<JObject>()
                .Single(r => (string?)r["id"] == "dr_kouchou_12");
            Check((string?)kouchouFollowDrink["trigger"] == "remaining_turn" && (int?)kouchouFollowDrink["turn"] == 5,
                "follow_default drink rule was not synced to default_timing.turn=5 on Save");
            // 校验 drink_limits 正例保留、null 子字段与空条目清理、全空省略该键
            Check(JToken.DeepEquals(complexReloaded.Drinks("好调")["drink_limits"], new JObject
                {
                    ["21"] = new JObject { ["max"] = 1 }
                }), "好调 drink_limits null/empty pruning mismatch on Save");
            Check(JToken.DeepEquals(complexReloaded.Drinks("集中")["drink_limits"], new JObject
                {
                    ["22"] = new JObject { ["max"] = 2, ["pre_battle2_max"] = 1 }
                }), "集中 drink_limits mismatch after Save");
            Check(JToken.DeepEquals(complexReloaded.Drinks("全力")["drink_limits"], new JObject
                {
                    ["28"] = new JObject { ["pre_battle2_max"] = 0 }
                }), "全力 drink_limits mismatch after Save");
            Check(complexReloaded.Drinks("好印象")["drink_limits"] == null,
                "好印象 empty drink_limits was not omitted on Save");
            Check(complexReloaded.Drinks("元気")["drink_limits"] == null
                && complexReloaded.Drinks("強気")["drink_limits"] == null,
                "Unconfigured drink_limits key unexpectedly appeared on Save");
            // 校验 schedule 随机撤回双开关正例保留 true、省略 false
            Check(complexReloaded.Schedule("好调")["revert_random_upgrade"]?.Type == JTokenType.Boolean
                && (bool)complexReloaded.Schedule("好调")["revert_random_upgrade"]!
                && complexReloaded.Schedule("好调")["revert_random_change"] == null,
                "好调 schedule optional flags normalization mismatch on Save");
            Check(complexReloaded.Schedule("集中")["revert_random_upgrade"]?.Type == JTokenType.Boolean
                && (bool)complexReloaded.Schedule("集中")["revert_random_upgrade"]!
                && complexReloaded.Schedule("集中")["revert_random_change"]?.Type == JTokenType.Boolean
                && (bool)complexReloaded.Schedule("集中")["revert_random_change"]!,
                "集中 schedule optional flags mismatch after Save");
            Check(complexReloaded.Schedule("全力")["revert_random_upgrade"] == null
                && complexReloaded.Schedule("全力")["revert_random_change"]?.Type == JTokenType.Boolean
                && (bool)complexReloaded.Schedule("全力")["revert_random_change"]!,
                "全力 schedule optional flags mismatch after Save");
            Check(complexReloaded.Schedule("好印象")["revert_random_upgrade"] == null
                && complexReloaded.Schedule("好印象")["revert_random_change"] == null,
                "好印象 false schedule optional flags were not omitted on Save");
            Check(complexReloaded.Schedule("元気")["revert_random_upgrade"] == null
                && complexReloaded.Schedule("元気")["revert_random_change"] == null
                && complexReloaded.Schedule("強気")["revert_random_upgrade"] == null
                && complexReloaded.Schedule("強気")["revert_random_change"] == null,
                "Unconfigured schedule optional flags unexpectedly appeared on Save");
            // 校验 priority_values 保存排序与归一化：強気重排+删孤儿+12.0->12，好印象连号省略，其余未配置保持缺省
            Check(JToken.DeepEquals(complexReloaded.Battle("強気")["priority_card_ids"], new JArray(383, 385, 381))
                && JToken.DeepEquals(complexReloaded.Battle("強気")["priority_values"], new JObject
                {
                    ["383"] = 0.5,
                    ["385"] = 2.5,
                    ["381"] = 12L
                }), "強気 priority_values sort/normalize mismatch on Save");
            Check(complexReloaded.Battle("好印象")["priority_values"] == null,
                "好印象 sequential priority_values was not omitted on Save");
            Check(complexReloaded.Battle("好调")["priority_values"] == null
                && complexReloaded.Battle("集中")["priority_values"] == null
                && complexReloaded.Battle("元気")["priority_values"] == null
                && complexReloaded.Battle("全力")["priority_values"] == null,
                "Unconfigured priority_values key unexpectedly appeared on Save");

            // 验证未保存的空/null drink_limits 与显式 false 随机撤回开关在 Export 时同样归一化且不污染源文档，且非法键在 Save 时拒写盘
            var exportSeed = (JObject)complexSeed.DeepClone();
            var exportedRawKouchou = HifPriorityShare.Export(exportSeed, "好调", HifPriorityShare.AllModules, catalog);
            Check(JToken.DeepEquals(exportedRawKouchou["data"]!["drinks"]!["drink_limits"], new JObject
                {
                    ["21"] = new JObject { ["max"] = 1 }
                }), "HifPriorityShare.Export did not normalize drink_limits null/empty entries");
            Check(exportSeed["professions"]!["好调"]!["drinks"]!["drink_limits"]!["12"] != null,
                "HifPriorityShare.Export mutated source document drink_limits");
            Check(exportedRawKouchou["data"]!["schedule"]!["revert_random_upgrade"]?.Type == JTokenType.Boolean
                && (bool)exportedRawKouchou["data"]!["schedule"]!["revert_random_upgrade"]!
                && exportedRawKouchou["data"]!["schedule"]!["revert_random_change"] == null,
                "HifPriorityShare.Export did not normalize 好调 schedule optional flags");
            Check(exportSeed["professions"]!["好调"]!["schedule"]!["revert_random_change"]?.Type == JTokenType.Boolean
                && !(bool)exportSeed["professions"]!["好调"]!["schedule"]!["revert_random_change"]!,
                "HifPriorityShare.Export mutated source document schedule optional flags");
            var exportedRawKouinsho = HifPriorityShare.Export(exportSeed, "好印象", HifPriorityShare.AllModules, catalog);
            Check(exportedRawKouinsho["data"]!["drinks"]!["drink_limits"] == null,
                "HifPriorityShare.Export did not omit empty drink_limits");
            Check(exportedRawKouinsho["data"]!["battle"]!["priority_values"] == null,
                "HifPriorityShare.Export did not omit sequential priority_values");
            Check(exportSeed["professions"]!["好印象"]!["battle"]!["priority_values"]!["295"] != null,
                "HifPriorityShare.Export mutated source document priority_values");
            Check(exportedRawKouinsho["data"]!["schedule"]!["revert_random_upgrade"] == null
                && exportedRawKouinsho["data"]!["schedule"]!["revert_random_change"] == null,
                "HifPriorityShare.Export did not omit false schedule optional flags");
            Check(exportSeed["professions"]!["好印象"]!["schedule"]!["revert_random_upgrade"]?.Type == JTokenType.Boolean
                && !(bool)exportSeed["professions"]!["好印象"]!["schedule"]!["revert_random_upgrade"]!,
                "HifPriorityShare.Export mutated source document 好印象 schedule optional flags");
            var exportedShuchuFull = HifPriorityShare.Export(complexReloaded.Document, "集中", HifPriorityShare.AllModules, catalog);
            Check(HifPriorityShare.SummarizeModule(exportedShuchuFull, "drinks", catalog).Contains("，持有上限 1 种", StringComparison.Ordinal),
                "集中 drinks share summary missing drink_limits count");
            Check(HifPriorityShare.SummarizeModule(exportedShuchuFull, "schedule", catalog).EndsWith("，随机撤回=强化/换卡", StringComparison.Ordinal),
                "集中 schedule share summary missing revert_random_upgrade/revert_random_change suffix");
            // 验证手写含显式 false 的合法分享包在 Import 时同样归一化省略 false 且不污染输入包
            var rawImportPkg = (JObject)exportedRawKouchou.DeepClone();
            rawImportPkg["data"]!["schedule"]!["revert_random_change"] = false;
            var importedFromRawPkg = HifPriorityShare.Import(
                HifStrategyV2Store.BlankStrategyV2(), rawImportPkg, "好调", HifPriorityShare.AllModules, catalog);
            Check(importedFromRawPkg["professions"]!["好调"]!["schedule"]!["revert_random_upgrade"]?.Type == JTokenType.Boolean
                && (bool)importedFromRawPkg["professions"]!["好调"]!["schedule"]!["revert_random_upgrade"]!
                && importedFromRawPkg["professions"]!["好调"]!["schedule"]!["revert_random_change"] == null,
                "HifPriorityShare.Import did not normalize false schedule optional flags");
            Check(rawImportPkg["data"]!["schedule"]!["revert_random_change"]?.Type == JTokenType.Boolean
                && !(bool)rawImportPkg["data"]!["schedule"]!["revert_random_change"]!,
                "HifPriorityShare.Import mutated input share package");

            // 验证非法空条目（未知 drink_id / 未知 null 字段）与空白键拒过，且非优先饮料及 pre_battle2_max > max 合法
            var invalidEmptyLimit = HifStrategyV2Store.BlankStrategyV2();
            invalidEmptyLimit["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject { ["999"] = new JObject() };
            Check(HifStrategyV2Store.ValidateStrategyV2(invalidEmptyLimit, catalog).Count > 0,
                "Unknown drink_id with empty limit object was unexpectedly accepted");
            var invalidNullField = HifStrategyV2Store.BlankStrategyV2();
            invalidNullField["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
            {
                ["22"] = new JObject { ["foo"] = JValue.CreateNull() }
            };
            Check(HifStrategyV2Store.ValidateStrategyV2(invalidNullField, catalog).Count > 0,
                "Unknown null field in drink_limits was unexpectedly accepted");
            var invalidSpaceKey = HifStrategyV2Store.BlankStrategyV2();
            invalidSpaceKey["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
            {
                [" 22"] = new JObject { ["max"] = 1 }
            };
            Check(HifStrategyV2Store.ValidateStrategyV2(invalidSpaceKey, catalog).Count > 0,
                "Whitespace drink_limits key was unexpectedly accepted");
            var validUnlistedAndHigherPre2 = HifStrategyV2Store.BlankStrategyV2();
            validUnlistedAndHigherPre2["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
            {
                ["5"] = new JObject { ["max"] = 1, ["pre_battle2_max"] = 3 }
            };
            var unlistedErrors = HifStrategyV2Store.ValidateStrategyV2(validUnlistedAndHigherPre2, catalog);
            Check(unlistedErrors.Count == 0,
                "Valid unlisted drink_limits with pre_battle2_max > max was rejected: " + string.Join("; ", unlistedErrors));

            // 二次保存幂等校验 + 非法修改保存拒写盘校验
            var savedComplexBytes = File.ReadAllBytes(HifStrategyV2Store.StrategyPath);
            complexReloaded.Save();
            var complexSecond = HifStrategyV2Store.Load();
            Check(JToken.DeepEquals(complexReloaded.Document, complexSecond.Document),
                "Complex 6-profession strategy second Save was not idempotent");

            complexSecond.Schedule("好调")["day3_action"] = "invalid_action";
            try
            {
                complexSecond.Save();
                throw new Exception("HifStrategyV2Store.Save unexpectedly accepted invalid day3_action");
            }
            catch (InvalidOperationException ex)
            {
                Check(ex.Message.Contains("day3_action", StringComparison.Ordinal), "Unexpected Save rejection: " + ex.Message);
            }
            Check(File.ReadAllBytes(HifStrategyV2Store.StrategyPath).SequenceEqual(savedComplexBytes),
                "Rejected Save mutated strategy_v2.json on disk");

            // 非法空条目（未知 drink_id）必须被 Save 拦截，不得被归一化吞掉或改写磁盘
            var complexThird = HifStrategyV2Store.Load();
            complexThird.Drinks("集中")["drink_limits"] = new JObject { ["999"] = new JObject() };
            try
            {
                complexThird.Save();
                throw new Exception("HifStrategyV2Store.Save unexpectedly accepted invalid empty drink_limits entry");
            }
            catch (InvalidOperationException ex)
            {
                Check(ex.Message.Contains("drink_limits", StringComparison.Ordinal), "Unexpected drink_limits Save rejection: " + ex.Message);
            }
            Check(File.ReadAllBytes(HifStrategyV2Store.StrategyPath).SequenceEqual(savedComplexBytes),
                "Rejected drink_limits Save mutated strategy_v2.json on disk");

            // 非法非布尔随机撤回开关必须被 Save 先校验拦截，不得被归一化吞掉或改写磁盘
            var complexFourth = HifStrategyV2Store.Load();
            complexFourth.Schedule("集中")["revert_random_upgrade"] = JValue.CreateNull();
            try
            {
                complexFourth.Save();
                throw new Exception("HifStrategyV2Store.Save unexpectedly accepted null revert_random_upgrade");
            }
            catch (InvalidOperationException ex)
            {
                Check(ex.Message.Contains("revert_random_upgrade", StringComparison.Ordinal),
                    "Unexpected revert_random_upgrade Save rejection: " + ex.Message);
            }
            Check(File.ReadAllBytes(HifStrategyV2Store.StrategyPath).SequenceEqual(savedComplexBytes),
                "Rejected revert_random_upgrade Save mutated strategy_v2.json on disk");

            // 非法 priority_values 必须被 Save 先校验拦截，不得被归一化吞掉或改写磁盘
            var complexFifth = HifStrategyV2Store.Load();
            complexFifth.Battle("集中")["priority_values"] = new JObject { ["999999"] = 1 };
            try
            {
                complexFifth.Save();
                throw new Exception("HifStrategyV2Store.Save unexpectedly accepted unknown card_id in priority_values");
            }
            catch (InvalidOperationException ex)
            {
                Check(ex.Message.Contains("无效 card_id", StringComparison.Ordinal),
                    "Unexpected priority_values Save rejection: " + ex.Message);
            }
            Check(File.ReadAllBytes(HifStrategyV2Store.StrategyPath).SequenceEqual(savedComplexBytes),
                "Rejected priority_values Save mutated strategy_v2.json on disk");

            var complexNormalized = (JObject)complexReloaded.Document.DeepClone();

            // 区域性无关校验：在逗号小数点文化（de-DE）下重载与校验结果保持一致
            var previousCulture = CultureInfo.CurrentCulture;
            try
            {
                CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
                var deErrors = HifStrategyV2Store.ValidateStrategyV2(JObject.Parse(complexNormalized.ToString(Formatting.None)), catalog);
                Check(deErrors.Count == 0, "de-DE culture rejected valid complex strategy: " + string.Join("; ", deErrors));
            }
            finally
            {
                CultureInfo.CurrentCulture = previousCulture;
            }

            // 3. 分享往返、规范化用例与非法边界用例
            var shareRoundtrips = BuildShareRoundtrips(complexNormalized, catalog);
            var normalizationCases = BuildNormalizationCases(catalog);
            var invalidCases = BuildInvalidCases(complexNormalized, catalog);

            // 4. 构造确定性向量包并二次序列化验证逐字节一致
            var bundle = new JObject
            {
                ["vector_format"] = VectorFormat,
                ["vector_version"] = VectorVersion,
                ["contract"] = BuildContractSnapshot(catalog),
                ["blank_strategy_v2"] = HifStrategyV2Store.BlankStrategyV2(),
                ["default_strategy"] = new JObject
                {
                    ["document"] = defaultNormalized,
                    ["roundtrip_idempotent"] = true,
                    ["sha256"] = CanonicalSha256(defaultNormalized)
                },
                ["complex_strategy"] = new JObject
                {
                    ["document"] = complexNormalized,
                    ["roundtrip_idempotent"] = true,
                    ["sha256"] = CanonicalSha256(complexNormalized),
                    ["pruned_empty_sequence_source_id"] = prunedEmptySourceId
                },
                ["share_roundtrips"] = shareRoundtrips,
                ["normalization_cases"] = normalizationCases,
                ["invalid_cases"] = invalidCases
            };

            var serializedFirst = bundle.ToString(Formatting.Indented) + "\n";
            var serializedSecond = JObject.Parse(serializedFirst).ToString(Formatting.Indented) + "\n";
            Check(string.Equals(serializedFirst, serializedSecond, StringComparison.Ordinal),
                "Exported cross-lang vector JSON is not deterministic across re-serialization");

            HifStrategyV2Store.AtomicWriteBytes(outputPath, new UTF8Encoding(false).GetBytes(serializedFirst));
            var bundleSha = Convert.ToHexString(SHA256.HashData(new UTF8Encoding(false).GetBytes(serializedFirst))).ToLowerInvariant();
            Console.WriteLine(
                $"Cross-lang vectors QA passed: 6 professions, {shareRoundtrips.Count} share roundtrips, " +
                $"{normalizationCases.Count} normalization cases, {invalidCases.Count} invalid cases, sha256={bundleSha[..12]}");
        }
        finally
        {
            if (hifConfigDirExisted)
            {
                if (Directory.Exists(hifConfigDir))
                {
                    foreach (var file in Directory.GetFiles(hifConfigDir)) File.Delete(file);
                }
                else
                {
                    Directory.CreateDirectory(hifConfigDir);
                }
                foreach (var (filePath, bytes) in originalFiles)
                    File.WriteAllBytes(filePath, bytes);
            }
            else
            {
                if (Directory.Exists(hifConfigDir)) Directory.Delete(hifConfigDir, recursive: true);
                if (!configDirExisted && Directory.Exists(configDir) && !Directory.EnumerateFileSystemEntries(configDir).Any())
                    Directory.Delete(configDir);
            }
        }
    }
}
