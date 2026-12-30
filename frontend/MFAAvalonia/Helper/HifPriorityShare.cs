using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Helper;

public static class HifPriorityShare
{
    public const string Format = "MaaGakumasu-HIF-strategy-v2";
    public const int Version = 2;

    public static readonly string[] RequiredModules = ["battle", "sequences"];
    public static readonly string[] OptionalModules = ["schedule", "acquisition", "drinks"];
    public static readonly string[] AllModules = ["battle", "sequences", "schedule", "acquisition", "drinks"];

    public static string ModuleLabel(string module) => module switch
    {
        "battle" => "出牌优先级与条件规则",
        "sequences" => "出牌编排",
        "schedule" => "本战流程",
        "acquisition" => "获取、换出与定制",
        "drinks" => "饮料策略",
        _ => module
    };

    public static List<string> NormalizeModules(IEnumerable<string> modules)
    {
        var chosen = modules.Distinct(StringComparer.Ordinal).ToList();
        var unknown = chosen.Where(m => !AllModules.Contains(m)).ToList();
        if (unknown.Count > 0)
            throw new InvalidOperationException($"包含未知分享模块：{string.Join("、", unknown)}");
        var missing = RequiredModules.Where(m => !chosen.Contains(m)).ToList();
        if (missing.Count > 0)
            throw new InvalidOperationException($"分享模块必须包含必选模块（{string.Join("、", RequiredModules.Select(ModuleLabel))}），缺少：{string.Join("、", missing.Select(ModuleLabel))}");
        return AllModules.Where(chosen.Contains).ToList();
    }

    public static JObject Export(
        JObject strategyDocument,
        string profession,
        IEnumerable<string> modules,
        HifStrategyCatalog catalog)
    {
        if (!HifStrategyV2Store.Professions.Contains(profession))
            throw new InvalidOperationException($"未知职业：{profession}");
        var profCfg = strategyDocument["professions"]?[profession] as JObject
            ?? throw new InvalidOperationException($"缺少职业配置：{profession}");

        var profErrors = HifStrategyV2Store.ValidateProfessionStrategy(profCfg, catalog, $"professions.{profession}");
        if (profErrors.Count > 0)
            throw new InvalidOperationException("源配置检查失败，无法导出：" + string.Join("；", profErrors.Take(5)));

        var selected = NormalizeModules(modules);
        var payload = new JObject();
        var battleCopy = (JObject)profCfg["battle"]!.DeepClone();
        if ((string?)battleCopy["unconfigured_card_policy"] == "smart")
            battleCopy["unconfigured_card_policy"] = "default";
        HifStrategyV2Store.NormalizePriorityValues(battleCopy);
        HifStrategyV2Store.NormalizeBattleOptionalFields(battleCopy);
        var sequencesCopy = battleCopy["play_sequences"] is JArray seqs ? (JArray)seqs.DeepClone() : new JArray();
        battleCopy.Remove("play_sequences");
        payload["battle"] = battleCopy;
        payload["sequences"] = sequencesCopy;

        foreach (var optMod in OptionalModules)
        {
            if (selected.Contains(optMod))
            {
                var cloned = profCfg[optMod]!.DeepClone();
                if (optMod == "schedule" && cloned is JObject scheduleClone)
                    HifStrategyV2Store.NormalizeScheduleOptionalFlags(scheduleClone);
                else if (optMod == "acquisition" && cloned is JObject acqClone)
                    HifStrategyV2Store.NormalizeAcquisitionOptionalFields(acqClone);
                else if (optMod == "drinks" && cloned is JObject drinksClone)
                {
                    HifStrategyV2Store.NormalizeDrinkLimits(drinksClone);
                    HifStrategyV2Store.NormalizeDrinkRuleOptionalFields(drinksClone);
                }
                payload[optMod] = cloned;
            }
        }

        return new JObject
        {
            ["format"] = Format,
            ["version"] = Version,
            ["profession"] = profession,
            ["modules"] = new JArray(selected),
            ["data"] = payload
        };
    }

    public static List<string> ValidateErrors(JToken? token, string? expectedProfession, HifStrategyCatalog catalog)
    {
        var errors = new List<string>();
        if (token is not JObject package)
        {
            errors.Add("分享包必须是 JSON 对象");
            return errors;
        }
        var rawFormat = package["format"]?.Type == JTokenType.String ? (string?)package["format"] : package["format"]?.ToString();
        if (package["format"]?.Type != JTokenType.String || rawFormat != Format)
        {
            var fmtDisplay = string.IsNullOrWhiteSpace(rawFormat) ? "缺失" : rawFormat;
            errors.Add($"分享包格式不受支持：{fmtDisplay}（需使用新版策略格式分享文件）");
        }
        if (!HifStrategyV2Store.IsInt(package["version"], out var ver) || ver != Version)
            errors.Add($"分享包版本必须为 {Version}");
        var profession = package["profession"]?.Type == JTokenType.String ? (string)package["profession"]! : null;
        if (profession == null || !HifStrategyV2Store.Professions.Contains(profession))
        {
            var rawProf = package["profession"]?.Type == JTokenType.String ? (string?)package["profession"] : package["profession"]?.ToString();
            var profDisplay = string.IsNullOrWhiteSpace(rawProf) ? "缺失" : rawProf;
            errors.Add($"分享包职业无效：{profDisplay}");
        }
        else if (expectedProfession != null && profession != expectedProfession)
            errors.Add($"分享包职业为 {profession}，请先切换到该职业再导入");

        List<string> selected = [];
        if (package["modules"] is not JArray rawModules || rawModules.Any(m => m.Type != JTokenType.String))
        {
            errors.Add("分享包模块列表格式无效（应为模块名称列表）");
        }
        else
        {
            try
            {
                selected = NormalizeModules(rawModules.Values<string>().OfType<string>());
            }
            catch (InvalidOperationException ex)
            {
                errors.Add(ex.Message);
            }
        }

        if (package["data"] is not JObject payload)
        {
            errors.Add("分享包数据内容缺失或格式无效");
            return errors;
        }

        if (selected.Count > 0)
        {
            var payloadKeys = payload.Properties().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
            if (!payloadKeys.SetEquals(selected))
                errors.Add("分享包数据分区与声明的模块列表不一致");

            var merged = HifStrategyV2Store.BlankProfessionStrategy(profession ?? "");
            if (payload["battle"] is JObject battleObj)
            {
                var battleMerged = (JObject)battleObj.DeepClone();
                if (payload["sequences"] is JArray seqArr)
                    battleMerged["play_sequences"] = seqArr.DeepClone();
                merged["battle"] = battleMerged;
            }
            else
            {
                errors.Add("分享包缺少有效的出牌配置数据");
            }
            if (payload["sequences"] is not JArray)
                errors.Add("分享包的出牌编排数据格式无效");

            foreach (var optMod in OptionalModules)
            {
                if (selected.Contains(optMod))
                    merged[optMod] = payload[optMod]?.DeepClone() ?? JValue.CreateNull();
            }
            errors.AddRange(HifStrategyV2Store.ValidateProfessionStrategy(merged, catalog, "share.data"));
        }

        return errors;
    }

    public static JObject Validate(JObject package, string? expectedProfession, HifStrategyCatalog catalog)
    {
        var errors = ValidateErrors(package, expectedProfession, catalog);
        if (errors.Count > 0)
            throw new InvalidOperationException(string.Join("；", errors.Take(5)));
        return (JObject)package.DeepClone();
    }

    public static JObject Import(
        JObject strategyDocument,
        JObject package,
        string? targetProfession,
        IEnumerable<string>? modules,
        HifStrategyCatalog catalog)
    {
        Validate(package, targetProfession, catalog);
        var profession = (string)package["profession"]!;
        var pkgModules = ((JArray)package["modules"]!).Values<string>().OfType<string>().ToList();
        var applyModules = modules == null ? pkgModules : NormalizeModules(modules);
        var missingInPkg = applyModules.Where(m => !pkgModules.Contains(m)).ToList();
        if (missingInPkg.Count > 0)
            throw new InvalidOperationException($"分享包不包含所选模块：{string.Join("、", missingInPkg.Select(ModuleLabel))}");

        var result = (JObject)strategyDocument.DeepClone();
        var profs = result["professions"] as JObject ?? (JObject)(result["professions"] = new JObject());
        if (profs[profession] is not JObject target)
            profs[profession] = target = HifStrategyV2Store.BlankProfessionStrategy(profession);

        var payload = (JObject)package["data"]!;
        var battleMerged = (JObject)payload["battle"]!.DeepClone();
        if ((string?)battleMerged["unconfigured_card_policy"] == "smart")
            battleMerged["unconfigured_card_policy"] = "default";
        HifStrategyV2Store.NormalizePriorityValues(battleMerged);
        battleMerged["play_sequences"] = payload["sequences"]!.DeepClone();
        HifStrategyV2Store.NormalizeBattleOptionalFields(battleMerged);
        target["battle"] = battleMerged;

        foreach (var optMod in OptionalModules)
        {
            if (applyModules.Contains(optMod))
            {
                var cloned = payload[optMod]!.DeepClone();
                if (optMod == "schedule" && cloned is JObject scheduleClone)
                    HifStrategyV2Store.NormalizeScheduleOptionalFlags(scheduleClone);
                else if (optMod == "acquisition" && cloned is JObject acqClone)
                    HifStrategyV2Store.NormalizeAcquisitionOptionalFields(acqClone);
                else if (optMod == "drinks" && cloned is JObject drinksClone)
                {
                    HifStrategyV2Store.NormalizeDrinkLimits(drinksClone);
                    HifStrategyV2Store.NormalizeDrinkRuleOptionalFields(drinksClone);
                }
                target[optMod] = cloned;
            }
        }
        return result;
    }

    public static string SummarizeModule(JObject package, string module, HifStrategyCatalog catalog)
    {
        var payload = package["data"] as JObject;
        if (payload == null) return "";
        switch (module)
        {
            case "battle":
            {
                var battle = payload["battle"] as JObject;
                var cardIds = (battle?["priority_card_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var rulesArr = battle?["card_rules"] as JArray;
                var rulesCount = rulesArr?.Count ?? 0;
                var preview = cardIds.Count == 0
                    ? "无"
                    : string.Join("、", cardIds.Take(4).Select(catalog.CardName)) + (cardIds.Count > 4 ? "…" : "");
                var summary = $"出牌优先级 {cardIds.Count} 张（{preview}），条件规则 {rulesCount} 条";
                var customRuleCount = rulesArr?.OfType<JObject>().Count(HasCustomCardRuleFilter) ?? 0;
                if (customRuleCount > 0)
                    summary += $"，含定制过滤 {customRuleCount} 条";
                var handRuleCount = rulesArr?.OfType<JObject>().Count(HasCardRuleHandPrecondition) ?? 0;
                if (handRuleCount > 0)
                    summary += $"，含手牌前提 {handRuleCount} 条";
                var noExtraCount = (battle?["no_extra_turn_card_ids"] as JArray)?.Count ?? 0;
                if (noExtraCount > 0)
                    summary += $"，追加回合禁用 {noExtraCount} 张";
                var holdCount = (battle?["hold_priority_card_ids"] as JArray)?.Count ?? 0;
                if (holdCount > 0)
                    summary += $"，优先保留 {holdCount} 张";
                var unconfSummary = SummarizeNonDefaultUnconfiguredPolicy(battle);
                if (!string.IsNullOrEmpty(unconfSummary))
                    summary += $"，{unconfSummary}";
                var edc = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
                if (edc.Enabled)
                {
                    var scopeLabel = edc.Scope == "include_configured" ? "包含已配置的限1回卡" : "仅未配置的限1回卡";
                    var edcParts = new List<string> { $"剩余回合≥{edc.MinRemainingTurns}", scopeLabel };
                    if (edc.Priority is { } prio)
                        edcParts.Add($"限1回卡插入位={HifStrategyV2Store.FormatPriorityValue(prio)}");
                    if (!edc.PrioritizeSafeExtraPlay)
                        edcParts.Add("先打安全再动卡=关");
                    if (edc.ExcludeCardIds.Count > 0)
                        edcParts.Add($"不参与早中期优先出限1回卡 {edc.ExcludeCardIds.Count} 张");
                    summary += $"，早中期优先出限1回卡（{string.Join("，", edcParts)}）";
                }
                if (battle?["prefer_customized"]?.Type == JTokenType.Boolean && !(bool)battle["prefer_customized"]!)
                    summary += "，不优先出定制版";
                return summary;
            }
            case "sequences":
            {
                var seqs = payload["sequences"] as JArray ?? new JArray();
                var names = seqs.OfType<JObject>().Take(3).Select(seq =>
                {
                    var start = catalog.CardName(HifPlaySequenceConfig.SourceCardId(seq));
                    var targets = HifPlaySequenceConfig.Targets(seq).Select(catalog.CardName).ToList();
                    return targets.Count > 0
                        ? $"{start}→{string.Join("/", targets.Take(2))}{(targets.Count > 2 ? "…" : "")}"
                        : $"{start}（用饮）";
                }).ToList();
                var tail = seqs.Count > 3 ? "…" : "";
                var summary = seqs.Count == 0 ? "0 条出牌编排" : $"{seqs.Count} 条（{string.Join("；", names)}{tail}）";
                var customSeqCount = seqs.OfType<JObject>().Count(HasCustomSequenceFilter);
                if (customSeqCount > 0)
                    summary += $"，含定制过滤 {customSeqCount} 条";
                var pullSeqCount = seqs.OfType<JObject>().Count(seq => HifPlaySequenceConfig.PullSourceDrinkIds(seq).Count > 0);
                if (pullSeqCount > 0)
                {
                    var makeRoomCount = seqs.OfType<JObject>().Count(seq =>
                        HifPlaySequenceConfig.PullSourceDrinkIds(seq).Count > 0
                        && HifPlaySequenceConfig.PullSourceMakeHandRoom(seq));
                    summary += makeRoomCount > 0
                        ? $"，含缺起始卡用饮 {pullSeqCount} 条（满 5 张先腾空位 {makeRoomCount} 条）"
                        : $"，含缺起始卡用饮 {pullSeqCount} 条";
                }
                return summary;
            }
            case "schedule":
            {
                var sch = payload["schedule"] as JObject;
                var l1 = $"{sch?["lesson1_attr"]}/{FormatLessonCategory((string?)sch?["lesson1_category"])}";
                var l2 = $"{sch?["lesson2_attr"]}/{FormatLessonCategory((string?)sch?["lesson2_category"])}";
                var d3 = (string?)sch?["day3_action"] switch
                {
                    "supply" => "支给",
                    "go_out" => "外出",
                    "rest" => "休息",
                    var other => other ?? "休息"
                };
                var d6 = (string?)sch?["day6_action"] switch
                {
                    "consult" => "相谈",
                    "rest" => "休息",
                    var other => other ?? "休息"
                };
                var swap = (string?)sch?["second_swap_mode"] switch
                {
                    "prefer_first_out" => "优先换出首次换入卡",
                    "consult_delete" => "相谈删卡",
                    "none" => "不做额外处理",
                    var other => other ?? "不做额外处理"
                };
                var parts = new List<string>
                {
                    $"授业1={l1}",
                    $"授业2={l2}",
                    $"第3/6天={d3}/{d6}",
                    $"二次换卡={swap}"
                };
                if (sch?["sp_priority"] is JArray spArr)
                {
                    var spList = spArr.Values<string>().OfType<string>().ToList();
                    if (spList.Count == 3 && !(spList[0] == "Da" && spList[1] == "Vo" && spList[2] == "Vi"))
                        parts.Add($"SP 顺位={string.Join(">", spList)}");
                }
                if (sch?["teacher_event"]?.Type == JTokenType.Boolean && (bool)sch!["teacher_event"]!)
                    parts.Add("老师活动（4 选 1 候选卡）=开");
                var redraws = new List<string>();
                if (sch?["lesson_redraw"]?.Type == JTokenType.Boolean && (bool)sch!["lesson_redraw"]!)
                    redraws.Add("授业");
                if (sch?["supply_redraw"]?.Type == JTokenType.Boolean && (bool)sch!["supply_redraw"]!)
                    redraws.Add("支给");
                if (redraws.Count > 0)
                    parts.Add($"再抽选={string.Join("/", redraws)}");
                var shopSummary = SummarizeCustomShop(sch?["custom_shop"] as JObject);
                if (!string.IsNullOrEmpty(shopSummary))
                    parts.Add(shopSummary);
                var revertUpgrade = sch?["revert_random_upgrade"]?.Type == JTokenType.Boolean && (bool)sch!["revert_random_upgrade"]!;
                var revertChange = sch?["revert_random_change"]?.Type == JTokenType.Boolean && (bool)sch!["revert_random_change"]!;
                if (revertUpgrade && revertChange)
                    parts.Add("随机撤回=强化/换卡");
                else if (revertUpgrade)
                    parts.Add("随机撤回=强化");
                else if (revertChange)
                    parts.Add("随机撤回=换卡");
                return string.Join("，", parts);
            }
            case "acquisition":
            {
                var acq = payload["acquisition"] as JObject;
                var pref = (acq?["preferred_card_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var swap = (acq?["swap_out_card_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var cust = (acq?["customizations"] as JArray)?.Count ?? 0;
                var prefText = pref.Count > 0 ? $"（{string.Join("、", pref.Take(3).Select(catalog.CardName))}{(pref.Count > 3 ? "…" : "")}）" : "";
                var summary = $"优先获取 {pref.Count} 张{prefText}，授业换出 {swap.Count} 张，定制 {cust} 张";
                if (acq?["auto_clear_trouble"]?.Type == JTokenType.Boolean && !(bool)acq["auto_clear_trouble"]!)
                    summary += "，自动清理烦恼卡=关";
                var swapPolicy = HifStrategyV2Store.GetSwapOutUpgradePolicy(acq);
                if (!string.Equals(swapPolicy, HifStrategyV2Store.DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
                {
                    var policyLabel = HifStrategyV2Store.SwapOutUpgradePolicyLabels.TryGetValue(swapPolicy, out var mapped)
                        ? mapped
                        : swapPolicy;
                    summary += $"，换出强化卡策略={policyLabel}";
                }
                var customUpgradePrefCount = CountSwapOutCardUpgradePrefs(acq?["swap_out_options"] as JObject);
                if (customUpgradePrefCount > 0)
                    summary += $"，单卡换出强化偏好 {customUpgradePrefCount} 张";
                var customSwapOptCount = CountSwapOutCustomSwitches(acq?["swap_out_options"] as JObject);
                if (customSwapOptCount > 0)
                    summary += $"，含单卡定制换出设置 {customSwapOptCount} 张";
                return summary;
            }
            case "drinks":
            {
                var dr = payload["drinks"] as JObject;
                var pref = (dr?["preferred_drink_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var keepCount = (dr?["keep_drink_ids"] as JArray)?.Count ?? 0;
                var buy = (dr?["shop_buy_drink_ids"] as JArray)?.Count ?? 0;
                var disabledCount = (dr?["disabled_drink_ids"] as JArray)?.Count ?? 0;
                var rulesArr = dr?["battle_rules"] as JArray;
                var rules = rulesArr?.Count ?? 0;
                var preview = pref.Count > 0 ? $"（{string.Join("、", pref.Take(3).Select(catalog.DrinkName))}{(pref.Count > 3 ? "…" : "")}）" : "";
                var summary = $"单独设置 {pref.Count} 种{preview}，商店购买 {buy} 种，本战规则 {rules} 条";
                if (keepCount > 0) summary += $"，保留 {keepCount} 种";
                if (disabledCount > 0) summary += $"，禁用 {disabledCount} 种";
                var limitCount = CountEffectiveDrinkLimits(dr?["drink_limits"] as JObject);
                if (limitCount > 0) summary += $"，持有上限 {limitCount} 种";
                var handPreCount = CountDrinkHandPreconditions(rulesArr);
                if (handPreCount > 0) summary += $"，含手牌前提 {handPreCount} 条";
                var makeRoomCount = CountDrinkMakeHandRoom(rulesArr);
                if (makeRoomCount > 0) summary += $"，含满 5 张先腾空位 {makeRoomCount} 条";
                var retrieveCount = CountDrinkRetrieveRules(rulesArr);
                if (retrieveCount > 0) summary += $"，含选卡顺位 {retrieveCount} 条";
                var perTurnSummary = SummarizeDrinkPerTurnCaps(rulesArr);
                if (!string.IsNullOrEmpty(perTurnSummary)) summary += $"，{perTurnSummary}";
                var fbpSummary = SummarizeNonDefaultFirstBattlePolicy(dr?["first_battle_policy"] as JObject);
                if (!string.IsNullOrEmpty(fbpSummary)) summary += $"，{fbpSummary}";
                var dtSummary = SummarizeNonDefaultTiming(dr?["default_timing"] as JObject);
                if (!string.IsNullOrEmpty(dtSummary)) summary += $"，{dtSummary}";
                return summary;
            }
            default:
                return "";
        }
    }

    private static bool HasCustomCardRuleFilter(JObject rule) =>
        (rule["custom_filter"]?.Type == JTokenType.String && (string)rule["custom_filter"]! is "customized" or "uncustomized")
        || (HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mcc) && mcc is >= 1 and <= 3)
        || rule["custom_option_ids"] is JArray { Count: > 0 };

    private static bool HasCardRuleHandPrecondition(JObject rule) =>
        rule["hand_contains_card_ids"] is JArray { Count: > 0 }
        || rule["hand_excludes_card_ids"] is JArray { Count: > 0 };

    private static bool HasCustomSequenceFilter(JObject seq) =>
        (seq["source_custom_filter"]?.Type == JTokenType.String && (string)seq["source_custom_filter"]! is "customized" or "uncustomized")
        || (seq["target_custom_filter"]?.Type == JTokenType.String && (string)seq["target_custom_filter"]! is "customized" or "uncustomized");

    private static int CountDrinkHandPreconditions(JArray? rules)
    {
        if (rules == null) return 0;
        return rules.OfType<JObject>().Count(r =>
            r["hand_contains_card_ids"] is JArray { Count: > 0 }
            || r["hand_excludes_card_ids"] is JArray { Count: > 0 }
            || (HifStrategyV2Store.IsInt(r["min_playable_cards"], out var mpc) && mpc >= 1));
    }

    private static int CountDrinkMakeHandRoom(JArray? rules)
    {
        if (rules == null) return 0;
        return rules.OfType<JObject>().Count(r =>
            r["make_hand_room"]?.Type == JTokenType.Boolean && (bool)r["make_hand_room"]!);
    }

    private static string SummarizeDrinkPerTurnCaps(JArray? rules)
    {
        if (rules == null) return "";
        var caps = rules.OfType<JObject>()
            .Select(HifStrategyV2Store.GetDrinkRuleMaxUsesPerTurn)
            .Where(c => c.HasValue)
            .Select(c => c!.Value)
            .ToList();
        if (caps.Count == 0) return "";
        if (caps.Count == 1) return $"单回合最多 {caps[0].ToString(CultureInfo.InvariantCulture)} 瓶";
        var distinct = caps.Distinct().Select(c => c.ToString(CultureInfo.InvariantCulture)).ToList();
        var capText = distinct.Count == 1 ? distinct[0] : string.Join("/", distinct);
        return $"单回合最多 {capText} 瓶（{caps.Count} 条）";
    }

    private static int CountSwapOutCardUpgradePrefs(JObject? swapOutOptions)
    {
        if (swapOutOptions == null) return 0;
        var count = 0;
        foreach (var prop in swapOutOptions.Properties())
        {
            if (prop.Value is JObject entry
                && entry["upgrade_preference"]?.Type == JTokenType.String
                && (string)entry["upgrade_preference"]! is { } pref
                && Array.IndexOf(HifStrategyV2Store.ValidSwapOutCardUpgradePrefs, pref) >= 0
                && !string.Equals(pref, HifStrategyV2Store.DefaultSwapOutCardUpgradePref, StringComparison.Ordinal))
            {
                count++;
            }
        }
        return count;
    }

    private static int CountEffectiveDrinkLimits(JObject? limits)
    {
        if (limits == null) return 0;
        var count = 0;
        foreach (var prop in limits.Properties())
        {
            if (prop.Value is JObject entry
                && (HifStrategyV2Store.IsInt(entry["max"], out _)
                    || HifStrategyV2Store.IsInt(entry["pre_battle2_max"], out _)))
            {
                count++;
            }
        }
        return count;
    }

    private static string FormatLessonCategory(string? category) => category switch
    {
        "好调" => "好调/好印象/強気",
        "集中" => "集中/元気/全力",
        "不限" => "不限",
        null => "好调/好印象/強気",
        _ => category
    };

    private static string SummarizeNonDefaultUnconfiguredPolicy(JObject? battle)
    {
        if (battle == null) return "";
        var rawPolicy = (string?)battle["unconfigured_card_policy"] ?? "default";
        var policy = rawPolicy == "smart" ? "default" : rawPolicy;
        var pref = battle["unconfigured_card_preference"] as JObject;
        var lateTurns = HifStrategyV2Store.IsInt(pref?["remaining_turns_lte"], out var lt) ? lt : 3;
        var preferUpgraded = pref?["prefer_upgraded"]?.Type == JTokenType.Boolean && (bool)pref["prefer_upgraded"]!;
        if (policy == "default" && lateTurns == 3 && !preferUpgraded)
            return "";
        return policy switch
        {
            "default" => $"未配置卡=自动分层（收尾≤{lateTurns}回合{(preferUpgraded ? "，优先使用强化卡" : "")}）",
            "mental" => preferUpgraded ? "未配置卡=优先精神卡 (M)（优先使用强化卡）" : "未配置卡=优先精神卡 (M)",
            "active" => preferUpgraded ? "未配置卡=优先行动卡 (A)（优先使用强化卡）" : "未配置卡=优先行动卡 (A)",
            "remaining_turns" => $"未配置卡=按剩余回合切换（收尾≤{lateTurns}回合{(preferUpgraded ? "，优先使用强化卡" : "")}）",
            _ => $"未配置卡={policy}"
        };
    }

    private static string SummarizeCustomShop(JObject? shop)
    {
        if (shop == null) return "";
        var items = new List<string>();
        if (shop["enabled"]?.Type == JTokenType.Boolean && !(bool)shop["enabled"]!)
            items.Add("中场技能卡定制=关");
        if (shop["interval_heal"]?.Type == JTokenType.Boolean && (bool)shop["interval_heal"]!)
            items.Add("未满体力自动回体");
        if (shop["consult_buy_drink"]?.Type == JTokenType.Boolean && (bool)shop["consult_buy_drink"]!)
            items.Add("相谈买饮");
        if (shop["custom_end_buy_drink"]?.Type == JTokenType.Boolean && (bool)shop["custom_end_buy_drink"]!)
            items.Add("定制后买饮");
        if (shop["keep_drink_by_priority"]?.Type == JTokenType.Boolean && (bool)shop["keep_drink_by_priority"]!)
            items.Add("按优先级留饮");
        if (HifStrategyV2Store.IsInt(shop["heal_reserve"], out var hr) && hr > 0)
            items.Add($"回体留 P={hr}");
        if (HifStrategyV2Store.IsInt(shop["drink_reserve"], out var dr) && dr > 0)
            items.Add($"买饮留 P={dr}");
        return items.Count > 0 ? $"中场定制与买饮（{string.Join("、", items)}）" : "";
    }

    private static int CountSwapOutCustomSwitches(JObject? swapOutOptions)
    {
        if (swapOutOptions == null) return 0;
        return swapOutOptions.Properties().Count(p =>
            p.Value is JObject entry
            && (entry["prefer_uncustomized"]?.Type == JTokenType.Boolean
                || entry["allow_customized"]?.Type == JTokenType.Boolean));
    }

    private static int CountDrinkRetrieveRules(JArray? rules)
    {
        if (rules == null) return 0;
        return rules.OfType<JObject>().Count(r => r["retrieve_card_ids"] is JArray { Count: > 0 });
    }

    private static string SummarizeNonDefaultFirstBattlePolicy(JObject? fbp)
    {
        if (fbp == null) return "";
        var enabled = fbp["enabled"]?.Type != JTokenType.Boolean || (bool)fbp["enabled"]!;
        var maxUses = HifStrategyV2Store.IsInt(fbp["max_uses"], out var mu) ? mu : -1;
        var unconfMax = HifStrategyV2Store.IsInt(fbp["unconfigured_max_uses"], out var umu) ? umu : -1;
        if (enabled && maxUses < 0 && unconfMax < 0)
            return "";
        static string Cap(int v) => v < 0 ? "不限量" : $"最多 {v} 瓶";
        return $"一战总上限={Cap(maxUses)}，未配置饮料一战使用={(enabled ? "开" : "关")}（单种上限={Cap(unconfMax)}）";
    }

    private static string SummarizeNonDefaultTiming(JObject? dt)
    {
        if (dt == null) return "";
        var mode = (string?)dt["mode"] ?? "remaining_turn";
        var turn = HifStrategyV2Store.IsInt(dt["turn"], out var t) ? t : 4;
        if (mode == "remaining_turn" && turn == 4)
            return "";
        var label = mode switch
        {
            "first_turn" => "每场第 1 回合",
            "never" => "不自动使用",
            "remaining_turn" => $"剩余回合={turn}",
            _ => mode
        };
        return $"默认时机={label}";
    }
}
