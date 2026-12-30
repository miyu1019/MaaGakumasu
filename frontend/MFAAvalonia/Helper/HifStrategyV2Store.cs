using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.RegularExpressions;

namespace MFAAvalonia.Helper;

public sealed record HifCardMeta(
    int Id,
    string Name,
    string BaseName,
    string OcrTerm,
    string Rarity,
    string Plan,
    string Type,
    string SourceType,
    bool Upgraded,
    bool PriorityOnly);

public sealed record HifCustomOptionMeta(int Id, string Name, int Max);

public sealed record HifDrinkMeta(int Id, string Name, string Rarity, string Plan, string Actions);

public sealed record HifCardSemanticTraits(
    bool ExtraPlay,
    bool HasLimit,
    bool RetainHold,
    bool LegendDoubleImmune,
    bool DirectStaminaCost,
    string? StanceChange,
    bool DoubleNextCard,
    bool ExtraTurn,
    bool ConsumesAllGenki,
    bool ImmediateExtraPlay = false,
    bool ConsumesAllResource = false,
    bool AddsDeckCards = false,
    string CompressionTier = "none");

public sealed record HifCardSemantics(int Id, string Rarity, HifCardSemanticTraits Traits);

public sealed record HifCustomizationSemanticTraits(
    bool RemovesLimit,
    bool GrantsExtraPlay,
    bool AddsRetain,
    bool AddsExtraTurn,
    string? StanceMod);

public sealed record HifCustomizationSemantics(int Id, HifCustomizationSemanticTraits Traits);

/// <summary>可选只读卡牌/定制语义目录（文件缺席时安全降级为空字典，绝不阻断启动或编辑）。</summary>
public sealed class HifCardSemanticsCatalog
{
    public static readonly IReadOnlySet<string> ValidCompressionTiers = new HashSet<string>(StringComparer.Ordinal)
    {
        "safe_free",
        "safe_normal",
        "timing_sensitive",
        "risky",
        "none"
    };

    public static readonly HifCardSemanticsCatalog Empty = new(
        new Dictionary<int, HifCardSemantics>(),
        new Dictionary<int, HifCustomizationSemantics>());

    public IReadOnlyDictionary<int, HifCardSemantics> CardsById { get; }
    public IReadOnlyDictionary<int, HifCustomizationSemantics> CustomizationsById { get; }
    public bool IsAvailable => CardsById.Count > 0 || CustomizationsById.Count > 0;

    private HifCardSemanticsCatalog(
        Dictionary<int, HifCardSemantics> cardsById,
        Dictionary<int, HifCustomizationSemantics> customizationsById)
    {
        CardsById = cardsById;
        CustomizationsById = customizationsById;
    }

    public static HifCardSemanticsCatalog LoadOptional(string? path = null)
    {
        var filePath = path ?? HifLayout.CatalogPath("hif_card_semantics.json");
        if (!File.Exists(filePath))
            return Empty;
        try
        {
            var root = JObject.Parse(File.ReadAllText(filePath, Encoding.UTF8));
            var cards = new Dictionary<int, HifCardSemantics>();
            if (root["cards"] is JObject cardsObj)
            {
                foreach (var prop in cardsObj.Properties())
                {
                    if (!int.TryParse(prop.Name, NumberStyles.None, CultureInfo.InvariantCulture, out var cardId) || cardId <= 0)
                        continue;
                    if (prop.Value is not JObject cardObj) continue;
                    var traits = cardObj["traits"] as JObject;
                    var rarity = cardObj["rarity"]?.Type == JTokenType.String ? (string)cardObj["rarity"]! : "";
                    var consumesAllGenki = ReadBool(traits, "consumes_all_genki");
                    cards[cardId] = new HifCardSemantics(
                        cardId,
                        rarity,
                        new HifCardSemanticTraits(
                            ExtraPlay: ReadBool(traits, "extra_play"),
                            HasLimit: ReadBool(traits, "has_limit"),
                            RetainHold: ReadBool(traits, "retain_hold"),
                            LegendDoubleImmune: ReadBool(traits, "legend_double_immune") || string.Equals(rarity, "L", StringComparison.OrdinalIgnoreCase),
                            DirectStaminaCost: ReadBool(traits, "direct_stamina_cost"),
                            StanceChange: ReadNullableString(traits, "stance_change"),
                            DoubleNextCard: ReadBool(traits, "double_next_card"),
                            ExtraTurn: ReadBool(traits, "extra_turn"),
                            ConsumesAllGenki: consumesAllGenki,
                            ImmediateExtraPlay: ReadBool(traits, "immediate_extra_play"),
                            ConsumesAllResource: ReadBool(traits, "consumes_all_resource") || consumesAllGenki,
                            AddsDeckCards: ReadBool(traits, "adds_deck_cards"),
                            CompressionTier: ReadCompressionTier(traits)));
                }
            }

            var customizations = new Dictionary<int, HifCustomizationSemantics>();
            if (root["customizations"] is JObject custObj)
            {
                foreach (var prop in custObj.Properties())
                {
                    if (!int.TryParse(prop.Name, NumberStyles.None, CultureInfo.InvariantCulture, out var optId) || optId <= 0)
                        continue;
                    if (prop.Value is not JObject entryObj) continue;
                    var traits = entryObj["traits"] as JObject;
                    customizations[optId] = new HifCustomizationSemantics(
                        optId,
                        new HifCustomizationSemanticTraits(
                            RemovesLimit: ReadBool(traits, "removes_limit"),
                            GrantsExtraPlay: ReadBool(traits, "grants_extra_play"),
                            AddsRetain: ReadBool(traits, "adds_retain"),
                            AddsExtraTurn: ReadBool(traits, "adds_extra_turn"),
                            StanceMod: ReadNullableString(traits, "stance_mod")));
                }
            }

            return new HifCardSemanticsCatalog(cards, customizations);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            LoggerHelper.Warning($"HIF 语义目录读取失败，已降级为空目录：{ex.Message}");
            return Empty;
        }
    }

    public bool TryGetCard(int cardId, out HifCardSemantics semantics) =>
        CardsById.TryGetValue(cardId, out semantics!);

    public bool TryGetCustomization(int optionId, out HifCustomizationSemantics semantics) =>
        CustomizationsById.TryGetValue(optionId, out semantics!);

    public List<string> GetSemanticBadges(int cardId, IReadOnlyCollection<int>? customOptionIds = null)
    {
        var badges = new List<string>();
        if (!CardsById.TryGetValue(cardId, out var card))
            return badges;

        // 仅即时再行动（非条件/延迟）记为「使用数+1」。
        var immediateExtraPlay = card.Traits.ImmediateExtraPlay;
        var hasLimit = card.Traits.HasLimit;
        var retainHold = card.Traits.RetainHold;
        var extraTurn = card.Traits.ExtraTurn;
        var stance = card.Traits.StanceChange;

        if (customOptionIds != null)
        {
            foreach (var optId in customOptionIds)
            {
                if (!CustomizationsById.TryGetValue(optId, out var cust)) continue;
                if (cust.Traits.GrantsExtraPlay) immediateExtraPlay = true;
                if (cust.Traits.RemovesLimit) hasLimit = false;
                if (cust.Traits.AddsRetain) retainHold = true;
                if (cust.Traits.AddsExtraTurn) extraTurn = true;
                if (!string.IsNullOrEmpty(cust.Traits.StanceMod)) stance = cust.Traits.StanceMod;
            }
        }

        if (card.Traits.LegendDoubleImmune) badges.Add("L卡不追加发动");
        if (immediateExtraPlay) badges.Add("使用数+1");
        if (extraTurn) badges.Add("回合+1");
        if (retainHold) badges.Add("保留");
        if (hasLimit) badges.Add("限1回");
        if (card.Traits.DirectStaminaCost) badges.Add("体力消费");
        var stanceLabel = stance switch
        {
            "strong" => "強気",
            "preservation" => "温存",
            "full_power" => "全力",
            "leisure" => "悠闲",
            _ => null
        };
        if (stanceLabel != null) badges.Add(stanceLabel);
        return badges;
    }

    private static string ReadCompressionTier(JObject? obj)
    {
        var raw = ReadNullableString(obj, "compression_tier");
        return raw != null && ValidCompressionTiers.Contains(raw) ? raw : "none";
    }

    private static bool ReadBool(JObject? obj, string key) =>
        obj?[key]?.Type == JTokenType.Boolean && (bool)obj[key]!;

    private static string? ReadNullableString(JObject? obj, string key) =>
        obj?[key]?.Type == JTokenType.String && !string.IsNullOrWhiteSpace((string?)obj[key])
            ? (string)obj[key]!
            : null;
}

public sealed record HifEarlyDeckCompressionConfig(
    bool Enabled,
    int MinRemainingTurns,
    string Scope,
    double? Priority,
    bool PrioritizeSafeExtraPlay,
    IReadOnlyList<int> ExcludeCardIds)
{
    public HifEarlyDeckCompressionConfig(bool enabled, int minRemainingTurns, string scope)
        : this(enabled, minRemainingTurns, scope, null, true, [])
    {
    }
}

public sealed record HifLegacyArchiveMarker(
    int SchemaVersion,
    string ArchivedAt,
    IReadOnlyList<string> LegacyFiles,
    string ArchiveDir,
    string ArchiveRelDir,
    string StrategyPath);

public sealed class HifStrategyCatalog
{
    public IReadOnlyDictionary<int, HifCardMeta> CardsById { get; }
    public IReadOnlyDictionary<string, int> CardIdByName { get; }
    public IReadOnlyDictionary<int, IReadOnlyList<HifCustomOptionMeta>> CustomOptionsByCardId { get; }
    public IReadOnlyDictionary<int, HifDrinkMeta> DrinksById { get; }
    public IReadOnlyList<HifDrinkMeta> DrinksOrdered { get; }
    public IReadOnlyList<HifCardMeta> CardsOrdered { get; }
    public string CustomizationRevision { get; }
    public HifCardSemanticsCatalog Semantics { get; }

    private HifStrategyCatalog(
        Dictionary<int, HifCardMeta> cardsById,
        Dictionary<int, IReadOnlyList<HifCustomOptionMeta>> customOptions,
        Dictionary<int, HifDrinkMeta> drinksById,
        List<HifDrinkMeta> drinksOrdered,
        string customizationRevision,
        HifCardSemanticsCatalog semantics)
    {
        CardsById = cardsById;
        CardIdByName = cardsById.Values.ToDictionary(c => c.Name, c => c.Id, StringComparer.Ordinal);
        CustomOptionsByCardId = customOptions;
        DrinksById = drinksById;
        DrinksOrdered = drinksOrdered;
        CardsOrdered = cardsById.Values.OrderBy(c => c.PriorityOnly ? 1 : 0).ThenBy(c => c.Id).ToList();
        CustomizationRevision = customizationRevision;
        Semantics = semantics;
    }

    public static HifStrategyCatalog Load()
    {
        var images = JObject.Parse(File.ReadAllText(HifLayout.CatalogPath("hif_priority_card_images.json"), Encoding.UTF8));
        var priorityCatalog = JObject.Parse(File.ReadAllText(HifLayout.CatalogPath("hif_priority_card_catalog.json"), Encoding.UTF8));
        var targetCatalog = JArray.Parse(File.ReadAllText(HifLayout.CatalogPath("hif_target_card_catalog.json"), Encoding.UTF8));
        var customCatalog = JObject.Parse(File.ReadAllText(HifLayout.CatalogPath("hif_customization_catalog.json"), Encoding.UTF8));
        var drinkCatalog = JObject.Parse(File.ReadAllText(HifLayout.CatalogPath("hif_drink_catalog.json"), Encoding.UTF8));

        var targetById = new Dictionary<int, JObject>();
        foreach (var item in targetCatalog.OfType<JObject>())
        {
            if (item["id"]?.Type == JTokenType.Integer && (int)item["id"]! is > 0 and var id)
                targetById[id] = item;
        }

        var cardsById = new Dictionary<int, HifCardMeta>();
        foreach (var prop in images.Properties())
        {
            if (prop.Value.Type != JTokenType.Integer) continue;
            var cardId = (int)prop.Value!;
            if (cardId <= 0) continue;
            var name = prop.Name;
            var hasTarget = targetById.TryGetValue(cardId, out var target);
            var prioEntry = priorityCatalog[name] as JObject;
            var baseName = name.TrimEnd('+', '＋');
            var ocrTerm = (string?)prioEntry?["name"] ?? baseName;
            var cardType = (string?)target?["type"] ?? (string?)prioEntry?["type"] ?? (baseName == "眠気" ? "trouble" : "");
            var sourceType = (string?)target?["sourceType"] ?? (cardType == "trouble" ? "trouble" : "");
            var plan = (string?)target?["plan"] ?? (cardType == "trouble" ? "free" : "");
            var rarity = (string?)target?["rarity"] ?? "";
            var upgraded = (bool?)target?["upgraded"] ?? name.EndsWith("+", StringComparison.Ordinal);
            cardsById[cardId] = new HifCardMeta(
                cardId, name, baseName, ocrTerm, rarity, plan, cardType, sourceType, upgraded, PriorityOnly: !hasTarget);
        }

        var customOptions = new Dictionary<int, IReadOnlyList<HifCustomOptionMeta>>();
        foreach (var card in (customCatalog["cards"] as JArray ?? new JArray()).OfType<JObject>())
        {
            if (card["id"]?.Type != JTokenType.Integer) continue;
            var cardId = (int)card["id"]!;
            var options = new List<HifCustomOptionMeta>();
            foreach (var opt in (card["options"] as JArray ?? new JArray()).OfType<JObject>())
            {
                if (opt["id"]?.Type == JTokenType.Integer && opt["max"]?.Type == JTokenType.Integer)
                    options.Add(new HifCustomOptionMeta((int)opt["id"]!, (string?)opt["name"] ?? "", (int)opt["max"]!));
            }
            if (options.Count > 0) customOptions[cardId] = options;
        }

        var drinksById = new Dictionary<int, HifDrinkMeta>();
        var drinksOrdered = new List<HifDrinkMeta>();
        foreach (var drink in (drinkCatalog["drinks"] as JArray ?? new JArray()).OfType<JObject>())
        {
            if (drink["id"]?.Type != JTokenType.Integer) continue;
            var id = (int)drink["id"]!;
            if (id <= 0) continue;
            var meta = new HifDrinkMeta(
                id,
                (string?)drink["name"] ?? "",
                (string?)drink["rarity"] ?? "",
                (string?)drink["plan"] ?? "",
                (string?)drink["actions"] ?? "");
            drinksById[id] = meta;
            drinksOrdered.Add(meta);
        }

        var revision = (string?)customCatalog["sourceRevision"] ?? "";
        var semantics = HifCardSemanticsCatalog.LoadOptional();
        return new HifStrategyCatalog(cardsById, customOptions, drinksById, drinksOrdered, revision, semantics);
    }

    public bool HasCard(int cardId) => CardsById.ContainsKey(cardId);
    public bool HasDrink(int drinkId) => DrinksById.ContainsKey(drinkId);
    public bool IsCustomizable(int cardId) => CustomOptionsByCardId.ContainsKey(cardId);
    public string CardName(int cardId) => CardsById.TryGetValue(cardId, out var meta) ? meta.Name : $"#{cardId}";
    public string DrinkName(int drinkId) => DrinksById.TryGetValue(drinkId, out var meta) ? meta.Name : $"#{drinkId}";

    public string CustomOptionName(int cardId, int optionId)
    {
        if (CustomOptionsByCardId.TryGetValue(cardId, out var options))
        {
            foreach (var opt in options)
            {
                if (opt.Id == optionId && !string.IsNullOrWhiteSpace(opt.Name))
                    return opt.Name;
            }
        }
        return $"#{optionId}";
    }

    public (Dictionary<int, int> Targets, List<string> Errors) ResolveCustomOptions(int cardId, JToken? rawOptions)
    {
        var errors = new List<string>();
        var targets = new Dictionary<int, int>();
        if (!CustomOptionsByCardId.TryGetValue(cardId, out var optionList))
        {
            errors.Add($"card_id={cardId} 不在可定制卡牌目录中");
            return (targets, errors);
        }
        var maxima = optionList.ToDictionary(o => o.Id, o => o.Max);
        var nameToId = optionList.ToDictionary(o => o.Name, o => o.Id, StringComparer.Ordinal);

        if (rawOptions is JObject dict)
        {
            foreach (var prop in dict.Properties())
            {
                if (!int.TryParse(prop.Name, NumberStyles.Integer, CultureInfo.InvariantCulture, out var optId))
                {
                    errors.Add($"定制项目键无效: {prop.Name}");
                    continue;
                }
                if (!maxima.TryGetValue(optId, out var max))
                {
                    errors.Add($"card_id={cardId} 不存在定制项目 id={optId}");
                    continue;
                }
                if (!HifStrategyV2Store.IsInt(prop.Value, out var count) || count < 0 || count > max)
                {
                    errors.Add($"card_id={cardId} 定制项目 id={optId} 目标次数无效: {prop.Value}（上限 {max}）");
                    continue;
                }
                if (count > 0) targets[optId] = count;
            }
            return (targets, errors);
        }

        if (rawOptions is not JArray list)
        {
            errors.Add($"card_id={cardId} 的 options 必须是数组或对象");
            return (targets, errors);
        }

        for (var idx = 0; idx < list.Count; idx++)
        {
            var item = list[idx];
            if (item.Type == JTokenType.String)
            {
                var name = (string)item!;
                if (!nameToId.TryGetValue(name, out var optId))
                {
                    errors.Add($"card_id={cardId} options[{idx}] 未知定制项名称: {name}");
                    continue;
                }
                targets[optId] = targets.GetValueOrDefault(optId) + 1;
            }
            else if (HifStrategyV2Store.IsInt(item, out var directId))
            {
                if (!maxima.ContainsKey(directId))
                {
                    errors.Add($"card_id={cardId} options[{idx}] 未知定制项 ID: {directId}");
                    continue;
                }
                targets[directId] = targets.GetValueOrDefault(directId) + 1;
            }
            else if (item is JObject obj)
            {
                int optId = 0;
                var hasId = obj["option_id"] != null && HifStrategyV2Store.IsInt(obj["option_id"], out optId);
                if (!hasId && obj["option_id"] == null && obj["name"]?.Type == JTokenType.String
                    && nameToId.TryGetValue((string)obj["name"]!, out var mappedId))
                {
                    optId = mappedId;
                    hasId = true;
                }
                var countToken = obj["target"] ?? obj["count"];
                var count = 1;
                var validCount = countToken == null || HifStrategyV2Store.IsInt(countToken, out count);
                if (!hasId || !maxima.TryGetValue(optId, out var max))
                {
                    errors.Add($"card_id={cardId} options[{idx}] 定制项无效");
                    continue;
                }
                if (!validCount || count < 1 || count > max)
                {
                    errors.Add($"card_id={cardId} options[{idx}] 目标次数无效（上限 {max}）");
                    continue;
                }
                targets[optId] = targets.GetValueOrDefault(optId) + count;
            }
            else
            {
                errors.Add($"card_id={cardId} options[{idx}] 格式无效");
            }
        }

        foreach (var (optId, count) in targets)
        {
            if (count > maxima[optId])
                errors.Add($"card_id={cardId} 定制项目 id={optId} 累计次数 {count} 超过上限 {maxima[optId]}");
        }
        return (targets, errors);
    }
}

public sealed class HifStrategyV2Store
{
    public const int SchemaVersion = 2;
    public static readonly string[] Professions = ["好调", "集中", "好印象", "元気", "全力", "強気"];

    public static readonly string[] LegacyV1Filenames =
    [
        "cards_priority.json",
        "cards_priority.before_visual_editor.json",
        "hif_drink_profiles.json",
        "hif_custom_card_selection.json",
        "custom_cards.json",
        "play_sequences.json",
        "swap_out_priority.json"
    ];

    public static readonly IReadOnlySet<string> FixedNumericMetrics = new HashSet<string>(StringComparer.Ordinal)
    {
        "remaining_turns",
        "stamina",
        "stamina_max",
        "stamina_pct",
        "genki",
        "full_power",
        "extra_turn",
        "multiplier_pct"
    };

    public static readonly IReadOnlySet<string> ExtendedNumericMetrics = new HashSet<string>(StringComparer.Ordinal)
    {
        "remaining_card_uses",
        "hand_card_count",
        "additional_card_uses",
        "double_card_effect",
        "turns_until_last_main_attr"
    };

    public static readonly IReadOnlySet<string> ExtendedBoolMetrics = new HashSet<string>(StringComparer.Ordinal)
    {
        "is_final_attr_turn"
    };

    public static readonly IReadOnlyDictionary<string, string> HudMetricLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["remaining_turns"] = "剩余回合",
            ["remaining_card_uses"] = "技能卡使用次数",
            ["hand_card_count"] = "手牌张数",
            ["additional_card_uses"] = "技能卡使用数追加",
            ["double_card_effect"] = "技能卡追加发动",
            ["turns_until_last_main_attr"] = "距末次主属性回合",
            ["is_final_attr_turn"] = "是否与末回合同属性",
            ["stamina_pct"] = "体力百分比",
            ["stamina"] = "当前体力",
            ["stamina_max"] = "体力上限",
            ["genki"] = "元气",
            ["multiplier_pct"] = "当前得分倍率",
            ["attribute"] = "当前回合属性 (Vo/Da/Vi)",
            ["extra_turn"] = "剩余追加回合 (+N)",
            ["full_power"] = "全力值",
            ["pointer_state"] = "指针状态",
            ["buff:good_condition"] = "左侧状态 · 好调",
            ["buff:great_condition"] = "左侧状态 · 绝好调",
            ["buff:concentration"] = "左侧状态 · 集中",
            ["buff:good_impression"] = "左侧状态 · 好印象",
            ["buff:enthusiasm"] = "左侧状态 · 干劲（やる気）",
            ["buff:enthusiastic"] = "左侧状态 · 热意"
        };

    public static readonly IReadOnlyDictionary<string, IReadOnlySet<string>> FixedEnumMetrics =
        new Dictionary<string, IReadOnlySet<string>>(StringComparer.Ordinal)
        {
            ["pointer_state"] = new HashSet<string>(StringComparer.Ordinal) { "full_power", "strong", "preserve" },
            ["attribute"] = new HashSet<string>(StringComparer.Ordinal) { "vocal", "dance", "visual" }
        };

    public static readonly IReadOnlySet<string> KnownBuffMetrics = new HashSet<string>(StringComparer.Ordinal)
    {
        "buff:good_condition",
        "buff:great_condition",
        "buff:concentration",
        "buff:good_impression",
        "buff:enthusiasm",
        "buff:enthusiastic"
    };

    public static readonly IReadOnlySet<string> NumericOps = new HashSet<string>(StringComparer.Ordinal) { "<", "<=", "==", "!=", ">=", ">" };
    public static readonly IReadOnlySet<string> EnumOps = new HashSet<string>(StringComparer.Ordinal) { "==", "!=", "in", "not_in" };
    public static readonly IReadOnlySet<string> BoolOps = new HashSet<string>(StringComparer.Ordinal) { "==", "!=" };

    public static readonly IReadOnlySet<string> ValidAttrs = new HashSet<string>(StringComparer.Ordinal) { "Vo", "Da", "Vi" };
    public static readonly IReadOnlySet<string> ValidCategories = new HashSet<string>(StringComparer.Ordinal) { "好调", "集中", "不限" };
    public static readonly IReadOnlySet<string> ValidDay3Actions = new HashSet<string>(StringComparer.Ordinal) { "rest", "supply", "go_out" };
    public static readonly IReadOnlySet<string> ValidDay6Actions = new HashSet<string>(StringComparer.Ordinal) { "rest", "consult" };
    public static readonly IReadOnlySet<string> ValidSecondSwapModes = new HashSet<string>(StringComparer.Ordinal) { "none", "prefer_first_out", "consult_delete" };
    public static readonly IReadOnlySet<string> ValidExam2FailPolicies = new HashSet<string>(StringComparer.Ordinal) { "stop", "retry", "continue", "retry_then_continue", "retry_then_stop" };
    public static readonly IReadOnlySet<string> ValidRecallSwapModes = new HashSet<string>(StringComparer.Ordinal) { "skip", "first", "always", "manual_first", "manual_every" };
    public static readonly IReadOnlySet<string> ValidUnconfiguredPolicies = new HashSet<string>(StringComparer.Ordinal) { "default", "smart", "mental", "active", "remaining_turns" };
    public static readonly IReadOnlySet<string> ValidDrinkTriggers = new HashSet<string>(StringComparer.Ordinal) { "first_turn", "remaining_turn", "combo_only", "never", "hud_condition" };
    public static readonly IReadOnlySet<string> ValidTargetPolicies = new HashSet<string>(StringComparer.Ordinal) { "normal", "reserve_first", "combo_only" };
    public const int DefaultEarlyCompressionMinTurns = 4;
    public const int MinEarlyCompressionTurns = 2;
    public const int MaxEarlyCompressionTurns = 12;
    public const string DefaultEarlyCompressionScope = "unconfigured_only";
    public const bool DefaultEarlyCompressionPrioritizeSafeExtraPlay = true;
    public static readonly IReadOnlySet<string> ValidCompressionScopes = new HashSet<string>(StringComparer.Ordinal) { "unconfigured_only", "include_configured" };
    public static readonly IReadOnlySet<string> ValidCustomFilters = new HashSet<string>(StringComparer.Ordinal) { "any", "customized", "uncustomized" };

    public const string DefaultSwapOutUpgradePolicy = "prefer_unupgraded";
    public const string DefaultSwapOutCardUpgradePref = "inherit";
    public static readonly string[] ValidSwapOutUpgradePolicies = ["prefer_unupgraded", "inherit_for_preferred", "prefer_upgraded"];
    public static readonly string[] ValidSwapOutCardUpgradePrefs = ["inherit", "prefer_unupgraded", "prefer_upgraded"];

    public static readonly IReadOnlyDictionary<string, string> SwapOutUpgradePolicyLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["prefer_unupgraded"] = "不继承 +：优先换出未强化版",
            ["inherit_for_preferred"] = "仅优先获取卡继承 +：换出强化版（其余换未强化版）",
            ["prefer_upgraded"] = "全部继承 +：优先换出强化版"
        };

    public static readonly IReadOnlyDictionary<string, string> SwapOutCardUpgradePrefLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["inherit"] = "跟随全局",
            ["prefer_unupgraded"] = "优先换出未强化版",
            ["prefer_upgraded"] = "优先换出强化版"
        };

    public static string StrategyPath => HifLayout.PersonalPath("strategy_v2.json");
    public static string ArchiveMarkerPath => HifLayout.PersonalPath(".legacy_v1_archived.json");
    public static string DefaultStrategyPath => Path.Combine(AppPaths.DataRoot, "extensions", "hif", "defaults", "strategy_v2.json");

    public HifStrategyCatalog Catalog { get; }
    public JObject Document { get; private set; }
    public string OriginalHash { get; private set; } = "";
    public HifLegacyArchiveMarker? LegacyArchiveMarker { get; private set; }
    public bool IsDirty => _dirtySections.Count > 0;
    public IReadOnlySet<string> DirtySections => _dirtySections;
    public IReadOnlySet<string> DirtyProfessions => _dirtyProfessions;

    private readonly HashSet<string> _dirtySections = new(StringComparer.Ordinal);
    private readonly HashSet<string> _dirtyProfessions = new(StringComparer.Ordinal);

    public event Action? DirtyChanged;

    private HifStrategyV2Store(HifStrategyCatalog catalog, JObject document, string originalHash, HifLegacyArchiveMarker? archiveMarker)
    {
        Catalog = catalog;
        Document = document;
        OriginalHash = originalHash;
        LegacyArchiveMarker = archiveMarker;
    }

    public static HifStrategyV2Store Load()
    {
        var catalog = HifStrategyCatalog.Load();
        var marker = EnsureStrategyV2();
        var path = StrategyPath;
        var bytes = ReadAllBytesShared(path);
        var hash = Convert.ToHexString(SHA256.HashData(bytes));
        var doc = JObject.Parse(Encoding.UTF8.GetString(bytes));
        var errors = ValidateStrategyV2(doc, catalog);
        if (errors.Count > 0)
            throw new InvalidOperationException("strategy_v2.json 配置检查失败：" + string.Join("；", errors.Take(5)));
        if (doc["professions"] is JObject profs)
        {
            foreach (var prof in Professions)
            {
                if (profs[prof]?["battle"] is JObject battle)
                    battle.Remove("decision_mode");
            }
        }
        return new HifStrategyV2Store(catalog, doc, hash, marker);
    }

    public static HifLegacyArchiveMarker? EnsureStrategyV2(DateTime? now = null)
    {
        var strategyPath = StrategyPath;
        var strategyExists = File.Exists(strategyPath);
        var configDir = Path.GetDirectoryName(strategyPath)!;
        var legacyFound = LegacyV1Filenames.Where(name => File.Exists(Path.Combine(configDir, name))).ToList();
        if (strategyExists && legacyFound.Count == 0)
            return ReadLegacyArchiveMarker();

        JObject? defaultData = null;
        if (!strategyExists)
        {
            defaultData = File.Exists(DefaultStrategyPath)
                ? JObject.Parse(File.ReadAllText(DefaultStrategyPath, Encoding.UTF8))
                : BlankStrategyV2();
        }

        if (legacyFound.Count == 0)
        {
            AtomicWriteJson(strategyPath, defaultData!);
            LoggerHelper.Info($"HIF 策略配置: 已初始化默认配置 {strategyPath}");
            return ReadLegacyArchiveMarker();
        }

        var timestamp = now ?? DateTime.Now;
        var tsStr = timestamp.ToString("yyyyMMdd_HHmmss", CultureInfo.InvariantCulture);
        var backupRoot = Path.Combine(AppPaths.DataRoot, "backup");
        var archiveDir = Path.Combine(backupRoot, $"legacy_v1_{tsStr}");
        var suffix = 1;
        while (Directory.Exists(archiveDir) || File.Exists(archiveDir))
        {
            archiveDir = Path.Combine(backupRoot, $"legacy_v1_{tsStr}_{suffix}");
            suffix++;
        }
        Directory.CreateDirectory(archiveDir);

        var archivedFiles = new List<string>();
        foreach (var name in legacyFound)
        {
            var src = Path.Combine(configDir, name);
            var dst = Path.Combine(archiveDir, name);
            File.Copy(src, dst, overwrite: false);
            if (new FileInfo(dst).Length != new FileInfo(src).Length)
                throw new IOException($"旧版配置归档检查失败：{src} -> {dst}");
            archivedFiles.Add(name);
        }

        if (!strategyExists)
            AtomicWriteJson(strategyPath, defaultData!);
        var relDir = Path.GetRelativePath(AppPaths.DataRoot, archiveDir).Replace('\\', '/');
        var markerJson = new JObject
        {
            ["schema_version"] = SchemaVersion,
            ["archived_at"] = timestamp.ToString("yyyy-MM-ddTHH:mm:ss", CultureInfo.InvariantCulture),
            ["legacy_files"] = new JArray(archivedFiles),
            ["archive_dir"] = archiveDir,
            ["archive_rel_dir"] = relDir,
            ["strategy_path"] = "config/hif/strategy_v2.json"
        };
        AtomicWriteJson(ArchiveMarkerPath, markerJson);

        foreach (var name in archivedFiles)
        {
            try { File.Delete(Path.Combine(configDir, name)); }
            catch (IOException ex) { LoggerHelper.Warning($"HIF 策略配置: 移除已归档旧文件失败 {name}: {ex.Message}"); }
            catch (UnauthorizedAccessException ex) { LoggerHelper.Warning($"HIF 策略配置: 移除已归档旧文件失败 {name}: {ex.Message}"); }
        }

        if (strategyExists)
            LoggerHelper.Warning($"HIF 策略配置: 检测到旧版策略 [{string.Join(", ", archivedFiles)}]，已原样归档至 {relDir}（保留已有 strategy_v2.json）");
        else
            LoggerHelper.Warning($"HIF 策略配置: 检测到旧版策略 [{string.Join(", ", archivedFiles)}]，已原样归档至 {relDir} 并生成默认 strategy_v2.json");
        return ParseArchiveMarker(markerJson);
    }

    public static HifLegacyArchiveMarker? ReadLegacyArchiveMarker()
    {
        var markerPath = ArchiveMarkerPath;
        if (!File.Exists(markerPath)) return null;
        try
        {
            return ParseArchiveMarker(JObject.Parse(Encoding.UTF8.GetString(ReadAllBytesShared(markerPath))));
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    public void DismissLegacyArchiveMarker()
    {
        LegacyArchiveMarker = null;
        try
        {
            if (File.Exists(ArchiveMarkerPath)) File.Delete(ArchiveMarkerPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LoggerHelper.Warning($"HIF 策略配置: 清除归档横幅标记失败：{ex.Message}");
        }
    }

    private static HifLegacyArchiveMarker? ParseArchiveMarker(JObject obj)
    {
        var rel = (string?)obj["archive_rel_dir"] ?? "";
        var dir = (string?)obj["archive_dir"] ?? "";
        if (string.IsNullOrWhiteSpace(rel) && string.IsNullOrWhiteSpace(dir)) return null;
        var files = (obj["legacy_files"] as JArray)?.Values<string>().Where(s => !string.IsNullOrWhiteSpace(s)).Select(s => s!).ToList() ?? [];
        return new HifLegacyArchiveMarker(
            (int?)obj["schema_version"] ?? SchemaVersion,
            (string?)obj["archived_at"] ?? "",
            files,
            dir,
            rel,
            (string?)obj["strategy_path"] ?? "config/hif/strategy_v2.json");
    }

    public JObject Profession(string profession) => (JObject)Document["professions"]![profession]!;
    public JObject Schedule(string profession) => (JObject)Profession(profession)["schedule"]!;
    public JObject Battle(string profession) => (JObject)Profession(profession)["battle"]!;
    public JObject Acquisition(string profession) => (JObject)Profession(profession)["acquisition"]!;
    public JObject Drinks(string profession) => (JObject)Profession(profession)["drinks"]!;

    public void MarkDirty(string section, string profession)
    {
        _dirtySections.Add(section);
        if (!string.IsNullOrWhiteSpace(profession)) _dirtyProfessions.Add(profession);
        DirtyChanged?.Invoke();
    }

    public bool IsSectionDirty(string section) => _dirtySections.Contains(section);

    public void ClearDirty()
    {
        _dirtySections.Clear();
        _dirtyProfessions.Clear();
        DirtyChanged?.Invoke();
    }

    public void Save()
    {
        var path = StrategyPath;
        var currentHash = File.Exists(path) ? Convert.ToHexString(SHA256.HashData(ReadAllBytesShared(path))) : "";
        if (!string.IsNullOrEmpty(OriginalHash) && currentHash != OriginalHash)
            throw new InvalidOperationException("策略文件已在外部被修改，本次未保存。请点击「放弃修改」重新加载后再编辑。");

        // 清理各职业无内容的空编排，归一化旧版 "smart" 策略并同步跟随默认时机的饮料规则。
        foreach (var prof in Professions)
        {
            var battle = Battle(prof);
            if ((string?)battle["unconfigured_card_policy"] == "smart")
                battle["unconfigured_card_policy"] = "default";
            if (battle["play_sequences"] is JArray sequences)
            {
                for (var i = sequences.Count - 1; i >= 0; i--)
                {
                    if (sequences[i] is JObject seq && HifPlaySequenceConfig.IsEmpty(seq))
                        sequences.RemoveAt(i);
                    else if (sequences[i] is JObject validSeq)
                        HifPlaySequenceConfig.Normalize(validSeq, Catalog);
                }
            }
            SyncFollowDefaultDrinkRules(Drinks(prof));
        }

        var errors = ValidateStrategyV2(Document, Catalog);
        if (errors.Count > 0)
            throw new InvalidOperationException(string.Join("；", errors.Take(5)));

        foreach (var prof in Professions)
        {
            var schedule = Schedule(prof);
            SyncScheduleRestDays(schedule);
            NormalizeScheduleOptionalFlags(schedule);
            var battle = Battle(prof);
            SortPriorityCardsByValues(battle);
            NormalizeBattleOptionalFields(battle);
            var acquisition = Acquisition(prof);
            NormalizeAcquisitionOptionalFields(acquisition);
            var drinks = Drinks(prof);
            NormalizeDrinkLimits(drinks);
            NormalizeDrinkRuleOptionalFields(drinks);
        }

        AtomicWriteJson(path, Document);
        OriginalHash = Convert.ToHexString(SHA256.HashData(ReadAllBytesShared(path)));
        ClearDirty();
    }

    /// <summary>允许读写与删除共享的读文件封装，避免 Windows 上与并发原子替换或快照复制互相触发共享冲突。</summary>
    public static byte[] ReadAllBytesShared(string path)
    {
        const int maxAttempts = 5;
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
                using var ms = new MemoryStream(stream.CanSeek && stream.Length is > 0 and <= int.MaxValue ? (int)stream.Length : 4096);
                stream.CopyTo(ms);
                return ms.ToArray();
            }
            catch (Exception ex) when (IsTransientFileLock(ex) && attempt < maxAttempts)
            {
                System.Threading.Thread.Sleep(attempt * 25);
            }
        }
    }

    public static void AtomicWriteJson(string path, JToken data)
    {
        var bytes = new UTF8Encoding(false).GetBytes(data.ToString(Formatting.Indented) + "\n");
        AtomicWriteBytes(path, bytes);
    }

    public static void AtomicWriteBytes(string path, byte[] bytes)
    {
        var dir = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(dir)) Directory.CreateDirectory(dir);
        var temporary = $"{path}.{Guid.NewGuid():N}.tmp";
        try
        {
            File.WriteAllBytes(temporary, bytes);
            MoveWithRetry(temporary, path);
        }
        finally
        {
            if (File.Exists(temporary))
            {
                try { File.Delete(temporary); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }

    private static void MoveWithRetry(string sourcePath, string destinationPath)
    {
        const int maxAttempts = 5;
        for (var attempt = 1; ; attempt++)
        {
            try
            {
                File.Move(sourcePath, destinationPath, overwrite: true);
                return;
            }
            catch (Exception ex) when (IsTransientFileLock(ex) && attempt < maxAttempts)
            {
                System.Threading.Thread.Sleep(attempt * 25);
            }
        }
    }

    private static bool IsTransientFileLock(Exception ex) =>
        (ex is IOException and not FileNotFoundException and not DirectoryNotFoundException)
        || ex is UnauthorizedAccessException;

    public static JObject BlankProfessionStrategy(string profession = "")
    {
        var defaultUnknown = profession == "全力" ? 8.0 : 11.0;
        return new JObject
        {
            ["schedule"] = new JObject
            {
                ["lesson1_attr"] = "Vo",
                ["lesson1_category"] = "好调",
                ["lesson2_attr"] = "Vo",
                ["lesson2_category"] = "好调",
                ["sp_priority"] = new JArray("Da", "Vo", "Vi"),
                ["rest_days"] = new JArray(3, 6),
                ["day3_action"] = "rest",
                ["day6_action"] = "rest",
                ["teacher_event"] = false,
                ["lesson_redraw"] = false,
                ["supply_redraw"] = false,
                ["second_swap_mode"] = "none",
                ["exam1_retry_threshold"] = 0,
                ["exam2_fail_policy"] = "stop",
                ["recall_swap_mode"] = "skip",
                ["use_items"] = new JObject
                {
                    ["support_point"] = false,
                    ["note"] = false
                },
                ["custom_shop"] = new JObject
                {
                    ["enabled"] = true,
                    ["interval_heal"] = false,
                    ["consult_buy_drink"] = false,
                    ["custom_end_buy_drink"] = false,
                    ["keep_drink_by_priority"] = false,
                    ["drink_fallback_buy"] = false,
                    ["heal_reserve"] = 0,
                    ["drink_reserve"] = 0
                }
            },
            ["battle"] = new JObject
            {
                ["priority_card_ids"] = new JArray(),
                ["unknown_priority"] = defaultUnknown,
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
                ["hold_priority_card_ids"] = new JArray(),
                ["hold_priority_ordered"] = true,
                ["card_rules"] = new JArray(),
                ["play_sequences"] = new JArray()
            },
            ["acquisition"] = new JObject
            {
                ["preferred_card_ids"] = new JArray(),
                ["swap_out_card_ids"] = new JArray(),
                ["swap_out_options"] = new JObject(),
                ["auto_clear_trouble"] = true,
                ["customizations"] = new JArray()
            },
            ["drinks"] = new JObject
            {
                ["preferred_drink_ids"] = new JArray(),
                ["keep_drink_ids"] = new JArray(),
                ["shop_buy_drink_ids"] = new JArray(),
                ["disabled_drink_ids"] = new JArray(),
                ["first_battle_policy"] = new JObject
                {
                    ["enabled"] = true,
                    ["max_uses"] = -1,
                    ["unconfigured_max_uses"] = -1
                },
                ["default_timing"] = new JObject
                {
                    ["mode"] = "remaining_turn",
                    ["turn"] = 4
                },
                ["battle_rules"] = new JArray()
            }
        };
    }

    public static JObject BlankStrategyV2()
    {
        var professions = new JObject();
        foreach (var prof in Professions) professions[prof] = BlankProfessionStrategy(prof);
        return new JObject
        {
            ["schema_version"] = SchemaVersion,
            ["professions"] = professions
        };
    }

    public static void SyncScheduleRestDays(JObject schedule)
    {
        var days = (schedule["rest_days"] as JArray)
            ?.Where(t => IsInt(t, out _))
            .Select(t => (int)t!)
            .Where(d => d is >= 1 and <= 6 && d != 3 && d != 6)
            .Distinct()
            .ToList() ?? [];
        if (((string?)schedule["day3_action"] ?? "rest") == "rest") days.Add(3);
        if (((string?)schedule["day6_action"] ?? "rest") == "rest") days.Add(6);
        days.Sort();
        var updated = new JArray(days);
        if (schedule["rest_days"] is not JArray current || !JToken.DeepEquals(current, updated))
            schedule["rest_days"] = updated;
    }

    public static void NormalizeScheduleOptionalFlags(JObject schedule)
    {
        foreach (var key in new[] { "revert_random_upgrade", "revert_random_change" })
        {
            if (schedule[key] is { Type: JTokenType.Boolean } token && !(bool)token!)
                schedule.Remove(key);
        }
    }

    public static void SyncFollowDefaultDrinkRules(JObject drinks)
    {
        if (drinks["battle_rules"] is not JArray rules) return;
        var dt = drinks["default_timing"] as JObject;
        var mode = (string?)dt?["mode"] ?? "remaining_turn";
        if (mode is not ("never" or "first_turn" or "remaining_turn")) return;
        var turn = IsInt(dt?["turn"], out var tv) ? Math.Clamp(tv, 1, 99) : 4;
        foreach (var rule in rules.OfType<JObject>())
        {
            if (rule["follow_default"]?.Type == JTokenType.Boolean && (bool)rule["follow_default"]!)
            {
                rule["trigger"] = mode;
                if (mode == "remaining_turn") rule["turn"] = turn;
                else rule.Remove("turn");
            }
        }
    }

    public static void NormalizeDrinkLimits(JObject drinks)
    {
        if (drinks["drink_limits"] is not JObject limits) return;
        foreach (var prop in limits.Properties().ToList())
        {
            if (prop.Value is not JObject entry) continue;
            foreach (var key in new[] { "max", "pre_battle2_max" })
            {
                if (entry[key]?.Type == JTokenType.Null)
                    entry.Remove(key);
            }
            if (entry.Count == 0)
                prop.Remove();
        }
        if (limits.Count == 0)
            drinks.Remove("drink_limits");
    }

    public static HifEarlyDeckCompressionConfig EffectiveEarlyDeckCompression(JObject? battle)
    {
        if (battle?["early_deck_compression"] is not JObject cfg)
            return new HifEarlyDeckCompressionConfig(false, DefaultEarlyCompressionMinTurns, DefaultEarlyCompressionScope);
        var enabled = cfg["enabled"]?.Type == JTokenType.Boolean && (bool)cfg["enabled"]!;
        var minTurns = IsInt(cfg["min_remaining_turns"], out var mt)
            ? Math.Clamp(mt, MinEarlyCompressionTurns, MaxEarlyCompressionTurns)
            : DefaultEarlyCompressionMinTurns;
        var rawScope = cfg["scope"]?.Type == JTokenType.String ? (string)cfg["scope"]! : null;
        var scope = rawScope != null && ValidCompressionScopes.Contains(rawScope)
            ? rawScope
            : DefaultEarlyCompressionScope;
        double? priority = cfg["priority"] is { Type: not JTokenType.Null } prioToken
            && IsFiniteNumber(prioToken, out var prioVal) && prioVal >= 0
            ? (Math.Abs(prioVal) <= 1e-9 ? 0.0 : prioVal)
            : null;
        var prioritizeSafeExtraPlay = cfg["prioritize_safe_extra_play"]?.Type == JTokenType.Boolean
            ? (bool)cfg["prioritize_safe_extra_play"]!
            : DefaultEarlyCompressionPrioritizeSafeExtraPlay;
        var excludeCardIds = ReadPositiveIntIdList(cfg["exclude_card_ids"]);
        return new HifEarlyDeckCompressionConfig(enabled, minTurns, scope, priority, prioritizeSafeExtraPlay, excludeCardIds);
    }

    public static JObject BuildEarlyDeckCompressionObject(HifEarlyDeckCompressionConfig config)
    {
        if (!config.Enabled)
            return new JObject { ["enabled"] = false };
        var obj = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = Math.Clamp(config.MinRemainingTurns, MinEarlyCompressionTurns, MaxEarlyCompressionTurns),
            ["scope"] = ValidCompressionScopes.Contains(config.Scope) ? config.Scope : DefaultEarlyCompressionScope
        };
        if (config.Priority is { } prio && double.IsFinite(prio) && prio >= 0)
            obj["priority"] = ToCanonicalPriorityToken(prio);
        if (!config.PrioritizeSafeExtraPlay)
            obj["prioritize_safe_extra_play"] = false;
        if (config.ExcludeCardIds is { Count: > 0 })
        {
            var deduped = new List<int>(config.ExcludeCardIds.Count);
            var seen = new HashSet<int>();
            foreach (var id in config.ExcludeCardIds)
            {
                if (id > 0 && seen.Add(id))
                    deduped.Add(id);
            }
            if (deduped.Count > 0)
                obj["exclude_card_ids"] = new JArray(deduped);
        }
        return obj;
    }

    public static void SetEarlyDeckCompression(JObject battle, HifEarlyDeckCompressionConfig config)
    {
        ArgumentNullException.ThrowIfNull(battle);
        if (!config.Enabled)
        {
            battle.Remove("early_deck_compression");
            return;
        }
        battle["early_deck_compression"] = BuildEarlyDeckCompressionObject(config);
    }

    public static double? GetCompressionPriority(JObject? battle) =>
        EffectiveEarlyDeckCompression(battle).Priority;

    public static void SetCompressionPriority(JObject battle, double? priority)
    {
        ArgumentNullException.ThrowIfNull(battle);
        if (priority is { } p && (!double.IsFinite(p) || p < 0))
            throw new ArgumentOutOfRangeException(nameof(priority), "限1回卡插入位必须是非负有限数字或 null");
        if (battle["early_deck_compression"] is not JObject edc)
        {
            if (priority == null) return;
            edc = new JObject { ["enabled"] = false };
            battle["early_deck_compression"] = edc;
        }
        if (priority == null)
            edc.Remove("priority");
        else
            edc["priority"] = ToCanonicalPriorityToken(priority.Value);
    }

    public static bool GetCompressionPrioritizeSafeExtraPlay(JObject? battle) =>
        EffectiveEarlyDeckCompression(battle).PrioritizeSafeExtraPlay;

    public static void SetCompressionPrioritizeSafeExtraPlay(JObject battle, bool value)
    {
        ArgumentNullException.ThrowIfNull(battle);
        if (battle["early_deck_compression"] is not JObject edc)
        {
            if (value) return;
            edc = new JObject { ["enabled"] = false };
            battle["early_deck_compression"] = edc;
        }
        if (value)
            edc.Remove("prioritize_safe_extra_play");
        else
            edc["prioritize_safe_extra_play"] = false;
    }

    public static IReadOnlyList<int> GetCompressionExcludeCardIds(JObject? battle) =>
        EffectiveEarlyDeckCompression(battle).ExcludeCardIds;

    public static bool IsCompressionExcluded(JObject? battle, int cardId) =>
        cardId > 0 && EffectiveEarlyDeckCompression(battle).ExcludeCardIds.Contains(cardId);

    public static void SetCompressionExcluded(JObject battle, int cardId, bool excluded)
    {
        ArgumentNullException.ThrowIfNull(battle);
        if (cardId <= 0)
            throw new ArgumentOutOfRangeException(nameof(cardId), "cardId 必须是正整数");
        if (battle["early_deck_compression"] is not JObject edc)
        {
            if (!excluded) return;
            edc = new JObject { ["enabled"] = false };
            battle["early_deck_compression"] = edc;
        }
        var list = ReadPositiveIntIdList(edc["exclude_card_ids"]).ToList();
        if (excluded)
        {
            if (!list.Contains(cardId))
                list.Add(cardId);
            edc["exclude_card_ids"] = new JArray(list);
        }
        else if (list.Remove(cardId))
        {
            if (list.Count == 0)
                edc.Remove("exclude_card_ids");
            else
                edc["exclude_card_ids"] = new JArray(list);
        }
    }

    public static string GetSwapOutUpgradePolicy(JObject? acquisition)
    {
        if (acquisition?["swap_out_upgrade_policy"]?.Type == JTokenType.String
            && (string)acquisition["swap_out_upgrade_policy"]! is { } policy
            && Array.IndexOf(ValidSwapOutUpgradePolicies, policy) >= 0)
            return policy;
        return DefaultSwapOutUpgradePolicy;
    }

    public static void SetSwapOutUpgradePolicy(JObject acquisition, string? policy)
    {
        ArgumentNullException.ThrowIfNull(acquisition);
        var normalized = string.IsNullOrWhiteSpace(policy) ? DefaultSwapOutUpgradePolicy : policy;
        if (Array.IndexOf(ValidSwapOutUpgradePolicies, normalized) < 0)
            throw new ArgumentException($"无效换出强化卡策略: {policy}", nameof(policy));
        if (string.Equals(normalized, DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
            acquisition.Remove("swap_out_upgrade_policy");
        else
            acquisition["swap_out_upgrade_policy"] = normalized;
    }

    public static string GetSwapOutCardUpgradePreference(JObject? acquisition, int cardId)
    {
        if (cardId <= 0) return DefaultSwapOutCardUpgradePref;
        var key = cardId.ToString(CultureInfo.InvariantCulture);
        if (acquisition?["swap_out_options"] is JObject opts
            && opts[key] is JObject entry
            && entry["upgrade_preference"]?.Type == JTokenType.String
            && (string)entry["upgrade_preference"]! is { } pref
            && Array.IndexOf(ValidSwapOutCardUpgradePrefs, pref) >= 0)
            return pref;
        return DefaultSwapOutCardUpgradePref;
    }

    public static void SetSwapOutCardUpgradePreference(JObject acquisition, int cardId, string? preference)
    {
        ArgumentNullException.ThrowIfNull(acquisition);
        if (cardId <= 0)
            throw new ArgumentOutOfRangeException(nameof(cardId), "cardId 必须是正整数");
        var normalized = string.IsNullOrWhiteSpace(preference) ? DefaultSwapOutCardUpgradePref : preference;
        if (Array.IndexOf(ValidSwapOutCardUpgradePrefs, normalized) < 0)
            throw new ArgumentException($"无效强化偏好: {preference}", nameof(preference));
        var key = cardId.ToString(CultureInfo.InvariantCulture);
        if (string.Equals(normalized, DefaultSwapOutCardUpgradePref, StringComparison.Ordinal))
        {
            if (acquisition["swap_out_options"] is JObject opts && opts[key] is JObject entry)
            {
                entry.Remove("upgrade_preference");
                if (entry.Count == 0)
                    opts.Remove(key);
            }
            return;
        }
        var swapOpts = acquisition["swap_out_options"] as JObject
            ?? (JObject)(acquisition["swap_out_options"] = new JObject());
        var target = swapOpts[key] as JObject
            ?? (JObject)(swapOpts[key] = new JObject());
        target["upgrade_preference"] = normalized;
    }

    public static int? GetDrinkRuleMaxUsesPerTurn(JObject? rule) =>
        IsInt(rule?["max_uses_per_turn"], out var value) && value >= 1 ? value : null;

    public static void SetDrinkRuleMaxUsesPerTurn(JObject rule, int? maxUsesPerTurn)
    {
        ArgumentNullException.ThrowIfNull(rule);
        if (maxUsesPerTurn is null or <= 0)
            rule.Remove("max_uses_per_turn");
        else
            rule["max_uses_per_turn"] = maxUsesPerTurn.Value;
    }

    private static IReadOnlyList<int> ReadPositiveIntIdList(JToken? token)
    {
        if (token is not JArray arr || arr.Count == 0)
            return [];
        var list = new List<int>(arr.Count);
        var seen = new HashSet<int>();
        foreach (var item in arr)
        {
            if (IsInt(item, out var id) && id > 0 && seen.Add(id))
                list.Add(id);
        }
        return list.Count == 0 ? [] : list;
    }

    private static bool TryNormalizeEarlyDeckCompression(JObject rawEdc, out JObject? normalized)
    {
        normalized = null;
        foreach (var prop in rawEdc.Properties())
        {
            if (prop.Name is not ("enabled" or "min_remaining_turns" or "scope"
                or "priority" or "prioritize_safe_extra_play" or "exclude_card_ids"))
                return false;
        }

        var enabled = false;
        if (rawEdc["enabled"] is { } enToken)
        {
            if (enToken.Type != JTokenType.Boolean) return false;
            enabled = (bool)enToken!;
        }

        var minTurns = DefaultEarlyCompressionMinTurns;
        if (rawEdc["min_remaining_turns"] is { } mtToken)
        {
            if (!IsInt(mtToken, out var mt) || mt < MinEarlyCompressionTurns || mt > MaxEarlyCompressionTurns)
                return false;
            minTurns = mt;
        }

        var scope = DefaultEarlyCompressionScope;
        if (rawEdc["scope"] is { } scopeToken)
        {
            if (scopeToken.Type != JTokenType.String || !ValidCompressionScopes.Contains((string)scopeToken!))
                return false;
            scope = (string)scopeToken!;
        }

        double? priority = null;
        if (rawEdc["priority"] is { Type: not JTokenType.Null } prioToken)
        {
            if (!IsFiniteNumber(prioToken, out var prioVal) || prioVal < 0)
                return false;
            priority = Math.Abs(prioVal) <= 1e-9 ? 0.0 : prioVal;
        }

        var prioritizeSafeExtraPlay = DefaultEarlyCompressionPrioritizeSafeExtraPlay;
        if (rawEdc["prioritize_safe_extra_play"] is { } safeToken)
        {
            if (safeToken.Type != JTokenType.Boolean) return false;
            prioritizeSafeExtraPlay = (bool)safeToken!;
        }

        List<int> excludeIds = [];
        if (rawEdc["exclude_card_ids"] is { } exToken)
        {
            if (exToken is not JArray exArr) return false;
            var seen = new HashSet<int>();
            foreach (var item in exArr)
            {
                if (!IsInt(item, out var id) || id <= 0) return false;
                if (seen.Add(id))
                    excludeIds.Add(id);
            }
        }

        if (!enabled)
            return true;

        normalized = BuildEarlyDeckCompressionObject(
            new HifEarlyDeckCompressionConfig(enabled, minTurns, scope, priority, prioritizeSafeExtraPlay, excludeIds));
        return true;
    }

    public static bool EffectivePreferCustomized(JObject? battle) =>
        battle?["prefer_customized"]?.Type == JTokenType.Boolean ? (bool)battle["prefer_customized"]! : true;

    internal static void NormalizeOptionalIdList(JObject container, string key)
    {
        if (container[key] is not JArray arr) return;
        if (arr.Count == 0)
        {
            container.Remove(key);
            return;
        }
        var deduped = new List<int>(arr.Count);
        var seen = new HashSet<int>();
        foreach (var item in arr)
        {
            if (!IsInt(item, out var id) || id <= 0)
                return;
            if (seen.Add(id))
                deduped.Add(id);
        }
        if (deduped.Count == 0)
            container.Remove(key);
        else if (deduped.Count != arr.Count)
            container[key] = new JArray(deduped);
    }

    internal static void NormalizePullSource(JObject seq, bool removeWhenIncomplete = false)
    {
        var token = seq["pull_source"];
        if (token == null) return;
        if (token.Type == JTokenType.Null)
        {
            seq.Remove("pull_source");
            return;
        }
        if (token is not JObject ps) return;
        if (ps.Properties().Any(p => p.Name is not ("drink_ids" or "conditions" or "make_hand_room")))
            return;

        var drinkIds = new List<int>();
        if (ps["drink_ids"] is { } rawDrinks)
        {
            if (rawDrinks is not JArray dArr) return;
            var seen = new HashSet<int>();
            foreach (var item in dArr)
            {
                if (!IsInt(item, out var did) || did <= 0) return;
                if (seen.Add(did)) drinkIds.Add(did);
            }
        }

        JArray conditions;
        if (ps["conditions"] == null)
            conditions = new JArray();
        else if (ps["conditions"] is JArray cArr)
            conditions = (JArray)cArr.DeepClone();
        else
            return;

        var makeHandRoom = false;
        if (ps["make_hand_room"] is { } rawMakeRoom)
        {
            if (rawMakeRoom.Type != JTokenType.Boolean) return;
            makeHandRoom = (bool)rawMakeRoom!;
        }

        if (drinkIds.Count == 0 && conditions.Count == 0 && !makeHandRoom)
        {
            seq.Remove("pull_source");
            return;
        }

        if (HifPlaySequenceConfig.Targets(seq).Count == 0 || drinkIds.Count == 0)
        {
            if (removeWhenIncomplete)
                seq.Remove("pull_source");
            return;
        }

        var normalized = new JObject
        {
            ["drink_ids"] = new JArray(drinkIds),
            ["conditions"] = conditions
        };
        if (makeHandRoom)
            normalized["make_hand_room"] = true;
        seq["pull_source"] = normalized;
    }

    public static void NormalizeBattleOptionalFields(JObject battle)
    {
        battle.Remove("decision_mode");
        if (battle["prefer_customized"]?.Type == JTokenType.Boolean && (bool)battle["prefer_customized"]!)
            battle.Remove("prefer_customized");
        if (battle["early_deck_compression"] is JObject rawEdc
            && TryNormalizeEarlyDeckCompression(rawEdc, out var normalizedEdc))
        {
            if (normalizedEdc == null)
                battle.Remove("early_deck_compression");
            else
                battle["early_deck_compression"] = normalizedEdc;
        }

        if (battle["card_rules"] is JArray rules)
        {
            foreach (var rule in rules.OfType<JObject>())
            {
                if (rule["custom_filter"]?.Type == JTokenType.String
                    && string.Equals((string)rule["custom_filter"]!, "any", StringComparison.Ordinal))
                    rule.Remove("custom_filter");
                if (rule["min_custom_count"]?.Type == JTokenType.Null)
                    rule.Remove("min_custom_count");
                if (rule["custom_option_ids"] is JArray { Count: 0 })
                    rule.Remove("custom_option_ids");
                NormalizeOptionalIdList(rule, "hand_contains_card_ids");
                NormalizeOptionalIdList(rule, "hand_excludes_card_ids");
            }
        }

        if (battle["play_sequences"] is JArray seqs)
        {
            foreach (var seq in seqs.OfType<JObject>())
            {
                foreach (var cfKey in new[] { "source_custom_filter", "target_custom_filter" })
                {
                    if (seq[cfKey]?.Type == JTokenType.String
                        && string.Equals((string)seq[cfKey]!, "any", StringComparison.Ordinal))
                        seq.Remove(cfKey);
                }
                NormalizePullSource(seq);
            }
        }
    }

    public static void NormalizeAcquisitionOptionalFields(JObject acquisition)
    {
        if (acquisition["swap_out_upgrade_policy"]?.Type == JTokenType.String
            && string.Equals((string)acquisition["swap_out_upgrade_policy"]!, DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
        {
            acquisition.Remove("swap_out_upgrade_policy");
        }
        if (acquisition["swap_out_options"] is JObject opts)
        {
            foreach (var prop in opts.Properties().ToList())
            {
                if (prop.Value is not JObject entry) continue;
                if (entry["upgrade_preference"]?.Type == JTokenType.String
                    && string.Equals((string)entry["upgrade_preference"]!, DefaultSwapOutCardUpgradePref, StringComparison.Ordinal))
                {
                    entry.Remove("upgrade_preference");
                }
                if (entry.Count == 0 && IsCanonicalPositiveIntKey(prop.Name, out _))
                    prop.Remove();
            }
        }
    }

    public static void NormalizeDrinkRuleOptionalFields(JObject drinks)
    {
        if (drinks["battle_rules"] is not JArray rules) return;
        foreach (var rule in rules.OfType<JObject>())
        {
            NormalizeOptionalIdList(rule, "hand_contains_card_ids");
            NormalizeOptionalIdList(rule, "hand_excludes_card_ids");
            if (rule["min_playable_cards"]?.Type == JTokenType.Null)
                rule.Remove("min_playable_cards");
            if (rule["max_uses_per_turn"]?.Type == JTokenType.Null)
                rule.Remove("max_uses_per_turn");
            if (rule["make_hand_room"]?.Type == JTokenType.Boolean && !(bool)rule["make_hand_room"]!)
                rule.Remove("make_hand_room");
        }
    }

    public static JObject NormalizeStrategyV2(JObject document)
    {
        ArgumentNullException.ThrowIfNull(document);
        var normalized = (JObject)document.DeepClone();
        if (normalized["professions"] is JObject profs)
        {
            foreach (var prop in profs.Properties())
            {
                if (prop.Value is not JObject profCfg) continue;
                if (profCfg["battle"] is JObject battle)
                {
                    SortPriorityCardsByValues(battle);
                    NormalizeBattleOptionalFields(battle);
                }
                if (profCfg["acquisition"] is JObject acquisition)
                    NormalizeAcquisitionOptionalFields(acquisition);
                if (profCfg["drinks"] is JObject drinks)
                {
                    NormalizeDrinkLimits(drinks);
                    NormalizeDrinkRuleOptionalFields(drinks);
                }
                if (profCfg["schedule"] is JObject schedule)
                {
                    SyncScheduleRestDays(schedule);
                    NormalizeScheduleOptionalFlags(schedule);
                }
            }
        }
        return normalized;
    }

    public static double ReadPriorityValue(JObject? battle, int cardId, int fallbackIndex)
    {
        if (battle?["priority_values"] is JObject pv)
        {
            var key = cardId.ToString(CultureInfo.InvariantCulture);
            if (IsFiniteNumber(pv[key], out var val) && val >= 0)
                return val == 0 ? 0.0 : val;
        }
        return fallbackIndex;
    }

    public static void NormalizePriorityValues(JObject battle)
    {
        if (battle["priority_values"] is not JObject) return;

        var cardIds = (battle["priority_card_ids"] as JArray)
            ?.Where(t => IsInt(t, out _))
            .Select(t => (int)t!)
            .ToList() ?? [];
        if (cardIds.Count == 0)
        {
            battle.Remove("priority_values");
            return;
        }

        var effective = new double[cardIds.Count];
        var allDefault = true;
        for (var i = 0; i < cardIds.Count; i++)
        {
            var val = ReadPriorityValue(battle, cardIds[i], i);
            effective[i] = val;
            if (Math.Abs(val - i) > 1e-9)
                allDefault = false;
        }

        if (allDefault)
        {
            battle.Remove("priority_values");
            return;
        }

        var normalized = new JObject();
        for (var i = 0; i < cardIds.Count; i++)
            normalized[cardIds[i].ToString(CultureInfo.InvariantCulture)] = ToCanonicalPriorityToken(effective[i]);
        battle["priority_values"] = normalized;
    }

    public static void SortPriorityCardsByValues(JObject battle)
    {
        if (battle["priority_values"] is not JObject) return;

        var cardIds = (battle["priority_card_ids"] as JArray)
            ?.Where(t => IsInt(t, out _))
            .Select(t => (int)t!)
            .ToList() ?? [];
        if (cardIds.Count == 0)
        {
            battle.Remove("priority_values");
            return;
        }

        var items = new List<(int CardId, int OriginalIndex, double Priority)>(cardIds.Count);
        for (var i = 0; i < cardIds.Count; i++)
            items.Add((cardIds[i], i, ReadPriorityValue(battle, cardIds[i], i)));

        items.Sort((a, b) =>
        {
            var cmp = a.Priority.CompareTo(b.Priority);
            return cmp != 0 ? cmp : a.OriginalIndex.CompareTo(b.OriginalIndex);
        });

        battle["priority_card_ids"] = new JArray(items.Select(x => x.CardId));
        var materialized = new JObject();
        foreach (var item in items)
            materialized[item.CardId.ToString(CultureInfo.InvariantCulture)] = ToCanonicalPriorityToken(item.Priority);
        battle["priority_values"] = materialized;
        NormalizePriorityValues(battle);
    }

    private static JValue ToCanonicalPriorityToken(double value)
    {
        if (Math.Abs(value) <= 1e-9)
            return new JValue(0L);
        var rounded = Math.Round(value);
        if (Math.Abs(value - rounded) <= 1e-9 && rounded >= 0 && rounded <= 9007199254740992.0)
            return new JValue((long)rounded);
        return new JValue(value);
    }

    public static string FormatPriorityValue(double value)
    {
        if (Math.Abs(value) <= 1e-9) return "0";
        var rounded = Math.Round(value);
        if (Math.Abs(value - rounded) <= 1e-9 && rounded >= 0 && rounded <= 9007199254740992.0)
            return ((long)rounded).ToString(CultureInfo.InvariantCulture);
        return value.ToString("0.########", CultureInfo.InvariantCulture);
    }

    private static bool IsCanonicalPositiveIntKey(string key, out int value) =>
        int.TryParse(key, NumberStyles.None, CultureInfo.InvariantCulture, out value)
        && value > 0
        && string.Equals(value.ToString(CultureInfo.InvariantCulture), key, StringComparison.Ordinal);

    public static bool IsInt(JToken? token, out int value)
    {
        if (token?.Type == JTokenType.Integer)
        {
            var raw = (long)token!;
            if (raw >= int.MinValue && raw <= int.MaxValue)
            {
                value = (int)raw;
                return true;
            }
        }
        value = 0;
        return false;
    }

    public static bool IsFiniteNumber(JToken? token, out double value)
    {
        if (token?.Type is JTokenType.Integer or JTokenType.Float)
        {
            value = (double)token!;
            return double.IsFinite(value);
        }
        value = 0;
        return false;
    }

    public static List<string> ValidateHudCondition(JToken? token, string path = "condition")
    {
        var errors = new List<string>();
        if (token is not JObject cond)
        {
            errors.Add($"{path}: 条件必须是对象");
            return errors;
        }
        var unknownKeys = cond.Properties().Select(p => p.Name).Where(n => n is not ("metric" or "op" or "value")).OrderBy(n => n, StringComparer.Ordinal).ToList();
        if (unknownKeys.Count > 0)
            errors.Add($"{path}: 含不支持的字段 [{string.Join(", ", unknownKeys)}]");

        var metricToken = cond["metric"];
        var opToken = cond["op"];
        var valueToken = cond["value"];
        if (metricToken?.Type != JTokenType.String || string.IsNullOrEmpty((string?)metricToken))
        {
            errors.Add($"{path}.metric: 必须是非空字符串");
            return errors;
        }
        if (opToken?.Type != JTokenType.String || string.IsNullOrEmpty((string?)opToken))
        {
            errors.Add($"{path}.op: 必须是非空字符串");
            return errors;
        }
        var metric = (string)metricToken!;
        var op = (string)opToken!;

        if (FixedNumericMetrics.Contains(metric) || ExtendedNumericMetrics.Contains(metric))
        {
            if (!NumericOps.Contains(op))
                errors.Add($"{path}.op: 战斗条件 {metric} 不支持运算符 {op}");
            if (metric == "stamina_pct")
            {
                if (!IsFiniteNumber(valueToken, out var num))
                    errors.Add($"{path}.value: 战斗条件 {metric} 的值必须是数字");
                else if (num < 0.0 || num > 100.0)
                    errors.Add($"{path}.value: stamina_pct 必须在 0–100 范围内");
            }
            else
            {
                if (!IsInt(valueToken, out var iv) || iv < 0)
                    errors.Add($"{path}.value: 战斗条件 {metric} 的值必须是非负整数");
            }
            return errors;
        }

        if (ExtendedBoolMetrics.Contains(metric))
        {
            if (!BoolOps.Contains(op))
                errors.Add($"{path}.op: 战斗条件 {metric} 不支持运算符 {op}");
            if (valueToken?.Type != JTokenType.Boolean)
                errors.Add($"{path}.value: 战斗条件 {metric} 的值必须是布尔值");
            return errors;
        }

        if (FixedEnumMetrics.TryGetValue(metric, out var allowed))
        {
            if (!EnumOps.Contains(op))
                errors.Add($"{path}.op: 战斗条件 {metric} 不支持运算符 {op}");
            if (op is "in" or "not_in")
            {
                if (valueToken is not JArray arr || arr.Count == 0
                    || arr.Any(v => v.Type != JTokenType.String || !allowed.Contains((string)v!)))
                    errors.Add($"{path}.value: {metric} 的 {op} 值必须是非空合法选项数组");
            }
            else
            {
                if (valueToken?.Type != JTokenType.String || !allowed.Contains((string)valueToken!))
                    errors.Add($"{path}.value: {metric} 的值必须是合法选项");
            }
            return errors;
        }

        if (metric.StartsWith("buff:", StringComparison.Ordinal))
        {
            if (!KnownBuffMetrics.Contains(metric))
            {
                errors.Add($"{path}.metric: 未知左侧状态 {metric}");
                return errors;
            }
            if (!NumericOps.Contains(op))
            {
                errors.Add($"{path}.op: 左侧状态 {metric} 不支持运算符 {op}");
                return errors;
            }
            if (!IsInt(valueToken, out var bv))
            {
                errors.Add($"{path}.value: 左侧状态 {metric} 的值必须是整数");
                return errors;
            }
            if (bv < 0)
                errors.Add($"{path}.value: 左侧状态 {metric} 不能为负数");
            else if (op is "==" or "!=" && bv == 0)
                errors.Add($"{path}: 左侧状态 {metric} 不允许使用 '{op} 0'（安全保护 / Fail-Safe）");
            else if (op == "<=" && bv <= 0)
                errors.Add($"{path}: 左侧状态 {metric} 不允许使用 '<= 0'（安全保护 / Fail-Safe）");
            else if (op == "<" && bv <= 1)
                errors.Add($"{path}: 左侧状态 {metric} 不允许使用 '< {bv}'（等价于 == 0，违反安全保护 / Fail-Safe）");
            else if (op == ">=" && bv <= 0)
                errors.Add($"{path}: 左侧状态 {metric} 不允许使用 '>= 0'（安全保护：无正向检出保护）");
            return errors;
        }

        errors.Add($"{path}.metric: 不支持的战斗条件 {metric}");
        return errors;
    }

    public static List<string> ValidateConditionsList(JToken? token, string path)
    {
        var errors = new List<string>();
        if (token == null) return errors;
        if (token is not JArray arr)
        {
            errors.Add($"{path}: conditions 必须是数组");
            return errors;
        }
        for (var i = 0; i < arr.Count; i++)
            errors.AddRange(ValidateHudCondition(arr[i], $"{path}[{i}]"));
        return errors;
    }

    private static List<string> ValidateIdList(JToken? token, Func<int, bool> isValid, string path, string label, bool allowDuplicates = false)
    {
        var errors = new List<string>();
        if (token is not JArray arr)
        {
            errors.Add($"{path}: 必须是整数 ID 数组");
            return errors;
        }
        var seen = new HashSet<int>();
        for (var i = 0; i < arr.Count; i++)
        {
            if (!IsInt(arr[i], out var id) || !isValid(id))
            {
                errors.Add($"{path}[{i}]: 无效 {label} {arr[i]}");
                continue;
            }
            if (!allowDuplicates && !seen.Add(id))
                errors.Add($"{path}[{i}]: 重复 {label} {id}");
        }
        return errors;
    }

    public static List<string> ValidateSchedule(JToken? token, string path = "schedule")
    {
        var errors = new List<string>();
        if (token is not JObject schedule)
        {
            errors.Add($"{path}: 必须是对象");
            return errors;
        }
        if (schedule["rest_days"] is { } restToken)
        {
            if (restToken is not JArray arr || arr.Any(d => !IsInt(d, out var iv) || iv < 1 || iv > 6))
                errors.Add($"{path}.rest_days: 必须是 1–6 的整数数组");
            else if (arr.Select(d => (int)d!).Distinct().Count() != arr.Count)
                errors.Add($"{path}.rest_days: 不能含重复天数");
        }
        if (schedule["exam1_retry_threshold"] is { } thr && (!IsInt(thr, out var thrVal) || thrVal < 0))
            errors.Add($"{path}.exam1_retry_threshold: 必须是非负整数");
        if (schedule["exam2_fail_policy"] is { } e2 && (e2.Type != JTokenType.String || !ValidExam2FailPolicies.Contains((string)e2!)))
            errors.Add($"{path}.exam2_fail_policy: 无效策略 {e2}");
        if (schedule["recall_swap_mode"] is { } rsm && (rsm.Type != JTokenType.String || !ValidRecallSwapModes.Contains((string)rsm!)))
            errors.Add($"{path}.recall_swap_mode: 无效回忆切换模式 {rsm}");
        if (schedule["use_items"] is { } uiToken)
        {
            if (uiToken is not JObject uiObj || uiObj.Properties().Any(p => p.Value.Type != JTokenType.Boolean))
                errors.Add($"{path}.use_items: 必须是键值均为布尔的对象");
        }
        if (schedule["custom_shop"] is { } csToken)
        {
            if (csToken is not JObject shop)
                errors.Add($"{path}.custom_shop: 必须是对象");
            else
            {
                foreach (var bk in new[] { "enabled", "interval_heal", "consult_buy_drink", "custom_end_buy_drink", "keep_drink_by_priority", "drink_fallback_buy" })
                    if (shop[bk] != null && shop[bk]!.Type != JTokenType.Boolean)
                        errors.Add($"{path}.custom_shop.{bk}: 必须是布尔值");
                foreach (var ik in new[] { "heal_reserve", "drink_reserve" })
                    if (shop[ik] != null && (!IsInt(shop[ik], out var iv) || iv < 0))
                        errors.Add($"{path}.custom_shop.{ik}: 必须是非负整数");
            }
        }
        foreach (var ak in new[] { "lesson1_attr", "lesson2_attr" })
            if (schedule[ak] is { } av && (av.Type != JTokenType.String || !ValidAttrs.Contains((string)av!)))
                errors.Add($"{path}.{ak}: 必须是 Vo/Da/Vi 之一");
        foreach (var ck in new[] { "lesson1_category", "lesson2_category" })
            if (schedule[ck] is { } cv && (cv.Type != JTokenType.String || !ValidCategories.Contains((string)cv!)))
                errors.Add($"{path}.{ck}: 必须是 好调/集中/不限 之一");
        if (schedule["sp_priority"] is { } spToken)
        {
            if (spToken is not JArray sp || sp.Count != 3 || sp.Any(v => v.Type != JTokenType.String)
                || !sp.Select(v => (string)v!).ToHashSet(StringComparer.Ordinal).SetEquals(ValidAttrs))
                errors.Add($"{path}.sp_priority: 必须是 ['Vo', 'Da', 'Vi'] 的排列");
        }
        if (schedule["day3_action"] is { } d3 && (d3.Type != JTokenType.String || !ValidDay3Actions.Contains((string)d3!)))
            errors.Add($"{path}.day3_action: 无效第3天行动 {d3}");
        if (schedule["day6_action"] is { } d6 && (d6.Type != JTokenType.String || !ValidDay6Actions.Contains((string)d6!)))
            errors.Add($"{path}.day6_action: 无效第6天行动 {d6}");
        if (schedule["second_swap_mode"] is { } ssm && (ssm.Type != JTokenType.String || !ValidSecondSwapModes.Contains((string)ssm!)))
            errors.Add($"{path}.second_swap_mode: 无效二次换卡模式 {ssm}");
        foreach (var bk in new[] { "teacher_event", "lesson_redraw", "supply_redraw", "revert_random_upgrade", "revert_random_change" })
            if (schedule[bk] != null && schedule[bk]!.Type != JTokenType.Boolean)
                errors.Add($"{path}.{bk}: 必须是布尔值");
        return errors;
    }

    public static List<string> ValidatePlaySequences(JToken? token, HifStrategyCatalog catalog, string path = "play_sequences")
    {
        var errors = new List<string>();
        if (token is not JArray sequences)
        {
            errors.Add($"{path}: 必须是数组");
            return errors;
        }
        var seenIds = new HashSet<string>(StringComparer.Ordinal);
        var seenSources = new HashSet<int>();
        var graph = new Dictionary<int, List<int>>();

        for (var idx = 0; idx < sequences.Count; idx++)
        {
            var sp = $"{path}[{idx}]";
            if (sequences[idx] is not JObject seq)
            {
                errors.Add($"{sp}: 必须是对象");
                continue;
            }
            if (seq["id"]?.Type != JTokenType.String || string.IsNullOrWhiteSpace((string?)seq["id"]))
                errors.Add($"{sp}.id: 必须是非空字符串");
            else if (!seenIds.Add((string)seq["id"]!))
                errors.Add($"{sp}.id: 重复编排 ID {seq["id"]}");

            if (seq["name"] != null && seq["name"]!.Type != JTokenType.String)
                errors.Add($"{sp}.name: 必须是字符串");
            errors.AddRange(ValidateConditionsList(seq["conditions"], $"{sp}.conditions"));

            var hasSteps = seq["steps"] != null;
            var hasSource = seq["source_card_id"] != null;
            if (!hasSteps && !hasSource)
            {
                errors.Add($"{sp}: 必须提供 steps 或 source_card_id");
                continue;
            }

            int? sourceCid = null;
            var targetCids = new List<int>();
            var stepCardSteps = new List<int>();
            var stepHasDrinks = false;
            var hadCardStepError = false;

            if (hasSteps)
            {
                if (seq["steps"] is not JArray steps || steps.Count == 0)
                {
                    errors.Add($"{sp}.steps: 必须是非空数组");
                }
                else
                {
                    for (var sIdx = 0; sIdx < steps.Count; sIdx++)
                    {
                        var stp = $"{sp}.steps[{sIdx}]";
                        if (steps[sIdx] is not JObject step)
                        {
                            errors.Add($"{stp}: 必须是对象");
                            continue;
                        }
                        var kind = (string?)step["kind"];
                        if (kind == "card")
                        {
                            if (!IsInt(step["card_id"], out var cid) || !catalog.HasCard(cid))
                            {
                                errors.Add($"{stp}.card_id: 无效 card_id {step["card_id"]}");
                                hadCardStepError = true;
                            }
                            else stepCardSteps.Add(cid);
                        }
                        else if (kind == "drink")
                        {
                            if (!IsInt(step["drink_id"], out var did) || !catalog.HasDrink(did))
                                errors.Add($"{stp}.drink_id: 无效 drink_id {step["drink_id"]}");
                            else stepHasDrinks = true;
                        }
                        else
                        {
                            errors.Add($"{stp}.kind: 必须是 'card' 或 'drink'");
                        }
                    }
                    if (stepCardSteps.Count > 0)
                    {
                        sourceCid = stepCardSteps[0];
                        var seenStepTargets = new HashSet<int>();
                        foreach (var cid in stepCardSteps.Skip(1))
                        {
                            if (cid == sourceCid)
                                errors.Add($"{sp}.steps: 不能包含与起始卡相同的后续卡 {cid}");
                            else if (!seenStepTargets.Add(cid))
                                errors.Add($"{sp}.steps: 后续目标卡重复 {cid}");
                            else
                                targetCids.Add(cid);
                        }
                    }
                    else if (!hasSource && !hadCardStepError)
                    {
                        errors.Add($"{sp}.steps: 编排至少需要一张起始卡（不能为纯饮料编排）");
                    }
                }
            }

            if (hasSource)
            {
                if (!IsInt(seq["source_card_id"], out var cid) || !catalog.HasCard(cid))
                    errors.Add($"{sp}.source_card_id: 无效 card_id {seq["source_card_id"]}");
                else
                {
                    if (stepCardSteps.Count > 0 && stepCardSteps[0] != cid)
                        errors.Add($"{sp}: steps 首个卡牌 {stepCardSteps[0]} 与 source_card_id {cid} 不一致");
                    sourceCid = cid;
                }
            }

            if (seq["target_card_ids"] is { } targetToken)
            {
                errors.AddRange(ValidateIdList(targetToken, catalog.HasCard, $"{sp}.target_card_ids", "card_id"));
                if (targetToken is JArray tArr)
                {
                    var validList = new List<int>();
                    foreach (var item in tArr)
                    {
                        if (IsInt(item, out var tid) && catalog.HasCard(tid))
                        {
                            if (sourceCid is { } sc && tid == sc)
                                errors.Add($"{sp}.target_card_ids: 不能包含起始卡 {sc}");
                            validList.Add(tid);
                        }
                    }
                    targetCids = validList;
                }
            }

            if (seq["wait_turns"] != null && (!IsInt(seq["wait_turns"], out var wt) || wt < 0 || wt > 6))
                errors.Add($"{sp}.wait_turns: 必须是 0–6 的整数");
            if (seq["wait_after_success"] != null && seq["wait_after_success"]!.Type != JTokenType.Boolean)
                errors.Add($"{sp}.wait_after_success: 必须是布尔值");
            if (seq["target_policy"] is { } tp && (tp.Type != JTokenType.String || !ValidTargetPolicies.Contains((string)tp!)))
                errors.Add($"{sp}.target_policy: 无效后续卡策略 {tp}");
            foreach (var cfKey in new[] { "source_custom_filter", "target_custom_filter" })
            {
                if (seq[cfKey] is { } cfToken && (cfToken.Type != JTokenType.String || !ValidCustomFilters.Contains((string)cfToken!)))
                    errors.Add($"{sp}.{cfKey}: 无效定制过滤 {cfToken}");
            }

            var hasBeforeOrAfter = stepHasDrinks && targetCids.Count == 0;
            var hasWaitingDrinks = false;
            if (seq["drinks"] is { } drinksToken)
            {
                if (drinksToken is not JObject drinksObj || drinksObj.Properties().Any(p => p.Name is not ("before" or "after" or "waiting" or "targets")))
                    errors.Add($"{sp}.drinks: 格式无效");
                else
                {
                    foreach (var slot in new[] { "before", "after", "waiting" })
                        if (drinksObj[slot] != null)
                            errors.AddRange(ValidateIdList(drinksObj[slot], catalog.HasDrink, $"{sp}.drinks.{slot}", "drink_id"));
                    if (drinksObj["before"] is JArray { Count: > 0 } || drinksObj["after"] is JArray { Count: > 0 })
                        hasBeforeOrAfter = true;
                    if (drinksObj["waiting"] is JArray { Count: > 0 })
                        hasWaitingDrinks = true;
                    if (drinksObj["targets"] is { } perToken)
                    {
                        if (perToken is not JObject perTarget)
                            errors.Add($"{sp}.drinks.targets: 必须是对象");
                        else
                        {
                            var validTargets = targetCids.Select(c => c.ToString(CultureInfo.InvariantCulture)).ToHashSet(StringComparer.Ordinal);
                            foreach (var entry in perTarget.Properties())
                            {
                                if (!validTargets.Contains(entry.Name))
                                {
                                    errors.Add($"{sp}.drinks.targets.{entry.Name}: 不在目标卡列表中");
                                    continue;
                                }
                                if (entry.Value is not JObject slots || slots.Properties().Any(p => p.Name is not ("before" or "after")))
                                {
                                    errors.Add($"{sp}.drinks.targets.{entry.Name}: 格式无效");
                                    continue;
                                }
                                foreach (var slot in new[] { "before", "after" })
                                    if (slots[slot] != null)
                                        errors.AddRange(ValidateIdList(slots[slot], catalog.HasDrink, $"{sp}.drinks.targets.{entry.Name}.{slot}", "drink_id"));
                            }
                        }
                    }
                }
            }

            if (seq["pull_source"] is { Type: not JTokenType.Null } psToken)
            {
                var psp = $"{sp}.pull_source";
                if (psToken is not JObject ps)
                {
                    errors.Add($"{psp}: 必须是对象或 null");
                }
                else
                {
                    var unknownKeys = ps.Properties()
                        .Select(p => p.Name)
                        .Where(n => n is not ("drink_ids" or "conditions" or "make_hand_room"))
                        .OrderBy(n => n, StringComparer.Ordinal)
                        .ToList();
                    if (unknownKeys.Count > 0)
                        errors.Add($"{psp}: 含不支持的字段 [{string.Join(", ", unknownKeys)}]");

                    var hasPullDrinks = false;
                    if (ps["drink_ids"] is { } pullDrinksToken)
                    {
                        errors.AddRange(ValidateIdList(pullDrinksToken, catalog.HasDrink, $"{psp}.drink_ids", "drink_id"));
                        if (pullDrinksToken is JArray { Count: > 0 })
                            hasPullDrinks = true;
                    }

                    var pullCondsToken = ps["conditions"];
                    errors.AddRange(ValidateConditionsList(pullCondsToken, $"{psp}.conditions"));
                    var hasPullConds = pullCondsToken is JArray { Count: > 0 };

                    var makeHandRoom = false;
                    if (ps["make_hand_room"] is { } makeRoomToken)
                    {
                        if (makeRoomToken.Type != JTokenType.Boolean)
                            errors.Add($"{psp}.make_hand_room: 必须是布尔值");
                        else
                            makeHandRoom = (bool)makeRoomToken!;
                    }

                    if ((hasPullConds || makeHandRoom) && !hasPullDrinks)
                        errors.Add($"{psp}.drink_ids: 配置缺起始卡用饮条件或满5张先腾空位时至少需要 1 瓶饮料");
                    if (targetCids.Count == 0 && (hasPullDrinks || hasPullConds || makeHandRoom))
                        errors.Add($"{psp}: 没有后续卡的编排不能配置缺起始卡用饮");
                }
            }

            if (sourceCid is { } src)
            {
                if (!seenSources.Add(src))
                    errors.Add($"{sp}: 重复起始卡 card_id={src}（同一起始卡仅允许一条编排）");
                if (targetCids.Count == 0 && hasWaitingDrinks)
                    errors.Add($"{sp}: 没有后续卡的编排不能设置等待用饮");
                if (targetCids.Count == 0 && !hasBeforeOrAfter)
                    errors.Add($"{sp}: 空的出牌编排（至少需要后续卡或前置/后置用饮）");
                if (targetCids.Count > 0)
                {
                    if (!graph.TryGetValue(src, out var list)) graph[src] = list = [];
                    list.AddRange(targetCids);
                }
            }
        }

        var visited = new HashSet<int>();
        var visiting = new HashSet<int>();
        bool HasCycle(int node)
        {
            if (visiting.Contains(node)) return true;
            if (visited.Contains(node)) return false;
            visiting.Add(node);
            if (graph.TryGetValue(node, out var nexts))
                foreach (var nxt in nexts)
                    if (HasCycle(nxt)) return true;
            visiting.Remove(node);
            visited.Add(node);
            return false;
        }
        foreach (var node in graph.Keys)
        {
            if (HasCycle(node))
            {
                errors.Add($"{path}: 出牌编排之间不能形成循环编排");
                break;
            }
        }
        return errors;
    }

    public static List<string> ValidateBattle(JToken? token, HifStrategyCatalog catalog, string path = "battle")
    {
        var errors = new List<string>();
        if (token is not JObject battle)
        {
            errors.Add($"{path}: 必须是对象");
            return errors;
        }
        if (battle["priority_card_ids"] == null)
            errors.Add($"{path}.priority_card_ids: 缺少必填字段");
        else
            errors.AddRange(ValidateIdList(battle["priority_card_ids"], catalog.HasCard, $"{path}.priority_card_ids", "card_id"));

        if (battle["priority_values"] is { } pvToken)
        {
            if (pvToken is not JObject prioValues)
            {
                errors.Add($"{path}.priority_values: 必须是对象");
            }
            else
            {
                foreach (var prop in prioValues.Properties())
                {
                    var pvp = $"{path}.priority_values.{prop.Name}";
                    if (!IsCanonicalPositiveIntKey(prop.Name, out var cid))
                    {
                        errors.Add($"{pvp}: 键必须是整数 card_id");
                        continue;
                    }
                    if (!catalog.HasCard(cid))
                    {
                        errors.Add($"{pvp}: 无效 card_id");
                        continue;
                    }
                    if (!IsFiniteNumber(prop.Value, out var prioVal) || prioVal < 0)
                        errors.Add($"{pvp}: 必须是非负数字");
                }
            }
        }

        if (battle["unknown_priority"] != null && (!IsFiniteNumber(battle["unknown_priority"], out var up) || up < 0))
            errors.Add($"{path}.unknown_priority: 必须是非负数字");
        if (battle["unconfigured_card_policy"] is { } ucp && (ucp.Type != JTokenType.String || !ValidUnconfiguredPolicies.Contains((string)ucp!)))
            errors.Add($"{path}.unconfigured_card_policy: 无效策略 {ucp}");

        if (battle["unconfigured_card_preference"] is { } prefToken)
        {
            if (prefToken is not JObject pref)
                errors.Add($"{path}.unconfigured_card_preference: 必须是对象");
            else
            {
                if (pref.Properties().Any(p => p.Name is not ("mode" or "early" or "late" or "remaining_turns_lte" or "prefer_upgraded")))
                    errors.Add($"{path}.unconfigured_card_preference: 含不支持字段");
                if (pref["mode"] != null && (pref["mode"]!.Type != JTokenType.String || (string)pref["mode"]! is not ("none" or "mental" or "active" or "remaining_turns")))
                    errors.Add($"{path}.unconfigured_card_preference.mode: 无效值");
                if (pref["early"] != null && (pref["early"]!.Type != JTokenType.String || (string)pref["early"]! is not ("none" or "mental" or "active")))
                    errors.Add($"{path}.unconfigured_card_preference.early: 无效值");
                if (pref["late"] != null && (pref["late"]!.Type != JTokenType.String || (string)pref["late"]! is not ("none" or "mental" or "active")))
                    errors.Add($"{path}.unconfigured_card_preference.late: 无效值");
                if (pref["remaining_turns_lte"] != null && (!IsInt(pref["remaining_turns_lte"], out var rtl) || rtl < 1 || rtl > 99))
                    errors.Add($"{path}.unconfigured_card_preference.remaining_turns_lte: 必须是 1–99 整数");
                if (pref["prefer_upgraded"] != null && pref["prefer_upgraded"]!.Type != JTokenType.Boolean)
                    errors.Add($"{path}.unconfigured_card_preference.prefer_upgraded: 必须是布尔值");
            }
        }

        foreach (var lf in new[] { "no_extra_turn_card_ids", "hold_priority_card_ids" })
            if (battle[lf] != null)
                errors.AddRange(ValidateIdList(battle[lf], catalog.HasCard, $"{path}.{lf}", "card_id"));
        if (battle["hold_priority_ordered"] != null && battle["hold_priority_ordered"]!.Type != JTokenType.Boolean)
            errors.Add($"{path}.hold_priority_ordered: 必须是布尔值");
        if (battle["prefer_customized"] != null && battle["prefer_customized"]!.Type != JTokenType.Boolean)
            errors.Add($"{path}.prefer_customized: 必须是布尔值");
        if (battle["early_deck_compression"] is { } edcToken)
        {
            if (edcToken is not JObject edc)
            {
                errors.Add($"{path}.early_deck_compression: 必须是对象");
            }
            else
            {
                var unknownKeys = edc.Properties()
                    .Select(p => p.Name)
                    .Where(n => n is not ("enabled" or "min_remaining_turns" or "scope"
                        or "priority" or "prioritize_safe_extra_play" or "exclude_card_ids"))
                    .OrderBy(n => n, StringComparer.Ordinal)
                    .ToList();
                if (unknownKeys.Count > 0)
                    errors.Add($"{path}.early_deck_compression: 含不支持的字段 [{string.Join(", ", unknownKeys)}]");
                if (edc["enabled"] != null && edc["enabled"]!.Type != JTokenType.Boolean)
                    errors.Add($"{path}.early_deck_compression.enabled: 必须是布尔值");
                if (edc["min_remaining_turns"] != null
                    && (!IsInt(edc["min_remaining_turns"], out var mt) || mt < MinEarlyCompressionTurns || mt > MaxEarlyCompressionTurns))
                    errors.Add($"{path}.early_deck_compression.min_remaining_turns: 必须是 {MinEarlyCompressionTurns}–{MaxEarlyCompressionTurns} 整数");
                if (edc["scope"] != null
                    && (edc["scope"]!.Type != JTokenType.String || !ValidCompressionScopes.Contains((string)edc["scope"]!)))
                    errors.Add($"{path}.early_deck_compression.scope: 无效范围 {edc["scope"]}");
                if (edc["priority"] is { Type: not JTokenType.Null } prioToken
                    && (!IsFiniteNumber(prioToken, out var prioVal) || prioVal < 0))
                    errors.Add($"{path}.early_deck_compression.priority: 必须是非负数字或 null");
                if (edc["prioritize_safe_extra_play"] != null && edc["prioritize_safe_extra_play"]!.Type != JTokenType.Boolean)
                    errors.Add($"{path}.early_deck_compression.prioritize_safe_extra_play: 必须是布尔值");
                if (edc["exclude_card_ids"] != null)
                    errors.AddRange(ValidateIdList(edc["exclude_card_ids"], catalog.HasCard, $"{path}.early_deck_compression.exclude_card_ids", "card_id"));
            }
        }

        if (battle["card_rules"] is { } crToken)
        {
            if (crToken is not JArray rules)
                errors.Add($"{path}.card_rules: 必须是数组");
            else
            {
                for (var idx = 0; idx < rules.Count; idx++)
                {
                    var rp = $"{path}.card_rules[{idx}]";
                    if (rules[idx] is not JObject rule)
                    {
                        errors.Add($"{rp}: 必须是对象");
                        continue;
                    }
                    var cidValid = IsInt(rule["card_id"], out var cid) && catalog.HasCard(cid);
                    if (!cidValid)
                        errors.Add($"{rp}.card_id: 无效 card_id {rule["card_id"]}");
                    if (rule["priority_boost"] is { Type: not JTokenType.Null } pb && !IsFiniteNumber(pb, out _))
                        errors.Add($"{rp}.priority_boost: 必须是数字");
                    if (rule["priority_override"] is { Type: not JTokenType.Null } po && (!IsFiniteNumber(po, out var poVal) || poVal < 0))
                        errors.Add($"{rp}.priority_override: 必须是非负数字或 null");
                    if (rule["max_uses_per_battle"] is { Type: not JTokenType.Null } mu && (!IsInt(mu, out var muVal) || muVal < 1))
                        errors.Add($"{rp}.max_uses_per_battle: 必须是正整数或 null");
                    if (rule["gate"] is { Type: not JTokenType.Null } gt && gt.Type != JTokenType.Boolean)
                        errors.Add($"{rp}.gate: 必须是布尔值或 null");
                    if (rule["custom_filter"] is { } cf && (cf.Type != JTokenType.String || !ValidCustomFilters.Contains((string)cf!)))
                        errors.Add($"{rp}.custom_filter: 无效定制过滤 {cf}");
                    if (rule["min_custom_count"] is { Type: not JTokenType.Null } mcc && (!IsInt(mcc, out var mccVal) || mccVal < 1 || mccVal > 3))
                        errors.Add($"{rp}.min_custom_count: 必须是 1–3 的整数或 null");
                    if (rule["custom_option_ids"] is { } optIdsToken)
                    {
                        if (optIdsToken is not JArray optArr)
                        {
                            errors.Add($"{rp}.custom_option_ids: 必须是整数 option_id 数组");
                        }
                        else if (optArr.Count > 0)
                        {
                            IReadOnlyList<HifCustomOptionMeta>? validOpts = null;
                            var hasOpts = cidValid && catalog.CustomOptionsByCardId.TryGetValue(cid, out validOpts);
                            if (cidValid && !hasOpts)
                            {
                                errors.Add($"{rp}.custom_option_ids: card_id={cid} 不在可定制卡牌目录中");
                            }
                            else
                            {
                                var validOptSet = validOpts?.Select(o => o.Id).ToHashSet();
                                var seenOpts = new HashSet<int>();
                                for (var oIdx = 0; oIdx < optArr.Count; oIdx++)
                                {
                                    if (!IsInt(optArr[oIdx], out var oid) || (validOptSet != null && !validOptSet.Contains(oid)))
                                    {
                                        errors.Add($"{rp}.custom_option_ids[{oIdx}]: 无效定制项 ID {optArr[oIdx]}");
                                        continue;
                                    }
                                    if (!seenOpts.Add(oid))
                                        errors.Add($"{rp}.custom_option_ids[{oIdx}]: 重复定制项 ID {oid}");
                                }
                            }
                        }
                    }
                    if (rule["hand_contains_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["hand_contains_card_ids"], catalog.HasCard, $"{rp}.hand_contains_card_ids", "card_id"));
                    if (rule["hand_excludes_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["hand_excludes_card_ids"], catalog.HasCard, $"{rp}.hand_excludes_card_ids", "card_id"));
                    errors.AddRange(ValidateConditionsList(rule["conditions"], $"{rp}.conditions"));
                }
            }
        }

        if (battle["play_sequences"] != null)
            errors.AddRange(ValidatePlaySequences(battle["play_sequences"], catalog, $"{path}.play_sequences"));
        return errors;
    }

    public static List<string> ValidateAcquisition(JToken? token, HifStrategyCatalog catalog, string path = "acquisition")
    {
        var errors = new List<string>();
        if (token is not JObject acq)
        {
            errors.Add($"{path}: 必须是对象");
            return errors;
        }
        if (acq["preferred_card_ids"] != null)
            errors.AddRange(ValidateIdList(acq["preferred_card_ids"], catalog.HasCard, $"{path}.preferred_card_ids", "card_id"));
        if (acq["swap_out_card_ids"] != null)
            errors.AddRange(ValidateIdList(acq["swap_out_card_ids"], catalog.HasCard, $"{path}.swap_out_card_ids", "card_id"));
        if (acq["auto_clear_trouble"] != null && acq["auto_clear_trouble"]!.Type != JTokenType.Boolean)
            errors.Add($"{path}.auto_clear_trouble: 必须是布尔值");
        if (acq["swap_out_upgrade_policy"] is { } supToken
            && (supToken.Type != JTokenType.String || Array.IndexOf(ValidSwapOutUpgradePolicies, (string)supToken!) < 0))
            errors.Add($"{path}.swap_out_upgrade_policy: 无效换出强化卡策略 {supToken}");

        if (acq["swap_out_options"] is { } soToken)
        {
            if (soToken is not JObject opts)
                errors.Add($"{path}.swap_out_options: 必须是对象");
            else
            {
                foreach (var prop in opts.Properties())
                {
                    if (!int.TryParse(prop.Name, NumberStyles.Integer, CultureInfo.InvariantCulture, out var cid))
                    {
                        errors.Add($"{path}.swap_out_options.{prop.Name}: 键必须是整数 card_id");
                        continue;
                    }
                    if (!catalog.HasCard(cid))
                    {
                        errors.Add($"{path}.swap_out_options.{prop.Name}: 无效 card_id");
                        continue;
                    }
                    if (prop.Value is not JObject rule)
                    {
                        errors.Add($"{path}.swap_out_options.{prop.Name}: 值必须是对象");
                        continue;
                    }
                    foreach (var bk in new[] { "prefer_uncustomized", "allow_customized" })
                        if (rule[bk] != null && rule[bk]!.Type != JTokenType.Boolean)
                            errors.Add($"{path}.swap_out_options.{prop.Name}.{bk}: 必须是布尔值");
                    if (rule["upgrade_preference"] is { } upToken
                        && (upToken.Type != JTokenType.String || Array.IndexOf(ValidSwapOutCardUpgradePrefs, (string)upToken!) < 0))
                        errors.Add($"{path}.swap_out_options.{prop.Name}.upgrade_preference: 无效强化偏好 {upToken}");
                }
            }
        }

        if (acq["customizations"] is { } custToken)
        {
            if (custToken is not JArray custs)
                errors.Add($"{path}.customizations: 必须是数组");
            else
            {
                var seen = new HashSet<int>();
                for (var idx = 0; idx < custs.Count; idx++)
                {
                    var cp = $"{path}.customizations[{idx}]";
                    if (custs[idx] is not JObject entry)
                    {
                        errors.Add($"{cp}: 必须是对象");
                        continue;
                    }
                    if (!IsInt(entry["card_id"], out var cid) || !catalog.HasCard(cid))
                    {
                        errors.Add($"{cp}.card_id: 无效 card_id {entry["card_id"]}");
                        continue;
                    }
                    if (!seen.Add(cid))
                        errors.Add($"{cp}.card_id: 重复定制卡牌 {cid}");
                    if (entry["protect_from_swap_out"] != null && entry["protect_from_swap_out"]!.Type != JTokenType.Boolean)
                        errors.Add($"{cp}.protect_from_swap_out: 必须是布尔值");
                    var rawOpts = entry["options"];
                    if (rawOpts is JArray { Count: > 0 } or JObject { Count: > 0 })
                    {
                        var (_, optErrors) = catalog.ResolveCustomOptions(cid, rawOpts);
                        errors.AddRange(optErrors.Select(err => $"{cp}: {err}"));
                    }
                    else if (rawOpts != null && rawOpts is not (JArray or JObject))
                    {
                        errors.Add($"{cp}.options: 必须是数组或对象");
                    }
                }
            }
        }
        return errors;
    }

    public static List<string> ValidateDrinks(JToken? token, HifStrategyCatalog catalog, string path = "drinks")
    {
        var errors = new List<string>();
        if (token is not JObject drinks)
        {
            errors.Add($"{path}: 必须是对象");
            return errors;
        }
        foreach (var f in new[] { "preferred_drink_ids", "keep_drink_ids", "shop_buy_drink_ids", "disabled_drink_ids" })
            if (drinks[f] != null)
                errors.AddRange(ValidateIdList(drinks[f], catalog.HasDrink, $"{path}.{f}", "drink_id"));

        if (drinks["drink_limits"] is { } dlToken)
        {
            if (dlToken is not JObject limits)
            {
                errors.Add($"{path}.drink_limits: 必须是对象");
            }
            else
            {
                foreach (var prop in limits.Properties())
                {
                    var lp = $"{path}.drink_limits.{prop.Name}";
                    if (!IsCanonicalPositiveIntKey(prop.Name, out var did))
                    {
                        errors.Add($"{lp}: 键必须是规范正整数 drink_id");
                        continue;
                    }
                    if (!catalog.HasDrink(did))
                    {
                        errors.Add($"{lp}: 无效 drink_id {did}");
                        continue;
                    }
                    if (prop.Value is not JObject entry)
                    {
                        errors.Add($"{lp}: 值必须是对象");
                        continue;
                    }
                    var unknownKeys = entry.Properties()
                        .Select(p => p.Name)
                        .Where(n => n is not ("max" or "pre_battle2_max"))
                        .OrderBy(n => n, StringComparer.Ordinal)
                        .ToList();
                    if (unknownKeys.Count > 0)
                        errors.Add($"{lp}: 含不支持的字段 [{string.Join(", ", unknownKeys)}]");
                    if (entry["max"] is { Type: not JTokenType.Null } maxToken
                        && (!IsInt(maxToken, out var maxVal) || maxVal < 1 || maxVal > 4))
                    {
                        errors.Add($"{lp}.max: 必须是 1..4 整数或 null");
                    }
                    if (entry["pre_battle2_max"] is { Type: not JTokenType.Null } pre2Token
                        && (!IsInt(pre2Token, out var pre2Val) || pre2Val < 0 || pre2Val > 4))
                    {
                        errors.Add($"{lp}.pre_battle2_max: 必须是 0..4 整数或 null");
                    }
                }
            }
        }

        if (drinks["first_battle_policy"] is { } fbpToken)
        {
            if (fbpToken is not JObject fbp)
                errors.Add($"{path}.first_battle_policy: 必须是对象");
            else
            {
                if (fbp["enabled"] != null && fbp["enabled"]!.Type != JTokenType.Boolean)
                    errors.Add($"{path}.first_battle_policy.enabled: 必须是布尔值");
                foreach (var k in new[] { "max_uses", "unconfigured_max_uses" })
                    if (fbp[k] != null && (!IsInt(fbp[k], out var iv) || iv < -1 || iv > 4))
                        errors.Add($"{path}.first_battle_policy.{k}: 必须是 -1..4 整数");
            }
        }

        if (drinks["default_timing"] is { } dtToken)
        {
            if (dtToken is not JObject dt)
                errors.Add($"{path}.default_timing: 必须是对象");
            else
            {
                var mode = dt["mode"]?.Type == JTokenType.String ? (string)dt["mode"]! : null;
                if (mode is not ("never" or "first_turn" or "remaining_turn"))
                    errors.Add($"{path}.default_timing.mode: 无效模式 {dt["mode"]}");
                else if (mode == "remaining_turn" && (!IsInt(dt["turn"], out var turn) || turn < 1 || turn > 99))
                    errors.Add($"{path}.default_timing.turn: 必须是 1–99 整数");
            }
        }

        if (drinks["battle_rules"] is { } brToken)
        {
            if (brToken is not JArray rules)
                errors.Add($"{path}.battle_rules: 必须是数组");
            else
            {
                var seenIds = new HashSet<string>(StringComparer.Ordinal);
                for (var idx = 0; idx < rules.Count; idx++)
                {
                    var rp = $"{path}.battle_rules[{idx}]";
                    if (rules[idx] is not JObject rule)
                    {
                        errors.Add($"{rp}: 必须是对象");
                        continue;
                    }
                    if (rule["id"]?.Type != JTokenType.String || string.IsNullOrWhiteSpace((string?)rule["id"]))
                        errors.Add($"{rp}.id: 必须是非空字符串");
                    else if (!seenIds.Add((string)rule["id"]!))
                        errors.Add($"{rp}.id: 重复饮料规则 ID {rule["id"]}");
                    if (!IsInt(rule["drink_id"], out var did) || !catalog.HasDrink(did))
                        errors.Add($"{rp}.drink_id: 无效 drink_id {rule["drink_id"]}");
                    var trigger = rule["trigger"]?.Type == JTokenType.String ? (string)rule["trigger"]! : null;
                    if (trigger == null || !ValidDrinkTriggers.Contains(trigger))
                        errors.Add($"{rp}.trigger: 无效触发时机 {rule["trigger"]}");
                    else if (trigger == "remaining_turn")
                    {
                        var turnToken = rule["turn"];
                        var hasTurnCond = rule["conditions"] is JArray conds && conds.OfType<JObject>().Any(c => (string?)c["metric"] == "remaining_turns");
                        if ((turnToken == null || turnToken.Type == JTokenType.Null) && !hasTurnCond)
                            errors.Add($"{rp}.turn: remaining_turn 触发必须提供 turn 或 remaining_turns 条件");
                        else if (turnToken != null && turnToken.Type != JTokenType.Null && (!IsInt(turnToken, out var tv) || tv < 1 || tv > 99))
                            errors.Add($"{rp}.turn: 必须是 1–99 整数");
                    }
                    else if (trigger == "hud_condition")
                    {
                        var conds = rule["conditions"];
                        if (conds == null || conds.Type == JTokenType.Null || (conds is JArray condArr && condArr.Count == 0))
                            errors.Add($"{rp}.conditions: hud_condition 触发至少需要 1 条战斗条件");
                    }
                    foreach (var bk in new[] { "first_battle_enabled", "second_battle_enabled", "follow_default", "make_hand_room" })
                        if (rule[bk] != null && rule[bk]!.Type != JTokenType.Boolean)
                            errors.Add($"{rp}.{bk}: 必须是布尔值");
                    if (rule["first_battle_max_uses"] != null && (!IsInt(rule["first_battle_max_uses"], out var fbm) || fbm < -1 || fbm > 4))
                        errors.Add($"{rp}.first_battle_max_uses: 必须是 -1..4 整数");
                    errors.AddRange(ValidateConditionsList(rule["conditions"], $"{rp}.conditions"));
                    if (rule["retrieve_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["retrieve_card_ids"], catalog.HasCard, $"{rp}.retrieve_card_ids", "card_id"));
                    if (rule["hand_contains_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["hand_contains_card_ids"], catalog.HasCard, $"{rp}.hand_contains_card_ids", "card_id"));
                    if (rule["hand_excludes_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["hand_excludes_card_ids"], catalog.HasCard, $"{rp}.hand_excludes_card_ids", "card_id"));
                    if (rule["min_playable_cards"] is { Type: not JTokenType.Null } mpc && (!IsInt(mpc, out var mpcVal) || mpcVal < 1))
                        errors.Add($"{rp}.min_playable_cards: 必须是正整数或 null");
                    if (rule["max_uses_per_turn"] is { Type: not JTokenType.Null } mut && (!IsInt(mut, out var mutVal) || mutVal < 1))
                        errors.Add($"{rp}.max_uses_per_turn: 必须是正整数或 null");
                }
            }
        }
        return errors;
    }

    public static List<string> ValidateProfessionStrategy(JToken? token, HifStrategyCatalog catalog, string path = "profession")
    {
        var errors = new List<string>();
        if (token is not JObject prof)
        {
            errors.Add($"{path}: 必须是对象");
            return errors;
        }
        foreach (var section in new[] { "schedule", "battle", "acquisition", "drinks" })
            if (prof[section] == null)
                errors.Add($"{path}.{section}: 缺少必填分区");
        if (prof["schedule"] != null) errors.AddRange(ValidateSchedule(prof["schedule"], $"{path}.schedule"));
        if (prof["battle"] != null) errors.AddRange(ValidateBattle(prof["battle"], catalog, $"{path}.battle"));
        if (prof["acquisition"] != null) errors.AddRange(ValidateAcquisition(prof["acquisition"], catalog, $"{path}.acquisition"));
        if (prof["drinks"] != null) errors.AddRange(ValidateDrinks(prof["drinks"], catalog, $"{path}.drinks"));
        return errors;
    }

    public static List<string> ValidateStrategyV2(JToken? token, HifStrategyCatalog? catalog = null)
    {
        catalog ??= HifStrategyCatalog.Load();
        var errors = new List<string>();
        if (token is not JObject data)
        {
            errors.Add("strategy_v2: 顶层必须是 JSON 对象");
            return errors;
        }
        if (!IsInt(data["schema_version"], out var ver) || ver != SchemaVersion)
            errors.Add($"schema_version 必须为整数 {SchemaVersion}，实际为 {data["schema_version"]}");
        if (data["professions"] is not JObject professions)
        {
            errors.Add("professions 必须是对象");
            return errors;
        }
        var missing = Professions.Where(p => professions[p] == null).ToList();
        if (missing.Count > 0) errors.Add($"professions 缺少必需职业: [{string.Join(", ", missing)}]");
        var extra = professions.Properties().Select(p => p.Name).Where(p => !Professions.Contains(p)).ToList();
        if (extra.Count > 0) errors.Add($"professions 含未知职业: [{string.Join(", ", extra)}]");
        foreach (var prof in Professions)
        {
            if (professions[prof] != null)
                errors.AddRange(ValidateProfessionStrategy(professions[prof], catalog, $"professions.{prof}"));
        }
        return errors;
    }

    private static readonly Regex ValidationPathPrefixRegex = new(
        @"^(?<path>[^:\s：]+):\s*(?<msg>.+)$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex PathSegmentIndexRegex = new(
        @"^(?<name>[^\[]+)\[(?<idx>\d+)\]$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex CardIdAssignRegex = new(
        @"(\s*)\bcard_id=(\d+)\b",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex DrinkIdAssignRegex = new(
        @"(\s*)\bdrink_id=(\d+)\b",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex InvalidCardIdRegex = new(
        @"无效 card_id(?:\s+(\S+))?",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex DuplicateCardIdRegex = new(
        @"重复 card_id\s+(\d+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex InvalidDrinkIdRegex = new(
        @"无效 drink_id(?:\s+(\S+))?",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex DuplicateDrinkIdRegex = new(
        @"重复 drink_id\s+(\d+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex DuplicateCustomCardRegex = new(
        @"重复定制卡牌\s+(\d+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex SequenceCardIdPhraseRegex = new(
        @"(不能包含与起始卡相同的后续卡|不能包含起始卡|后续目标卡重复)\s+(\d+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex SequenceSourceMismatchRegex = new(
        @"steps 首个卡牌 (\d+) 与 source_card_id (\d+) 不一致",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex CustomOptionIdRegex = new(
        @"定制项目 id=(\d+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex QuotedOpValueRegex = new(
        @"'(==|!=|<=|<|>=|>)\s*(\d+)'",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex BuffMetricPhraseRegex = new(
        @"左侧状态\s+(buff:[a-z_]+)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex StandaloneMetricRegex = new(
        @"(?<![A-Za-z0-9_])(buff:[a-z_]+|remaining_turns|remaining_card_uses|hand_card_count|additional_card_uses|double_card_effect|turns_until_last_main_attr|is_final_attr_turn|stamina_pct|stamina_max|stamina|genki|multiplier_pct|attribute|extra_turn|full_power|pointer_state)(?![A-Za-z0-9_])",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex SchemaVersionErrorRegex = new(
        @"^schema_version 必须为整数 (\d+)，实际为\s*(.*)$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex ProfessionsListErrorRegex = new(
        @"^professions (缺少必需职业|含未知职业):\s*\[(.*)\]$",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex CustomOptionArrayIndexRegex = new(
        @"options\[(\d+)\]\s*",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly IReadOnlyDictionary<string, string> ScheduleFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["rest_days"] = "休息日",
            ["day3_action"] = "第 3 天行动",
            ["day6_action"] = "第 6 天行动",
            ["lesson1_attr"] = "第 1 次授业属性",
            ["lesson1_category"] = "第 1 次授业分类",
            ["lesson2_attr"] = "第 2 次授业属性",
            ["lesson2_category"] = "第 2 次授业分类",
            ["sp_priority"] = "SP 授业属性顺位",
            ["teacher_event"] = "老师活动",
            ["lesson_redraw"] = "授业再抽选",
            ["supply_redraw"] = "支给再抽选",
            ["second_swap_mode"] = "二次换卡模式",
            ["exam1_retry_threshold"] = "本战 1 再挑战分数线",
            ["exam2_fail_policy"] = "本战 2 败退处理",
            ["recall_swap_mode"] = "选拔回忆更换模式",
            ["revert_random_upgrade"] = "随机强化自动撤回",
            ["revert_random_change"] = "随机换卡自动撤回",
            ["use_items"] = "道具使用",
            ["custom_shop"] = "中场定制与商店"
        };

    private static readonly IReadOnlyDictionary<string, string> CustomShopFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["enabled"] = "启用中场技能卡定制",
            ["interval_heal"] = "中场未满体力自动回体",
            ["consult_buy_drink"] = "相谈购买饮料",
            ["custom_end_buy_drink"] = "定制结束后购买饮料",
            ["keep_drink_by_priority"] = "饮料栏满按优先级留饮",
            ["drink_fallback_buy"] = "备用购饮",
            ["heal_reserve"] = "回体保留 P 点数",
            ["drink_reserve"] = "买饮保留 P 点数"
        };

    private static readonly IReadOnlyDictionary<string, string> EarlyCompressionFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["enabled"] = "开关",
            ["min_remaining_turns"] = "生效剩余回合下限",
            ["scope"] = "适用范围",
            ["priority"] = "限 1 回卡插入位",
            ["prioritize_safe_extra_play"] = "先打安全再动卡",
            ["exclude_card_ids"] = "排除卡牌列表"
        };

    private static readonly IReadOnlyDictionary<string, string> CardRuleFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["card_id"] = "目标卡牌",
            ["priority_boost"] = "优先级调整",
            ["priority_override"] = "指定优先级",
            ["max_uses_per_battle"] = "本场最多使用次数",
            ["gate"] = "使用限制开关",
            ["custom_filter"] = "定制筛选",
            ["min_custom_count"] = "最少定制次数",
            ["custom_option_ids"] = "限定定制项",
            ["hand_contains_card_ids"] = "手牌包含卡牌",
            ["hand_excludes_card_ids"] = "手牌不含卡牌"
        };

    private static readonly IReadOnlyDictionary<string, string> SequenceFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["id"] = "编排标识",
            ["name"] = "编排名称",
            ["source_card_id"] = "起始卡",
            ["target_card_ids"] = "后续卡",
            ["wait_turns"] = "最多等待回合",
            ["wait_after_success"] = "组合完成后，再次打出起始卡仍空过等待",
            ["target_policy"] = "后续卡策略",
            ["source_custom_filter"] = "起始卡定制筛选",
            ["target_custom_filter"] = "后续卡定制筛选"
        };

    private static readonly IReadOnlyDictionary<string, string> DrinkRuleFieldLabels =
        new Dictionary<string, string>(StringComparer.Ordinal)
        {
            ["id"] = "规则标识",
            ["drink_id"] = "目标饮料",
            ["trigger"] = "触发时机",
            ["turn"] = "剩余回合数",
            ["first_battle_enabled"] = "本战 1 启用",
            ["second_battle_enabled"] = "本战 2 启用",
            ["first_battle_max_uses"] = "本战 1 用饮上限",
            ["follow_default"] = "跟随默认时机",
            ["make_hand_room"] = "满 5 张先腾空位",
            ["retrieve_card_ids"] = "指定卡牌",
            ["hand_contains_card_ids"] = "手牌包含卡牌",
            ["hand_excludes_card_ids"] = "手牌不含卡牌",
            ["min_playable_cards"] = "最少可出手牌数",
            ["max_uses_per_turn"] = "单回合最多使用瓶数"
        };

    /// <summary>将底层 schema 校验错误翻译为玩家可读的中文定位与提示，不改变底层 Validate* 原始输出。</summary>
    public static string FormatValidationErrorForUser(string rawError, HifStrategyCatalog? catalog = null)
    {
        if (string.IsNullOrWhiteSpace(rawError))
            return string.Empty;

        var text = rawError.Trim();
        var outerPrefix = string.Empty;
        if (text.StartsWith("strategy_v2.json 配置检查失败：", StringComparison.Ordinal))
        {
            outerPrefix = "策略配置检查失败：";
            text = text["strategy_v2.json 配置检查失败：".Length..].Trim();
        }
        else if (text.StartsWith("源配置检查失败，无法导出：", StringComparison.Ordinal))
        {
            outerPrefix = "源配置检查失败，无法导出：";
            text = text["源配置检查失败，无法导出：".Length..].Trim();
        }
        else if (text.StartsWith("应用后的配置检查失败：", StringComparison.Ordinal))
        {
            outerPrefix = "应用后的配置检查失败：";
            text = text["应用后的配置检查失败：".Length..].Trim();
        }

        if (text.Contains('；'))
        {
            var segments = text.Split('；', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            if (segments.Length > 1 && segments.Any(LooksLikeRawSchemaError))
            {
                return outerPrefix + string.Join("；", segments.Select(s => FormatSingleValidationErrorForUser(s, catalog)));
            }
        }

        return outerPrefix + FormatSingleValidationErrorForUser(text, catalog);
    }

    /// <summary>批量格式化校验错误供界面横幅或弹窗展示，默认最多展示 5 条并附剩余条数提示。</summary>
    public static string FormatValidationErrorsForUser(
        IEnumerable<string> errors,
        HifStrategyCatalog? catalog = null,
        int maxCount = 5)
    {
        if (errors == null)
            return string.Empty;

        var list = errors.Where(e => !string.IsNullOrWhiteSpace(e)).ToList();
        if (list.Count == 0)
            return string.Empty;

        var limit = maxCount > 0 ? Math.Min(maxCount, list.Count) : list.Count;
        var formatted = list.Take(limit).Select(e => FormatValidationErrorForUser(e, catalog));
        var joined = string.Join("；", formatted);
        if (list.Count > limit)
            joined += $"（另有 {list.Count - limit} 项错误）";
        return joined;
    }

    private static bool LooksLikeRawSchemaError(string text)
    {
        if (text.StartsWith("strategy_v2:", StringComparison.Ordinal)
            || text.StartsWith("schema_version ", StringComparison.Ordinal)
            || text.StartsWith("professions ", StringComparison.Ordinal))
            return true;

        var match = ValidationPathPrefixRegex.Match(text);
        if (!match.Success)
            return false;
        return IsKnownValidationPathRoot(match.Groups["path"].Value);
    }

    private static bool IsKnownValidationPathRoot(string path)
    {
        var first = path.Split('.', 2)[0];
        var bracket = first.IndexOf('[');
        if (bracket > 0)
            first = first[..bracket];
        return first is "professions" or "share" or "profession"
            or "schedule" or "battle" or "acquisition" or "drinks"
            or "play_sequences" or "condition" or "strategy_v2";
    }

    private static string FormatSingleValidationErrorForUser(string rawError, HifStrategyCatalog? catalog)
    {
        if (string.Equals(rawError, "strategy_v2: 顶层必须是 JSON 对象", StringComparison.Ordinal))
            return "策略文件格式无效：顶层必须是配置对象";
        if (string.Equals(rawError, "professions 必须是对象", StringComparison.Ordinal))
            return "策略配置的职业数据格式无效";

        var verMatch = SchemaVersionErrorRegex.Match(rawError);
        if (verMatch.Success)
        {
            var actual = string.IsNullOrWhiteSpace(verMatch.Groups[2].Value) ? "空" : verMatch.Groups[2].Value.Trim();
            return $"策略配置版本不兼容（需要版本 {verMatch.Groups[1].Value}，当前为 {actual}）";
        }

        var profListMatch = ProfessionsListErrorRegex.Match(rawError);
        if (profListMatch.Success)
        {
            var items = profListMatch.Groups[2].Value
                .Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);
            return $"策略配置{profListMatch.Groups[1].Value}：{string.Join("、", items)}";
        }

        var match = ValidationPathPrefixRegex.Match(rawError);
        if (match.Success && IsKnownValidationPathRoot(match.Groups["path"].Value))
        {
            var rawPath = match.Groups["path"].Value;
            var rawMessage = match.Groups["msg"].Value.Trim();
            var location = FormatValidationPath(rawPath, rawMessage, catalog);
            var message = FormatValidationMessageBody(rawMessage, catalog);
            return string.IsNullOrEmpty(location) ? message : $"【{location}】{message}";
        }

        return FormatValidationMessageBody(rawError, catalog);
    }

    private static string FormatValidationPath(string rawPath, string rawMessage, HifStrategyCatalog? catalog)
    {
        var segments = rawPath.Split('.', StringSplitOptions.RemoveEmptyEntries);
        if (segments.Length == 0)
            return string.Empty;

        var parts = new List<string>();
        var i = 0;

        if (segments[0] == "professions" && segments.Length >= 2)
        {
            parts.Add(segments[1]);
            i = 2;
        }
        else if (segments[0] == "share" && segments.Length >= 2 && segments[1] == "data")
        {
            parts.Add("分享配置");
            i = 2;
        }
        else if (segments[0] == "profession")
        {
            i = 1;
        }

        if (i >= segments.Length)
            return string.Join(" · ", parts);

        var (sectionName, sectionIdx) = ParsePathSegment(segments[i]);
        switch (sectionName)
        {
            case "schedule":
                FormatSchedulePath(segments, i + 1, parts);
                break;
            case "battle":
                FormatBattlePath(segments, i + 1, rawMessage, catalog, parts);
                break;
            case "play_sequences":
                FormatPlaySequencePath(segments, i, rawMessage, catalog, parts);
                break;
            case "acquisition":
                FormatAcquisitionPath(segments, i + 1, rawMessage, catalog, parts);
                break;
            case "drinks":
                FormatDrinksPath(segments, i + 1, rawMessage, catalog, parts);
                break;
            case "condition":
                parts.Add(sectionIdx.HasValue ? $"战斗条件 #{sectionIdx.Value + 1}" : "战斗条件");
                FormatConditionLeaf(segments, i + 1, rawMessage, parts);
                break;
            default:
                parts.Add(segments[i]);
                break;
        }

        return string.Join(" · ", parts.Where(p => !string.IsNullOrWhiteSpace(p)));
    }

    private static (string Name, int? Index) ParsePathSegment(string segment)
    {
        var m = PathSegmentIndexRegex.Match(segment);
        if (m.Success && int.TryParse(m.Groups["idx"].Value, NumberStyles.None, CultureInfo.InvariantCulture, out var idx))
            return (m.Groups["name"].Value, idx);
        return (segment, null);
    }

    private static void FormatSchedulePath(string[] segments, int index, List<string> parts)
    {
        parts.Add("本战流程");
        if (index >= segments.Length) return;

        var (field, _) = ParsePathSegment(segments[index]);
        if (field == "custom_shop")
        {
            parts.Add("中场定制与商店");
            if (index + 1 < segments.Length && CustomShopFieldLabels.TryGetValue(segments[index + 1], out var shopField))
                parts.Add(shopField);
            return;
        }

        if (ScheduleFieldLabels.TryGetValue(field, out var label))
            parts.Add(label);
    }

    private static void FormatBattlePath(string[] segments, int index, string rawMessage, HifStrategyCatalog? catalog, List<string> parts)
    {
        if (index >= segments.Length)
        {
            parts.Add("出牌策略");
            return;
        }

        var (field, idx) = ParsePathSegment(segments[index]);
        if (field == "card_rules")
        {
            parts.Add(idx.HasValue ? $"单卡条件规则 #{idx.Value + 1}" : "单卡条件规则");
            if (index + 1 >= segments.Length) return;
            var (sub, subIdx) = ParsePathSegment(segments[index + 1]);
            if (sub == "conditions")
            {
                if (subIdx.HasValue)
                    parts.Add($"战斗条件 #{subIdx.Value + 1}");
                else if (!rawMessage.Contains("战斗条件", StringComparison.Ordinal))
                    parts.Add("战斗条件");
                FormatConditionLeaf(segments, index + 2, rawMessage, parts);
            }
            else if (CardRuleFieldLabels.TryGetValue(sub, out var subLabel))
            {
                parts.Add(subIdx.HasValue ? $"{subLabel}第 {subIdx.Value + 1} 项" : subLabel);
            }
            return;
        }

        if (field == "play_sequences")
        {
            FormatPlaySequencePath(segments, index, rawMessage, catalog, parts);
            return;
        }

        if (field == "early_deck_compression")
        {
            parts.Add("早中期优先出限 1 回卡");
            if (index + 1 < segments.Length)
            {
                var (sub, subIdx) = ParsePathSegment(segments[index + 1]);
                if (EarlyCompressionFieldLabels.TryGetValue(sub, out var subLabel))
                    parts.Add(subIdx.HasValue ? $"{subLabel}第 {subIdx.Value + 1} 项" : subLabel);
            }
            return;
        }

        parts.Add("出牌策略");
        switch (field)
        {
            case "priority_card_ids":
                parts.Add(idx.HasValue ? $"出牌优先级列表第 {idx.Value + 1} 项" : "出牌优先级列表");
                break;
            case "priority_values":
                parts.Add("出牌优先级数值");
                if (index + 1 < segments.Length)
                {
                    var key = segments[index + 1];
                    parts.Add(int.TryParse(key, NumberStyles.None, CultureInfo.InvariantCulture, out var cid)
                        ? FormatCardNameOrId(cid, catalog)
                        : key);
                }
                break;
            case "unknown_priority":
                parts.Add("未配置卡默认优先级");
                break;
            case "unconfigured_card_policy":
                parts.Add("未配置卡策略");
                break;
            case "unconfigured_card_preference":
                parts.Add("未配置卡偏好");
                if (index + 1 < segments.Length)
                {
                    var prefLabel = segments[index + 1] switch
                    {
                        "mode" => "偏好模式",
                        "early" => "早中期偏好",
                        "late" => "收尾阶段偏好",
                        "remaining_turns_lte" => "收尾剩余回合阈值",
                        "prefer_upgraded" => "优先使用强化卡",
                        _ => null
                    };
                    if (prefLabel != null) parts.Add(prefLabel);
                }
                break;
            case "no_extra_turn_card_ids":
                parts.Add(idx.HasValue ? $"有追加回合 (+N) 时不使用列表第 {idx.Value + 1} 项" : "有追加回合 (+N) 时不使用列表");
                break;
            case "hold_priority_card_ids":
                parts.Add(idx.HasValue ? $"优先保留卡列表第 {idx.Value + 1} 项" : "优先保留卡列表");
                break;
            case "hold_priority_ordered":
                parts.Add("按勾选顺位保留");
                break;
            case "prefer_customized":
                parts.Add("优先使用定制版");
                break;
        }
    }

    private static void FormatPlaySequencePath(string[] segments, int index, string rawMessage, HifStrategyCatalog? catalog, List<string> parts)
    {
        var (_, seqIdx) = ParsePathSegment(segments[index]);
        parts.Add(seqIdx.HasValue ? $"出牌编排 #{seqIdx.Value + 1}" : "出牌编排");
        if (index + 1 >= segments.Length) return;

        var (sub, subIdx) = ParsePathSegment(segments[index + 1]);
        if (sub == "conditions")
        {
            if (subIdx.HasValue)
                parts.Add($"触发条件 #{subIdx.Value + 1}");
            else
                parts.Add("触发条件");
            FormatConditionLeaf(segments, index + 2, rawMessage, parts);
            return;
        }
        if (sub == "steps")
        {
            parts.Add(subIdx.HasValue ? $"步骤 #{subIdx.Value + 1}" : "编排步骤");
            if (index + 2 < segments.Length)
            {
                var stepField = segments[index + 2] switch
                {
                    "card_id" => "卡牌",
                    "drink_id" => "饮料",
                    "kind" => "步骤类型",
                    _ => null
                };
                if (stepField != null) parts.Add(stepField);
            }
            return;
        }
        if (sub == "drinks")
        {
            if (index + 2 >= segments.Length)
            {
                parts.Add("编排用饮");
                return;
            }
            var (slot, slotIdx) = ParsePathSegment(segments[index + 2]);
            switch (slot)
            {
                case "before":
                    parts.Add(slotIdx.HasValue ? $"前置用饮第 {slotIdx.Value + 1} 项" : "前置用饮");
                    break;
                case "after":
                    parts.Add(slotIdx.HasValue ? $"后置用饮第 {slotIdx.Value + 1} 项" : "后置用饮");
                    break;
                case "waiting":
                    parts.Add(slotIdx.HasValue ? $"缺后续卡用饮第 {slotIdx.Value + 1} 项" : "缺后续卡用饮");
                    break;
                case "targets":
                    if (index + 3 < segments.Length && int.TryParse(segments[index + 3], NumberStyles.None, CultureInfo.InvariantCulture, out var tid))
                    {
                        var suffix = index + 4 < segments.Length
                            ? ParsePathSegment(segments[index + 4]).Name switch
                            {
                                "before" => "前置用饮",
                                "after" => "后置用饮",
                                _ => "用饮"
                            }
                            : "用饮";
                        parts.Add($"后续卡（{FormatCardNameOrId(tid, catalog)}）{suffix}");
                    }
                    else
                    {
                        parts.Add("后续卡用饮");
                    }
                    break;
            }
            return;
        }
        if (sub == "pull_source")
        {
            parts.Add("缺起始卡用饮");
            if (index + 2 >= segments.Length) return;
            var (psField, psIdx) = ParsePathSegment(segments[index + 2]);
            if (psField == "conditions")
            {
                parts.Add(psIdx.HasValue ? $"触发条件 #{psIdx.Value + 1}" : "触发条件");
                FormatConditionLeaf(segments, index + 3, rawMessage, parts);
            }
            else if (psField == "drink_ids")
            {
                if (!rawMessage.Contains("缺起始卡用饮", StringComparison.Ordinal))
                    parts.Add(psIdx.HasValue ? $"饮料列表第 {psIdx.Value + 1} 项" : "饮料列表");
            }
            else if (psField == "make_hand_room")
            {
                parts.Add("满 5 张先腾空位");
            }
            return;
        }

        if (SequenceFieldLabels.TryGetValue(sub, out var seqFieldLabel))
            parts.Add(subIdx.HasValue ? $"{seqFieldLabel}第 {subIdx.Value + 1} 项" : seqFieldLabel);
    }

    private static void FormatAcquisitionPath(string[] segments, int index, string rawMessage, HifStrategyCatalog? catalog, List<string> parts)
    {
        if (index >= segments.Length)
        {
            parts.Add("获取、换出与定制");
            return;
        }

        var (field, idx) = ParsePathSegment(segments[index]);
        if (field == "customizations")
        {
            parts.Add(idx.HasValue ? $"技能卡定制 #{idx.Value + 1}" : "技能卡定制");
            if (index + 1 < segments.Length)
            {
                var sub = segments[index + 1];
                if (sub == "protect_from_swap_out")
                    parts.Add("换出时保护定制版");
                else if (sub == "options")
                    parts.Add("定制项");
                else if (sub == "card_id" && !rawMessage.Contains("重复定制卡牌", StringComparison.Ordinal))
                    parts.Add("卡牌");
            }
            return;
        }

        if (field == "swap_out_options")
        {
            if (index + 1 < segments.Length && int.TryParse(segments[index + 1], NumberStyles.None, CultureInfo.InvariantCulture, out var cid))
            {
                parts.Add($"单卡换出设置（{FormatCardNameOrId(cid, catalog)}）");
                if (index + 2 < segments.Length)
                {
                    var optLabel = segments[index + 2] switch
                    {
                        "prefer_uncustomized" => "优先换出未定制版",
                        "allow_customized" => "允许换出定制版",
                        "upgrade_preference" => "强化偏好",
                        _ => null
                    };
                    if (optLabel != null) parts.Add(optLabel);
                }
            }
            else
            {
                parts.Add("单卡换出设置");
            }
            return;
        }

        parts.Add("获取、换出与定制");
        var label = field switch
        {
            "preferred_card_ids" => idx.HasValue ? $"优先获取卡列表第 {idx.Value + 1} 项" : "优先获取卡列表",
            "swap_out_card_ids" => idx.HasValue ? $"优先换出卡列表第 {idx.Value + 1} 项" : "优先换出卡列表",
            "auto_clear_trouble" => "自动清理烦恼卡",
            "swap_out_upgrade_policy" => "换出强化卡策略",
            _ => null
        };
        if (label != null) parts.Add(label);
    }

    private static void FormatDrinksPath(string[] segments, int index, string rawMessage, HifStrategyCatalog? catalog, List<string> parts)
    {
        if (index >= segments.Length)
        {
            parts.Add("饮料策略");
            return;
        }

        var (field, idx) = ParsePathSegment(segments[index]);
        if (field == "battle_rules")
        {
            parts.Add(idx.HasValue ? $"饮料规则 #{idx.Value + 1}" : "饮料规则");
            if (index + 1 >= segments.Length) return;

            var (sub, subIdx) = ParsePathSegment(segments[index + 1]);
            if (sub == "conditions")
            {
                if (subIdx.HasValue)
                    parts.Add($"战斗条件 #{subIdx.Value + 1}");
                else if (!rawMessage.StartsWith("hud_condition", StringComparison.Ordinal))
                    parts.Add("战斗条件");
                FormatConditionLeaf(segments, index + 2, rawMessage, parts);
            }
            else if (sub == "turn" && rawMessage.StartsWith("remaining_turn", StringComparison.Ordinal))
            {
                // 消息主体已点明「按剩余回合触发必须设置剩余回合数」，避免重复标注字段。
            }
            else if (DrinkRuleFieldLabels.TryGetValue(sub, out var ruleLabel))
            {
                parts.Add(subIdx.HasValue ? $"{ruleLabel}第 {subIdx.Value + 1} 项" : ruleLabel);
            }
            return;
        }

        if (field == "drink_limits")
        {
            if (index + 1 < segments.Length && int.TryParse(segments[index + 1], NumberStyles.None, CultureInfo.InvariantCulture, out var did))
            {
                parts.Add($"饮料持有上限（{FormatDrinkNameOrId(did, catalog)}）");
                if (index + 2 < segments.Length)
                {
                    var limLabel = segments[index + 2] switch
                    {
                        "max" => "持有上限",
                        "pre_battle2_max" => "二战前上限",
                        _ => null
                    };
                    if (limLabel != null) parts.Add(limLabel);
                }
            }
            else
            {
                parts.Add("饮料持有上限");
            }
            return;
        }

        if (field == "first_battle_policy")
        {
            parts.Add("本战 1 用饮策略");
            if (index + 1 < segments.Length)
            {
                var fbpLabel = segments[index + 1] switch
                {
                    "enabled" => "允许未配置饮料一战使用",
                    "max_uses" => "本战 1 总用饮上限",
                    "unconfigured_max_uses" => "未配置饮料一战上限",
                    _ => null
                };
                if (fbpLabel != null) parts.Add(fbpLabel);
            }
            return;
        }

        if (field == "default_timing")
        {
            parts.Add("默认用饮时机");
            if (index + 1 < segments.Length)
            {
                var dtLabel = segments[index + 1] switch
                {
                    "mode" => "触发方式",
                    "turn" => "剩余回合数",
                    _ => null
                };
                if (dtLabel != null) parts.Add(dtLabel);
            }
            return;
        }

        parts.Add("饮料策略");
        var label = field switch
        {
            "preferred_drink_ids" => idx.HasValue ? $"优先领取饮料第 {idx.Value + 1} 项" : "优先领取饮料",
            "keep_drink_ids" => idx.HasValue ? $"优先保留饮料第 {idx.Value + 1} 项" : "优先保留饮料",
            "shop_buy_drink_ids" => idx.HasValue ? $"中场购买饮料第 {idx.Value + 1} 项" : "中场购买饮料",
            "disabled_drink_ids" => idx.HasValue ? $"禁用饮料第 {idx.Value + 1} 项" : "禁用饮料",
            _ => null
        };
        if (label != null) parts.Add(label);
    }

    private static void FormatConditionLeaf(string[] segments, int index, string rawMessage, List<string> parts)
    {
        if (index >= segments.Length) return;
        // 多数条件错误主体已包含指标名/运算符/阈值提示，仅在主体未明确说明时补充定位。
        if (rawMessage.Contains("战斗条件", StringComparison.Ordinal)
            || rawMessage.Contains("左侧状态", StringComparison.Ordinal)
            || rawMessage.Contains("stamina_pct", StringComparison.Ordinal))
            return;

        var leaf = segments[index] switch
        {
            "metric" => "条件指标",
            "op" => "运算符",
            "value" => "条件阈值",
            _ => null
        };
        if (leaf != null) parts.Add(leaf);
    }

    private static string FormatValidationMessageBody(string rawMessage, HifStrategyCatalog? catalog)
    {
        var msg = rawMessage.Trim();

        // 1. 左侧状态安全保护 / Fail-Safe 说明对齐面板玩家措辞
        msg = msg.Replace("（等价于 == 0，违反安全保护 / Fail-Safe）", "（左侧状态不支持判断为 0 或不存在，阈值至少为 1；未识别到时视为不满足）", StringComparison.Ordinal);
        msg = msg.Replace("（安全保护 / Fail-Safe）", "（左侧状态不支持判断为 0 或不存在，阈值至少为 1；未识别到时视为不满足）", StringComparison.Ordinal);
        msg = msg.Replace("（安全保护：无正向检出保护）", "（左侧状态不支持判断为 0 或不存在，阈值至少为 1；未识别到时视为不满足）", StringComparison.Ordinal);

        // 2. 常见结构化提示替换
        msg = msg.Replace("remaining_turn 触发必须提供 turn 或 remaining_turns 条件", "按剩余回合触发必须设置剩余回合数，或添加「剩余回合」战斗条件", StringComparison.Ordinal);
        msg = msg.Replace("hud_condition 触发至少需要 1 条战斗条件", "按战斗条件触发至少需要 1 条战斗条件", StringComparison.Ordinal);
        msg = msg.Replace("必须是 好调/集中/不限 之一", "授业分类无效，仅支持「好调/好印象/強気」「集中/元気/全力」「不限」", StringComparison.Ordinal);
        msg = msg.Replace("必须提供 steps 或 source_card_id", "必须指定起始卡或编排步骤", StringComparison.Ordinal);
        msg = msg.Replace("conditions 必须是数组", "战斗条件列表格式无效", StringComparison.Ordinal);
        msg = msg.Replace("的 options 必须是数组或对象", "的定制项格式无效", StringComparison.Ordinal);
        msg = msg.Replace("必须是 -1..4 整数", "必须是 -1～4 的整数（-1 表示不限）", StringComparison.Ordinal);
        msg = msg.Replace("必须是 1..4 整数", "必须是 1～4 的整数", StringComparison.Ordinal);
        msg = msg.Replace("必须是 0..4 整数", "必须是 0～4 的整数", StringComparison.Ordinal);
        msg = msg.Replace("或 null", "或留空（不限）", StringComparison.Ordinal);
        msg = msg.Replace("0–100", "0～100", StringComparison.Ordinal);
        msg = msg.Replace("1–99", "1～99", StringComparison.Ordinal);
        msg = msg.Replace("0–6", "0～6", StringComparison.Ordinal);
        msg = msg.Replace("1–6", "1～6", StringComparison.Ordinal);
        msg = msg.Replace("1–3", "1～3", StringComparison.Ordinal);
        msg = msg.Replace("键必须是规范正整数 drink_id", "键值必须是有效的饮料编号", StringComparison.Ordinal);
        msg = msg.Replace("键必须是整数 card_id", "键值必须是有效的卡牌编号", StringComparison.Ordinal);
        msg = msg.Replace("必须是整数 option_id 数组", "必须是定制项编号列表", StringComparison.Ordinal);
        msg = msg.Replace("必须是整数 ID 数组", "必须是有效的编号列表", StringComparison.Ordinal);
        msg = msg.Replace("必须是 'card' 或 'drink'", "步骤类型必须是卡牌或饮料", StringComparison.Ordinal);
        msg = msg.Replace("必须是 ['Vo', 'Da', 'Vi'] 的排列", "必须是 Vo、Da、Vi 三种属性的完整排列", StringComparison.Ordinal);
        msg = msg.Replace("必须是键值均为布尔的对象", "各项道具开关必须为开启或关闭", StringComparison.Ordinal);
        msg = msg.Replace("必须是布尔值", "必须为开启或关闭", StringComparison.Ordinal);

        // 3. 卡牌 / 饮料 ID 解析为可读名称
        msg = SequenceSourceMismatchRegex.Replace(msg, m =>
        {
            var stepCid = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
            var srcCid = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
            return $"步骤中的首张卡{FormatCardQuoted(stepCid, catalog)}与起始卡{FormatCardQuoted(srcCid, catalog)}不一致";
        });
        msg = SequenceCardIdPhraseRegex.Replace(msg, m =>
        {
            var cid = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
            return $"{m.Groups[1].Value}{FormatCardQuoted(cid, catalog)}";
        });
        msg = DuplicateCustomCardRegex.Replace(msg, m =>
        {
            var cid = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
            return $"重复定制卡牌{FormatCardQuoted(cid, catalog)}";
        });
        msg = DuplicateCardIdRegex.Replace(msg, m =>
        {
            var cid = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
            return $"重复卡牌{FormatCardQuoted(cid, catalog)}";
        });
        msg = DuplicateDrinkIdRegex.Replace(msg, m =>
        {
            var did = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
            return $"重复饮料{FormatDrinkQuoted(did, catalog)}";
        });
        msg = InvalidCardIdRegex.Replace(msg, m =>
        {
            var rawId = m.Groups[1].Value;
            return string.IsNullOrEmpty(rawId) ? "无效卡牌" : $"无效卡牌（{rawId}）";
        });
        msg = InvalidDrinkIdRegex.Replace(msg, m =>
        {
            var rawId = m.Groups[1].Value;
            return string.IsNullOrEmpty(rawId) ? "无效饮料" : $"无效饮料（{rawId}）";
        });
        msg = CardIdAssignRegex.Replace(msg, m =>
        {
            var cid = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
            return catalog != null && catalog.HasCard(cid)
                ? $"「{catalog.CardName(cid)}」"
                : $"{m.Groups[1].Value}卡牌 #{cid}";
        });
        msg = DrinkIdAssignRegex.Replace(msg, m =>
        {
            var did = int.Parse(m.Groups[2].Value, CultureInfo.InvariantCulture);
            return catalog != null && catalog.HasDrink(did)
                ? $"「{catalog.DrinkName(did)}」"
                : $"{m.Groups[1].Value}饮料 #{did}";
        });
        msg = CustomOptionIdRegex.Replace(msg, m => $"定制项 #{m.Groups[1].Value}");
        msg = CustomOptionArrayIndexRegex.Replace(msg, m =>
        {
            var idx = int.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
            return $"第 {idx + 1} 个定制项 ";
        });

        // 4. 战斗条件指标与运算符可读化
        msg = BuffMetricPhraseRegex.Replace(msg, m =>
        {
            var metric = m.Groups[1].Value;
            return HudMetricLabels.TryGetValue(metric, out var label) ? label : $"左侧状态（{metric}）";
        });
        msg = StandaloneMetricRegex.Replace(msg, m =>
        {
            var metric = m.Groups[1].Value;
            return HudMetricLabels.TryGetValue(metric, out var label) ? label : metric;
        });
        msg = QuotedOpValueRegex.Replace(msg, m =>
        {
            var op = m.Groups[1].Value switch
            {
                "==" => "=",
                "!=" => "≠",
                "<=" => "≤",
                ">=" => "≥",
                var other => other
            };
            return $"「{op} {m.Groups[2].Value}」";
        });

        // 5. 残留英文触发键替换
        msg = msg.Replace("hud_condition", "按战斗条件触发", StringComparison.Ordinal);
        msg = msg.Replace("remaining_turn", "按剩余回合触发", StringComparison.Ordinal);
        msg = msg.Replace("Fail-Safe", "安全保护", StringComparison.OrdinalIgnoreCase);

        return msg;
    }

    private static string FormatCardNameOrId(int cardId, HifStrategyCatalog? catalog) =>
        catalog != null && catalog.HasCard(cardId) ? catalog.CardName(cardId) : $"卡牌 #{cardId}";

    private static string FormatCardQuoted(int cardId, HifStrategyCatalog? catalog) =>
        catalog != null && catalog.HasCard(cardId) ? $"「{catalog.CardName(cardId)}」" : $"卡牌 #{cardId}";

    private static string FormatDrinkNameOrId(int drinkId, HifStrategyCatalog? catalog) =>
        catalog != null && catalog.HasDrink(drinkId) ? catalog.DrinkName(drinkId) : $"饮料 #{drinkId}";

    private static string FormatDrinkQuoted(int drinkId, HifStrategyCatalog? catalog) =>
        catalog != null && catalog.HasDrink(drinkId) ? $"「{catalog.DrinkName(drinkId)}」" : $"饮料 #{drinkId}";
}
