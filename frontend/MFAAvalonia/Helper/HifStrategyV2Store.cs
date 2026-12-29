using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;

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

    private HifStrategyCatalog(
        Dictionary<int, HifCardMeta> cardsById,
        Dictionary<int, IReadOnlyList<HifCustomOptionMeta>> customOptions,
        Dictionary<int, HifDrinkMeta> drinksById,
        List<HifDrinkMeta> drinksOrdered,
        string customizationRevision)
    {
        CardsById = cardsById;
        CardIdByName = cardsById.Values.ToDictionary(c => c.Name, c => c.Id, StringComparer.Ordinal);
        CustomOptionsByCardId = customOptions;
        DrinksById = drinksById;
        DrinksOrdered = drinksOrdered;
        CardsOrdered = cardsById.Values.OrderBy(c => c.PriorityOnly ? 1 : 0).ThenBy(c => c.Id).ToList();
        CustomizationRevision = customizationRevision;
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
        return new HifStrategyCatalog(cardsById, customOptions, drinksById, drinksOrdered, revision);
    }

    public bool HasCard(int cardId) => CardsById.ContainsKey(cardId);
    public bool HasDrink(int drinkId) => DrinksById.ContainsKey(drinkId);
    public bool IsCustomizable(int cardId) => CustomOptionsByCardId.ContainsKey(cardId);
    public string CardName(int cardId) => CardsById.TryGetValue(cardId, out var meta) ? meta.Name : $"#{cardId}";
    public string DrinkName(int drinkId) => DrinksById.TryGetValue(drinkId, out var meta) ? meta.Name : $"#{drinkId}";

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
            throw new InvalidOperationException("strategy_v2.json 校验失败：" + string.Join("；", errors.Take(5)));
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
            LoggerHelper.Info($"HIF Schema v2: 已初始化默认配置 {strategyPath}");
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
                throw new IOException($"归档校验失败：{src} -> {dst}");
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
            catch (IOException ex) { LoggerHelper.Warning($"HIF Schema v2: 移除已归档旧文件失败 {name}: {ex.Message}"); }
            catch (UnauthorizedAccessException ex) { LoggerHelper.Warning($"HIF Schema v2: 移除已归档旧文件失败 {name}: {ex.Message}"); }
        }

        if (strategyExists)
            LoggerHelper.Warning($"HIF Schema v2: 检测到旧版 v1 策略 [{string.Join(", ", archivedFiles)}]，已原样归档至 {relDir}（保留已有 strategy_v2.json）");
        else
            LoggerHelper.Warning($"HIF Schema v2: 检测到旧版 v1 策略 [{string.Join(", ", archivedFiles)}]，已原样归档至 {relDir} 并生成默认 strategy_v2.json");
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
            LoggerHelper.Warning($"HIF Schema v2: 清除归档横幅标记失败：{ex.Message}");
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
            throw new InvalidOperationException("配置已被其他窗口修改，未保存。点「放弃修改」重新读取后再修改。");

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
            SortPriorityCardsByValues(Battle(prof));
            NormalizeDrinkLimits(Drinks(prof));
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

        if (FixedNumericMetrics.Contains(metric))
        {
            if (!NumericOps.Contains(op))
                errors.Add($"{path}.op: 固定数值仪表 {metric} 不支持运算符 {op}");
            if (metric == "stamina_pct")
            {
                if (!IsFiniteNumber(valueToken, out var num))
                    errors.Add($"{path}.value: 固定数值仪表 {metric} 的值必须是数字");
                else if (num < 0.0 || num > 100.0)
                    errors.Add($"{path}.value: stamina_pct 必须在 0–100 范围内");
            }
            else
            {
                if (!IsInt(valueToken, out var iv) || iv < 0)
                    errors.Add($"{path}.value: 固定数值仪表 {metric} 的值必须是非负整数");
            }
            return errors;
        }

        if (FixedEnumMetrics.TryGetValue(metric, out var allowed))
        {
            if (!EnumOps.Contains(op))
                errors.Add($"{path}.op: 枚举仪表 {metric} 不支持运算符 {op}");
            if (op is "in" or "not_in")
            {
                if (valueToken is not JArray arr || arr.Count == 0
                    || arr.Any(v => v.Type != JTokenType.String || !allowed.Contains((string)v!)))
                    errors.Add($"{path}.value: {metric} 的 {op} 值必须是非空合法枚举数组");
            }
            else
            {
                if (valueToken?.Type != JTokenType.String || !allowed.Contains((string)valueToken!))
                    errors.Add($"{path}.value: {metric} 的值必须是合法枚举");
            }
            return errors;
        }

        if (metric.StartsWith("buff:", StringComparison.Ordinal))
        {
            if (!KnownBuffMetrics.Contains(metric))
            {
                errors.Add($"{path}.metric: 未知左侧 Buff 指标 {metric}");
                return errors;
            }
            if (!NumericOps.Contains(op))
            {
                errors.Add($"{path}.op: 左侧 Buff 指标 {metric} 不支持运算符 {op}");
                return errors;
            }
            if (!IsInt(valueToken, out var bv))
            {
                errors.Add($"{path}.value: 左侧 Buff 指标 {metric} 的值必须是整数");
                return errors;
            }
            if (bv < 0)
                errors.Add($"{path}.value: 左侧 Buff 指标 {metric} 不能为负数");
            else if (op is "==" or "!=" && bv == 0)
                errors.Add($"{path}: 左侧可滚出 Buff 指标 {metric} 严禁使用 '{op} 0' 语义（Fail-Safe 铁律）");
            else if (op == "<=" && bv <= 0)
                errors.Add($"{path}: 左侧可滚出 Buff 指标 {metric} 严禁使用 '<= 0' 语义（Fail-Safe 铁律）");
            else if (op == "<" && bv <= 1)
                errors.Add($"{path}: 左侧可滚出 Buff 指标 {metric} 严禁使用 '< {bv}' 语义（等价于 == 0，违反 Fail-Safe 铁律）");
            else if (op == ">=" && bv <= 0)
                errors.Add($"{path}: 左侧可滚出 Buff 指标 {metric} 严禁使用 '>= 0' 语义（无正向检出保护）");
            return errors;
        }

        errors.Add($"{path}.metric: 不支持的 HUD 指标 {metric}");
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
                errors.Add($"{path}: 出牌编排之间不能形成循环引用");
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
                    if (!IsInt(rule["card_id"], out var cid) || !catalog.HasCard(cid))
                        errors.Add($"{rp}.card_id: 无效 card_id {rule["card_id"]}");
                    if (rule["priority_boost"] is { Type: not JTokenType.Null } pb && !IsFiniteNumber(pb, out _))
                        errors.Add($"{rp}.priority_boost: 必须是数字");
                    if (rule["priority_override"] is { Type: not JTokenType.Null } po && (!IsFiniteNumber(po, out var poVal) || poVal < 0))
                        errors.Add($"{rp}.priority_override: 必须是非负数字或 null");
                    if (rule["max_uses_per_battle"] is { Type: not JTokenType.Null } mu && (!IsInt(mu, out var muVal) || muVal < 1))
                        errors.Add($"{rp}.max_uses_per_battle: 必须是正整数或 null");
                    if (rule["gate"] is { Type: not JTokenType.Null } gt && gt.Type != JTokenType.Boolean)
                        errors.Add($"{rp}.gate: 必须是布尔值或 null");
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
                            errors.Add($"{rp}.conditions: hud_condition 触发至少需要 1 条 HUD 条件");
                    }
                    foreach (var bk in new[] { "first_battle_enabled", "second_battle_enabled", "follow_default" })
                        if (rule[bk] != null && rule[bk]!.Type != JTokenType.Boolean)
                            errors.Add($"{rp}.{bk}: 必须是布尔值");
                    if (rule["first_battle_max_uses"] != null && (!IsInt(rule["first_battle_max_uses"], out var fbm) || fbm < -1 || fbm > 4))
                        errors.Add($"{rp}.first_battle_max_uses: 必须是 -1..4 整数");
                    errors.AddRange(ValidateConditionsList(rule["conditions"], $"{rp}.conditions"));
                    if (rule["retrieve_card_ids"] != null)
                        errors.AddRange(ValidateIdList(rule["retrieve_card_ids"], catalog.HasCard, $"{rp}.retrieve_card_ids", "card_id"));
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
}
