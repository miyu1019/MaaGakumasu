using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Helper;

/// <summary>内置默认策略与用户配置的差异类型。</summary>
public enum HifDefaultDiffKind
{
    /// <summary>内置默认存在、用户配置缺失（默认勾选）。</summary>
    Added = 0,

    /// <summary>内置默认与用户配置均存在但内容不同（默认不勾选，须手动确认覆盖）。</summary>
    Modified = 1
}

/// <summary>单条可选合入的策略差异项。</summary>
public sealed record HifDefaultDiffEntry(
    string Key,
    string Section,
    string DisplayName,
    HifDefaultDiffKind Kind,
    bool DefaultSelected,
    string UserSummary,
    string DefaultSummary);

/// <summary>单个职业的内置默认策略比对结果。</summary>
public sealed class HifDefaultDiffReport
{
    public string Profession { get; }
    public bool IsDefaultEmpty { get; }
    public IReadOnlyList<HifDefaultDiffEntry> Entries { get; }
    public bool HasChanges => Entries.Count > 0;
    public int AddedCount { get; }
    public int ModifiedCount { get; }
    public IReadOnlySet<string> DefaultSelectedKeys { get; }

    public HifDefaultDiffReport(string profession, bool isDefaultEmpty, IReadOnlyList<HifDefaultDiffEntry> entries)
    {
        Profession = profession;
        IsDefaultEmpty = isDefaultEmpty;
        Entries = entries;
        AddedCount = entries.Count(e => e.Kind == HifDefaultDiffKind.Added);
        ModifiedCount = entries.Count(e => e.Kind == HifDefaultDiffKind.Modified);
        DefaultSelectedKeys = entries
            .Where(e => e.DefaultSelected)
            .Select(e => e.Key)
            .ToHashSet(StringComparer.Ordinal);
    }
}

/// <summary>
/// Schema v2 内置默认策略只读比对与选择性合入引擎（纯 C#、零 UI / Maa 依赖）。
/// </summary>
public static class HifDefaultStrategyDiff
{
    public const int SchemaVersion = 2;

    public const string SectionPriorityCards = "出牌优先级";
    public const string SectionPlaySequences = "出牌编排";
    public const string SectionDrinks = "饮料策略";
    public const string SectionTargetCards = "优先获取";
    public const string SectionSwapOutCards = "授业换出";
    public const string SectionCustomCards = "定制目标";
    public const string SectionScheduleAndShop = "本战流程";

    public const string KeySchedule = "schedule";
    public const string KeyShop = "shop";
    public const string KeyBattleSettings = "battle_settings";
    public const string KeyAcquisitionSettings = "acquisition_settings";
    public const string KeyDrinkSettings = "drink_settings";

    private const string PrefixPriorityCards = "priority_cards:";
    private const string PrefixCardRules = "card_rules:";
    private const string PrefixNoExtraTurnCards = "no_extra_turn_cards:";
    private const string PrefixHoldPriorityCards = "hold_priority_cards:";
    private const string PrefixPlaySequences = "play_sequences:";
    private const string PrefixTargetCards = "target_cards:";
    private const string PrefixSwapOutCards = "swap_out_cards:";
    private const string PrefixCustomCards = "custom_cards:";
    private const string PrefixDrinkRules = "drink_rules:";

    private static readonly string[] OptionalScheduleBoolFlags = ["revert_random_upgrade", "revert_random_change"];

    private static bool IsOptionalScheduleBoolFlag(string name) =>
        string.Equals(name, "revert_random_upgrade", StringComparison.Ordinal)
        || string.Equals(name, "revert_random_change", StringComparison.Ordinal);

    /// <summary>判断内置默认中指定职业是否留空（缺省、空对象或与空白职业模板完全一致）。</summary>
    public static bool IsBlankDefaultProfession(JObject? defaultProf, string profession)
    {
        if (defaultProf == null || defaultProf.Count == 0)
            return true;
        var blank = CreateBlankProfession(profession);
        return MatchesBlankSubset(defaultProf, blank);
    }

    /// <summary>只读比对用户配置与内置默认策略，生成指定职业的结构化差异报告（不修改任何输入）。</summary>
    public static HifDefaultDiffReport BuildDiff(
        JObject userDoc,
        JObject defaultDoc,
        string profession,
        Func<int, string>? cardNameResolver = null,
        Func<int, string>? drinkNameResolver = null,
        Func<int, int, string>? customOptionNameResolver = null)
    {
        ArgumentNullException.ThrowIfNull(userDoc);
        ArgumentNullException.ThrowIfNull(defaultDoc);
        ArgumentException.ThrowIfNullOrWhiteSpace(profession);

        var defaultProf = GetProfessionObject(defaultDoc, profession);
        if (IsBlankDefaultProfession(defaultProf, profession))
            return new HifDefaultDiffReport(profession, isDefaultEmpty: true, []);

        var userProf = GetProfessionObject(userDoc, profession);
        var entries = new List<HifDefaultDiffEntry>();
        var seenKeys = new HashSet<string>(StringComparer.Ordinal);

        void AddEntry(HifDefaultDiffEntry entry)
        {
            if (seenKeys.Add(entry.Key))
                entries.Add(entry);
        }

        DiffBattle(userProf?["battle"] as JObject, defaultProf!["battle"] as JObject, cardNameResolver, drinkNameResolver, customOptionNameResolver, AddEntry);
        DiffAcquisition(userProf?["acquisition"] as JObject, defaultProf["acquisition"] as JObject, cardNameResolver, customOptionNameResolver, AddEntry);
        DiffDrinks(userProf?["drinks"] as JObject, defaultProf["drinks"] as JObject, cardNameResolver, drinkNameResolver, AddEntry);
        DiffScheduleAndShop(userProf?["schedule"] as JObject, defaultProf["schedule"] as JObject, AddEntry);

        return new HifDefaultDiffReport(profession, isDefaultEmpty: false, entries);
    }

    /// <summary>
    /// 返回深拷贝新文档：仅合入 <paramref name="selectedKeys"/> 命中的差异项，
    /// 完整保留其余职业及用户独有自定义项，输出维持 Schema v2 合法结构。
    /// </summary>
    public static JObject ApplySelected(
        JObject userDoc,
        JObject defaultDoc,
        string profession,
        IReadOnlySet<string> selectedKeys)
    {
        ArgumentNullException.ThrowIfNull(userDoc);
        ArgumentNullException.ThrowIfNull(defaultDoc);
        ArgumentException.ThrowIfNullOrWhiteSpace(profession);
        ArgumentNullException.ThrowIfNull(selectedKeys);

        var result = (JObject)userDoc.DeepClone();
        if (selectedKeys.Count == 0)
            return result;

        var defaultProf = GetProfessionObject(defaultDoc, profession);
        if (IsBlankDefaultProfession(defaultProf, profession))
            return result;

        // 仅作用于真实存在差异的键，忽略无关/陈旧/已一致键，保证严格幂等。
        var report = BuildDiff(userDoc, defaultDoc, profession);
        var activeKeys = report.Entries
            .Select(e => e.Key)
            .Where(selectedKeys.Contains)
            .ToHashSet(StringComparer.Ordinal);
        if (activeKeys.Count == 0)
            return result;

        if (result["schema_version"] == null)
            result["schema_version"] = SchemaVersion;

        var professions = result["professions"] as JObject;
        if (professions == null)
        {
            professions = new JObject();
            result["professions"] = professions;
        }

        var userProf = professions[profession] as JObject;
        if (userProf == null)
        {
            userProf = CreateBlankProfession(profession);
            professions[profession] = userProf;
        }

        ApplyBattle(userProf, defaultProf!["battle"] as JObject, activeKeys);
        ApplyAcquisition(userProf, defaultProf["acquisition"] as JObject, activeKeys);
        ApplyDrinks(userProf, defaultProf["drinks"] as JObject, activeKeys);
        ApplyScheduleAndShop(userProf, defaultProf["schedule"] as JObject, activeKeys);

        return result;
    }

    #region Battle Diff & Apply

    private static void DiffBattle(
        JObject? userBattle,
        JObject? defaultBattle,
        Func<int, string>? cardNameResolver,
        Func<int, string>? drinkNameResolver,
        Func<int, int, string>? customOptionNameResolver,
        Action<HifDefaultDiffEntry> addEntry)
    {
        if (defaultBattle == null) return;

        // 1. 出牌优先级（顺序敏感：LIS 判定相对顺序，兼容自定义 priority_values）
        DiffPriorityCards(userBattle, defaultBattle, cardNameResolver, addEntry);

        // 2. 单卡条件规则（按 card_id 分组）
        var defCardRules = ReadObjects(defaultBattle["card_rules"]);
        var userCardRules = ReadObjects(userBattle?["card_rules"]);
        foreach (var cardId in DistinctCardIdsInOrder(defCardRules, "card_id"))
        {
            var defGroup = defCardRules.Where(r => TryGetInt(r["card_id"], out var cid) && cid == cardId).ToList();
            var userGroup = userCardRules.Where(r => TryGetInt(r["card_id"], out var cid) && cid == cardId).ToList();
            var name = $"{ResolveCardName(cardId, cardNameResolver)} 条件规则";
            if (userGroup.Count == 0)
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixCardRules}{cardId}",
                    SectionPriorityCards,
                    name,
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "无条件规则",
                    SummarizeCardRules(defGroup, cardNameResolver, customOptionNameResolver)));
            }
            else if (!CardRuleListEquivalent(userGroup, defGroup))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixCardRules}{cardId}",
                    SectionPriorityCards,
                    name,
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    SummarizeCardRules(userGroup, cardNameResolver, customOptionNameResolver),
                    SummarizeCardRules(defGroup, cardNameResolver, customOptionNameResolver)));
            }
        }

        // 3. 追加回合禁用卡（集合语义）
        DiffOrderedIdList(
            ReadIntIds(userBattle?["no_extra_turn_card_ids"]),
            ReadIntIds(defaultBattle["no_extra_turn_card_ids"]),
            PrefixNoExtraTurnCards,
            SectionPriorityCards,
            ordered: false,
            id => $"{ResolveCardName(id, cardNameResolver)}（追加回合禁用）",
            "未禁用",
            _ => "已禁用",
            _ => "追加回合不出",
            addEntry);

        // 4. 保留优先卡（按默认 hold_priority_ordered 决定是否检查相对顺位）
        var holdOrdered = defaultBattle["hold_priority_ordered"]?.Type != JTokenType.Boolean
            || (bool)defaultBattle["hold_priority_ordered"]!;
        DiffOrderedIdList(
            ReadIntIds(userBattle?["hold_priority_card_ids"]),
            ReadIntIds(defaultBattle["hold_priority_card_ids"]),
            PrefixHoldPriorityCards,
            SectionPriorityCards,
            ordered: holdOrdered,
            id => $"{ResolveCardName(id, cardNameResolver)}（保留优先）",
            "未加入",
            r => $"保留顺位 #{r}",
            r => holdOrdered ? $"保留顺位 #{r}" : "加入保留名单",
            addEntry);

        // 5. 出牌通用设置（含可选 prefer_customized / early_deck_compression，仅在内置默认声明时参与比对）
        DiffBattleSettings(userBattle, defaultBattle, cardNameResolver, addEntry);

        // 6. 出牌编排（按 id 或同 source_card_id 匹配，并判环防默认勾选或合入成环）
        var defSeqs = ReadObjects(defaultBattle["play_sequences"]);
        var userSeqs = ReadObjects(userBattle?["play_sequences"]);
        var simulatedDefaultSeqs = new List<JObject>(userSeqs);
        foreach (var defSeq in defSeqs)
        {
            var seqKey = PlaySequenceKey(defSeq);
            var matchedUser = FindMatchingSequence(userSeqs, defSeq);
            var displayName = FormatSequenceDisplayName(defSeq, cardNameResolver);
            var singleCandidate = SimulateReplaceSequence(userSeqs, defSeq);
            var cyclesWithUser = HasSequenceCycle(singleCandidate);

            if (matchedUser == null)
            {
                var combinedCandidate = cyclesWithUser ? singleCandidate : SimulateReplaceSequence(simulatedDefaultSeqs, defSeq);
                var wouldCycle = cyclesWithUser || HasSequenceCycle(combinedCandidate);
                var defaultSelected = !wouldCycle;
                if (defaultSelected)
                    simulatedDefaultSeqs = combinedCandidate;

                var userSummary = wouldCycle
                    ? FormatSequenceCycleConflict(cyclesWithUser ? userSeqs : simulatedDefaultSeqs, defSeq, cardNameResolver)
                    : "未配置";
                addEntry(new HifDefaultDiffEntry(
                    seqKey,
                    SectionPlaySequences,
                    displayName,
                    HifDefaultDiffKind.Added,
                    DefaultSelected: defaultSelected,
                    userSummary,
                    SummarizeSequence(defSeq, cardNameResolver, drinkNameResolver)));
            }
            else if (!SequenceEquivalent(matchedUser, defSeq))
            {
                var baseSummary = SummarizeSequence(matchedUser, cardNameResolver, drinkNameResolver);
                var userSummary = cyclesWithUser
                    ? $"{baseSummary}（应用后将与已有编排形成循环冲突）"
                    : baseSummary;
                addEntry(new HifDefaultDiffEntry(
                    seqKey,
                    SectionPlaySequences,
                    displayName,
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    userSummary,
                    SummarizeSequence(defSeq, cardNameResolver, drinkNameResolver)));
            }
        }
    }

    private static void ApplyBattle(JObject userProf, JObject? defaultBattle, HashSet<string> activeKeys)
    {
        if (defaultBattle == null) return;
        var needsBattle = activeKeys.Any(k =>
            k.StartsWith(PrefixPriorityCards, StringComparison.Ordinal)
            || k.StartsWith(PrefixCardRules, StringComparison.Ordinal)
            || k.StartsWith(PrefixNoExtraTurnCards, StringComparison.Ordinal)
            || k.StartsWith(PrefixHoldPriorityCards, StringComparison.Ordinal)
            || k.StartsWith(PrefixPlaySequences, StringComparison.Ordinal)
            || k == KeyBattleSettings);
        if (!needsBattle) return;

        var userBattle = EnsureSection(userProf, "battle");
        if (userBattle["priority_card_ids"] == null)
            userBattle["priority_card_ids"] = new JArray();

        // 1. priority_card_ids（保护用户自定义 priority_values，按需合入内置自定义数值）
        var selectedPriorityIds = ExtractSelectedIntIds(activeKeys, PrefixPriorityCards);
        if (selectedPriorityIds.Count > 0)
        {
            var origUserIds = ReadIntIds(userBattle["priority_card_ids"]);
            var defIds = ReadIntIds(defaultBattle["priority_card_ids"]);
            var defIndex = BuildIndexMap(defIds);
            var userHasCustom = HasCustomPriorityValues(userBattle, origUserIds);
            var defHasCustom = HasCustomPriorityValues(defaultBattle, defIds);

            var origValues = new Dictionary<int, double>(origUserIds.Count);
            for (var i = 0; i < origUserIds.Count; i++)
                origValues[origUserIds[i]] = ReadPriorityValue(userBattle, origUserIds[i], i);

            var merged = MergeOrderedIds(origUserIds, defIds, selectedPriorityIds, ordered: true);
            userBattle["priority_card_ids"] = new JArray(merged);

            if (!userHasCustom && !defHasCustom)
            {
                userBattle.Remove("priority_values");
            }
            else if (defHasCustom)
            {
                var updatedValues = new JObject();
                for (var i = 0; i < merged.Count; i++)
                {
                    var cid = merged[i];
                    var val = selectedPriorityIds.Contains(cid) && defIndex.TryGetValue(cid, out var dIdx)
                        ? ReadPriorityValue(defaultBattle, cid, dIdx)
                        : origValues.GetValueOrDefault(cid, i);
                    updatedValues[cid.ToString(CultureInfo.InvariantCulture)] = ToCanonicalPriorityToken(val);
                }
                userBattle["priority_values"] = updatedValues;
                NormalizePriorityValues(userBattle);
            }
            else
            {
                var assigned = AssignMonotonicPriorityValues(merged, origValues, selectedPriorityIds);
                var updatedValues = new JObject();
                for (var i = 0; i < merged.Count; i++)
                    updatedValues[merged[i].ToString(CultureInfo.InvariantCulture)] = ToCanonicalPriorityToken(assigned[i]);
                userBattle["priority_values"] = updatedValues;
                NormalizePriorityValues(userBattle);
            }
        }

        // 2. card_rules
        var selectedRuleCardIds = ExtractSelectedIntIds(activeKeys, PrefixCardRules);
        if (selectedRuleCardIds.Count > 0)
        {
            var userRules = userBattle["card_rules"] as JArray ?? new JArray();
            var defRules = ReadObjects(defaultBattle["card_rules"]);
            foreach (var cardId in DistinctCardIdsInOrder(defRules, "card_id").Where(selectedRuleCardIds.Contains))
            {
                var replacements = defRules
                    .Where(r => TryGetInt(r["card_id"], out var cid) && cid == cardId)
                    .Select(r => (JToken)CanonicalizeCardRule(r))
                    .ToList();
                ReplaceObjectsByIntField(userRules, "card_id", cardId, replacements);
            }
            userBattle["card_rules"] = userRules;
        }

        // 3. no_extra_turn_card_ids
        var selectedNoExtraIds = ExtractSelectedIntIds(activeKeys, PrefixNoExtraTurnCards);
        if (selectedNoExtraIds.Count > 0)
        {
            var merged = MergeOrderedIds(
                ReadIntIds(userBattle["no_extra_turn_card_ids"]),
                ReadIntIds(defaultBattle["no_extra_turn_card_ids"]),
                selectedNoExtraIds,
                ordered: false);
            userBattle["no_extra_turn_card_ids"] = new JArray(merged);
        }

        // 4. hold_priority_card_ids
        var selectedHoldIds = ExtractSelectedIntIds(activeKeys, PrefixHoldPriorityCards);
        if (selectedHoldIds.Count > 0)
        {
            var holdOrdered = defaultBattle["hold_priority_ordered"]?.Type != JTokenType.Boolean
                || (bool)defaultBattle["hold_priority_ordered"]!;
            var merged = MergeOrderedIds(
                ReadIntIds(userBattle["hold_priority_card_ids"]),
                ReadIntIds(defaultBattle["hold_priority_card_ids"]),
                selectedHoldIds,
                ordered: holdOrdered);
            userBattle["hold_priority_card_ids"] = new JArray(merged);
        }

        // 5. battle_settings
        if (activeKeys.Contains(KeyBattleSettings))
        {
            CopyNamedProperties(
                userBattle,
                defaultBattle,
                ["unknown_priority", "unconfigured_card_policy", "unconfigured_card_preference", "hold_priority_ordered", "prefer_customized", "early_deck_compression"]);
            userBattle.Remove("decision_mode");
            if (defaultBattle["prefer_customized"] != null
                && userBattle["prefer_customized"]?.Type == JTokenType.Boolean
                && (bool)userBattle["prefer_customized"]!)
                userBattle.Remove("prefer_customized");
            if (defaultBattle["early_deck_compression"] != null)
            {
                var effEdc = HifStrategyV2Store.EffectiveEarlyDeckCompression(userBattle);
                if (!effEdc.Enabled)
                    userBattle.Remove("early_deck_compression");
                else
                    userBattle["early_deck_compression"] = CanonicalizeEarlyDeckCompression(effEdc);
            }
        }

        // 6. play_sequences（替换同 id 或同 source_card_id，杜绝重复起始卡）
        if (activeKeys.Any(k => k.StartsWith(PrefixPlaySequences, StringComparison.Ordinal)))
        {
            var userSeqs = userBattle["play_sequences"] as JArray ?? new JArray();
            foreach (var defSeq in ReadObjects(defaultBattle["play_sequences"]))
            {
                if (!activeKeys.Contains(PlaySequenceKey(defSeq))) continue;
                var defId = GetNonEmptyString(defSeq["id"]);
                var defSource = SequenceSourceCardId(defSeq);
                var insertAt = -1;
                for (var i = userSeqs.Count - 1; i >= 0; i--)
                {
                    if (userSeqs[i] is not JObject existing) continue;
                    var sameId = defId != null && string.Equals(GetNonEmptyString(existing["id"]), defId, StringComparison.Ordinal);
                    var sameSource = defSource > 0 && SequenceSourceCardId(existing) == defSource;
                    if (sameId || sameSource)
                    {
                        insertAt = i;
                        userSeqs.RemoveAt(i);
                    }
                }
                var clone = CanonicalizeSequence(defSeq);
                if (insertAt >= 0 && insertAt <= userSeqs.Count)
                    userSeqs.Insert(insertAt, clone);
                else
                    userSeqs.Add(clone);
            }
            if (HasSequenceCycle(userSeqs.OfType<JObject>()))
                throw new InvalidOperationException("应用所选出牌编排后将与现有编排形成循环编排，请取消冲突项或先调整已有编排。");
            userBattle["play_sequences"] = userSeqs;
        }
    }

    private static void DiffBattleSettings(
        JObject? userBattle,
        JObject defaultBattle,
        Func<int, string>? cardNameResolver,
        Action<HifDefaultDiffEntry> addEntry)
    {
        var baseFields = new[]
        {
            "unknown_priority",
            "unconfigured_card_policy",
            "unconfigured_card_preference",
            "hold_priority_ordered"
        };
        var defSubset = new JObject();
        var userSubset = new JObject();
        foreach (var field in baseFields)
        {
            if (defaultBattle[field] is { } defVal)
                defSubset[field] = defVal.DeepClone();
            if (userBattle?[field] is { } userVal)
                userSubset[field] = userVal.DeepClone();
        }
        var userHasBase = userSubset.Count > 0;
        if (defaultBattle["prefer_customized"] is { } defPrefer)
        {
            defSubset["prefer_customized"] = defPrefer.DeepClone();
            if (userBattle?["prefer_customized"] is { } uPrefer)
                userSubset["prefer_customized"] = uPrefer.DeepClone();
            else if (userHasBase)
                userSubset["prefer_customized"] = true;
        }
        if (defaultBattle["early_deck_compression"] is JObject)
        {
            defSubset["early_deck_compression"] = CanonicalizeEarlyDeckCompression(
                HifStrategyV2Store.EffectiveEarlyDeckCompression(defaultBattle));
            if (userBattle?["early_deck_compression"] is JObject || userHasBase)
            {
                userSubset["early_deck_compression"] = CanonicalizeEarlyDeckCompression(
                    HifStrategyV2Store.EffectiveEarlyDeckCompression(userBattle));
            }
        }
        if (defSubset.Count == 0) return;

        if (userSubset.Count == 0)
        {
            var summary = SummarizeBattleSettingsAdded(defSubset, cardNameResolver);
            addEntry(new HifDefaultDiffEntry(
                KeyBattleSettings,
                SectionPriorityCards,
                "出牌通用设置",
                HifDefaultDiffKind.Added,
                DefaultSelected: true,
                "未配置",
                summary));
            return;
        }

        if (!TokensEquivalent(userSubset, defSubset))
        {
            var (userSummary, defSummary) = SummarizeBattleSettingsDiff(userSubset, defSubset, cardNameResolver);
            addEntry(new HifDefaultDiffEntry(
                KeyBattleSettings,
                SectionPriorityCards,
                "出牌通用设置",
                HifDefaultDiffKind.Modified,
                DefaultSelected: false,
                userSummary,
                defSummary));
        }
    }

    private static JObject CanonicalizeEarlyDeckCompression(HifEarlyDeckCompressionConfig cfg) =>
        HifStrategyV2Store.BuildEarlyDeckCompressionObject(cfg);

    private static JObject CanonicalizeCardRule(JObject rule)
    {
        var clone = (JObject)rule.DeepClone();
        if (clone["custom_filter"]?.Type == JTokenType.String
            && string.Equals((string)clone["custom_filter"]!, "any", StringComparison.Ordinal))
            clone.Remove("custom_filter");
        if (clone["min_custom_count"]?.Type == JTokenType.Null)
            clone.Remove("min_custom_count");
        if (clone["custom_option_ids"] is JArray { Count: 0 })
            clone.Remove("custom_option_ids");
        HifStrategyV2Store.NormalizeOptionalIdList(clone, "hand_contains_card_ids");
        HifStrategyV2Store.NormalizeOptionalIdList(clone, "hand_excludes_card_ids");
        return clone;
    }

    private static bool CardRuleListEquivalent(List<JObject> a, List<JObject> b)
    {
        if (a.Count != b.Count) return false;
        for (var i = 0; i < a.Count; i++)
        {
            if (!TokensEquivalent(CanonicalizeCardRule(a[i]), CanonicalizeCardRule(b[i])))
                return false;
        }
        return true;
    }

    private static JObject CanonicalizeSequence(JObject seq)
    {
        var clone = (JObject)seq.DeepClone();
        foreach (var cfKey in new[] { "source_custom_filter", "target_custom_filter" })
        {
            if (clone[cfKey]?.Type == JTokenType.String
                && string.Equals((string)clone[cfKey]!, "any", StringComparison.Ordinal))
                clone.Remove(cfKey);
        }
        HifStrategyV2Store.NormalizePullSource(clone);
        return clone;
    }

    private static bool SequenceEquivalent(JObject a, JObject b) =>
        TokensEquivalent(CanonicalizeSequence(a), CanonicalizeSequence(b));

    private static void DiffPriorityCards(
        JObject? userBattle,
        JObject defaultBattle,
        Func<int, string>? cardNameResolver,
        Action<HifDefaultDiffEntry> addEntry)
    {
        var defaultIds = ReadIntIds(defaultBattle["priority_card_ids"]);
        if (defaultIds.Count == 0) return;

        var userIds = ReadIntIds(userBattle?["priority_card_ids"]);
        var userRank = BuildIndexMap(userIds);
        var inLis = ComputeCanonicalLis(userIds, defaultIds);
        var userHasCustom = HasCustomPriorityValues(userBattle, userIds);
        var defHasCustom = HasCustomPriorityValues(defaultBattle, defaultIds);

        for (var i = 0; i < defaultIds.Count; i++)
        {
            var id = defaultIds[i];
            var defRank = i + 1;
            var defVal = ReadPriorityValue(defaultBattle, id, i);
            var defSummary = defHasCustom
                ? $"顺位 #{defRank}（优先级 {FormatPriorityValue(defVal)}）"
                : $"顺位 #{defRank}";

            if (!userRank.TryGetValue(id, out var uIdx))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixPriorityCards}{id}",
                    SectionPriorityCards,
                    ResolveCardName(id, cardNameResolver),
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "未加入",
                    defSummary));
                continue;
            }

            var userVal = ReadPriorityValue(userBattle, id, uIdx);
            var orderMatches = inLis.Contains(id);
            var valueMatches = !defHasCustom || Math.Abs(userVal - defVal) <= 1e-9;
            if (!orderMatches || !valueMatches)
            {
                var userSummary = userHasCustom || defHasCustom
                    ? $"顺位 #{uIdx + 1}（优先级 {FormatPriorityValue(userVal)}）"
                    : $"顺位 #{uIdx + 1}";
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixPriorityCards}{id}",
                    SectionPriorityCards,
                    ResolveCardName(id, cardNameResolver),
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    userSummary,
                    defSummary));
            }
        }
    }

    private static double ReadPriorityValue(JObject? battle, int cardId, int fallbackIndex)
    {
        if (battle?["priority_values"] is JObject pv)
        {
            var key = cardId.ToString(CultureInfo.InvariantCulture);
            if (TryGetFiniteNumber(pv[key], out var val) && val >= 0)
                return val == 0 ? 0.0 : val;
        }
        return fallbackIndex;
    }

    private static bool HasCustomPriorityValues(JObject? battle, List<int> cardIds)
    {
        if (battle?["priority_values"] is not JObject || cardIds.Count == 0)
            return false;
        for (var i = 0; i < cardIds.Count; i++)
        {
            if (Math.Abs(ReadPriorityValue(battle, cardIds[i], i) - i) > 1e-9)
                return true;
        }
        return false;
    }

    private static void NormalizePriorityValues(JObject battle)
    {
        if (battle["priority_values"] is not JObject) return;
        var cardIds = ReadIntIds(battle["priority_card_ids"]);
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

    // 未选中的用户卡保持原自定义数值不变；选中新增/调序的卡在相邻锚点之间单调插值，确保保存按值重排后不回滚且一步收敛。
    private static double[] AssignMonotonicPriorityValues(
        IReadOnlyList<int> merged,
        IReadOnlyDictionary<int, double> origValues,
        HashSet<int> selectedPriorityIds)
    {
        var count = merged.Count;
        var result = new double[count];
        var isAnchor = new bool[count];
        for (var i = 0; i < count; i++)
        {
            if (!selectedPriorityIds.Contains(merged[i]) && origValues.TryGetValue(merged[i], out var existing))
            {
                isAnchor[i] = true;
                result[i] = existing;
            }
        }

        var idx = 0;
        while (idx < count)
        {
            if (isAnchor[idx])
            {
                idx++;
                continue;
            }
            var start = idx;
            while (idx < count && !isAnchor[idx])
                idx++;
            var runLen = idx - start;
            var hasLeft = start > 0;
            var hasRight = idx < count;

            if (hasLeft && hasRight)
            {
                var left = result[start - 1];
                var right = result[idx];
                if (right <= left + 1e-9)
                {
                    for (var j = 0; j < runLen; j++)
                        result[start + j] = left;
                }
                else
                {
                    var firstInt = Math.Floor(left) + 1.0;
                    var firstHalf = Math.Floor(left * 2.0 + 1e-9) / 2.0 + 0.5;
                    if (firstInt + (runLen - 1) < right - 1e-9)
                    {
                        for (var j = 0; j < runLen; j++)
                            result[start + j] = Math.Min(9999.0, firstInt + j);
                    }
                    else if (firstHalf + (runLen - 1) * 0.5 < right - 1e-9)
                    {
                        for (var j = 0; j < runLen; j++)
                            result[start + j] = Math.Min(9999.0, firstHalf + j * 0.5);
                    }
                    else
                    {
                        var prev = left;
                        for (var j = 0; j < runLen; j++)
                        {
                            var raw = left + (right - left) * (j + 1) / (runLen + 1);
                            var rounded = Math.Round(raw * 100.0, MidpointRounding.AwayFromZero) / 100.0;
                            var clamped = Math.Clamp(rounded, prev, right);
                            result[start + j] = clamped;
                            prev = clamped;
                        }
                    }
                }
            }
            else if (hasRight)
            {
                var right = result[idx];
                if (right >= runLen)
                {
                    var first = Math.Max(0.0, Math.Ceiling(right) - runLen);
                    for (var j = 0; j < runLen; j++)
                        result[start + j] = first + j;
                }
                else if (right * 2.0 >= runLen)
                {
                    var first = Math.Max(0.0, Math.Ceiling(right * 2.0) / 2.0 - runLen * 0.5);
                    for (var j = 0; j < runLen; j++)
                        result[start + j] = first + j * 0.5;
                }
                else
                {
                    for (var j = 0; j < runLen; j++)
                        result[start + j] = 0.0;
                }
            }
            else if (hasLeft)
            {
                var baseVal = Math.Floor(result[start - 1]) + 1.0;
                for (var j = 0; j < runLen; j++)
                    result[start + j] = Math.Min(9999.0, baseVal + j);
            }
            else
            {
                for (var j = 0; j < runLen; j++)
                    result[start + j] = j;
            }
        }

        return result;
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

    private static string FormatPriorityValue(double value)
    {
        if (Math.Abs(value) <= 1e-9) return "0";
        var rounded = Math.Round(value);
        if (Math.Abs(value - rounded) <= 1e-9 && rounded >= 0 && rounded <= 9007199254740992.0)
            return ((long)rounded).ToString(CultureInfo.InvariantCulture);
        return value.ToString("0.########", CultureInfo.InvariantCulture);
    }

    private static bool TryGetFiniteNumber(JToken? token, out double value)
    {
        if (token?.Type is JTokenType.Integer or JTokenType.Float)
        {
            value = (double)token!;
            return double.IsFinite(value);
        }
        value = 0;
        return false;
    }

    #endregion

    #region Acquisition Diff & Apply

    private static void DiffAcquisition(
        JObject? userAcq,
        JObject? defaultAcq,
        Func<int, string>? cardNameResolver,
        Func<int, int, string>? customOptionNameResolver,
        Action<HifDefaultDiffEntry> addEntry)
    {
        if (defaultAcq == null) return;

        // 1. 优先获取（顺序敏感）
        DiffOrderedIdList(
            ReadIntIds(userAcq?["preferred_card_ids"]),
            ReadIntIds(defaultAcq["preferred_card_ids"]),
            PrefixTargetCards,
            SectionTargetCards,
            ordered: true,
            id => ResolveCardName(id, cardNameResolver),
            "未加入",
            r => $"优先获取顺位 #{r}",
            r => $"优先获取顺位 #{r}",
            addEntry);

        // 2. 授业换出（合并 swap_out_card_ids 与 swap_out_options[cardId]）
        var defSwapIds = ReadIntIds(defaultAcq["swap_out_card_ids"]);
        var userSwapIds = ReadIntIds(userAcq?["swap_out_card_ids"]);
        var defSwapOpts = defaultAcq["swap_out_options"] as JObject;
        var userSwapOpts = userAcq?["swap_out_options"] as JObject;

        var defSwapSet = defSwapIds.ToHashSet();
        var userSwapSet = userSwapIds.ToHashSet();
        var swapLis = ComputeCanonicalLis(userSwapIds, defSwapIds);
        var defSwapRank = BuildIndexMap(defSwapIds);
        var userSwapRank = BuildIndexMap(userSwapIds);

        var allDefaultSwapIds = new List<int>(defSwapIds);
        if (defSwapOpts != null)
        {
            foreach (var prop in defSwapOpts.Properties())
            {
                if (int.TryParse(prop.Name, NumberStyles.Integer, CultureInfo.InvariantCulture, out var cid)
                    && cid > 0
                    && CanonicalizeSwapOutOption(prop.Value) != null
                    && !allDefaultSwapIds.Contains(cid))
                    allDefaultSwapIds.Add(cid);
            }
        }

        foreach (var cardId in allDefaultSwapIds)
        {
            var idKey = cardId.ToString(CultureInfo.InvariantCulture);
            var inDefList = defSwapSet.Contains(cardId);
            var inUserList = userSwapSet.Contains(cardId);
            var defOpt = CanonicalizeSwapOutOption(defSwapOpts?[idKey]);
            var userOpt = CanonicalizeSwapOutOption(userSwapOpts?[idKey]);
            var userHasAny = inUserList || userOpt != null;
            var name = ResolveCardName(cardId, cardNameResolver);

            if (!userHasAny)
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixSwapOutCards}{cardId}",
                    SectionSwapOutCards,
                    name,
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "未加入",
                    SummarizeSwapOut(inDefList, defSwapRank.GetValueOrDefault(cardId, -1) + 1, defOpt)));
                continue;
            }

            var listMatches = inDefList == inUserList && (!inDefList || swapLis.Contains(cardId));
            var optMatches = (defOpt == null && userOpt == null)
                || (defOpt != null && userOpt != null && TokensEquivalent(userOpt, defOpt));
            if (!listMatches || !optMatches)
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixSwapOutCards}{cardId}",
                    SectionSwapOutCards,
                    name,
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    SummarizeSwapOut(inUserList, userSwapRank.GetValueOrDefault(cardId, -1) + 1, userOpt),
                    SummarizeSwapOut(inDefList, defSwapRank.GetValueOrDefault(cardId, -1) + 1, defOpt)));
            }
        }

        // 3. 授业换出通用设置（auto_clear_trouble + 可选 swap_out_upgrade_policy）
        DiffAcquisitionSettings(userAcq, defaultAcq, addEntry);

        // 4. 定制目标（按 card_id 唯一匹配）
        var defCusts = ReadObjects(defaultAcq["customizations"]);
        var userCusts = ReadObjects(userAcq?["customizations"]);
        var userCustById = new Dictionary<int, JObject>();
        foreach (var entry in userCusts)
        {
            if (TryGetInt(entry["card_id"], out var cid) && !userCustById.ContainsKey(cid))
                userCustById[cid] = entry;
        }

        foreach (var defEntry in defCusts)
        {
            if (!TryGetInt(defEntry["card_id"], out var cardId) || cardId <= 0) continue;
            var name = ResolveCardName(cardId, cardNameResolver);
            if (!userCustById.TryGetValue(cardId, out var userEntry))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixCustomCards}{cardId}",
                    SectionCustomCards,
                    name,
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "未配置",
                    SummarizeCustomization(defEntry, customOptionNameResolver)));
            }
            else if (!CustomizationEquivalent(userEntry, defEntry))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixCustomCards}{cardId}",
                    SectionCustomCards,
                    name,
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    SummarizeCustomization(userEntry, customOptionNameResolver),
                    SummarizeCustomization(defEntry, customOptionNameResolver)));
            }
        }
    }

    private static void ApplyAcquisition(JObject userProf, JObject? defaultAcq, HashSet<string> activeKeys)
    {
        if (defaultAcq == null) return;
        var needsAcq = activeKeys.Any(k =>
            k.StartsWith(PrefixTargetCards, StringComparison.Ordinal)
            || k.StartsWith(PrefixSwapOutCards, StringComparison.Ordinal)
            || k.StartsWith(PrefixCustomCards, StringComparison.Ordinal)
            || k == KeyAcquisitionSettings);
        if (!needsAcq) return;

        var userAcq = EnsureSection(userProf, "acquisition");

        // 1. preferred_card_ids
        var selectedTargets = ExtractSelectedIntIds(activeKeys, PrefixTargetCards);
        if (selectedTargets.Count > 0)
        {
            var merged = MergeOrderedIds(
                ReadIntIds(userAcq["preferred_card_ids"]),
                ReadIntIds(defaultAcq["preferred_card_ids"]),
                selectedTargets,
                ordered: true);
            userAcq["preferred_card_ids"] = new JArray(merged);
        }

        // 2. swap_out_card_ids + swap_out_options
        var selectedSwaps = ExtractSelectedIntIds(activeKeys, PrefixSwapOutCards);
        if (selectedSwaps.Count > 0)
        {
            var defSwapIds = ReadIntIds(defaultAcq["swap_out_card_ids"]);
            var merged = MergeOrderedIdsWithRemoval(
                ReadIntIds(userAcq["swap_out_card_ids"]),
                defSwapIds,
                selectedSwaps,
                ordered: true);
            userAcq["swap_out_card_ids"] = new JArray(merged);

            var defOpts = defaultAcq["swap_out_options"] as JObject;
            var userOpts = userAcq["swap_out_options"] as JObject ?? new JObject();
            foreach (var cardId in selectedSwaps)
            {
                var idKey = cardId.ToString(CultureInfo.InvariantCulture);
                var canonicalOpt = CanonicalizeSwapOutOption(defOpts?[idKey]);
                if (canonicalOpt != null)
                    userOpts[idKey] = canonicalOpt;
                else
                    userOpts.Remove(idKey);
            }
            userAcq["swap_out_options"] = userOpts;
        }

        // 3. auto_clear_trouble + 可选 swap_out_upgrade_policy
        if (activeKeys.Contains(KeyAcquisitionSettings))
        {
            CopyNamedProperties(userAcq, defaultAcq, ["auto_clear_trouble", "swap_out_upgrade_policy"]);
            if (userAcq["swap_out_upgrade_policy"]?.Type == JTokenType.String
                && string.Equals((string)userAcq["swap_out_upgrade_policy"]!, HifStrategyV2Store.DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
            {
                userAcq.Remove("swap_out_upgrade_policy");
            }
        }

        // 4. customizations
        var selectedCustomIds = ExtractSelectedIntIds(activeKeys, PrefixCustomCards);
        if (selectedCustomIds.Count > 0)
        {
            var userCusts = userAcq["customizations"] as JArray ?? new JArray();
            foreach (var defEntry in ReadObjects(defaultAcq["customizations"]))
            {
                if (!TryGetInt(defEntry["card_id"], out var cid) || !selectedCustomIds.Contains(cid)) continue;
                ReplaceObjectsByIntField(userCusts, "card_id", cid, [defEntry.DeepClone()]);
            }
            userAcq["customizations"] = userCusts;
        }
    }

    private static void DiffAcquisitionSettings(
        JObject? userAcq,
        JObject defaultAcq,
        Action<HifDefaultDiffEntry> addEntry)
    {
        var defSubset = new JObject();
        var userSubset = new JObject();
        if (defaultAcq["auto_clear_trouble"] is { } defAutoClear)
            defSubset["auto_clear_trouble"] = defAutoClear.DeepClone();
        if (userAcq?["auto_clear_trouble"] is { } userAutoClear)
            userSubset["auto_clear_trouble"] = userAutoClear.DeepClone();

        var userHasBase = userSubset.Count > 0;
        if (defaultAcq["swap_out_upgrade_policy"] != null)
        {
            defSubset["swap_out_upgrade_policy"] = HifStrategyV2Store.GetSwapOutUpgradePolicy(defaultAcq);
            if (userAcq?["swap_out_upgrade_policy"] != null || userHasBase)
                userSubset["swap_out_upgrade_policy"] = HifStrategyV2Store.GetSwapOutUpgradePolicy(userAcq);
        }
        if (defSubset.Count == 0) return;

        if (userSubset.Count == 0)
        {
            if (defSubset.Count == 1
                && defSubset["swap_out_upgrade_policy"]?.Type == JTokenType.String
                && string.Equals((string)defSubset["swap_out_upgrade_policy"]!, HifStrategyV2Store.DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
            {
                return;
            }
            var summary = string.Join("，", defSubset.Properties().Select(p => FormatAcquisitionSettingField(p.Name, p.Value)));
            addEntry(new HifDefaultDiffEntry(
                KeyAcquisitionSettings,
                SectionSwapOutCards,
                "授业换出通用设置",
                HifDefaultDiffKind.Added,
                DefaultSelected: true,
                "未配置",
                summary));
            return;
        }

        if (!TokensEquivalent(userSubset, defSubset))
        {
            var (userSummary, defSummary) = SummarizeObjectDiff(userSubset, defSubset, FormatAcquisitionSettingField);
            addEntry(new HifDefaultDiffEntry(
                KeyAcquisitionSettings,
                SectionSwapOutCards,
                "授业换出通用设置",
                HifDefaultDiffKind.Modified,
                DefaultSelected: false,
                userSummary,
                defSummary));
        }
    }

    private static JObject? CanonicalizeSwapOutOption(JToken? token)
    {
        if (token is not JObject obj) return null;
        var clone = (JObject)obj.DeepClone();
        if (clone["upgrade_preference"]?.Type == JTokenType.String
            && string.Equals((string)clone["upgrade_preference"]!, HifStrategyV2Store.DefaultSwapOutCardUpgradePref, StringComparison.Ordinal))
        {
            clone.Remove("upgrade_preference");
        }
        return clone.Count == 0 ? null : clone;
    }

    #endregion

    #region Drinks Diff & Apply

    private readonly record struct NormalizedDrinkLimit(int? Max, int? PreBattle2Max)
    {
        public bool IsEmpty => !Max.HasValue && !PreBattle2Max.HasValue;
    }

    private static void DiffDrinks(
        JObject? userDrinks,
        JObject? defaultDrinks,
        Func<int, string>? cardNameResolver,
        Func<int, string>? drinkNameResolver,
        Action<HifDefaultDiffEntry> addEntry)
    {
        if (defaultDrinks == null) return;

        var defPref = ReadIntIds(defaultDrinks["preferred_drink_ids"]);
        var defKeep = ReadIntIds(defaultDrinks["keep_drink_ids"]);
        var defBuy = ReadIntIds(defaultDrinks["shop_buy_drink_ids"]);
        var defDisabled = ReadIntIds(defaultDrinks["disabled_drink_ids"]);
        var defRules = ReadObjects(defaultDrinks["battle_rules"]);
        var defLimits = ReadDrinkLimits(defaultDrinks["drink_limits"]);

        var userPref = ReadIntIds(userDrinks?["preferred_drink_ids"]);
        var userKeep = ReadIntIds(userDrinks?["keep_drink_ids"]);
        var userBuy = ReadIntIds(userDrinks?["shop_buy_drink_ids"]);
        var userDisabled = ReadIntIds(userDrinks?["disabled_drink_ids"]);
        var userRules = ReadObjects(userDrinks?["battle_rules"]);
        var userLimits = ReadDrinkLimits(userDrinks?["drink_limits"]);

        var prefLis = ComputeCanonicalLis(userPref, defPref);
        var keepLis = ComputeCanonicalLis(userKeep, defKeep);
        var buyLis = ComputeCanonicalLis(userBuy, defBuy);

        var defPrefRank = BuildIndexMap(defPref);
        var defKeepRank = BuildIndexMap(defKeep);
        var defBuyRank = BuildIndexMap(defBuy);
        var userPrefRank = BuildIndexMap(userPref);
        var userKeepRank = BuildIndexMap(userKeep);
        var userBuyRank = BuildIndexMap(userBuy);

        var defDisabledSet = defDisabled.ToHashSet();
        var userDisabledSet = userDisabled.ToHashSet();

        foreach (var drinkId in CollectDefaultDrinkIds(defPref, defKeep, defBuy, defRules, defDisabled, defLimits))
        {
            var defDrinkRules = defRules.Where(r => TryGetInt(r["drink_id"], out var did) && did == drinkId).ToList();
            var userDrinkRules = userRules.Where(r => TryGetInt(r["drink_id"], out var did) && did == drinkId).ToList();

            var inDefPref = defPrefRank.ContainsKey(drinkId);
            var inUserPref = userPrefRank.ContainsKey(drinkId);
            var inDefKeep = defKeepRank.ContainsKey(drinkId);
            var inUserKeep = userKeepRank.ContainsKey(drinkId);
            var inDefBuy = defBuyRank.ContainsKey(drinkId);
            var inUserBuy = userBuyRank.ContainsKey(drinkId);
            var inDefDisabled = defDisabledSet.Contains(drinkId);
            var inUserDisabled = userDisabledSet.Contains(drinkId);
            defLimits.TryGetValue(drinkId, out var defLimit);
            var hasUserLimit = userLimits.TryGetValue(drinkId, out var userLimit);

            var userHasAny = inUserPref || inUserKeep || inUserBuy || inUserDisabled || userDrinkRules.Count > 0 || hasUserLimit;
            var name = ResolveDrinkName(drinkId, drinkNameResolver);

            if (!userHasAny)
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixDrinkRules}{drinkId}",
                    SectionDrinks,
                    name,
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "未配置",
                    SummarizeDrink(
                        inDefPref ? defPrefRank[drinkId] + 1 : 0,
                        inDefKeep ? defKeepRank[drinkId] + 1 : 0,
                        inDefBuy ? defBuyRank[drinkId] + 1 : 0,
                        inDefDisabled,
                        defDrinkRules,
                        defLimit,
                        cardNameResolver)));
                continue;
            }

            var prefMatches = inDefPref == inUserPref && (!inDefPref || prefLis.Contains(drinkId));
            var keepMatches = inDefKeep == inUserKeep && (!inDefKeep || keepLis.Contains(drinkId));
            var buyMatches = inDefBuy == inUserBuy && (!inDefBuy || buyLis.Contains(drinkId));
            var disabledMatches = inDefDisabled == inUserDisabled;
            var limitsMatch = defLimit == userLimit;
            var otherUsedRuleIds = userRules
                .Where(r => !TryGetInt(r["drink_id"], out var did) || did != drinkId)
                .Select(r => GetNonEmptyString(r["id"]))
                .Where(id => id != null)
                .Select(id => id!)
                .ToHashSet(StringComparer.Ordinal);
            var rulesMatch = DrinkRulesEquivalent(
                userDrinkRules,
                defDrinkRules,
                otherUsedRuleIds,
                userDrinks?["default_timing"] as JObject,
                defaultDrinks["default_timing"] as JObject);

            if (!prefMatches || !keepMatches || !buyMatches || !disabledMatches || !limitsMatch || !rulesMatch)
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{PrefixDrinkRules}{drinkId}",
                    SectionDrinks,
                    name,
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    SummarizeDrink(
                        inUserPref ? userPrefRank[drinkId] + 1 : 0,
                        inUserKeep ? userKeepRank[drinkId] + 1 : 0,
                        inUserBuy ? userBuyRank[drinkId] + 1 : 0,
                        inUserDisabled,
                        userDrinkRules,
                        userLimit,
                        cardNameResolver),
                    SummarizeDrink(
                        inDefPref ? defPrefRank[drinkId] + 1 : 0,
                        inDefKeep ? defKeepRank[drinkId] + 1 : 0,
                        inDefBuy ? defBuyRank[drinkId] + 1 : 0,
                        inDefDisabled,
                        defDrinkRules,
                        defLimit,
                        cardNameResolver)));
            }
        }

        // 饮料通用设置（首战限饮 + 默认时机）
        DiffCompoundSettings(
            KeyDrinkSettings,
            SectionDrinks,
            "饮料通用设置",
            userDrinks,
            defaultDrinks,
            ["first_battle_policy", "default_timing"],
            FormatDrinkSettingField,
            addEntry);
    }

    private static void ApplyDrinks(JObject userProf, JObject? defaultDrinks, HashSet<string> activeKeys)
    {
        if (defaultDrinks == null) return;
        var selectedDrinkIds = ExtractSelectedIntIds(activeKeys, PrefixDrinkRules);
        var applySettings = activeKeys.Contains(KeyDrinkSettings);
        if (selectedDrinkIds.Count == 0 && !applySettings) return;

        var userDrinks = EnsureSection(userProf, "drinks");

        if (selectedDrinkIds.Count > 0)
        {
            userDrinks["preferred_drink_ids"] = new JArray(MergeOrderedIdsWithRemoval(
                ReadIntIds(userDrinks["preferred_drink_ids"]),
                ReadIntIds(defaultDrinks["preferred_drink_ids"]),
                selectedDrinkIds,
                ordered: true));

            userDrinks["keep_drink_ids"] = new JArray(MergeOrderedIdsWithRemoval(
                ReadIntIds(userDrinks["keep_drink_ids"]),
                ReadIntIds(defaultDrinks["keep_drink_ids"]),
                selectedDrinkIds,
                ordered: true));

            userDrinks["shop_buy_drink_ids"] = new JArray(MergeOrderedIdsWithRemoval(
                ReadIntIds(userDrinks["shop_buy_drink_ids"]),
                ReadIntIds(defaultDrinks["shop_buy_drink_ids"]),
                selectedDrinkIds,
                ordered: true));

            userDrinks["disabled_drink_ids"] = new JArray(MergeOrderedIdsWithRemoval(
                ReadIntIds(userDrinks["disabled_drink_ids"]),
                ReadIntIds(defaultDrinks["disabled_drink_ids"]),
                selectedDrinkIds,
                ordered: false));

            var userRules = userDrinks["battle_rules"] as JArray ?? new JArray();
            var defRules = ReadObjects(defaultDrinks["battle_rules"]);
            var defLimits = ReadDrinkLimits(defaultDrinks["drink_limits"]);
            var orderedSelection = CollectDefaultDrinkIds(
                ReadIntIds(defaultDrinks["preferred_drink_ids"]),
                ReadIntIds(defaultDrinks["keep_drink_ids"]),
                ReadIntIds(defaultDrinks["shop_buy_drink_ids"]),
                defRules,
                ReadIntIds(defaultDrinks["disabled_drink_ids"]),
                defLimits)
                .Where(selectedDrinkIds.Contains)
                .ToList();

            foreach (var drinkId in orderedSelection)
            {
                var otherUsedIds = userRules.OfType<JObject>()
                    .Where(r => !TryGetInt(r["drink_id"], out var did) || did != drinkId)
                    .Select(r => GetNonEmptyString(r["id"]))
                    .Where(id => id != null)
                    .Select(id => id!)
                    .ToHashSet(StringComparer.Ordinal);

                var replacements = new List<JToken>();
                foreach (var defRule in defRules.Where(r => TryGetInt(r["drink_id"], out var did) && did == drinkId))
                {
                    var clone = CanonicalizeDrinkRule(defRule);
                    var ruleId = GetNonEmptyString(clone["id"]) ?? $"dr_{drinkId}";
                    if (!otherUsedIds.Add(ruleId))
                    {
                        var suffix = 2;
                        while (!otherUsedIds.Add($"dr_{drinkId}_{suffix}")) suffix++;
                        clone["id"] = $"dr_{drinkId}_{suffix}";
                    }
                    replacements.Add(clone);
                }
                ReplaceObjectsByIntField(userRules, "drink_id", drinkId, replacements);
            }
            userDrinks["battle_rules"] = userRules;

            var userLimitsObj = userDrinks["drink_limits"] as JObject;
            var touchedLimits = false;
            foreach (var drinkId in selectedDrinkIds)
            {
                var idKey = drinkId.ToString(CultureInfo.InvariantCulture);
                if (defLimits.TryGetValue(drinkId, out var defLimit))
                {
                    userLimitsObj ??= new JObject();
                    var entry = new JObject();
                    if (defLimit.Max.HasValue) entry["max"] = defLimit.Max.Value;
                    if (defLimit.PreBattle2Max.HasValue) entry["pre_battle2_max"] = defLimit.PreBattle2Max.Value;
                    userLimitsObj[idKey] = entry;
                    touchedLimits = true;
                }
                else if (userLimitsObj != null && userLimitsObj.Remove(idKey))
                {
                    touchedLimits = true;
                }
            }
            if (userLimitsObj != null)
            {
                if (userLimitsObj.Count == 0)
                    userDrinks.Remove("drink_limits");
                else if (touchedLimits)
                    userDrinks["drink_limits"] = userLimitsObj;
            }
        }

        if (applySettings)
            CopyNamedProperties(userDrinks, defaultDrinks, ["first_battle_policy", "default_timing"]);

        // 只要合入了饮料规则或通用设置，即同步 follow_default 规则以与当前 default_timing 保持一致
        SyncFollowDefaultDrinkRules(userDrinks);
    }

    private static List<int> CollectDefaultDrinkIds(
        List<int> preferred,
        List<int> keep,
        List<int> shopBuy,
        List<JObject> battleRules,
        List<int> disabled,
        Dictionary<int, NormalizedDrinkLimit> drinkLimits)
    {
        var result = new List<int>();
        var seen = new HashSet<int>();
        void AddAll(IEnumerable<int> ids)
        {
            foreach (var id in ids)
                if (id > 0 && seen.Add(id))
                    result.Add(id);
        }

        AddAll(preferred);
        AddAll(keep);
        AddAll(shopBuy);
        AddAll(DistinctCardIdsInOrder(battleRules, "drink_id"));
        AddAll(disabled);
        AddAll(drinkLimits.Keys);
        return result;
    }

    private static Dictionary<int, NormalizedDrinkLimit> ReadDrinkLimits(JToken? token)
    {
        var result = new Dictionary<int, NormalizedDrinkLimit>();
        if (token is not JObject obj) return result;
        foreach (var prop in obj.Properties())
        {
            if (!TryParseCanonicalPositiveIntKey(prop.Name, out var did)) continue;
            if (prop.Value is not JObject entry) continue;
            int? max = TryGetInt(entry["max"], out var maxVal) ? maxVal : null;
            int? pre2 = TryGetInt(entry["pre_battle2_max"], out var pre2Val) ? pre2Val : null;
            var norm = new NormalizedDrinkLimit(max, pre2);
            if (!norm.IsEmpty)
                result[did] = norm;
        }
        return result;
    }

    private static bool TryParseCanonicalPositiveIntKey(string key, out int value) =>
        int.TryParse(key, NumberStyles.None, CultureInfo.InvariantCulture, out value)
        && value > 0
        && string.Equals(value.ToString(CultureInfo.InvariantCulture), key, StringComparison.Ordinal);

    private static bool IsBlankDrinkLimits(JObject limitsObj)
    {
        foreach (var prop in limitsObj.Properties())
        {
            if (!TryParseCanonicalPositiveIntKey(prop.Name, out _) || prop.Value is not JObject entry)
                return false;
            foreach (var sub in entry.Properties())
            {
                if (sub.Name is not ("max" or "pre_battle2_max") || sub.Value.Type != JTokenType.Null)
                    return false;
            }
        }
        return true;
    }

    private static void SyncFollowDefaultDrinkRules(JObject drinks)
    {
        if (drinks["battle_rules"] is not JArray rules) return;
        var dt = drinks["default_timing"] as JObject;
        var mode = (string?)dt?["mode"] ?? "remaining_turn";
        if (mode is not ("never" or "first_turn" or "remaining_turn")) return;
        var turn = TryGetInt(dt?["turn"], out var tv) ? Math.Clamp(tv, 1, 99) : 4;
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

    #endregion

    #region Schedule & Shop Diff & Apply

    private static void DiffScheduleAndShop(
        JObject? userSchedule,
        JObject? defaultSchedule,
        Action<HifDefaultDiffEntry> addEntry)
    {
        if (defaultSchedule == null) return;

        // 1. schedule（仅比对 defaultSchedule 声明的非 custom_shop 键，保留用户额外/历史键）
        var defSchedProps = defaultSchedule.Properties()
            .Where(p => !string.Equals(p.Name, "custom_shop", StringComparison.Ordinal))
            .ToList();
        if (defSchedProps.Count > 0)
        {
            var userHasSchedule = userSchedule != null
                && userSchedule.Properties().Any(p => !string.Equals(p.Name, "custom_shop", StringComparison.Ordinal));
            var defSchedObj = new JObject();
            var userSchedObj = new JObject();
            foreach (var prop in defSchedProps)
            {
                defSchedObj[prop.Name] = prop.Value.DeepClone();
                if (userSchedule?[prop.Name] is { } userVal)
                    userSchedObj[prop.Name] = userVal.DeepClone();
                else if (userHasSchedule && IsOptionalScheduleBoolFlag(prop.Name))
                    userSchedObj[prop.Name] = new JValue(false);
            }

            if (userSchedObj.Count == 0)
            {
                var allOptionalFalse = defSchedProps.All(p =>
                    IsOptionalScheduleBoolFlag(p.Name) && p.Value.Type == JTokenType.Boolean && !(bool)p.Value!);
                if (!allOptionalFalse)
                {
                    addEntry(new HifDefaultDiffEntry(
                        KeySchedule,
                        SectionScheduleAndShop,
                        "本战日程与事件",
                        HifDefaultDiffKind.Added,
                        DefaultSelected: true,
                        "未配置",
                        SummarizeScheduleCore(defSchedObj)));
                }
            }
            else if (!TokensEquivalent(userSchedObj, defSchedObj))
            {
                var (userSummary, defSummary) = SummarizeScheduleDiff(userSchedObj, defSchedObj);
                addEntry(new HifDefaultDiffEntry(
                    KeySchedule,
                    SectionScheduleAndShop,
                    "本战日程与事件",
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    userSummary,
                    defSummary));
            }
        }

        // 2. shop（仅比对 defShop 声明的键，保留用户额外/历史键）
        if (defaultSchedule["custom_shop"] is JObject defShop && defShop.Count > 0)
        {
            var userShopRaw = userSchedule?["custom_shop"] as JObject;
            var userShopObj = new JObject();
            if (userShopRaw != null)
            {
                foreach (var prop in defShop.Properties())
                {
                    if (userShopRaw[prop.Name] is { } uVal)
                        userShopObj[prop.Name] = uVal.DeepClone();
                }
            }

            if (userShopObj.Count == 0)
            {
                addEntry(new HifDefaultDiffEntry(
                    KeyShop,
                    SectionScheduleAndShop,
                    "定制与商店设置",
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    "未配置",
                    SummarizeShopFull(defShop)));
            }
            else if (!TokensEquivalent(userShopObj, defShop))
            {
                var (userSummary, defSummary) = SummarizeObjectDiff(userShopObj, defShop, FormatShopField);
                addEntry(new HifDefaultDiffEntry(
                    KeyShop,
                    SectionScheduleAndShop,
                    "定制与商店设置",
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    userSummary,
                    defSummary));
            }
        }
    }

    private static void ApplyScheduleAndShop(JObject userProf, JObject? defaultSchedule, HashSet<string> activeKeys)
    {
        if (defaultSchedule == null) return;
        var applySchedule = activeKeys.Contains(KeySchedule);
        var applyShop = activeKeys.Contains(KeyShop);
        if (!applySchedule && !applyShop) return;

        var userSchedule = EnsureSection(userProf, "schedule");

        if (applySchedule)
        {
            foreach (var prop in defaultSchedule.Properties())
            {
                if (string.Equals(prop.Name, "custom_shop", StringComparison.Ordinal)) continue;
                userSchedule[prop.Name] = prop.Value.DeepClone();
            }
            NormalizeScheduleOptionalFlags(userSchedule);

            // 部分默认改动第 3/6 天行动但未显式给出 rest_days 时，按 Schema v2 规则同步 rest_days
            if (defaultSchedule["rest_days"] == null
                && (defaultSchedule["day3_action"] != null || defaultSchedule["day6_action"] != null))
            {
                SyncScheduleRestDays(userSchedule);
            }
        }

        if (applyShop && defaultSchedule["custom_shop"] is JObject defShop)
        {
            var userShop = userSchedule["custom_shop"] as JObject;
            if (userShop == null)
            {
                userShop = new JObject();
                userSchedule["custom_shop"] = userShop;
            }
            foreach (var prop in defShop.Properties())
                userShop[prop.Name] = prop.Value.DeepClone();
        }
    }

    private static void SyncScheduleRestDays(JObject schedule)
    {
        var days = (schedule["rest_days"] as JArray)
            ?.Where(t => TryGetInt(t, out _))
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

    private static void NormalizeScheduleOptionalFlags(JObject schedule)
    {
        foreach (var key in OptionalScheduleBoolFlags)
        {
            if (schedule[key] is { Type: JTokenType.Boolean } token && !(bool)token!)
                schedule.Remove(key);
        }
    }

    #endregion

    #region Ordered ID List LIS-Anchor Diff & Merge

    private static void DiffOrderedIdList(
        List<int> userIds,
        List<int> defaultIds,
        string keyPrefix,
        string section,
        bool ordered,
        Func<int, string> displayNameFormatter,
        string missingUserSummary,
        Func<int, string> userRankFormatter,
        Func<int, string> defaultRankFormatter,
        Action<HifDefaultDiffEntry> addEntry)
    {
        if (defaultIds.Count == 0) return;

        var userRank = BuildIndexMap(userIds);
        var inLis = ordered ? ComputeCanonicalLis(userIds, defaultIds) : null;

        for (var i = 0; i < defaultIds.Count; i++)
        {
            var id = defaultIds[i];
            var defRank = i + 1;
            if (!userRank.TryGetValue(id, out var uIdx))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{keyPrefix}{id}",
                    section,
                    displayNameFormatter(id),
                    HifDefaultDiffKind.Added,
                    DefaultSelected: true,
                    missingUserSummary,
                    defaultRankFormatter(defRank)));
            }
            else if (ordered && !inLis!.Contains(id))
            {
                addEntry(new HifDefaultDiffEntry(
                    $"{keyPrefix}{id}",
                    section,
                    displayNameFormatter(id),
                    HifDefaultDiffKind.Modified,
                    DefaultSelected: false,
                    userRankFormatter(uIdx + 1),
                    defaultRankFormatter(defRank)));
            }
        }
    }

    /// <summary>
    /// 计算 userIds 与 defaultIds 公共元素的规范最长递增子序列（按 defaultIds 索引排序；
    /// 同长度平局时按默认索引序列字典序最小打破平局，确保单调收敛）。
    /// </summary>
    private static HashSet<int> ComputeCanonicalLis(List<int> userIds, List<int> defaultIds)
    {
        var defIndex = BuildIndexMap(defaultIds);
        var common = new List<(int Id, int DefIdx)>();
        foreach (var id in userIds)
        {
            if (defIndex.TryGetValue(id, out var idx))
                common.Add((id, idx));
        }

        var m = common.Count;
        if (m == 0) return [];

        var dp = new int[m];
        var prev = new int[m];
        for (var i = 0; i < m; i++)
        {
            dp[i] = 1;
            prev[i] = -1;
            for (var j = 0; j < i; j++)
            {
                if (common[j].DefIdx >= common[i].DefIdx) continue;
                var candLen = dp[j] + 1;
                if (candLen > dp[i] || (candLen == dp[i] && IsLexSmaller(common, prev, j, prev[i])))
                {
                    dp[i] = candLen;
                    prev[i] = j;
                }
            }
        }

        var bestEnd = 0;
        for (var i = 1; i < m; i++)
        {
            if (dp[i] > dp[bestEnd] || (dp[i] == dp[bestEnd] && IsLexSmaller(common, prev, i, bestEnd)))
                bestEnd = i;
        }

        var result = new HashSet<int>();
        for (var cur = bestEnd; cur >= 0; cur = prev[cur])
            result.Add(common[cur].Id);
        return result;
    }

    private static bool IsLexSmaller(List<(int Id, int DefIdx)> common, int[] prev, int endA, int endB)
    {
        if (endB < 0) return true;
        var seqA = ReconstructDefIndices(common, prev, endA);
        var seqB = ReconstructDefIndices(common, prev, endB);
        var len = Math.Min(seqA.Count, seqB.Count);
        for (var k = 0; k < len; k++)
        {
            if (seqA[k] != seqB[k])
                return seqA[k] < seqB[k];
        }
        return seqA.Count < seqB.Count;
    }

    private static List<int> ReconstructDefIndices(List<(int Id, int DefIdx)> common, int[] prev, int end)
    {
        var seq = new List<int>();
        for (var cur = end; cur >= 0; cur = prev[cur])
            seq.Add(common[cur].DefIdx);
        seq.Reverse();
        return seq;
    }

    /// <summary>仅合入存在于 defaultIds 且被选中的项（不移除未存在于 defaultIds 的项）。</summary>
    private static List<int> MergeOrderedIds(
        List<int> userIds,
        List<int> defaultIds,
        HashSet<int> selectedIds,
        bool ordered)
    {
        var defSet = defaultIds.ToHashSet();
        var filteredSelection = selectedIds.Where(defSet.Contains).ToHashSet();
        return MergeOrderedIdsWithRemoval(userIds, defaultIds, filteredSelection, ordered);
    }

    /// <summary>
    /// 选中项若在 defaultIds 中则按 LIS 锚点插入/归位，若不在 defaultIds 中则从列表移除；
    /// 已存在且已处于规范 LIS 中的项保持原位不动，完整保留用户自增项。
    /// </summary>
    private static List<int> MergeOrderedIdsWithRemoval(
        List<int> userIds,
        List<int> defaultIds,
        HashSet<int> selectedIds,
        bool ordered)
    {
        var result = new List<int>(userIds);
        if (selectedIds.Count == 0)
            return result;

        var defIndex = BuildIndexMap(defaultIds);
        var currentLis = ordered ? ComputeCanonicalLis(result, defaultIds) : null;

        // 1. 移除选中但不在 defaultIds 中的项，以及需要重排的乱序项
        var toInsert = new List<int>();
        foreach (var id in selectedIds)
        {
            var inDefault = defIndex.ContainsKey(id);
            var inUser = result.Contains(id);
            if (!inDefault)
            {
                if (inUser) result.Remove(id);
                continue;
            }
            if (!inUser)
            {
                toInsert.Add(id);
            }
            else if (ordered && !currentLis!.Contains(id))
            {
                result.Remove(id);
                toInsert.Add(id);
            }
        }

        if (toInsert.Count == 0)
            return result;

        toInsert.Sort((a, b) => defIndex[a].CompareTo(defIndex[b]));

        if (!ordered)
        {
            result.AddRange(toInsert);
            return result;
        }

        // 2. 基于剩余元素的规范 LIS 锚点依次插入，保证插入后新元素必进入 LIS 且不破坏既有顺序
        var anchors = ComputeCanonicalLis(result, defaultIds);
        foreach (var id in toInsert)
        {
            var targetDefIdx = defIndex[id];
            var insertPos = -1;

            // 寻找最后一个 defaultIndex < targetDefIdx 的锚点，紧随其后插入
            for (var i = result.Count - 1; i >= 0; i--)
            {
                var item = result[i];
                if (anchors.Contains(item) && defIndex.TryGetValue(item, out var itemDefIdx) && itemDefIdx < targetDefIdx)
                {
                    insertPos = i + 1;
                    break;
                }
            }

            // 若无前置锚点，则插入在第一个 defaultIndex > targetDefIdx 的锚点之前
            if (insertPos < 0)
            {
                for (var i = 0; i < result.Count; i++)
                {
                    var item = result[i];
                    if (anchors.Contains(item) && defIndex.TryGetValue(item, out var itemDefIdx) && itemDefIdx > targetDefIdx)
                    {
                        insertPos = i;
                        break;
                    }
                }
            }

            if (insertPos < 0)
                result.Add(id);
            else
                result.Insert(insertPos, id);

            anchors.Add(id);
        }

        return result;
    }

    #endregion

    #region Compound Settings & JSON Helpers

    private static void DiffCompoundSettings(
        string key,
        string section,
        string displayName,
        JObject? userParent,
        JObject defaultParent,
        string[] fieldNames,
        Func<string, JToken?, string> fieldFormatter,
        Action<HifDefaultDiffEntry> addEntry)
    {
        var defSubset = new JObject();
        var userSubset = new JObject();
        foreach (var field in fieldNames)
        {
            if (defaultParent[field] is { } defVal)
                defSubset[field] = defVal.DeepClone();
            if (userParent?[field] is { } userVal)
                userSubset[field] = userVal.DeepClone();
        }
        if (defSubset.Count == 0) return;

        if (userSubset.Count == 0)
        {
            var summary = string.Join("，", defSubset.Properties().Select(p => fieldFormatter(p.Name, p.Value)));
            addEntry(new HifDefaultDiffEntry(
                key,
                section,
                displayName,
                HifDefaultDiffKind.Added,
                DefaultSelected: true,
                "未配置",
                summary));
            return;
        }

        if (!TokensEquivalent(userSubset, defSubset))
        {
            var (userSummary, defSummary) = SummarizeObjectDiff(userSubset, defSubset, fieldFormatter);
            addEntry(new HifDefaultDiffEntry(
                key,
                section,
                displayName,
                HifDefaultDiffKind.Modified,
                DefaultSelected: false,
                userSummary,
                defSummary));
        }
    }

    private static void CopyNamedProperties(JObject target, JObject source, string[] fieldNames)
    {
        foreach (var field in fieldNames)
        {
            if (source[field] is { } val)
                target[field] = val.DeepClone();
        }
    }

    private static (string UserSummary, string DefaultSummary) SummarizeObjectDiff(
        JObject userObj,
        JObject defaultObj,
        Func<string, JToken?, string> formatter)
    {
        var userParts = new List<string>();
        var defParts = new List<string>();
        var keys = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var p in defaultObj.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);
        foreach (var p in userObj.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);

        foreach (var k in keys)
        {
            var uVal = userObj[k];
            var dVal = defaultObj[k];
            if (TokensEquivalent(uVal, dVal)) continue;
            userParts.Add(formatter(k, uVal));
            defParts.Add(formatter(k, dVal));
        }

        var userText = userParts.Count == 0 ? "与默认一致" : string.Join("，", userParts.Take(4)) + (userParts.Count > 4 ? $" 等 {userParts.Count} 项" : "");
        var defText = defParts.Count == 0 ? "与默认一致" : string.Join("，", defParts.Take(4)) + (defParts.Count > 4 ? $" 等 {defParts.Count} 项" : "");
        return (userText, defText);
    }

    private static bool MatchesBlankSubset(JToken candidate, JToken blank)
    {
        if (candidate is JObject cObj && blank is JObject bObj)
        {
            foreach (var prop in cObj.Properties())
            {
                if (bObj[prop.Name] is not { } blankVal)
                {
                    if (string.Equals(prop.Name, "drink_limits", StringComparison.Ordinal)
                        && bObj.ContainsKey("battle_rules")
                        && prop.Value is JObject limitsObj
                        && IsBlankDrinkLimits(limitsObj))
                    {
                        continue;
                    }
                    if (string.Equals(prop.Name, "priority_values", StringComparison.Ordinal)
                        && bObj.ContainsKey("priority_card_ids")
                        && prop.Value is JObject pvObj
                        && pvObj.Count == 0)
                    {
                        continue;
                    }
                    if (string.Equals(prop.Name, "decision_mode", StringComparison.Ordinal)
                        && bObj.ContainsKey("priority_card_ids"))
                    {
                        continue;
                    }
                    if (string.Equals(prop.Name, "early_deck_compression", StringComparison.Ordinal)
                        && bObj.ContainsKey("priority_card_ids")
                        && prop.Value is JObject edcObj
                        && !(edcObj["enabled"]?.Type == JTokenType.Boolean && (bool)edcObj["enabled"]!))
                    {
                        continue;
                    }
                    if (string.Equals(prop.Name, "prefer_customized", StringComparison.Ordinal)
                        && bObj.ContainsKey("priority_card_ids")
                        && prop.Value.Type == JTokenType.Boolean
                        && (bool)prop.Value!)
                    {
                        continue;
                    }
                    if (IsOptionalScheduleBoolFlag(prop.Name)
                        && bObj.ContainsKey("day3_action")
                        && prop.Value.Type == JTokenType.Boolean
                        && !(bool)prop.Value!)
                    {
                        continue;
                    }
                    if (string.Equals(prop.Name, "swap_out_upgrade_policy", StringComparison.Ordinal)
                        && bObj.ContainsKey("swap_out_card_ids")
                        && prop.Value.Type == JTokenType.String
                        && string.Equals((string)prop.Value!, HifStrategyV2Store.DefaultSwapOutUpgradePolicy, StringComparison.Ordinal))
                    {
                        continue;
                    }
                    return false;
                }
                if (string.Equals(prop.Name, "swap_out_options", StringComparison.Ordinal)
                    && bObj.ContainsKey("swap_out_card_ids")
                    && prop.Value is JObject swapOptsObj
                    && swapOptsObj.Properties().All(p => p.Value is JObject && CanonicalizeSwapOutOption(p.Value) == null))
                {
                    continue;
                }
                if (!MatchesBlankSubset(prop.Value, blankVal))
                    return false;
            }
            return true;
        }
        return TokensEquivalent(candidate, blank);
    }

    private static bool TokensEquivalent(JToken? a, JToken? b)
    {
        if (ReferenceEquals(a, b)) return true;
        if (a == null || b == null) return false;

        if (IsNumeric(a) && IsNumeric(b))
            return Math.Abs(Convert.ToDouble(a, CultureInfo.InvariantCulture) - Convert.ToDouble(b, CultureInfo.InvariantCulture)) <= 1e-9;

        if (a is JObject aObj && b is JObject bObj)
        {
            if (aObj.Count != bObj.Count) return false;
            foreach (var prop in aObj.Properties())
            {
                if (!bObj.TryGetValue(prop.Name, StringComparison.Ordinal, out var bVal))
                    return false;
                if (!TokensEquivalent(prop.Value, bVal))
                    return false;
            }
            return true;
        }

        if (a is JArray aArr && b is JArray bArr)
        {
            if (aArr.Count != bArr.Count) return false;
            for (var i = 0; i < aArr.Count; i++)
            {
                if (!TokensEquivalent(aArr[i], bArr[i]))
                    return false;
            }
            return true;
        }

        return JToken.DeepEquals(a, b);
    }

    private static bool TokenListEquivalent(List<JObject> a, List<JObject> b)
    {
        if (a.Count != b.Count) return false;
        for (var i = 0; i < a.Count; i++)
        {
            if (!TokensEquivalent(a[i], b[i]))
                return false;
        }
        return true;
    }

    private static JObject CanonicalizeDrinkRule(JObject rule)
    {
        var clone = (JObject)rule.DeepClone();
        HifStrategyV2Store.NormalizeOptionalIdList(clone, "hand_contains_card_ids");
        HifStrategyV2Store.NormalizeOptionalIdList(clone, "hand_excludes_card_ids");
        if (clone["min_playable_cards"]?.Type == JTokenType.Null)
            clone.Remove("min_playable_cards");
        if (clone["max_uses_per_turn"]?.Type == JTokenType.Null)
            clone.Remove("max_uses_per_turn");
        if (clone["make_hand_room"]?.Type == JTokenType.Boolean && !(bool)clone["make_hand_room"]!)
            clone.Remove("make_hand_room");
        return clone;
    }

    private static bool DrinkRulesEquivalent(
        List<JObject> userRules,
        List<JObject> defaultRules,
        HashSet<string> otherUsedIds,
        JObject? userDefaultTiming,
        JObject? defaultDefaultTiming)
    {
        if (userRules.Count != defaultRules.Count) return false;
        for (var i = 0; i < userRules.Count; i++)
        {
            var uCopy = CanonicalizeDrinkRule(userRules[i]);
            var dCopy = CanonicalizeDrinkRule(defaultRules[i]);
            if (TokensEquivalent(uCopy, dCopy)) continue;

            var relaxed = false;

            // 若默认规则 id 已被用户其他饮料占用导致合入时自动去重改名，忽略 id 字段差异
            var defId = GetNonEmptyString(defaultRules[i]["id"]);
            if (defId != null && otherUsedIds.Contains(defId))
            {
                uCopy.Remove("id");
                dCopy.Remove("id");
                relaxed = true;
            }

            // 双方均启用 follow_default 且各自已与自身 default_timing 一致时，时机差异归属 drink_settings
            if (IsFollowDefaultEnabled(userRules[i]) && IsFollowDefaultEnabled(defaultRules[i])
                && RuleMatchesDefaultTiming(userRules[i], userDefaultTiming)
                && RuleMatchesDefaultTiming(defaultRules[i], defaultDefaultTiming))
            {
                uCopy.Remove("trigger");
                uCopy.Remove("turn");
                dCopy.Remove("trigger");
                dCopy.Remove("turn");
                relaxed = true;
            }

            if (!relaxed || !TokensEquivalent(uCopy, dCopy))
                return false;
        }
        return true;
    }

    private static bool IsFollowDefaultEnabled(JObject rule) =>
        rule["follow_default"]?.Type == JTokenType.Boolean && (bool)rule["follow_default"]!;

    private static bool RuleMatchesDefaultTiming(JObject rule, JObject? defaultTiming)
    {
        var mode = (string?)defaultTiming?["mode"] ?? "remaining_turn";
        if (!string.Equals((string?)rule["trigger"], mode, StringComparison.Ordinal))
            return false;
        if (mode == "remaining_turn")
        {
            var expectedTurn = TryGetInt(defaultTiming?["turn"], out var tv) ? Math.Clamp(tv, 1, 99) : 4;
            return TryGetInt(rule["turn"], out var ruleTurn) && ruleTurn == expectedTurn;
        }
        return rule["turn"] == null || rule["turn"]!.Type == JTokenType.Null;
    }

    private static bool IsNumeric(JToken token) =>
        token.Type is JTokenType.Integer or JTokenType.Float;

    private static bool TryGetInt(JToken? token, out int value)
    {
        if (token?.Type == JTokenType.Integer)
        {
            var raw = (long)token!;
            if (raw is >= int.MinValue and <= int.MaxValue)
            {
                value = (int)raw;
                return true;
            }
        }
        value = 0;
        return false;
    }

    private static string? GetNonEmptyString(JToken? token)
    {
        if (token?.Type != JTokenType.String) return null;
        var s = (string?)token;
        return string.IsNullOrWhiteSpace(s) ? null : s;
    }

    private static List<int> ReadIntIds(JToken? token)
    {
        var list = new List<int>();
        if (token is not JArray arr) return list;
        var seen = new HashSet<int>();
        foreach (var item in arr)
        {
            if (TryGetInt(item, out var id) && id > 0 && seen.Add(id))
                list.Add(id);
        }
        return list;
    }

    private static List<JObject> ReadObjects(JToken? token) =>
        token is JArray arr ? arr.OfType<JObject>().ToList() : [];

    private static List<int> DistinctCardIdsInOrder(List<JObject> objects, string fieldName)
    {
        var result = new List<int>();
        var seen = new HashSet<int>();
        foreach (var obj in objects)
        {
            if (TryGetInt(obj[fieldName], out var id) && id > 0 && seen.Add(id))
                result.Add(id);
        }
        return result;
    }

    private static Dictionary<int, int> BuildIndexMap(List<int> ids)
    {
        var map = new Dictionary<int, int>(ids.Count);
        for (var i = 0; i < ids.Count; i++)
            map.TryAdd(ids[i], i);
        return map;
    }

    private static HashSet<int> ExtractSelectedIntIds(HashSet<string> activeKeys, string prefix)
    {
        var ids = new HashSet<int>();
        foreach (var key in activeKeys)
        {
            if (!key.StartsWith(prefix, StringComparison.Ordinal)) continue;
            if (int.TryParse(key.AsSpan(prefix.Length), NumberStyles.Integer, CultureInfo.InvariantCulture, out var id) && id > 0)
                ids.Add(id);
        }
        return ids;
    }

    private static void ReplaceObjectsByIntField(JArray array, string fieldName, int targetId, List<JToken> replacements)
    {
        var insertAt = -1;
        for (var i = array.Count - 1; i >= 0; i--)
        {
            if (array[i] is JObject obj && TryGetInt(obj[fieldName], out var id) && id == targetId)
            {
                insertAt = i;
                array.RemoveAt(i);
            }
        }
        if (replacements.Count == 0) return;

        if (insertAt >= 0 && insertAt <= array.Count)
        {
            for (var i = 0; i < replacements.Count; i++)
                array.Insert(insertAt + i, replacements[i]);
        }
        else
        {
            foreach (var item in replacements)
                array.Add(item);
        }
    }

    private static JObject? GetProfessionObject(JObject doc, string profession) =>
        doc["professions"] is JObject profs ? profs[profession] as JObject : null;

    private static JObject EnsureSection(JObject prof, string section)
    {
        if (prof[section] is JObject existing)
            return existing;
        var created = new JObject();
        prof[section] = created;
        return created;
    }

    private static string PlaySequenceKey(JObject seq)
    {
        var id = GetNonEmptyString(seq["id"]);
        if (id != null) return $"{PrefixPlaySequences}{id}";
        var source = SequenceSourceCardId(seq);
        return $"{PrefixPlaySequences}card_{source}";
    }

    private static int SequenceSourceCardId(JObject seq)
    {
        if (TryGetInt(seq["source_card_id"], out var cid) && cid > 0)
            return cid;
        if (seq["steps"] is JArray steps)
        {
            foreach (var step in steps.OfType<JObject>())
            {
                if ((string?)step["kind"] == "card" && TryGetInt(step["card_id"], out var scid) && scid > 0)
                    return scid;
            }
        }
        return 0;
    }

    private static List<int> SequenceTargetCardIds(JObject seq)
    {
        var source = SequenceSourceCardId(seq);
        if (seq["target_card_ids"] is JArray arr)
            return ReadIntIds(arr).Where(id => id != source).ToList();
        if (seq["steps"] is JArray steps)
        {
            var result = new List<int>();
            var seenFirst = false;
            foreach (var step in steps.OfType<JObject>())
            {
                if ((string?)step["kind"] != "card" || !TryGetInt(step["card_id"], out var cid) || cid <= 0) continue;
                if (!seenFirst) { seenFirst = true; continue; }
                if (cid != source && !result.Contains(cid)) result.Add(cid);
            }
            return result;
        }
        return [];
    }

    private static JObject? FindMatchingSequence(List<JObject> userSeqs, JObject defSeq)
    {
        var defId = GetNonEmptyString(defSeq["id"]);
        if (defId != null)
        {
            var byId = userSeqs.FirstOrDefault(s => string.Equals(GetNonEmptyString(s["id"]), defId, StringComparison.Ordinal));
            if (byId != null) return byId;
        }
        var defSource = SequenceSourceCardId(defSeq);
        if (defSource > 0)
            return userSeqs.FirstOrDefault(s => SequenceSourceCardId(s) == defSource);
        return null;
    }

    private static List<JObject> SimulateReplaceSequence(List<JObject> baseSeqs, JObject incoming)
    {
        var defId = GetNonEmptyString(incoming["id"]);
        var defSource = SequenceSourceCardId(incoming);
        var result = new List<JObject>(baseSeqs.Count + 1);
        foreach (var existing in baseSeqs)
        {
            var sameId = defId != null && string.Equals(GetNonEmptyString(existing["id"]), defId, StringComparison.Ordinal);
            var sameSource = defSource > 0 && SequenceSourceCardId(existing) == defSource;
            if (!sameId && !sameSource)
                result.Add(existing);
        }
        result.Add(incoming);
        return result;
    }

    private static bool HasSequenceCycle(IEnumerable<JObject> sequences)
    {
        var graph = new Dictionary<int, List<int>>();
        foreach (var seq in sequences)
        {
            var src = SequenceSourceCardId(seq);
            if (src <= 0) continue;
            var targets = SequenceTargetCardIds(seq);
            if (targets.Count == 0) continue;
            if (!graph.TryGetValue(src, out var list))
                graph[src] = list = [];
            list.AddRange(targets);
        }

        var visited = new HashSet<int>();
        var visiting = new HashSet<int>();

        bool Dfs(int node)
        {
            if (!visiting.Add(node)) return true;
            if (graph.TryGetValue(node, out var nexts))
            {
                foreach (var next in nexts)
                {
                    if (visited.Contains(next)) continue;
                    if (Dfs(next)) return true;
                }
            }
            visiting.Remove(node);
            visited.Add(node);
            return false;
        }

        foreach (var node in graph.Keys)
        {
            if (!visited.Contains(node) && Dfs(node))
                return true;
        }
        return false;
    }

    private static string FormatSequenceCycleConflict(
        List<JObject> existingSeqs,
        JObject incoming,
        Func<int, string>? cardNameResolver)
    {
        var incomingSource = SequenceSourceCardId(incoming);
        var incomingTargets = SequenceTargetCardIds(incoming);
        var conflictNames = new List<string>();
        foreach (var seq in existingSeqs)
        {
            var src = SequenceSourceCardId(seq);
            var tgts = SequenceTargetCardIds(seq);
            if ((src > 0 && incomingTargets.Contains(src)) || (incomingSource > 0 && tgts.Contains(incomingSource)))
                conflictNames.Add(FormatSequenceDisplayName(seq, cardNameResolver));
        }
        return conflictNames.Count > 0
            ? $"未配置（与已有编排 {string.Join("、", conflictNames.Take(2))} 存在循环冲突）"
            : "未配置（与已有编排存在循环冲突）";
    }

    private static JObject CreateBlankProfession(string profession)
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

    #endregion

    #region Display & Summary Formatting

    private static string ResolveCardName(int cardId, Func<int, string>? resolver)
    {
        var resolved = resolver?.Invoke(cardId);
        return string.IsNullOrWhiteSpace(resolved) ? $"#{cardId}" : resolved;
    }

    private static string ResolveDrinkName(int drinkId, Func<int, string>? resolver)
    {
        var resolved = resolver?.Invoke(drinkId);
        return string.IsNullOrWhiteSpace(resolved) ? $"#{drinkId}" : resolved;
    }

    private static string FormatBool(JToken? token) =>
        token?.Type == JTokenType.Boolean ? ((bool)token! ? "开" : "关") : "未设置";

    private static string FormatCardIdList(List<int> ids, Func<int, string>? cardNameResolver)
    {
        var preview = string.Join("/", ids.Take(2).Select(id => ResolveCardName(id, cardNameResolver)));
        return ids.Count > 2 ? $"{preview}等{ids.Count}张" : preview;
    }

    private static string ResolveCustomOptionName(int cardId, int optionId, Func<int, int, string>? resolver)
    {
        var resolved = resolver?.Invoke(cardId, optionId);
        return string.IsNullOrWhiteSpace(resolved) ? $"#{optionId}" : resolved;
    }

    private static bool CustomizationEquivalent(JObject a, JObject b) =>
        TokensEquivalent(CanonicalizeCustomization(a), CanonicalizeCustomization(b));

    private static JObject CanonicalizeCustomization(JObject entry)
    {
        var clone = (JObject)entry.DeepClone();
        if (clone["protect_from_swap_out"]?.Type != JTokenType.Boolean)
            clone["protect_from_swap_out"] = true;
        return clone;
    }

    private static string SummarizeCardRules(
        List<JObject> rules,
        Func<int, string>? cardNameResolver,
        Func<int, int, string>? customOptionNameResolver = null)
    {
        if (rules.Count == 0) return "无条件规则";
        var parts = new List<string>();
        foreach (var rule in rules.Take(2))
        {
            var attrs = new List<string>();
            var cardId = TryGetInt(rule["card_id"], out var cid) ? cid : 0;
            var explicitGate = rule["gate"]?.Type == JTokenType.Boolean ? (bool?)rule["gate"] : null;
            var hasOverride = rule["priority_override"] is { Type: not JTokenType.Null };
            var hasBoost = TryGetFiniteNumber(rule["priority_boost"], out var boostVal) && Math.Abs(boostVal) > 1e-9;
            if (hasOverride)
            {
                var poText = TryGetFiniteNumber(rule["priority_override"], out var poVal)
                    ? FormatPriorityValue(poVal)
                    : rule["priority_override"]!.ToString();
                attrs.Add($"指定优先级={poText}");
            }
            if (hasBoost)
                attrs.Add(boostVal > 0 ? $"提前 +{FormatPriorityValue(boostVal)}" : $"延后 {FormatPriorityValue(Math.Abs(boostVal))}");
            else if (explicitGate == false && !hasOverride)
                attrs.Add("提前 +0（无变化）");
            if (rule["max_uses_per_battle"] is { Type: not JTokenType.Null } mu) attrs.Add($"本场限 {mu} 次");
            if (explicitGate == true || (explicitGate == null && !hasOverride && !hasBoost)) attrs.Add("满足条件才出牌");
            var cf = (string?)rule["custom_filter"];
            if (cf == "customized") attrs.Add("仅定制版");
            else if (cf == "uncustomized") attrs.Add("仅未定制版");
            if (TryGetInt(rule["min_custom_count"], out var mcc) && mcc is >= 1 and <= 3)
                attrs.Add($"定制≥{mcc}项");
            var optIds = ReadIntIds(rule["custom_option_ids"]);
            if (optIds.Count > 0)
            {
                var optPreview = string.Join("/", optIds.Take(2).Select(oid => ResolveCustomOptionName(cardId, oid, customOptionNameResolver)))
                    + (optIds.Count > 2 ? "…" : "");
                attrs.Add($"指定{optIds.Count}项定制（{optPreview}）");
            }
            var handContains = ReadIntIds(rule["hand_contains_card_ids"]);
            if (handContains.Count > 0)
                attrs.Add($"手牌包含{FormatCardIdList(handContains, cardNameResolver)}");
            var handExcludes = ReadIntIds(rule["hand_excludes_card_ids"]);
            if (handExcludes.Count > 0)
                attrs.Add($"手牌不含{FormatCardIdList(handExcludes, cardNameResolver)}");
            var condSummary = SummarizeHudConditions(rule["conditions"]);
            if (!string.IsNullOrEmpty(condSummary)) attrs.Add(condSummary);
            parts.Add(attrs.Count > 0 ? string.Join("/", attrs) : "默认规则");
        }
        var body = string.Join("；", parts);
        return rules.Count > 2 ? $"{rules.Count} 条（{body} 等）" : $"{rules.Count} 条（{body}）";
    }

    private static string SummarizeHudConditions(JToken? token)
    {
        if (token is not JArray arr || arr.Count == 0) return "";
        var items = new List<string>();
        foreach (var cond in arr.OfType<JObject>().Take(3))
            items.Add(FormatHudCondition(cond));
        var joined = string.Join(" 且 ", items);
        return arr.Count > 3 ? $"{joined} 等{arr.Count}条条件" : joined;
    }

    private static string FormatHudCondition(JObject cond)
    {
        var metric = (string?)cond["metric"] ?? "";
        var op = (string?)cond["op"] ?? "";
        var label = HifStrategyV2Store.HudMetricLabels.TryGetValue(metric, out var mapped) ? mapped : metric;
        if (metric == "multiplier_pct" && label.EndsWith(" (%)", StringComparison.Ordinal))
            label = label[..^4];
        var opText = op switch
        {
            "<=" => "≤",
            ">=" => "≥",
            "==" => "=",
            "!=" => "≠",
            "in" => " 属于 ",
            "not_in" => " 不属于 ",
            _ => op
        };
        string valText;
        if (metric == "attribute")
        {
            static string MapAttr(string raw) => raw switch { "vocal" => "Vo", "dance" => "Da", "visual" => "Vi", _ => raw };
            valText = cond["value"] is JArray list
                ? string.Join("/", list.Values<string>().Where(v => v != null).Select(v => MapAttr(v!)))
                : MapAttr((string?)cond["value"] ?? "");
        }
        else if (metric == "pointer_state")
        {
            static string MapPtr(string raw) => raw switch { "full_power" => "全力", "strong" => "強気", "preserve" => "温存", _ => raw };
            valText = cond["value"] is JArray list
                ? string.Join("/", list.Values<string>().Where(v => v != null).Select(v => MapPtr(v!)))
                : MapPtr((string?)cond["value"] ?? "");
        }
        else if (cond["value"]?.Type == JTokenType.Boolean)
        {
            valText = (bool)cond["value"]! ? "是" : "否";
        }
        else
        {
            var unit = metric switch
            {
                "remaining_turns" or "turns_until_last_main_attr" or "extra_turn" => "回合",
                "remaining_card_uses" or "additional_card_uses" or "double_card_effect" => "次",
                "hand_card_count" => "张",
                "stamina_pct" or "multiplier_pct" => "%",
                _ => ""
            };
            valText = (cond["value"]?.ToString() ?? "") + unit;
        }
        return $"{label}{opText}{valText}";
    }

    private static string SummarizeBattleSettingsAdded(JObject defSubset, Func<int, string>? cardNameResolver)
    {
        var parts = new List<string>();
        var unconfiguredHandled = false;
        foreach (var prop in defSubset.Properties())
        {
            if (prop.Name is "unconfigured_card_policy" or "unconfigured_card_preference")
            {
                if (!unconfiguredHandled)
                {
                    parts.Add(FormatUnconfiguredCombined(defSubset));
                    unconfiguredHandled = true;
                }
                continue;
            }
            parts.Add(FormatBattleSettingField(prop.Name, prop.Value, cardNameResolver));
        }
        return string.Join("，", parts);
    }

    private static (string UserSummary, string DefaultSummary) SummarizeBattleSettingsDiff(
        JObject userSubset,
        JObject defSubset,
        Func<int, string>? cardNameResolver)
    {
        var userParts = new List<string>();
        var defParts = new List<string>();
        var keys = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var p in defSubset.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);
        foreach (var p in userSubset.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);

        var unconfiguredHandled = false;
        foreach (var k in keys)
        {
            if (k is "unconfigured_card_policy" or "unconfigured_card_preference")
            {
                if (unconfiguredHandled) continue;
                unconfiguredHandled = true;
                var policySame = TokensEquivalent(userSubset["unconfigured_card_policy"], defSubset["unconfigured_card_policy"]);
                var prefSame = TokensEquivalent(userSubset["unconfigured_card_preference"], defSubset["unconfigured_card_preference"]);
                if (policySame && prefSame) continue;
                var uText = FormatUnconfiguredCombined(userSubset);
                var dText = FormatUnconfiguredCombined(defSubset);
                if (string.Equals(uText, dText, StringComparison.Ordinal))
                {
                    // 极少数仅非活跃子字段（如 mental 模式下隐藏的 remaining_turns_lte）不同时补明细节，避免同文对比
                    uText = FormatUnconfiguredCombined(userSubset, includeDetailedPreference: true);
                    dText = FormatUnconfiguredCombined(defSubset, includeDetailedPreference: true);
                }
                userParts.Add(uText);
                defParts.Add(dText);
                continue;
            }

            var uVal = userSubset[k];
            var dVal = defSubset[k];
            if (TokensEquivalent(uVal, dVal)) continue;
            userParts.Add(FormatBattleSettingField(k, uVal, cardNameResolver));
            defParts.Add(FormatBattleSettingField(k, dVal, cardNameResolver));
        }

        var userSummary = userParts.Count == 0 ? "与默认一致" : string.Join("，", userParts.Take(4)) + (userParts.Count > 4 ? $" 等 {userParts.Count} 项" : "");
        var defSummary = defParts.Count == 0 ? "与默认一致" : string.Join("，", defParts.Take(4)) + (defParts.Count > 4 ? $" 等 {defParts.Count} 项" : "");
        return (userSummary, defSummary);
    }

    private static string FormatUnconfiguredCombined(JObject subset, bool includeDetailedPreference = false)
    {
        var policyToken = subset["unconfigured_card_policy"];
        var pref = subset["unconfigured_card_preference"] as JObject;
        var hasPolicy = policyToken != null;
        if (!hasPolicy && pref != null)
            return $"未配置卡偏好={FormatUnconfiguredPreference(pref)}";
        if (hasPolicy && pref == null)
            return $"未配置卡策略={FormatUnconfiguredPolicy((string?)policyToken)}";
        if (!hasPolicy)
            return "未配置卡策略=未设置";

        var rawPolicy = (string?)policyToken;
        var normPolicy = rawPolicy == "smart" ? "default" : rawPolicy;
        var mode = (string?)pref!["mode"] ?? "none";
        var lateTurns = TryGetInt(pref["remaining_turns_lte"], out var lt) ? lt : 3;
        var up = pref["prefer_upgraded"]?.Type == JTokenType.Boolean && (bool)pref["prefer_upgraded"]!;
        var upSuffix = up ? "，优先使用强化卡" : "";

        string formatted;
        if (normPolicy == "default" && mode == "none")
        {
            formatted = $"未配置卡策略=自动分层（收尾≤{lateTurns}回合{upSuffix}）";
        }
        else if (normPolicy == "mental" && mode == "mental")
        {
            formatted = up ? "未配置卡策略=优先精神卡 (M)（优先使用强化卡）" : "未配置卡策略=优先精神卡 (M)";
        }
        else if (normPolicy == "active" && mode == "active")
        {
            formatted = up ? "未配置卡策略=优先行动卡 (A)（优先使用强化卡）" : "未配置卡策略=优先行动卡 (A)";
        }
        else if (normPolicy == "remaining_turns" && mode == "remaining_turns")
        {
            var early = FormatCardTypePreference((string?)pref["early"], "mental");
            var late = FormatCardTypePreference((string?)pref["late"], "active");
            formatted = $"未配置卡策略=按剩余回合切换（前{early}/后{late}，收尾≤{lateTurns}回合{upSuffix}）";
        }
        else
        {
            formatted = $"未配置卡策略={FormatUnconfiguredPolicy(rawPolicy)}（偏好={FormatUnconfiguredPreference(pref)}）";
        }

        if (includeDetailedPreference)
        {
            var early = FormatCardTypePreference((string?)pref["early"], "mental");
            var late = FormatCardTypePreference((string?)pref["late"], "active");
            formatted += $"[前{early}/后{late}/≤{lateTurns}回合]";
        }
        return formatted;
    }

    private static string FormatBattleSettingField(string field, JToken? val, Func<int, string>? cardNameResolver = null) => field switch
    {
        "prefer_customized" => $"同名卡优先出定制版={FormatBool(val)}",
        "early_deck_compression" => $"早中期优先出限1回卡={FormatEarlyDeckCompression(val as JObject, cardNameResolver)}",
        "unknown_priority" => $"未配置卡默认优先级={(val == null ? "未设置" : val.ToString())}",
        "unconfigured_card_policy" => $"未配置卡策略={FormatUnconfiguredPolicy((string?)val)}",
        "unconfigured_card_preference" => $"未配置卡偏好={FormatUnconfiguredPreference(val as JObject)}",
        "hold_priority_ordered" => $"按勾选顺位保留={FormatBool(val)}",
        _ => $"{field}={val?.ToString() ?? "未设置"}"
    };

    private static string FormatEarlyDeckCompression(JObject? cfg, Func<int, string>? cardNameResolver = null)
    {
        if (cfg == null || cfg["enabled"]?.Type != JTokenType.Boolean || !(bool)cfg["enabled"]!)
            return "关";
        var minTurns = TryGetInt(cfg["min_remaining_turns"], out var mt)
            ? mt
            : HifStrategyV2Store.DefaultEarlyCompressionMinTurns;
        var scopeLabel = (string?)cfg["scope"] switch
        {
            "include_configured" => "包含已配置的限1回卡",
            _ => "仅未配置的限1回卡"
        };
        var parts = new List<string> { $"剩余回合≥{minTurns}", scopeLabel };
        if (cfg["priority"] is { Type: not JTokenType.Null } prioToken
            && TryGetFiniteNumber(prioToken, out var prioVal) && prioVal >= 0)
            parts.Add($"限1回卡插入位={FormatPriorityValue(prioVal)}");
        if (cfg["prioritize_safe_extra_play"]?.Type == JTokenType.Boolean
            && !(bool)cfg["prioritize_safe_extra_play"]!)
            parts.Add("先打安全再动卡=关");
        var excludedIds = ReadIntIds(cfg["exclude_card_ids"]);
        if (excludedIds.Count > 0)
        {
            var namesSuffix = cardNameResolver != null ? $"（{FormatCardIdList(excludedIds, cardNameResolver)}）" : "";
            parts.Add($"不参与早中期优先出限1回卡 {excludedIds.Count} 张{namesSuffix}");
        }
        return $"开（{string.Join("，", parts)}）";
    }

    private static string FormatUnconfiguredPolicy(string? policy) => policy switch
    {
        "default" or "smart" => "自动分层",
        "mental" => "优先精神卡 (M)",
        "active" => "优先行动卡 (A)",
        "remaining_turns" => "按剩余回合切换",
        null => "未设置",
        _ => policy
    };

    private static string FormatCardTypePreference(string? raw, string fallback) => (raw ?? fallback) switch
    {
        "mental" => "精神卡 (M)",
        "active" => "行动卡 (A)",
        "none" => "不偏好",
        var other => other
    };

    private static string FormatUnconfiguredPreference(JObject? pref)
    {
        if (pref == null) return "未设置";
        var mode = (string?)pref["mode"] ?? "none";
        var lateTurns = TryGetInt(pref["remaining_turns_lte"], out var lt) ? lt : 3;
        var up = pref["prefer_upgraded"]?.Type == JTokenType.Boolean && (bool)pref["prefer_upgraded"]!;
        var upSuffix = up ? "，优先使用强化卡" : "";
        return mode switch
        {
            "none" => $"自动分层（收尾≤{lateTurns}回合{upSuffix}）",
            "mental" => up ? "优先精神卡 (M)（优先使用强化卡）" : "优先精神卡 (M)",
            "active" => up ? "优先行动卡 (A)（优先使用强化卡）" : "优先行动卡 (A)",
            "remaining_turns" => $"前{FormatCardTypePreference((string?)pref["early"], "mental")}/后{FormatCardTypePreference((string?)pref["late"], "active")}（收尾≤{lateTurns}回合{upSuffix}）",
            _ => up ? $"{mode}（优先使用强化卡）" : mode
        };
    }

    private static string FormatSequenceDisplayName(JObject seq, Func<int, string>? cardNameResolver)
    {
        var source = SequenceSourceCardId(seq);
        var targets = SequenceTargetCardIds(seq);
        if (cardNameResolver != null && source > 0)
        {
            var startName = ResolveCardName(source, cardNameResolver);
            if (targets.Count == 0) return $"{startName}（用饮编排）";
            var targetText = string.Join("/", targets.Take(2).Select(t => ResolveCardName(t, cardNameResolver)))
                + (targets.Count > 2 ? "…" : "");
            return $"{startName} → {targetText}";
        }
        var rawName = GetNonEmptyString(seq["name"]);
        if (rawName != null) return rawName;
        if (source > 0)
            return targets.Count > 0 ? $"#{source} → {string.Join("/", targets.Take(2).Select(t => $"#{t}"))}" : $"#{source}";
        return GetNonEmptyString(seq["id"]) ?? "出牌编排";
    }

    private static string SummarizeSequence(
        JObject seq,
        Func<int, string>? cardNameResolver,
        Func<int, string>? drinkNameResolver)
    {
        var parts = new List<string>();
        var targets = SequenceTargetCardIds(seq);
        if (targets.Count > 0)
        {
            parts.Add($"后续={string.Join("/", targets.Take(2).Select(t => ResolveCardName(t, cardNameResolver)))}{(targets.Count > 2 ? "…" : "")}");
            var waitTurns = TryGetInt(seq["wait_turns"], out var wt) ? wt : 0;
            parts.Add($"等待{waitTurns}回合");
            var policy = (string?)seq["target_policy"] switch
            {
                "reserve_first" => "首次组合前先不出",
                "combo_only" => "只用于衔接",
                "normal" => "可单独出",
                var other => other ?? "可单独出"
            };
            parts.Add(policy);
            if (seq["wait_after_success"]?.Type == JTokenType.Boolean && (bool)seq["wait_after_success"]!)
                parts.Add("组合完成后，再次打出起始卡仍空过等待");
        }
        else
        {
            parts.Add("单卡用饮编排");
        }

        if (seq["drinks"] is JObject drinks)
        {
            var waiting = ReadIntIds(drinks["waiting"]);
            var before = ReadIntIds(drinks["before"]);
            var after = ReadIntIds(drinks["after"]);
            if (before.Count > 0)
                parts.Add($"前置饮={string.Join("/", before.Select(d => ResolveDrinkName(d, drinkNameResolver)))}");
            if (waiting.Count > 0)
                parts.Add($"缺后续卡用饮={string.Join("/", waiting.Select(d => ResolveDrinkName(d, drinkNameResolver)))}");
            if (after.Count > 0)
                parts.Add($"后置饮={string.Join("/", after.Select(d => ResolveDrinkName(d, drinkNameResolver)))}");
            if (drinks["targets"] is JObject targetDrinks)
            {
                var orderedTargetIds = new List<int>(targets);
                foreach (var prop in targetDrinks.Properties())
                {
                    if (TryParseCanonicalPositiveIntKey(prop.Name, out var extraTid) && !orderedTargetIds.Contains(extraTid))
                        orderedTargetIds.Add(extraTid);
                }
                foreach (var tid in orderedTargetIds)
                {
                    if (targetDrinks[tid.ToString(CultureInfo.InvariantCulture)] is not JObject td) continue;
                    var tBefore = ReadIntIds(td["before"]);
                    var tAfter = ReadIntIds(td["after"]);
                    var tParts = new List<string>();
                    if (tBefore.Count > 0)
                        tParts.Add($"前置={string.Join("/", tBefore.Select(d => ResolveDrinkName(d, drinkNameResolver)))}");
                    if (tAfter.Count > 0)
                        tParts.Add($"后置={string.Join("/", tAfter.Select(d => ResolveDrinkName(d, drinkNameResolver)))}");
                    if (tParts.Count > 0)
                        parts.Add($"后续（{ResolveCardName(tid, cardNameResolver)}）用饮：{string.Join("，", tParts)}");
                }
            }
        }

        if (seq["pull_source"] is JObject pullSource)
        {
            var pullDrinks = ReadIntIds(pullSource["drink_ids"]);
            if (pullDrinks.Count > 0)
            {
                var psParts = new List<string>
                {
                    $"缺起始卡用饮={string.Join("/", pullDrinks.Select(d => ResolveDrinkName(d, drinkNameResolver)))}"
                };
                var psConds = SummarizeHudConditions(pullSource["conditions"]);
                if (!string.IsNullOrEmpty(psConds))
                    psParts.Add(psConds);
                if (pullSource["make_hand_room"]?.Type == JTokenType.Boolean && (bool)pullSource["make_hand_room"]!)
                    psParts.Add("满 5 张先腾空位");
                parts.Add(string.Join("，", psParts));
            }
        }

        var srcCf = (string?)seq["source_custom_filter"];
        if (srcCf == "customized") parts.Add("起始仅定制");
        else if (srcCf == "uncustomized") parts.Add("起始仅未定制");
        var tgtCf = (string?)seq["target_custom_filter"];
        if (tgtCf == "customized") parts.Add("后续仅定制");
        else if (tgtCf == "uncustomized") parts.Add("后续仅未定制");

        var condSummary = SummarizeHudConditions(seq["conditions"]);
        if (!string.IsNullOrEmpty(condSummary)) parts.Add(condSummary);
        return string.Join("｜", parts);
    }

    private static string SummarizeSwapOut(bool inList, int rank, JToken? optionToken)
    {
        var parts = new List<string>();
        if (inList) parts.Add($"换出顺位 #{rank}");
        if (optionToken is JObject opt)
        {
            if (opt["prefer_uncustomized"]?.Type == JTokenType.Boolean)
                parts.Add($"优先换出未定制版={FormatBool(opt["prefer_uncustomized"])}");
            if (opt["allow_customized"]?.Type == JTokenType.Boolean)
                parts.Add($"允许换出定制版={FormatBool(opt["allow_customized"])}");
            if (opt["upgrade_preference"]?.Type == JTokenType.String
                && (string)opt["upgrade_preference"]! is { } upPref
                && !string.Equals(upPref, HifStrategyV2Store.DefaultSwapOutCardUpgradePref, StringComparison.Ordinal))
            {
                var label = HifStrategyV2Store.SwapOutCardUpgradePrefLabels.TryGetValue(upPref, out var mapped)
                    ? mapped
                    : upPref;
                parts.Add($"强化偏好={label}");
            }
        }
        return parts.Count > 0 ? string.Join("，", parts) : "未配置";
    }

    private static string FormatAcquisitionSettingField(string field, JToken? val) => field switch
    {
        "auto_clear_trouble" => $"自动清理烦恼卡={FormatBool(val)}",
        "swap_out_upgrade_policy" => $"换出强化卡策略={FormatSwapOutUpgradePolicy((string?)val)}",
        _ => $"{field}={val?.ToString() ?? "未设置"}"
    };

    private static string FormatSwapOutUpgradePolicy(string? policy)
    {
        var effective = string.IsNullOrWhiteSpace(policy)
            ? HifStrategyV2Store.DefaultSwapOutUpgradePolicy
            : policy;
        return HifStrategyV2Store.SwapOutUpgradePolicyLabels.TryGetValue(effective, out var label)
            ? label
            : effective;
    }

    private static string SummarizeCustomization(JObject entry, Func<int, int, string>? customOptionNameResolver = null)
    {
        var cardId = TryGetInt(entry["card_id"], out var cid) ? cid : 0;
        var optCount = 0;
        var totalTarget = 0;
        var itemLabels = new List<string>();
        if (entry["options"] is JObject optObj)
        {
            foreach (var p in optObj.Properties())
            {
                if (TryGetInt(p.Value, out var cnt) && cnt > 0)
                {
                    optCount++;
                    totalTarget += cnt;
                    var optLabel = int.TryParse(p.Name, NumberStyles.Integer, CultureInfo.InvariantCulture, out var oid)
                        ? ResolveCustomOptionName(cardId, oid, customOptionNameResolver)
                        : p.Name;
                    itemLabels.Add($"{optLabel}×{cnt}");
                }
            }
        }
        else if (entry["options"] is JArray optArr)
        {
            foreach (var item in optArr)
            {
                if (item.Type == JTokenType.String && !string.IsNullOrWhiteSpace((string?)item))
                {
                    optCount++;
                    totalTarget++;
                    itemLabels.Add((string)item!);
                }
                else if (TryGetInt(item, out var directId))
                {
                    optCount++;
                    totalTarget++;
                    itemLabels.Add(ResolveCustomOptionName(cardId, directId, customOptionNameResolver));
                }
                else if (item is JObject obj)
                {
                    var cnt = TryGetInt(obj["target"] ?? obj["count"], out var c) && c > 0 ? c : 1;
                    optCount++;
                    totalTarget += cnt;
                    string optLabel;
                    if (obj["name"]?.Type == JTokenType.String && !string.IsNullOrWhiteSpace((string?)obj["name"]))
                        optLabel = (string)obj["name"]!;
                    else if (TryGetInt(obj["option_id"], out var oid))
                        optLabel = ResolveCustomOptionName(cardId, oid, customOptionNameResolver);
                    else
                        optLabel = "定制项";
                    itemLabels.Add($"{optLabel}×{cnt}");
                }
                else
                {
                    optCount++;
                    totalTarget++;
                }
            }
        }
        var protect = entry["protect_from_swap_out"]?.Type != JTokenType.Boolean || (bool)entry["protect_from_swap_out"]!;
        var detail = itemLabels.Count > 0
            ? $"{string.Join("、", itemLabels.Take(3))}{(itemLabels.Count > 3 ? "…" : "")}，目标 {totalTarget} 次"
            : $"目标 {totalTarget} 次";
        return $"定制项 {optCount} 项（{detail}），换出时保护定制版={(protect ? "开" : "关")}";
    }

    private static string SummarizeDrink(
        int prefRank,
        int keepRank,
        int buyRank,
        bool disabled,
        List<JObject> rules,
        NormalizedDrinkLimit limit,
        Func<int, string>? cardNameResolver)
    {
        var parts = new List<string>();
        if (disabled) parts.Add("禁用");
        if (prefRank > 0) parts.Add($"领取#{prefRank}");
        if (keepRank > 0) parts.Add($"保留#{keepRank}");
        if (buyRank > 0) parts.Add($"购买#{buyRank}");
        if (limit.Max.HasValue) parts.Add($"持有≤{limit.Max.Value}");
        if (limit.PreBattle2Max.HasValue) parts.Add($"本战 2 前≤{limit.PreBattle2Max.Value}");
        foreach (var rule in rules.Take(2))
            parts.Add(FormatDrinkRule(rule, cardNameResolver));
        if (rules.Count > 2) parts.Add($"等{rules.Count}条规则");
        return parts.Count > 0 ? string.Join("、", parts) : "未配置";
    }

    private static string FormatDrinkRule(JObject rule, Func<int, string>? cardNameResolver)
    {
        var trigger = (string?)rule["trigger"] switch
        {
            "first_turn" => "每场第 1 回合",
            "remaining_turn" => rule["turn"] != null ? $"剩余回合={rule["turn"]}" : "剩余回合",
            "combo_only" => "只在出牌编排中使用",
            "never" => "不自动使用",
            "hud_condition" => "按战斗条件触发",
            var other => other ?? "默认时机"
        };
        var followDefault = rule["follow_default"]?.Type == JTokenType.Boolean && (bool)rule["follow_default"]!;
        var extras = new List<string> { followDefault ? $"跟随默认（{trigger}）" : trigger };
        if (rule["first_battle_enabled"]?.Type == JTokenType.Boolean && !(bool)rule["first_battle_enabled"]!)
            extras.Add("本战 1 禁用");
        if (rule["second_battle_enabled"]?.Type == JTokenType.Boolean && !(bool)rule["second_battle_enabled"]!)
            extras.Add("本战 2 禁用");
        if (TryGetInt(rule["first_battle_max_uses"], out var fbm) && fbm >= 0)
            extras.Add($"本战 1 上限 {fbm} 瓶");
        if (TryGetInt(rule["max_uses_per_turn"], out var mut) && mut >= 1)
            extras.Add($"单回合最多 {mut} 瓶");
        var condSummary = SummarizeHudConditions(rule["conditions"]);
        if (!string.IsNullOrEmpty(condSummary)) extras.Add(condSummary);
        var retrieveIds = ReadIntIds(rule["retrieve_card_ids"]);
        if (retrieveIds.Count > 0)
            extras.Add($"选卡目标顺位 {retrieveIds.Count} 张（{FormatCardIdList(retrieveIds, cardNameResolver)}）");
        var handContains = ReadIntIds(rule["hand_contains_card_ids"]);
        if (handContains.Count > 0) extras.Add($"手牌包含{FormatCardIdList(handContains, cardNameResolver)}");
        var handExcludes = ReadIntIds(rule["hand_excludes_card_ids"]);
        if (handExcludes.Count > 0) extras.Add($"手牌不含{FormatCardIdList(handExcludes, cardNameResolver)}");
        if (TryGetInt(rule["min_playable_cards"], out var mpc) && mpc >= 1)
            extras.Add($"可出牌≥{mpc}张");
        if (rule["make_hand_room"]?.Type == JTokenType.Boolean && (bool)rule["make_hand_room"]!)
            extras.Add("满 5 张先腾空位");
        return string.Join("/", extras);
    }

    private static string FormatDrinkUseCap(JToken? token)
    {
        if (!TryGetInt(token, out var cap) || cap < 0)
            return "不限量";
        return $"最多 {cap} 瓶";
    }

    private static string FormatDrinkSettingField(string field, JToken? val) => field switch
    {
        "first_battle_policy" when val is JObject fbp =>
            $"一战饮料总上限={FormatDrinkUseCap(fbp["max_uses"])}，未配置饮料一战使用={FormatBool(fbp["enabled"])}（单种上限={FormatDrinkUseCap(fbp["unconfigured_max_uses"])}）",
        "default_timing" when val is JObject dt =>
            $"默认时机={((string?)dt["mode"] switch { "first_turn" => "每场第 1 回合", "never" => "不自动使用", "remaining_turn" => $"剩余回合={dt["turn"] ?? 4}", var m => m ?? "默认" })}",
        _ => $"{field}={val?.ToString() ?? "未设置"}"
    };

    private static string FormatLessonCategory(string? category) => category switch
    {
        "好调" => "好调/好印象/強気",
        "集中" => "集中/元気/全力",
        "不限" => "不限",
        null => "未设置",
        _ => category
    };

    private static string FormatRestDays(JArray arr)
    {
        var days = arr.Where(t => TryGetInt(t, out _)).Select(t => (int)t!).OrderBy(d => d).ToList();
        return days.Count == 0 ? "休息日=无" : $"休息日=第 {string.Join("、", days)} 天";
    }

    private static (string UserSummary, string DefaultSummary) SummarizeScheduleDiff(JObject userObj, JObject defaultObj)
    {
        var dayActionDiffers = !TokensEquivalent(userObj["day3_action"], defaultObj["day3_action"])
            || !TokensEquivalent(userObj["day6_action"], defaultObj["day6_action"]);

        var userParts = new List<string>();
        var defParts = new List<string>();
        var keys = new List<string>();
        var seen = new HashSet<string>(StringComparer.Ordinal);
        foreach (var p in defaultObj.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);
        foreach (var p in userObj.Properties())
            if (seen.Add(p.Name)) keys.Add(p.Name);

        foreach (var k in keys)
        {
            var uVal = userObj[k];
            var dVal = defaultObj[k];
            if (TokensEquivalent(uVal, dVal)) continue;
            // 第 3/6 天行动已发生变化时，同步派生的 rest_days 不重复占用预览槽位
            if (k == "rest_days" && dayActionDiffers && NonDay36RestDaysMatch(uVal as JArray, dVal as JArray))
                continue;
            userParts.Add(FormatScheduleField(k, uVal));
            defParts.Add(FormatScheduleField(k, dVal));
        }

        if (userParts.Count == 0 && !TokensEquivalent(userObj["rest_days"], defaultObj["rest_days"]))
        {
            userParts.Add(FormatScheduleField("rest_days", userObj["rest_days"]));
            defParts.Add(FormatScheduleField("rest_days", defaultObj["rest_days"]));
        }

        var userText = userParts.Count == 0 ? "与默认一致" : string.Join("，", userParts.Take(4)) + (userParts.Count > 4 ? $" 等 {userParts.Count} 项" : "");
        var defText = defParts.Count == 0 ? "与默认一致" : string.Join("，", defParts.Take(4)) + (defParts.Count > 4 ? $" 等 {defParts.Count} 项" : "");
        return (userText, defText);
    }

    private static bool NonDay36RestDaysMatch(JArray? a, JArray? b)
    {
        static List<int> OtherDays(JArray? arr) =>
            arr == null
                ? []
                : arr.Where(t => TryGetInt(t, out _)).Select(t => (int)t!).Where(d => d != 3 && d != 6).Distinct().OrderBy(d => d).ToList();
        return OtherDays(a).SequenceEqual(OtherDays(b));
    }

    private static string SummarizeScheduleCore(JObject sch)
    {
        var l1 = $"{sch["lesson1_attr"]}/{FormatLessonCategory((string?)sch["lesson1_category"])}";
        var l2 = $"{sch["lesson2_attr"]}/{FormatLessonCategory((string?)sch["lesson2_category"])}";
        var d3 = FormatDay3Action((string?)sch["day3_action"]);
        var d6 = FormatDay6Action((string?)sch["day6_action"]);
        var swap = FormatSecondSwapMode((string?)sch["second_swap_mode"]);
        var summary = $"授业1={l1}，授业2={l2}，第3/6天={d3}/{d6}，二次换卡={swap}";
        var revertUpgrade = sch["revert_random_upgrade"]?.Type == JTokenType.Boolean && (bool)sch["revert_random_upgrade"]!;
        var revertChange = sch["revert_random_change"]?.Type == JTokenType.Boolean && (bool)sch["revert_random_change"]!;
        if (revertUpgrade && revertChange)
            return $"{summary}，随机撤回=强化/换卡";
        if (revertUpgrade)
            return $"{summary}，随机撤回=强化";
        if (revertChange)
            return $"{summary}，随机撤回=换卡";
        return summary;
    }

    private static string FormatScheduleField(string field, JToken? val) => field switch
    {
        "lesson1_attr" => $"授业 1 属性={val?.ToString() ?? "未设置"}",
        "lesson1_category" => $"授业 1 分类={FormatLessonCategory((string?)val)}",
        "lesson2_attr" => $"授业 2 属性={val?.ToString() ?? "未设置"}",
        "lesson2_category" => $"授业 2 分类={FormatLessonCategory((string?)val)}",
        "sp_priority" when val is JArray arr => $"SP 顺位={string.Join(">", arr.Select(t => t.ToString()))}",
        "rest_days" when val is JArray arr => FormatRestDays(arr),
        "day3_action" => $"第 3 天={FormatDay3Action((string?)val)}",
        "day6_action" => $"第 6 天={FormatDay6Action((string?)val)}",
        "teacher_event" => $"老师活动（4 选 1 候选卡）={FormatBool(val)}",
        "lesson_redraw" => $"授业再抽选={FormatBool(val)}",
        "supply_redraw" => $"支给再抽选={FormatBool(val)}",
        "revert_random_upgrade" => $"随机强化事件自动撤回={FormatBool(val)}",
        "revert_random_change" => $"随机换卡事件自动撤回={FormatBool(val)}",
        "second_swap_mode" => $"二次换卡={FormatSecondSwapMode((string?)val)}",
        "exam1_retry_threshold" => $"本战 1 再挑战分数线={val?.ToString() ?? "0"}",
        "exam2_fail_policy" => $"本战 2 败退={FormatExam2FailPolicy((string?)val)}",
        "recall_swap_mode" => $"选拔回忆={FormatRecallSwapMode((string?)val)}",
        "use_items" when val is JObject ui => $"道具（支援Pt={FormatBool(ui["support_point"])}/笔记={FormatBool(ui["note"])}）",
        _ => $"{field}={val?.ToString() ?? "未设置"}"
    };

    private static string FormatDay3Action(string? action) => action switch
    {
        "rest" => "休息",
        "supply" => "支给",
        "go_out" => "外出",
        null => "未设置",
        _ => action
    };

    private static string FormatDay6Action(string? action) => action switch
    {
        "rest" => "休息",
        "consult" => "相谈",
        null => "未设置",
        _ => action
    };

    private static string FormatSecondSwapMode(string? mode) => mode switch
    {
        "none" => "不做额外处理",
        "prefer_first_out" => "优先换出首次换入卡",
        "consult_delete" => "相谈删卡",
        null => "未设置",
        _ => mode
    };

    private static string FormatExam2FailPolicy(string? policy) => policy switch
    {
        "stop" => "停止任务",
        "retry" => "自动再挑战",
        "continue" => "继续下一局",
        "retry_then_continue" => "再挑战后继续下一局",
        "retry_then_stop" => "再挑战后停止任务",
        null => "未设置",
        _ => policy
    };

    private static string FormatRecallSwapMode(string? mode) => mode switch
    {
        "skip" => "不更换",
        "first" or "manual_first" => "首局暂停手动更换",
        "always" or "manual_every" => "每次暂停手动更换",
        null => "未设置",
        _ => mode
    };

    private static string SummarizeShopFull(JObject shop)
    {
        var parts = new List<string>();
        if (shop["enabled"] != null)
            parts.Add($"启用中场技能卡定制={FormatBool(shop["enabled"])}");
        if (shop["interval_heal"]?.Type == JTokenType.Boolean && (bool)shop["interval_heal"]!)
            parts.Add("中场未满体力自动回体=开");
        if (shop["consult_buy_drink"]?.Type == JTokenType.Boolean && (bool)shop["consult_buy_drink"]!)
            parts.Add("相谈购买饮料=开");
        if (shop["custom_end_buy_drink"]?.Type == JTokenType.Boolean && (bool)shop["custom_end_buy_drink"]!)
            parts.Add("定制结束后购买饮料=开");
        if (shop["keep_drink_by_priority"]?.Type == JTokenType.Boolean && (bool)shop["keep_drink_by_priority"]!)
            parts.Add("饮料栏满按优先级留饮=开");
        if (shop["drink_fallback_buy"]?.Type == JTokenType.Boolean && (bool)shop["drink_fallback_buy"]!)
            parts.Add("饮料补购（仅配置文件）=开");
        if (shop["heal_reserve"] != null)
            parts.Add($"回体保留 P 点数={shop["heal_reserve"]}");
        if (shop["drink_reserve"] != null)
            parts.Add($"买饮保留 P 点数={shop["drink_reserve"]}");
        if (parts.Count == 0)
            parts.AddRange(shop.Properties().Select(p => FormatShopField(p.Name, p.Value)));
        return string.Join("，", parts);
    }

    private static string FormatShopField(string field, JToken? val) => field switch
    {
        "enabled" => $"启用中场技能卡定制={FormatBool(val)}",
        "interval_heal" => $"中场未满体力自动回体={FormatBool(val)}",
        "consult_buy_drink" => $"相谈购买饮料={FormatBool(val)}",
        "custom_end_buy_drink" => $"定制结束后购买饮料={FormatBool(val)}",
        "keep_drink_by_priority" => $"饮料栏满按优先级留饮={FormatBool(val)}",
        "drink_fallback_buy" => $"饮料补购（仅配置文件）={FormatBool(val)}",
        "heal_reserve" => $"回体保留 P 点数={val?.ToString() ?? "0"}",
        "drink_reserve" => $"买饮保留 P 点数={val?.ToString() ?? "0"}",
        _ => $"{field}={val?.ToString() ?? "未设置"}"
    };

    #endregion
}
