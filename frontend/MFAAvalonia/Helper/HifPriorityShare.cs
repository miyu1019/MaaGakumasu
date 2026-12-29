using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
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
            throw new InvalidOperationException($"分享模块必须包含必选模块（{string.Join("、", RequiredModules)}），缺少：{string.Join("、", missing)}");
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
            throw new InvalidOperationException("源配置校验失败，无法导出：" + string.Join("；", profErrors.Take(5)));

        var selected = NormalizeModules(modules);
        var payload = new JObject();
        var battleCopy = (JObject)profCfg["battle"]!.DeepClone();
        if ((string?)battleCopy["unconfigured_card_policy"] == "smart")
            battleCopy["unconfigured_card_policy"] = "default";
        HifStrategyV2Store.NormalizePriorityValues(battleCopy);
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
                else if (optMod == "drinks" && cloned is JObject drinksClone)
                    HifStrategyV2Store.NormalizeDrinkLimits(drinksClone);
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
        if (package["format"]?.Type != JTokenType.String || (string?)package["format"] != Format)
            errors.Add($"分享包 format 不受支持：{package["format"]}（需使用 Schema v2 分享文件）");
        if (!HifStrategyV2Store.IsInt(package["version"], out var ver) || ver != Version)
            errors.Add($"分享包 version 必须为 {Version}");
        var profession = package["profession"]?.Type == JTokenType.String ? (string)package["profession"]! : null;
        if (profession == null || !HifStrategyV2Store.Professions.Contains(profession))
            errors.Add($"分享包职业无效：{package["profession"]}");
        else if (expectedProfession != null && profession != expectedProfession)
            errors.Add($"分享包职业为 {profession}，请先切换到该职业再导入");

        List<string> selected = [];
        if (package["modules"] is not JArray rawModules || rawModules.Any(m => m.Type != JTokenType.String))
        {
            errors.Add("分享包 modules 必须是字符串数组");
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
            errors.Add("分享包 data 必须是对象");
            return errors;
        }

        if (selected.Count > 0)
        {
            var payloadKeys = payload.Properties().Select(p => p.Name).ToHashSet(StringComparer.Ordinal);
            if (!payloadKeys.SetEquals(selected))
                errors.Add("分享包 data 分区与 modules 声明不一致");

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
                errors.Add("分享包缺少有效 battle 数据");
            }
            if (payload["sequences"] is not JArray)
                errors.Add("分享包 sequences 必须是数组");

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
            throw new InvalidOperationException($"分享包不包含所选模块：{string.Join("、", missingInPkg)}");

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
        target["battle"] = battleMerged;

        foreach (var optMod in OptionalModules)
        {
            if (applyModules.Contains(optMod))
            {
                var cloned = payload[optMod]!.DeepClone();
                if (optMod == "schedule" && cloned is JObject scheduleClone)
                    HifStrategyV2Store.NormalizeScheduleOptionalFlags(scheduleClone);
                else if (optMod == "drinks" && cloned is JObject drinksClone)
                    HifStrategyV2Store.NormalizeDrinkLimits(drinksClone);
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
                var rulesCount = (battle?["card_rules"] as JArray)?.Count ?? 0;
                var preview = cardIds.Count == 0
                    ? "无"
                    : string.Join("、", cardIds.Take(4).Select(catalog.CardName)) + (cardIds.Count > 4 ? $" 等 {cardIds.Count} 张" : "");
                return $"出牌优先级 {cardIds.Count} 张（{preview}），条件规则 {rulesCount} 条";
            }
            case "sequences":
            {
                var seqs = payload["sequences"] as JArray ?? new JArray();
                var names = seqs.OfType<JObject>().Take(3).Select(seq =>
                {
                    var start = catalog.CardName(HifPlaySequenceConfig.SourceCardId(seq));
                    var targets = HifPlaySequenceConfig.Targets(seq).Select(catalog.CardName).ToList();
                    return targets.Count > 0 ? $"{start}→{string.Join("/", targets.Take(2))}" : $"{start}(用饮)";
                }).ToList();
                var tail = seqs.Count > 3 ? $" 等 {seqs.Count} 条" : "";
                return seqs.Count == 0 ? "0 条出牌编排" : $"{seqs.Count} 条（{string.Join("；", names)}{tail}）";
            }
            case "schedule":
            {
                var sch = payload["schedule"] as JObject;
                var l1 = $"{sch?["lesson1_attr"]}/{sch?["lesson1_category"]}";
                var l2 = $"{sch?["lesson2_attr"]}/{sch?["lesson2_category"]}";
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
                    "prefer_first_out" => "优先换出首入卡",
                    "consult_delete" => "相谈删卡",
                    "none" => "无",
                    var other => other ?? "无"
                };
                var summary = $"授业1={l1}，授业2={l2}，第3/6天={d3}/{d6}，二次换卡={swap}";
                var revertUpgrade = sch?["revert_random_upgrade"]?.Type == JTokenType.Boolean && (bool)sch!["revert_random_upgrade"]!;
                var revertChange = sch?["revert_random_change"]?.Type == JTokenType.Boolean && (bool)sch!["revert_random_change"]!;
                if (revertUpgrade && revertChange)
                    return $"{summary}，随机撤回=强化/换卡";
                if (revertUpgrade)
                    return $"{summary}，随机撤回=强化";
                if (revertChange)
                    return $"{summary}，随机撤回=换卡";
                return summary;
            }
            case "acquisition":
            {
                var acq = payload["acquisition"] as JObject;
                var pref = (acq?["preferred_card_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var swap = (acq?["swap_out_card_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var cust = (acq?["customizations"] as JArray)?.Count ?? 0;
                var prefText = pref.Count > 0 ? $"（{string.Join("、", pref.Take(3).Select(catalog.CardName))}{(pref.Count > 3 ? "…" : "")}）" : "";
                return $"优先获取 {pref.Count} 张{prefText}，授业换出 {swap.Count} 张，定制 {cust} 张";
            }
            case "drinks":
            {
                var dr = payload["drinks"] as JObject;
                var pref = (dr?["preferred_drink_ids"] as JArray)?.Select(t => (int)t!).ToList() ?? [];
                var buy = (dr?["shop_buy_drink_ids"] as JArray)?.Count ?? 0;
                var rules = (dr?["battle_rules"] as JArray)?.Count ?? 0;
                var preview = pref.Count > 0 ? $"（{string.Join("、", pref.Take(3).Select(catalog.DrinkName))}{(pref.Count > 3 ? "…" : "")}）" : "";
                var summary = $"单独设置 {pref.Count} 瓶{preview}，商店购买 {buy} 瓶，本战规则 {rules} 条";
                var limitCount = CountEffectiveDrinkLimits(dr?["drink_limits"] as JObject);
                return limitCount > 0 ? $"{summary}，持有上限 {limitCount} 种" : summary;
            }
            default:
                return "";
        }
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
}
