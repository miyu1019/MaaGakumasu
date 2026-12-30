using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed class HifDrinkPanel : HifStrategyPanel
{
    private enum CardListField
    {
        HandContains,
        HandExcludes,
        Retrieve
    }

    private sealed record ActiveCardPick(string RuleId, CardListField Field);

    private const string HandContainsTooltip =
        "手牌中（仅限可打出的技能卡）包含上述任一张卡时才触发";
    private const string HandExcludesTooltip =
        "手牌中（含不可打出的技能卡与烦恼卡）不包含上述任一张卡时才触发";
    private const string RetrieveTargetsTooltip =
        "使用会弹出选卡界面的饮料（如初星黒酢）时，按顺位优先选择这里指定的技能卡";
    private const string MakeHandRoomLabel =
        "手牌满 5 张时先打出 1 张不抽牌的「使用数+1」卡腾出空位";
    private const string MakeHandRoomTooltip =
        "仅在持有本饮料、除手牌张数外其他条件均满足且手牌满 5 张时生效；若当前技能卡使用次数 ≥ 2，也可打出不抽牌的普通技能卡。不会打出消耗关键资源导致条件失效的卡，找不到安全卡时照常出牌、不空过。";
    private const string MaxUsesPerTurnTooltip =
        "限制该规则在同一回合内最多使用瓶数，例如抽牌饮料设为 1 可避免满手同回合连喝溢出；配合战斗条件「手牌张数 ≤ 3」更佳";
    private const string RuleFirstBattleMaxTooltip =
        "本战 1 使用上限（按该饮料在本战 1 的总已用瓶数计；0 瓶 = 本战 1 不喝，不影响本战 2）。";
    private const string RemainingTurnTooltip =
        "剩余回合达到该值时饮用（错过未触发或受单回合上限限制时，后续回合会继续补喝）；设为 1 时会等待至无剩余追加回合 (+N) 时触发。";

    private static readonly Dictionary<int, Bitmap?> DrinkIconCache = new();
    private static readonly (string Mode, string Label)[] TimingModes =
    [
        ("default", "跟随默认"),
        ("first_turn", "每场第 1 回合"),
        ("remaining_turn", "剩余回合 ="),
        ("combo_only", "只在出牌编排中使用"),
        ("never", "不自动使用"),
        ("hud_condition", "按战斗条件触发")
    ];
    private static readonly (string Mode, string Label)[] ExtraRuleTimingModes =
    [
        ("hud_condition", "按战斗条件触发"),
        ("remaining_turn", "剩余回合 ="),
        ("first_turn", "每场第 1 回合"),
        ("never", "暂停此规则")
    ];
    private static readonly string[] OwnedMaxChoices =
    [
        "不限",
        "最多 1 瓶",
        "最多 2 瓶",
        "最多 3 瓶",
        "最多 4 瓶"
    ];
    private static readonly string[] PreBattle2OwnedMaxChoices =
    [
        "同通用上限",
        "0 瓶（不补）",
        "最多 1 瓶",
        "最多 2 瓶",
        "最多 3 瓶",
        "最多 4 瓶"
    ];

    private readonly HifStrategyV2Store? _store;
    private readonly StackPanel _rows = new() { Spacing = 8 };
    private readonly TextBlock _status = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _save = new() { Classes = { "hif-drink-button" }, Content = "保存饮料配置", IsEnabled = false };
    private readonly string _taskProfession;
    private readonly Dictionary<string, Action> _pickerHostRefreshers = new(StringComparer.Ordinal);
    private readonly HashSet<string> _collapsedRuleIds = new(StringComparer.Ordinal);
    private ActiveCardPick? _activePick;
    private HifCardPicker? _cardPicker;
    private string _profession;
    private bool _loaded;

    public Func<string, IReadOnlyDictionary<int, int>>? SequenceDrinkUses { get; set; }

    public HifDrinkPanel(string? initialProfession = null, HifStrategyV2Store? sharedStore = null)
    {
        _taskProfession = Professions.Contains(initialProfession) ? initialProfession! : "集中";
        _profession = _taskProfession;
        Title = "HIF 饮料配置";
        BuildLayout();
        try
        {
            _store = sharedStore ?? HifStrategyV2Store.Load();
            _loaded = true;
            RenderRows();
            _status.Text = $"{_profession}：饮料配置已加载";
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            _status.Text = $"饮料配置加载失败：{displayError}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifDrinkEditor");
            LoggerHelper.Error("加载 HIF 饮料面板失败", error);
        }
    }

    private HifStrategyCatalog Catalog => _store!.Catalog;
    private JObject Drinks(string? prof = null) => _store!.Drinks(prof ?? _profession);
    private JArray PreferredIds(string? prof = null) => Drinks(prof)["preferred_drink_ids"] as JArray ?? (JArray)(Drinks(prof)["preferred_drink_ids"] = new JArray());
    private JArray KeepIds(string? prof = null) => Drinks(prof)["keep_drink_ids"] as JArray ?? (JArray)(Drinks(prof)["keep_drink_ids"] = new JArray());
    private JArray ShopBuyIds(string? prof = null) => Drinks(prof)["shop_buy_drink_ids"] as JArray ?? (JArray)(Drinks(prof)["shop_buy_drink_ids"] = new JArray());
    private JArray DisabledIds(string? prof = null) => Drinks(prof)["disabled_drink_ids"] as JArray ?? (JArray)(Drinks(prof)["disabled_drink_ids"] = new JArray());
    private JObject FirstBattlePolicy(string? prof = null) => Drinks(prof)["first_battle_policy"] as JObject ?? (JObject)(Drinks(prof)["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = -1, ["unconfigured_max_uses"] = -1 });
    private JObject DefaultTiming(string? prof = null) => Drinks(prof)["default_timing"] as JObject ?? (JObject)(Drinks(prof)["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 4 });
    private JArray BattleRules(string? prof = null) => Drinks(prof)["battle_rules"] as JArray ?? (JArray)(Drinks(prof)["battle_rules"] = new JArray());
    private JArray? PriorityCardIds(string? prof = null) => _store?.Battle(prof ?? _profession)["priority_card_ids"] as JArray;

    private static List<int> ReadIntIds(JArray? arr) =>
        arr == null ? [] : arr.Where(t => HifStrategyV2Store.IsInt(t, out _)).Select(t => (int)t!).ToList();

    private static bool ContainsIntId(JArray arr, int id) =>
        arr.Any(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);

    private static void SetIntId(JArray arr, int id, bool present)
    {
        var existing = arr.FirstOrDefault(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);
        if (present && existing == null) arr.Add(id);
        else if (!present && existing != null) existing.Remove();
    }

    private static string CardListKey(CardListField field) => field switch
    {
        CardListField.HandContains => "hand_contains_card_ids",
        CardListField.HandExcludes => "hand_excludes_card_ids",
        _ => "retrieve_card_ids"
    };

    private static List<int> ReadRuleCardIds(JObject rule, CardListField field)
    {
        if (rule[CardListKey(field)] is not JArray arr) return [];
        var list = new List<int>(arr.Count);
        var seen = new HashSet<int>();
        foreach (var item in arr)
        {
            if (HifStrategyV2Store.IsInt(item, out var id) && id > 0 && seen.Add(id))
                list.Add(id);
        }
        return list;
    }

    private static void WriteRuleCardIds(JObject rule, CardListField field, List<int> ids)
    {
        var key = CardListKey(field);
        if (ids.Count == 0 && field != CardListField.Retrieve)
            rule.Remove(key);
        else
            rule[key] = new JArray(ids);
    }

    private static void ToggleRuleCardId(JObject rule, CardListField field, int cardId)
    {
        var ids = ReadRuleCardIds(rule, field);
        if (!ids.Remove(cardId))
            ids.Add(cardId);
        WriteRuleCardIds(rule, field, ids);
    }

    private static void MoveRuleCardId(JObject rule, CardListField field, int from, int to)
    {
        var ids = ReadRuleCardIds(rule, field);
        if (from < 0 || to < 0 || from >= ids.Count || to >= ids.Count || from == to) return;
        (ids[from], ids[to]) = (ids[to], ids[from]);
        WriteRuleCardIds(rule, field, ids);
    }

    private static int ReadMaxUsesPerTurn(JObject? rule) =>
        HifStrategyV2Store.IsInt(rule?["max_uses_per_turn"], out var value) && value >= 1 ? value : 0;

    private static bool HasAdvancedFields(JObject? rule)
    {
        if (rule == null) return false;
        if (rule["hand_contains_card_ids"] is JArray { Count: > 0 }) return true;
        if (rule["hand_excludes_card_ids"] is JArray { Count: > 0 }) return true;
        if (rule["retrieve_card_ids"] is JArray { Count: > 0 }) return true;
        if (HifStrategyV2Store.IsInt(rule["min_playable_cards"], out var mpc) && mpc >= 1) return true;
        if (rule["make_hand_room"]?.Type == JTokenType.Boolean && (bool)rule["make_hand_room"]!) return true;
        return false;
    }

    private static void ClearAdvancedFields(JObject rule)
    {
        rule.Remove("hand_contains_card_ids");
        rule.Remove("hand_excludes_card_ids");
        rule.Remove("min_playable_cards");
        rule.Remove("make_hand_room");
        rule["retrieve_card_ids"] = new JArray();
    }

    private List<JObject> FindDrinkRules(int drinkId, string? prof = null) =>
        BattleRules(prof).OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["drink_id"], out var did) && did == drinkId)
            .ToList();

    private JObject? FindPrimaryRule(int drinkId, string? prof = null) =>
        FindDrinkRules(drinkId, prof).FirstOrDefault();

    private string GenerateUniqueRuleId(int drinkId, string? prof = null)
    {
        var usedIds = BattleRules(prof).OfType<JObject>()
            .Select(r => (string?)r["id"])
            .Where(s => !string.IsNullOrWhiteSpace(s))
            .ToHashSet(StringComparer.Ordinal);
        var ruleId = $"dr_{drinkId}";
        var suffix = 2;
        while (usedIds.Contains(ruleId))
        {
            ruleId = $"dr_{drinkId}_{suffix}";
            suffix++;
        }
        return ruleId;
    }

    private JObject EnsurePrimaryRule(int drinkId, string? prof = null, bool followDefault = false)
    {
        var rules = BattleRules(prof);
        var existing = FindPrimaryRule(drinkId, prof);
        if (existing != null) return existing;
        var def = DefaultTiming(prof);
        var defMode = (string?)def["mode"] ?? "remaining_turn";
        var rule = new JObject
        {
            ["id"] = GenerateUniqueRuleId(drinkId, prof),
            ["drink_id"] = drinkId,
            ["trigger"] = defMode,
            ["conditions"] = new JArray(),
            ["retrieve_card_ids"] = new JArray()
        };
        if (followDefault)
            rule["follow_default"] = true;
        if (defMode == "remaining_turn")
            rule["turn"] = Math.Clamp((int?)def["turn"] ?? 4, 1, 99);
        rules.Add(rule);
        return rule;
    }

    private JObject AddExtraConditionRule(int drinkId, string profession)
    {
        EnsurePrimaryRule(drinkId, profession, followDefault: true);
        var rules = BattleRules(profession);
        var extra = new JObject
        {
            ["id"] = GenerateUniqueRuleId(drinkId, profession),
            ["drink_id"] = drinkId,
            ["trigger"] = "hud_condition",
            ["first_battle_enabled"] = true,
            ["second_battle_enabled"] = true,
            ["first_battle_max_uses"] = -1,
            ["conditions"] = new JArray
            {
                new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 4 }
            },
            ["retrieve_card_ids"] = new JArray()
        };
        var insertAt = -1;
        for (var i = rules.Count - 1; i >= 0; i--)
        {
            if (rules[i] is JObject r && HifStrategyV2Store.IsInt(r["drink_id"], out var did) && did == drinkId)
            {
                insertAt = i + 1;
                break;
            }
        }
        if (insertAt >= 0 && insertAt <= rules.Count)
            rules.Insert(insertAt, extra);
        else
            rules.Add(extra);
        return extra;
    }

    private void PruneRuleIfPureDefault(int drinkId, string profession)
    {
        // 仅当该饮料只剩 1 条纯默认跟随规则时剪枝，避免误删附加规则或导致附加规则顶替主规则。
        var drinkRules = FindDrinkRules(drinkId, profession);
        if (drinkRules.Count != 1) return;
        var rule = drinkRules[0];
        var isFollowDefault = rule["follow_default"]?.Type == JTokenType.Boolean && (bool)rule["follow_default"]!;
        if (!isFollowDefault) return;
        var firstOn = (bool?)rule["first_battle_enabled"] ?? true;
        var secondOn = (bool?)rule["second_battle_enabled"] ?? true;
        var limit = (int?)rule["first_battle_max_uses"] ?? -1;
        var conds = rule["conditions"] as JArray;
        if (firstOn && secondOn && limit == -1 && ReadMaxUsesPerTurn(rule) == 0 && (conds == null || conds.Count == 0) && !HasAdvancedFields(rule))
            BattleRules(profession).Remove(rule);
    }

    private static (int? Max, int? PreBattle2Max) ReadDrinkLimit(JObject drinks, int drinkId)
    {
        if (drinks["drink_limits"] is not JObject limits) return (null, null);
        var key = drinkId.ToString(CultureInfo.InvariantCulture);
        if (limits[key] is not JObject entry) return (null, null);
        int? max = HifStrategyV2Store.IsInt(entry["max"], out var mv) && mv is >= 1 and <= 4 ? mv : null;
        int? pre2 = HifStrategyV2Store.IsInt(entry["pre_battle2_max"], out var pv) && pv is >= 0 and <= 4 ? pv : null;
        return (max, pre2);
    }

    private static void NormalizeDrinkLimits(JObject drinks)
    {
        if (drinks["drink_limits"] is not JObject limits) return;
        foreach (var prop in limits.Properties().ToList())
        {
            if (prop.Value is not JObject entry) continue;
            foreach (var field in new[] { "max", "pre_battle2_max" })
                if (entry[field]?.Type == JTokenType.Null)
                    entry.Remove(field);
            if (!entry.HasValues)
                limits.Remove(prop.Name);
        }
        if (!limits.HasValues)
            drinks.Remove("drink_limits");
    }

    private static void NormalizeDrinkBattleRules(JObject drinks)
    {
        if (drinks["battle_rules"] is not JArray rules) return;
        foreach (var rule in rules.OfType<JObject>())
        {
            foreach (var key in new[] { "hand_contains_card_ids", "hand_excludes_card_ids" })
            {
                if (rule[key] is JArray { Count: 0 })
                    rule.Remove(key);
            }
            if (rule["min_playable_cards"] is { } mpcToken
                && (mpcToken.Type == JTokenType.Null || (HifStrategyV2Store.IsInt(mpcToken, out var mpcVal) && mpcVal <= 0)))
                rule.Remove("min_playable_cards");
            if (rule["max_uses_per_turn"] is { } mptToken
                && (mptToken.Type == JTokenType.Null || (HifStrategyV2Store.IsInt(mptToken, out var mptVal) && mptVal <= 0)))
                rule.Remove("max_uses_per_turn");
            if (rule["make_hand_room"] is { } roomToken
                && (roomToken.Type == JTokenType.Null || (roomToken.Type == JTokenType.Boolean && !(bool)roomToken!)))
                rule.Remove("make_hand_room");
        }
    }

    private void WriteDrinkLimit(string profession, int drinkId, int? max, int? preBattle2Max)
    {
        var drinks = Drinks(profession);
        var key = drinkId.ToString(CultureInfo.InvariantCulture);
        if (max == null && preBattle2Max == null)
        {
            if (drinks["drink_limits"] is JObject existing)
            {
                existing.Remove(key);
                NormalizeDrinkLimits(drinks);
            }
            return;
        }
        var limits = drinks["drink_limits"] as JObject ?? (JObject)(drinks["drink_limits"] = new JObject());
        var entry = new JObject();
        if (max != null) entry["max"] = max.Value;
        if (preBattle2Max != null) entry["pre_battle2_max"] = preBattle2Max.Value;
        limits[key] = entry;
        NormalizeDrinkLimits(drinks);
    }

    private void BuildLayout()
    {
        var root = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        root.Styles.Add(new Style(x => x.OfType<Button>().Class("hif-drink-button"))
        {
            Setters =
            {
                new Setter(Button.HeightProperty, 32d),
                new Setter(Button.MinHeightProperty, 32d),
                new Setter(Button.PaddingProperty, new Thickness(10, 4))
            }
        });
        root.Children.Add(new ScrollViewer { Content = _rows });
        _save.Click += (_, _) => SaveCore();
        _save.MinWidth = 140;
        var footer = Footer(_status, _save);
        Grid.SetRow(footer, 1);
        root.Children.Add(footer);
        Content = root;
    }

    protected override Button SaveButton => _save;

    public override string Profession
    {
        get => _profession;
        set
        {
            if (!Professions.Contains(value) || value == _profession) return;
            _profession = value;
            _activePick = null;
            _collapsedRuleIds.Clear();
            if (_loaded) RenderRows();
        }
    }

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _activePick = null;
        _collapsedRuleIds.Clear();
        _save.IsEnabled = _store.IsSectionDirty("drinks");
        RenderRows();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        _status.Text = message ?? $"{_profession}：饮料配置已保存；本次运行中的任务不受影响，下次重新开始任务时生效。";
    }

    public override string HelpText =>
        "领取顺位\n单独设置的饮料按从上到下顺序优先领取，可独立配置本战用饮规则；点击 ↑/↓ 仅调整领取顺位，不会同步重排「保留」或「购买」的勾选顺序。\n\n" +
        "一战上限与默认时机\n限制本战 1 合计使用瓶数；默认时机作用于未配置或设为「跟随默认」的饮料。定时规则错过或受单回合上限限制时后续回合会继续补喝；「剩 1 回合」会等待至无剩余追加回合 (+N) 时触发，若需在带追加回合（+N）的剩 1 回合使用，请改用「按战斗条件触发」（剩余回合 = 1 且剩余追加回合 (+N) ≥ 1）。\n\n" +
        "保留、购买与持有上限\n「保留」需在「本战流程」开启「饮料栏满按优先级留饮」后生效，用于饮料栏满溢出弹窗优先留下（任一饮料勾选「保留」时仅按「保留」名单优先，未勾选任何「保留」时回退领取顺位）；「购买」需在「本战流程」开启「相谈购买饮料」或「定制结束后购买饮料」后生效，同时满 4 瓶领饮腾位时也会优先保护已勾选「购买」的饮料。「持有上限」限制领饮、满栏留饮、相谈购饮与中场购饮中的最高持有瓶数；「二战前上限」仅在本战 1 后的中场商店购饮（本战 2 前补饮）时覆盖通用上限（设为 0 瓶表示本战 1 前照常拿/买、中场商店不再补）。\n\n" +
        "按战斗条件触发与多条规则\n选为「按战斗条件触发」或点击「＋ 添加条件规则」可为同一瓶饮料配置多条独立触发规则（每条至少保留 1 条战斗条件），每条规则均支持设置「单回合最多」（0 表示不限，抽牌饮料设为 1 可避免满手同回合连喝溢出），并支持手牌包含/不含、选卡目标顺位、最少可出牌数，以及手牌满 5 张时先打出 1 张不抽牌的「使用数+1」卡腾出空位。\n\n" +
        "禁用与单独设置\n「禁用」或双战均关会暂停领取、购买与自动使用；打开「单独设置」会自动取消禁用并加入领取顺位。";

    private static Bitmap? DrinkBitmap(int id)
    {
        if (DrinkIconCache.TryGetValue(id, out var cached)) return cached;
        Bitmap? bitmap = null;
        var path = Path.Combine(HifLayout.ImageRoot, "hif", "hif_drink_icons", $"{id}.webp");
        try { if (File.Exists(path)) bitmap = new Bitmap(path); }
        catch (Exception error) when (error is IOException or NotSupportedException) { }
        DrinkIconCache[id] = bitmap;
        return bitmap;
    }

    private static Image? DrinkImage(int id, int size) =>
        DrinkBitmap(id) is { } bmp ? new Image { Source = bmp, Width = size, Height = size, Stretch = Stretch.Uniform } : null;

    private static string PlanName(string? plan) => plan switch
    {
        "sense" => "感性",
        "logic" => "理性",
        "anomaly" => "非凡",
        _ => "不限"
    };

    private IReadOnlyList<HifLibraryCard> LibraryCards() =>
        Catalog.CardsOrdered
            .Select(c => new HifLibraryCard(c.Id, c.Name, c.Rarity, c.Plan, c.Type, c.SourceType, c.PriorityOnly))
            .ToList();

    private void DetachCardPicker()
    {
        if (_cardPicker == null) return;
        if (_cardPicker.Parent is Decorator decorator) decorator.Child = null;
        else if (_cardPicker.Parent is Panel panel) panel.Children.Remove(_cardPicker);
    }

    private void SetActivePick(ActiveCardPick? nextPick)
    {
        var prevRuleId = _activePick?.RuleId;
        _activePick = nextPick;
        if (prevRuleId != null && prevRuleId != nextPick?.RuleId && _pickerHostRefreshers.TryGetValue(prevRuleId, out var prevRefresh))
            prevRefresh();
        if (nextPick != null && _pickerHostRefreshers.TryGetValue(nextPick.RuleId, out var nextRefresh))
            nextRefresh();
        else if (prevRuleId != null && _pickerHostRefreshers.TryGetValue(prevRuleId, out var closeRefresh))
            closeRefresh();
    }

    private static HifCardPicker.TileState DescribeCardTile(JObject rule, CardListField field, HifLibraryCard card)
    {
        var ids = ReadRuleCardIds(rule, field);
        var idx = ids.IndexOf(card.Id);
        var detail = HifCardPicker.CardDetail(card);
        if (idx >= 0)
        {
            var badge = field == CardListField.Retrieve ? $"{idx + 1}" : "已选";
            var hint = field == CardListField.Retrieve ? $"第 {idx + 1} 顺位 · 点击移出" : "已加入 · 点击移出";
            return new HifCardPicker.TileState(true, false, badge, $"{detail}\n{hint}");
        }
        var addHint = field == CardListField.Retrieve ? "点击加入选卡顺位末尾" : "点击加入";
        return new HifCardPicker.TileState(false, false, "", $"{detail}\n{addHint}");
    }

    private Control BuildCardPickerBox(string drinkName, JObject rule, CardListField field, Action onChanged)
    {
        _cardPicker ??= new HifCardPicker(LibraryCards(), () => _profession)
        {
            ListViewportHeight = 260,
            PreferredSectionTitle = "当前卡表已配",
            Allowed = card => Catalog.HasCard(card.Id)
        };
        var prioSet = ReadIntIds(PriorityCardIds()).ToHashSet();
        _cardPicker.Preferred = card => prioSet.Contains(card.Id);
        _cardPicker.Describe = card => DescribeCardTile(rule, field, card);
        _cardPicker.Clicked = card =>
        {
            if (!Catalog.HasCard(card.Id)) return false;
            ToggleRuleCardId(rule, field, card.Id);
            onChanged();
            return true;
        };
        _cardPicker.CountText = (visible, allowed) =>
        {
            var count = ReadRuleCardIds(rule, field).Count;
            var label = field switch
            {
                CardListField.HandContains => "手牌包含",
                CardListField.HandExcludes => "手牌不含",
                _ => "选卡目标顺位"
            };
            return $"{label}（已选 {count} 张） · 显示 {visible}/{allowed} 张";
        };
        _cardPicker.Refresh();
        DetachCardPicker();

        var headerText = field switch
        {
            CardListField.HandContains => $"选择「{drinkName}」手牌包含卡（点击增删）",
            CardListField.HandExcludes => $"选择「{drinkName}」手牌不含卡（点击增删）",
            _ => $"选择「{drinkName}」选卡目标顺位（按点击顺序排列，再次点击移出）"
        };

        var body = new StackPanel { Spacing = 8 };
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
        head.Children.Add(new TextBlock
        {
            Text = headerText,
            FontWeight = FontWeight.SemiBold,
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        });
        var done = new Button { Content = "完成", Classes = { "Flat" }, Padding = new Thickness(10, 2), MinHeight = 0 };
        done.Click += (_, _) => SetActivePick(null);
        Grid.SetColumn(done, 1);
        head.Children.Add(done);
        body.Children.Add(head);
        body.Children.Add(_cardPicker);

        var box = new Border
        {
            Child = body,
            Padding = new Thickness(10, 8),
            CornerRadius = new CornerRadius(8),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        };
        box[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor5");
        return box;
    }

    public void RefreshRows()
    {
        if (_loaded) RenderRows();
    }

    // 与后端 battle_drink.py 一致：优先统计一战启用的规则，取并集上界（含 -1 即不限，否则取 max）。
    private static int EffectiveFirstBattleLimit(IEnumerable<JObject> rules)
    {
        var list = rules.ToList();
        if (list.Count == 0) return -1;
        var firstEnabledLimits = list
            .Where(r => (bool?)r["first_battle_enabled"] ?? true)
            .Select(r => (int?)r["first_battle_max_uses"] ?? -1)
            .ToList();
        var source = firstEnabledLimits.Count > 0
            ? firstEnabledLimits
            : list.Select(r => (int?)r["first_battle_max_uses"] ?? -1).ToList();
        return source.Any(v => v < 0) ? -1 : source.Max();
    }

    public string? SequenceHint(string profession, int drinkId)
    {
        if (!_loaded || _store == null || !Catalog.HasDrink(drinkId)) return null;
        if (ContainsIntId(DisabledIds(profession), drinkId))
            return "已禁用，不会喝";
        var policy = FirstBattlePolicy(profession);
        var drinkRules = FindDrinkRules(drinkId, profession);
        var isPreferred = ContainsIntId(PreferredIds(profession), drinkId);
        bool first;
        bool second;
        int limit;
        if (drinkRules.Count > 0)
        {
            first = drinkRules.Any(r => (bool?)r["first_battle_enabled"] ?? true);
            second = drinkRules.Any(r => (bool?)r["second_battle_enabled"] ?? true);
            limit = EffectiveFirstBattleLimit(drinkRules);
        }
        else if (isPreferred)
        {
            // 纯默认单独设置饮料会被 PruneRuleIfPureDefault 剪枝，仍视为已配置（一/二战全开、不限量）。
            first = true;
            second = true;
            limit = -1;
        }
        else
        {
            first = (bool?)policy["enabled"] ?? true;
            second = true;
            limit = (int?)policy["unconfigured_max_uses"] ?? -1;
        }
        var total = (int?)policy["max_uses"] ?? -1;
        var firstReason = !first ? "一战关闭" : limit == 0 ? "一战上限 0 瓶" : total == 0 ? "一战总上限 0 瓶" : null;
        if (firstReason != null && !second) return $"{firstReason}、二战关闭，不会喝";
        if (firstReason != null) return $"{firstReason}，只在二战喝";
        return second ? null : "二战关闭，只在一战喝";
    }

    private void RenderRows()
    {
        DetachCardPicker();
        _pickerHostRefreshers.Clear();
        _rows.Children.Clear();
        if (_store == null) return;
        var profession = _profession;
        var policy = FirstBattlePolicy(profession);
        var defaultRule = DefaultTiming(profession);
        var defaultMode = (string?)defaultRule["mode"] ?? "remaining_turn";

        var common = new StackPanel { Spacing = 6, Margin = new Thickness(10, 8) };
        common.Children.Add(new TextBlock { Text = "本战通用设置", FontWeight = FontWeight.SemiBold });
        var commonRules = new WrapPanel { Orientation = Orientation.Horizontal };

        var totalRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 22, 4) };
        totalRow.Children.Add(new TextBlock { Text = "一战饮料总上限", VerticalAlignment = VerticalAlignment.Center });
        totalRow.Children.Add(UseLimit(policy, "max_uses"));
        commonRules.Children.Add(totalRow);

        var defaultRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 0, 4) };
        defaultRow.Children.Add(new TextBlock { Text = "默认使用时机", VerticalAlignment = VerticalAlignment.Center });
        var defaultSelector = new ComboBox
        {
            ItemsSource = new[] { "不自动使用", "每场第 1 回合", "剩余回合 =" },
            SelectedIndex = defaultMode == "never" ? 0 : defaultMode == "first_turn" ? 1 : 2,
            Width = 148
        };
        var defaultTurns = new NumericUpDown
        {
            Minimum = 1,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            Width = 92,
            Value = Math.Clamp((int?)defaultRule["turn"] ?? 4, 1, 99),
            IsVisible = defaultSelector.SelectedIndex == 2
        };
        void UpdateDefault()
        {
            defaultTurns.IsVisible = defaultSelector.SelectedIndex == 2;
            var turn = Math.Clamp((int)Math.Round(defaultTurns.Value ?? 4), 1, 99);
            if (defaultTurns.Value != turn) defaultTurns.Value = turn;
            Drinks(profession)["default_timing"] = defaultSelector.SelectedIndex switch
            {
                0 => new JObject { ["mode"] = "never" },
                1 => new JObject { ["mode"] = "first_turn" },
                _ => new JObject { ["mode"] = "remaining_turn", ["turn"] = turn }
            };
            HifStrategyV2Store.SyncFollowDefaultDrinkRules(Drinks(profession));
            MarkChanged();
        }
        defaultSelector.SelectionChanged += (_, _) => UpdateDefault();
        defaultTurns.ValueChanged += (_, _) => UpdateDefault();
        defaultRow.Children.Add(defaultSelector);
        defaultRow.Children.Add(defaultTurns);
        ToolTip.SetTip(defaultRow, "作用于未配置或「跟随默认」的饮料；单项规则优先。定时规则错过或受单回合上限限制时后续回合会继续补喝；「剩 1 回合」会等待至无剩余追加回合 (+N) 时触发。");
        commonRules.Children.Add(defaultRow);
        common.Children.Add(commonRules);
        _rows.Children.Add(new Border { Name = "general", Child = common, BorderBrush = HifTheme.LineBrush, BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(8) });

        var fallback = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(10, 8) };
        fallback.Children.Add(new TextBlock { Text = "未配置饮料", FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 14, 4) });
        var (unconfiguredUse, unconfiguredEnabled) = LabeledSwitch("一战使用", (bool?)policy["enabled"] ?? true);
        unconfiguredUse.Margin = new Thickness(0, 0, 14, 4);
        var unconfiguredLimit = UseLimit(policy, "unconfigured_max_uses");
        unconfiguredLimit.IsEnabled = unconfiguredEnabled.IsChecked == true;
        unconfiguredEnabled.IsCheckedChanged += (_, _) =>
        {
            policy["enabled"] = unconfiguredEnabled.IsChecked == true;
            unconfiguredLimit.IsEnabled = unconfiguredEnabled.IsChecked == true;
            MarkChanged();
        };
        fallback.Children.Add(unconfiguredUse);
        var unconfLimitRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 0, 4) };
        unconfLimitRow.Children.Add(new TextBlock { Text = "单种上限", VerticalAlignment = VerticalAlignment.Center });
        unconfLimitRow.Children.Add(unconfiguredLimit);
        fallback.Children.Add(unconfLimitRow);
        _rows.Children.Add(new Border { Name = "unconfigured", Child = fallback, BorderBrush = HifTheme.LineBrush, BorderThickness = new Thickness(1), CornerRadius = new CornerRadius(8) });

        var preferredIds = ReadIntIds(PreferredIds(profession));
        _rows.Children.Add(SectionHeader($"单独设置的饮料 · 领取顺位（{preferredIds.Count}）",
            "从上到下优先领取（↑/↓ 仅调领取顺位，不重排「保留」与「购买」）；可设保留、购买、持有上限、一/二战开关与多条触发规则。"));
        if (preferredIds.Count == 0)
            _rows.Children.Add(new TextBlock
            {
                Text = "暂无单独设置的饮料，可在下方开启「单独设置」。",
                Opacity = HifTheme.SecondaryOpacity,
                Margin = new Thickness(4, 0, 0, 4)
            });

        for (var index = 0; index < preferredIds.Count; index++)
        {
            var id = preferredIds[index];
            if (!Catalog.DrinksById.TryGetValue(id, out var meta)) continue;
            _rows.Children.Add(BuildConfiguredDrinkCard(profession, meta, index, preferredIds.Count));
        }

        RenderOtherDrinks(preferredIds);
    }

    private Border BuildConfiguredDrinkCard(string profession, HifDrinkMeta meta, int index, int totalCount)
    {
        var id = meta.Id;
        var rule = FindPrimaryRule(id, profession);
        var keepArr = KeepIds(profession);
        var buyArr = ShopBuyIds(profession);

        var cardBody = new StackPanel { Spacing = 8, Margin = new Thickness(10, 8) };

        var topRow = new Grid { ColumnDefinitions = new ColumnDefinitions("52,*,Auto"), ColumnSpacing = 8 };
        if (DrinkImage(id, 44) is { } icon) topRow.Children.Add(icon);

        var title = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        title.Children.Add(new TextBlock { Text = $"#{index + 1}  {meta.Name}", FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        title.Children.Add(new TextBlock { Text = $"{meta.Rarity} · {PlanName(meta.Plan)}", FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
        var reserve = new TextBlock { FontSize = 12, Opacity = HifTheme.SecondaryOpacity };
        title.Children.Add(reserve);
        if (SequenceUses(profession, id) is { } seqText) title.Children.Add(seqText);
        Grid.SetColumn(title, 1);
        topRow.Children.Add(title);

        var topControls = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var (keepRow, keepSwitch) = LabeledSwitch("保留", ContainsIntId(keepArr, id));
        keepRow.Margin = new Thickness(0, 0, 10, 2);
        ToolTip.SetTip(keepRow, "饮料栏满溢出弹窗时优先留下（需在「本战流程」开启「饮料栏满按优先级留饮」后生效；任一饮料勾选后，未勾选的饮料不参与优先留饮；按勾选顺序生效，不随 ↑/↓ 领取顺位重排）。");
        keepSwitch.IsCheckedChanged += (_, _) =>
        {
            SetIntId(keepArr, id, keepSwitch.IsChecked == true);
            MarkChanged();
        };
        topControls.Children.Add(keepRow);

        var (buyRow, buySwitch) = LabeledSwitch("购买", ContainsIntId(buyArr, id));
        buyRow.Margin = new Thickness(0, 0, 10, 2);
        ToolTip.SetTip(buyRow, "相谈或中场定制后优先买入（需在「本战流程」开启对应购饮开关后生效）；满 4 瓶领饮腾位时也会优先保护已勾选「购买」的饮料（按勾选顺序生效，不随 ↑/↓ 领取顺位重排）。");
        buySwitch.IsCheckedChanged += (_, _) =>
        {
            SetIntId(buyArr, id, buySwitch.IsChecked == true);
            MarkChanged();
        };
        topControls.Children.Add(buyRow);

        var sourceIndex = index;
        var up = new Button { Classes = { "hif-drink-button", "Basic" }, Content = "↑", Width = 32, Padding = new Thickness(4), IsEnabled = index > 0, Margin = new Thickness(0, 0, 4, 2) };
        ToolTip.SetTip(up, "上移领取顺位（仅影响领取顺序，不重排「保留」与「购买」顺位）");
        up.Click += (_, _) => MovePreferred(sourceIndex, sourceIndex - 1);
        topControls.Children.Add(up);
        var down = new Button { Classes = { "hif-drink-button", "Basic" }, Content = "↓", Width = 32, Padding = new Thickness(4), IsEnabled = index < totalCount - 1, Margin = new Thickness(0, 0, 10, 2) };
        ToolTip.SetTip(down, "下移领取顺位（仅影响领取顺序，不重排「保留」与「购买」顺位）");
        down.Click += (_, _) => MovePreferred(sourceIndex, sourceIndex + 1);
        topControls.Children.Add(down);

        var (ownRow, ownSwitch) = LabeledSwitch("单独设置", true);
        ownRow.Margin = new Thickness(0, 0, 0, 2);
        ToolTip.SetTip(ownRow, "关闭后移回「其他饮料」并清除单项规则");
        ownSwitch.IsCheckedChanged += (_, _) =>
        {
            if (ownSwitch.IsChecked == true) return;
            var removedRuleIds = FindDrinkRules(id, profession)
                .Select(r => (string?)r["id"])
                .Where(s => !string.IsNullOrEmpty(s))
                .ToHashSet(StringComparer.Ordinal);
            if (_activePick != null && removedRuleIds.Contains(_activePick.RuleId))
                _activePick = null;
            SetIntId(PreferredIds(profession), id, false);
            SetIntId(keepArr, id, false);
            SetIntId(buyArr, id, false);
            var rules = BattleRules(profession);
            for (var i = rules.Count - 1; i >= 0; i--)
                if (rules[i] is JObject r && HifStrategyV2Store.IsInt(r["drink_id"], out var did) && did == id)
                    rules.RemoveAt(i);
            WriteDrinkLimit(profession, id, null, null);
            MarkChanged();
            Dispatcher.UIThread.Post(RenderRows);
        };
        topControls.Children.Add(ownRow);
        Grid.SetColumn(topControls, 2);
        topRow.Children.Add(topControls);
        cardBody.Children.Add(topRow);

        var firstOn = rule == null || ((bool?)rule["first_battle_enabled"] ?? true);
        var secondOn = rule == null || ((bool?)rule["second_battle_enabled"] ?? true);
        var isFollowDefault = rule == null || (rule["follow_default"]?.Type == JTokenType.Boolean && (bool)rule["follow_default"]!);
        var currentMode = isFollowDefault ? "default" : ((string?)rule!["trigger"] ?? "remaining_turn");
        var modeIndex = Math.Max(0, Array.FindIndex(TimingModes, m => m.Mode == currentMode));

        var (firstRow, firstSwitch) = LabeledSwitch("一战使用", firstOn);
        var (secondRow, secondSwitch) = LabeledSwitch("二战使用", secondOn);
        var bottleLimit = new ComboBox
        {
            Name = "first_battle_max_uses",
            ItemsSource = new[] { "不限量", "最多 0 瓶", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" },
            SelectedIndex = ((int?)rule?["first_battle_max_uses"] ?? -1) + 1,
            Width = 108,
            IsEnabled = firstOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(bottleLimit, RuleFirstBattleMaxTooltip);

        var timingSelector = new ComboBox
        {
            Name = "drink_timing",
            ItemsSource = TimingModes.Select(m => m.Label).ToList(),
            SelectedIndex = modeIndex,
            Width = 178,
            IsEnabled = firstOn || secondOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        var turnNum = new NumericUpDown
        {
            Minimum = 1,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            Width = 90,
            Value = Math.Clamp((int?)rule?["turn"] ?? 4, 1, 99),
            IsVisible = currentMode == "remaining_turn",
            IsEnabled = firstOn || secondOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(turnNum, RemainingTurnTooltip);

        var maxUsesPerTurnNum = new NumericUpDown
        {
            Name = "max_uses_per_turn",
            Minimum = 0,
            Maximum = 9,
            Increment = 1,
            FormatString = "0",
            ClipValueToMinMax = true,
            Width = 84,
            Value = Math.Clamp(ReadMaxUsesPerTurn(rule), 0, 9),
            IsEnabled = (firstOn || secondOn) && currentMode is not ("never" or "combo_only"),
            VerticalAlignment = VerticalAlignment.Center
        };

        var (currentOwnedMax, currentPreBattle2Max) = ReadDrinkLimit(Drinks(profession), id);
        var ownedMax = new ComboBox
        {
            Name = "owned_max",
            ItemsSource = OwnedMaxChoices,
            SelectedIndex = currentOwnedMax ?? 0,
            Width = 108,
            VerticalAlignment = VerticalAlignment.Center
        };
        var preBattle2OwnedMax = new ComboBox
        {
            Name = "pre_battle2_owned_max",
            ItemsSource = PreBattle2OwnedMaxChoices,
            SelectedIndex = currentPreBattle2Max is { } p2 ? p2 + 1 : 0,
            Width = 128,
            VerticalAlignment = VerticalAlignment.Center
        };
        void ApplyOwnedLimits()
        {
            if (ownedMax.SelectedIndex < 0 || preBattle2OwnedMax.SelectedIndex < 0) return;
            int? maxVal = ownedMax.SelectedIndex is >= 1 and <= 4 ? ownedMax.SelectedIndex : null;
            int? pre2Val = preBattle2OwnedMax.SelectedIndex is >= 1 and <= 5 ? preBattle2OwnedMax.SelectedIndex - 1 : null;
            WriteDrinkLimit(profession, id, maxVal, pre2Val);
            MarkChanged();
        }
        ownedMax.SelectionChanged += (_, _) => ApplyOwnedLimits();
        preBattle2OwnedMax.SelectionChanged += (_, _) => ApplyOwnedLimits();

        var addConditionRuleBtn = new Button
        {
            Name = "add_condition_rule",
            Classes = { "hif-drink-button", "Basic" },
            Content = "＋ 添加条件规则",
            Margin = new Thickness(0, 0, 0, 4),
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(addConditionRuleBtn, "为同一瓶饮料追加一条独立的条件触发规则（不影响主规则）");

        void UpdateBattleState()
        {
            var f = firstSwitch.IsChecked == true;
            var s = secondSwitch.IsChecked == true;
            var lim = bottleLimit.SelectedIndex - 1;
            var extras = FindDrinkRules(id, profession).Skip(1).ToList();
            var anyFirst = f || extras.Any(r => (bool?)r["first_battle_enabled"] ?? true);
            var anySecond = s || extras.Any(r => (bool?)r["second_battle_enabled"] ?? true);
            var anyBattle = anyFirst || anySecond;

            var firstLimits = new List<int>();
            if (f) firstLimits.Add(lim);
            foreach (var extra in extras)
            {
                if ((bool?)extra["first_battle_enabled"] ?? true)
                    firstLimits.Add((int?)extra["first_battle_max_uses"] ?? -1);
            }
            var effectiveFirstLimit = firstLimits.Count == 0
                ? 0
                : (firstLimits.Any(v => v < 0) ? -1 : firstLimits.Max());
            var effectiveFirst = anyFirst && effectiveFirstLimit != 0;

            buySwitch.IsEnabled = anyBattle;
            ownedMax.IsEnabled = anyBattle;
            preBattle2OwnedMax.IsEnabled = anyBattle;
            addConditionRuleBtn.IsEnabled = anyBattle || extras.Count > 0;

            reserve.Text = anySecond
                ? (!effectiveFirst ? "为二战保留" : "")
                : (!anyFirst
                    ? "两战均关闭（暂停领取、购买与自动使用）"
                    : (effectiveFirstLimit == 0
                        ? "一战上限 0 瓶且二战关闭（两战均不会自动使用）"
                        : "仅一战使用"));
            reserve.IsVisible = !string.IsNullOrEmpty(reserve.Text);
        }
        UpdateBattleState();

        var condHost = new ContentControl();
        void RefreshConditionHost()
        {
            var activeRule = FindPrimaryRule(id, profession);
            var trig = (string?)activeRule?["trigger"];
            var conds = activeRule?["conditions"] as JArray;
            if (activeRule != null && (trig == "hud_condition" || (conds != null && conds.Count > 0) || HasAdvancedFields(activeRule)))
            {
                var editor = BuildRuleDetailEditor(meta.Name, activeRule, trig, MarkChanged, framed: true, isExtraRule: false);
                editor.Margin = new Thickness(58, 2, 0, 0);
                condHost.Content = editor;
                condHost.IsVisible = true;
            }
            else
            {
                if (activeRule != null && _activePick?.RuleId == (string?)activeRule["id"])
                {
                    DetachCardPicker();
                    _activePick = null;
                }
                condHost.Content = null;
                condHost.IsVisible = false;
            }
        }
        RefreshConditionHost();

        var extraRulesHost = new StackPanel { Spacing = 8, Margin = new Thickness(58, 2, 0, 0) };
        void RefreshExtraRules()
        {
            var existingExtraIds = extraRulesHost.Children.OfType<Border>()
                .Select(b => b.Tag as string)
                .Where(s => !string.IsNullOrEmpty(s))
                .ToList();
            foreach (var oldId in existingExtraIds)
                _pickerHostRefreshers.Remove(oldId!);
            extraRulesHost.Children.Clear();

            var extras = FindDrinkRules(id, profession).Skip(1).ToList();
            for (var i = 0; i < extras.Count; i++)
            {
                var extraRule = extras[i];
                var extraIndex = i + 1;
                extraRulesHost.Children.Add(BuildExtraRuleCard(
                    profession,
                    meta,
                    extraRule,
                    extraIndex,
                    onDeleted: () =>
                    {
                        var removedId = (string?)extraRule["id"];
                        if (!string.IsNullOrEmpty(removedId))
                        {
                            _collapsedRuleIds.Remove(removedId);
                            _pickerHostRefreshers.Remove(removedId);
                            if (_activePick?.RuleId == removedId)
                            {
                                DetachCardPicker();
                                _activePick = null;
                            }
                        }
                        BattleRules(profession).Remove(extraRule);
                        PruneRuleIfPureDefault(id, profession);
                        RefreshExtraRules();
                        UpdateBattleState();
                        MarkChanged();
                    },
                    onBattleFlagChanged: UpdateBattleState));
            }
            extraRulesHost.IsVisible = extras.Count > 0;
        }
        RefreshExtraRules();

        addConditionRuleBtn.Click += (_, _) =>
        {
            var extra = AddExtraConditionRule(id, profession);
            if ((string?)extra["id"] is { } newId)
                _collapsedRuleIds.Remove(newId);
            RefreshExtraRules();
            UpdateBattleState();
            MarkChanged();
        };

        void ApplyRuleChanges(bool rebuildConditions = false)
        {
            var f = firstSwitch.IsChecked == true;
            var s = secondSwitch.IsChecked == true;
            var lim = bottleLimit.SelectedIndex - 1;
            var chosenMode = TimingModes[Math.Max(0, timingSelector.SelectedIndex)].Mode;
            var maxPerTurn = Math.Clamp((int)Math.Round(maxUsesPerTurnNum.Value ?? 0), 0, 9);
            if (maxUsesPerTurnNum.Value is { } mptRaw && mptRaw != maxPerTurn)
                maxUsesPerTurnNum.Value = maxPerTurn;

            bottleLimit.IsEnabled = f;
            timingSelector.IsEnabled = f || s;
            turnNum.IsVisible = chosenMode == "remaining_turn";
            turnNum.IsEnabled = (f || s) && chosenMode == "remaining_turn";
            maxUsesPerTurnNum.IsEnabled = (f || s) && chosenMode is not ("never" or "combo_only");

            if (chosenMode == "default" && f && s && lim == -1 && maxPerTurn <= 0)
            {
                var existing = FindPrimaryRule(id, profession);
                if (existing != null)
                {
                    var def = DefaultTiming(profession);
                    var defMode = (string?)def["mode"] ?? "remaining_turn";
                    existing["follow_default"] = true;
                    existing["trigger"] = defMode;
                    if (defMode == "remaining_turn") existing["turn"] = Math.Clamp((int?)def["turn"] ?? 4, 1, 99);
                    else existing.Remove("turn");
                    existing["first_battle_enabled"] = true;
                    existing["second_battle_enabled"] = true;
                    existing["first_battle_max_uses"] = -1;
                    existing.Remove("max_uses_per_turn");
                    if (rebuildConditions)
                    {
                        if (_activePick?.RuleId == (string?)existing["id"])
                        {
                            DetachCardPicker();
                            _activePick = null;
                        }
                        existing["conditions"] = new JArray();
                        ClearAdvancedFields(existing);
                    }
                    PruneRuleIfPureDefault(id, profession);
                }
            }
            else
            {
                var r = EnsurePrimaryRule(id, profession);
                if (chosenMode == "default")
                {
                    var def = DefaultTiming(profession);
                    var defMode = (string?)def["mode"] ?? "remaining_turn";
                    r["follow_default"] = true;
                    r["trigger"] = defMode;
                    if (defMode == "remaining_turn") r["turn"] = Math.Clamp((int?)def["turn"] ?? 4, 1, 99);
                    else r.Remove("turn");
                    if (rebuildConditions)
                    {
                        r["conditions"] = new JArray();
                        ClearAdvancedFields(r);
                    }
                }
                else
                {
                    r.Remove("follow_default");
                    r["trigger"] = chosenMode;
                    if (chosenMode == "remaining_turn")
                    {
                        var tv = Math.Clamp((int)Math.Round(turnNum.Value ?? 4), 1, 99);
                        if (turnNum.Value != tv) turnNum.Value = tv;
                        r["turn"] = tv;
                    }
                    else
                    {
                        r.Remove("turn");
                    }
                    if (chosenMode == "hud_condition")
                    {
                        var conds = r["conditions"] as JArray ?? (JArray)(r["conditions"] = new JArray());
                        if (rebuildConditions && conds.Count == 0)
                            conds.Add(new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 4 });
                    }
                    else if (rebuildConditions)
                    {
                        r["conditions"] = new JArray();
                        if (chosenMode is "never" or "combo_only")
                            ClearAdvancedFields(r);
                    }
                }
                r["first_battle_enabled"] = f;
                r["second_battle_enabled"] = s;
                r["first_battle_max_uses"] = lim;
                if (maxPerTurn >= 1)
                    r["max_uses_per_turn"] = maxPerTurn;
                else
                    r.Remove("max_uses_per_turn");
            }
            UpdateBattleState();
            if (rebuildConditions) RefreshConditionHost();
            MarkChanged();
        }

        firstSwitch.IsCheckedChanged += (_, _) => ApplyRuleChanges();
        secondSwitch.IsCheckedChanged += (_, _) => ApplyRuleChanges();
        bottleLimit.SelectionChanged += (_, _) => ApplyRuleChanges();
        timingSelector.SelectionChanged += (_, _) => ApplyRuleChanges(rebuildConditions: true);
        turnNum.ValueChanged += (_, _) =>
        {
            if (TimingModes[Math.Max(0, timingSelector.SelectedIndex)].Mode == "remaining_turn")
                ApplyRuleChanges();
        };
        maxUsesPerTurnNum.ValueChanged += (_, _) =>
        {
            if (maxUsesPerTurnNum.Value is not { } v) return;
            var iv = Math.Clamp((int)Math.Round(v), 0, 9);
            if (iv != v) maxUsesPerTurnNum.Value = iv;
            if (iv == ReadMaxUsesPerTurn(FindPrimaryRule(id, profession))) return;
            ApplyRuleChanges();
        };

        var rulesRow = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(58, 0, 0, 0) };
        var firstGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 14, 4) };
        firstGroup.Children.Add(firstRow);
        var firstCapLabel = new TextBlock { Text = "上限", FontSize = 12, Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(firstCapLabel, RuleFirstBattleMaxTooltip);
        firstGroup.Children.Add(firstCapLabel);
        firstGroup.Children.Add(bottleLimit);
        rulesRow.Children.Add(firstGroup);

        secondRow.Margin = new Thickness(0, 0, 16, 4);
        rulesRow.Children.Add(secondRow);

        var timingGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 14, 4) };
        timingGroup.Children.Add(new TextBlock { Text = "时机", VerticalAlignment = VerticalAlignment.Center });
        timingGroup.Children.Add(timingSelector);
        timingGroup.Children.Add(turnNum);
        rulesRow.Children.Add(timingGroup);

        var maxPerTurnGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 0, 4) };
        maxPerTurnGroup.Children.Add(new TextBlock { Text = "单回合最多", VerticalAlignment = VerticalAlignment.Center });
        maxPerTurnGroup.Children.Add(maxUsesPerTurnNum);
        maxPerTurnGroup.Children.Add(new TextBlock
        {
            Text = "瓶（0 = 不限）",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        maxPerTurnGroup.Children.Add(new TooltipBlock
        {
            Name = "max_uses_per_turn_tooltip",
            TooltipText = MaxUsesPerTurnTooltip,
            VerticalAlignment = VerticalAlignment.Center
        });
        rulesRow.Children.Add(maxPerTurnGroup);

        var ownedRow = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(58, 0, 0, 0) };
        var ownedGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 16, 4) };
        ownedGroup.Children.Add(new TextBlock { Text = "持有上限", VerticalAlignment = VerticalAlignment.Center });
        ownedGroup.Children.Add(ownedMax);
        ToolTip.SetTip(ownedGroup, "通用持有上限（1～4 瓶，不限表示不限制）；达到上限后领饮、满栏留饮、相谈购饮与中场购饮不再获取或购买该饮料。");
        ownedRow.Children.Add(ownedGroup);

        var preBattle2Group = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 16, 4) };
        preBattle2Group.Children.Add(new TextBlock { Text = "二战前上限", VerticalAlignment = VerticalAlignment.Center });
        preBattle2Group.Children.Add(preBattle2OwnedMax);
        ToolTip.SetTip(preBattle2Group, "仅在本战 1 后的中场商店购饮（本战 2 前补饮）时覆盖通用上限；0 瓶表示本战 1 前照常拿/买、中场商店不再补（例如初星黒酢在本战 2 前可设为 1 瓶）。");
        ownedRow.Children.Add(preBattle2Group);
        ownedRow.Children.Add(addConditionRuleBtn);

        cardBody.Children.Add(rulesRow);
        cardBody.Children.Add(ownedRow);
        cardBody.Children.Add(condHost);
        cardBody.Children.Add(extraRulesHost);

        return new Border
        {
            Child = cardBody,
            Tag = id,
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10)
        };
    }

    private Border BuildExtraRuleCard(
        string profession,
        HifDrinkMeta meta,
        JObject rule,
        int extraIndex,
        Action onDeleted,
        Action onBattleFlagChanged)
    {
        var ruleId = (string?)rule["id"];
        if (string.IsNullOrWhiteSpace(ruleId))
        {
            ruleId = GenerateUniqueRuleId(meta.Id, profession);
            rule["id"] = ruleId;
        }

        var container = new StackPanel { Spacing = 8 };
        var summaryText = new TextBlock
        {
            FontSize = 12,
            FontWeight = FontWeight.Medium,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        };
        summaryText[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");

        void RefreshSummary()
        {
            var desc = DescribeDrinkRule(rule);
            summaryText.Text = string.IsNullOrEmpty(desc)
                ? $"附加条件规则 {extraIndex}"
                : $"附加条件规则 {extraIndex} · {desc}";
        }
        RefreshSummary();

        var isCollapsed = _collapsedRuleIds.Contains(ruleId);
        var bodyPanel = new StackPanel { Spacing = 8, IsVisible = !isCollapsed };

        var head = new DockPanel();
        var headActions = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        var collapseBtn = new Button
        {
            Content = isCollapsed ? "展开" : "收起",
            Classes = { "Basic" },
            Padding = new Thickness(8, 2),
            MinHeight = 0,
            FontSize = 12
        };
        collapseBtn.Click += (_, _) =>
        {
            if (_collapsedRuleIds.Add(ruleId))
            {
                bodyPanel.IsVisible = false;
                collapseBtn.Content = "展开";
                if (_activePick?.RuleId == ruleId)
                    SetActivePick(null);
            }
            else
            {
                _collapsedRuleIds.Remove(ruleId);
                bodyPanel.IsVisible = true;
                collapseBtn.Content = "收起";
            }
        };
        var deleteBtn = new Button
        {
            Name = "delete_extra_rule",
            Content = "删除规则",
            Classes = { "Basic" },
            Padding = new Thickness(8, 2),
            MinHeight = 0,
            FontSize = 12
        };
        deleteBtn.Click += (_, _) => onDeleted();
        headActions.Children.Add(collapseBtn);
        headActions.Children.Add(deleteBtn);
        DockPanel.SetDock(headActions, Dock.Right);
        head.Children.Add(headActions);
        head.Children.Add(summaryText);
        container.Children.Add(head);

        var firstOn = (bool?)rule["first_battle_enabled"] ?? true;
        var secondOn = (bool?)rule["second_battle_enabled"] ?? true;
        var curTrigger = (string?)rule["trigger"] ?? "hud_condition";
        var modeChoices = ExtraRuleTimingModes.ToList();
        if (modeChoices.All(m => m.Mode != curTrigger))
        {
            var matched = TimingModes.FirstOrDefault(m => m.Mode == curTrigger);
            modeChoices.Add(string.IsNullOrEmpty(matched.Mode) ? (curTrigger, curTrigger) : matched);
        }
        var modeIdx = Math.Max(0, modeChoices.FindIndex(m => m.Mode == curTrigger));

        var firstCheck = new CheckBox
        {
            Content = "一战",
            IsChecked = firstOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        var bottleLimit = new ComboBox
        {
            Name = "extra_rule_first_battle_max_uses",
            ItemsSource = new[] { "不限量", "最多 0 瓶", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" },
            SelectedIndex = Math.Clamp(((int?)rule["first_battle_max_uses"] ?? -1) + 1, 0, 5),
            Width = 104,
            IsEnabled = firstOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(bottleLimit, RuleFirstBattleMaxTooltip);
        var secondCheck = new CheckBox
        {
            Content = "二战",
            IsChecked = secondOn,
            Margin = new Thickness(0, 0, 16, 4),
            VerticalAlignment = VerticalAlignment.Center
        };
        var triggerBox = new ComboBox
        {
            Name = "extra_rule_timing",
            ItemsSource = modeChoices.Select(m => m.Label).ToList(),
            SelectedIndex = modeIdx,
            Width = 148,
            IsEnabled = firstOn || secondOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        var turnNum = new NumericUpDown
        {
            Minimum = 1,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            Width = 86,
            Value = Math.Clamp((int?)rule["turn"] ?? 4, 1, 99),
            IsVisible = curTrigger == "remaining_turn",
            IsEnabled = (firstOn || secondOn) && curTrigger == "remaining_turn",
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(turnNum, RemainingTurnTooltip);
        var maxUsesPerTurnNum = new NumericUpDown
        {
            Name = "extra_rule_max_uses_per_turn",
            Minimum = 0,
            Maximum = 9,
            Increment = 1,
            FormatString = "0",
            ClipValueToMinMax = true,
            Width = 84,
            Value = Math.Clamp(ReadMaxUsesPerTurn(rule), 0, 9),
            IsEnabled = (firstOn || secondOn) && curTrigger is not ("never" or "combo_only"),
            VerticalAlignment = VerticalAlignment.Center
        };

        var detailHost = new ContentControl();
        void RefreshDetailHost()
        {
            var trig = (string?)rule["trigger"];
            var conds = rule["conditions"] as JArray;
            if (trig == "hud_condition" || (conds != null && conds.Count > 0) || HasAdvancedFields(rule))
            {
                detailHost.Content = BuildRuleDetailEditor(meta.Name, rule, trig, () =>
                {
                    RefreshSummary();
                    MarkChanged();
                }, framed: false, isExtraRule: true);
                detailHost.IsVisible = true;
            }
            else
            {
                if (_activePick?.RuleId == ruleId)
                {
                    DetachCardPicker();
                    _activePick = null;
                }
                detailHost.Content = null;
                detailHost.IsVisible = false;
            }
        }
        RefreshDetailHost();

        void ApplyExtraRuleChanges(bool triggerChanged = false)
        {
            var f = firstCheck.IsChecked == true;
            var s = secondCheck.IsChecked == true;
            var lim = bottleLimit.SelectedIndex - 1;
            var chosen = modeChoices[Math.Max(0, triggerBox.SelectedIndex)].Mode;
            var maxPerTurn = Math.Clamp((int)Math.Round(maxUsesPerTurnNum.Value ?? 0), 0, 9);
            if (maxUsesPerTurnNum.Value is { } mptRaw && mptRaw != maxPerTurn)
                maxUsesPerTurnNum.Value = maxPerTurn;

            bottleLimit.IsEnabled = f;
            triggerBox.IsEnabled = f || s;
            turnNum.IsVisible = chosen == "remaining_turn";
            turnNum.IsEnabled = (f || s) && chosen == "remaining_turn";
            maxUsesPerTurnNum.IsEnabled = (f || s) && chosen is not ("never" or "combo_only");

            rule.Remove("follow_default");
            rule["first_battle_enabled"] = f;
            rule["second_battle_enabled"] = s;
            rule["first_battle_max_uses"] = lim;
            rule["trigger"] = chosen;
            if (maxPerTurn >= 1)
                rule["max_uses_per_turn"] = maxPerTurn;
            else
                rule.Remove("max_uses_per_turn");

            if (chosen == "remaining_turn")
            {
                var tv = Math.Clamp((int)Math.Round(turnNum.Value ?? 4), 1, 99);
                if (turnNum.Value != tv) turnNum.Value = tv;
                rule["turn"] = tv;
            }
            else
            {
                rule.Remove("turn");
            }

            if (triggerChanged)
            {
                if (chosen == "hud_condition")
                {
                    var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
                    if (conds.Count == 0)
                        conds.Add(new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 4 });
                }
                else
                {
                    rule["conditions"] = new JArray();
                    if (chosen is "never" or "combo_only")
                        ClearAdvancedFields(rule);
                }
                RefreshDetailHost();
            }

            RefreshSummary();
            onBattleFlagChanged();
            MarkChanged();
        }

        firstCheck.IsCheckedChanged += (_, _) => ApplyExtraRuleChanges();
        secondCheck.IsCheckedChanged += (_, _) => ApplyExtraRuleChanges();
        bottleLimit.SelectionChanged += (_, _) => ApplyExtraRuleChanges();
        triggerBox.SelectionChanged += (_, _) => ApplyExtraRuleChanges(triggerChanged: true);
        turnNum.ValueChanged += (_, _) =>
        {
            if (modeChoices[Math.Max(0, triggerBox.SelectedIndex)].Mode == "remaining_turn")
                ApplyExtraRuleChanges();
        };
        maxUsesPerTurnNum.ValueChanged += (_, _) =>
        {
            if (maxUsesPerTurnNum.Value is not { } v) return;
            var iv = Math.Clamp((int)Math.Round(v), 0, 9);
            if (iv != v) maxUsesPerTurnNum.Value = iv;
            if (iv == ReadMaxUsesPerTurn(rule)) return;
            ApplyExtraRuleChanges();
        };

        var scopeRow = new WrapPanel { Orientation = Orientation.Horizontal };
        var firstGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4) };
        firstGroup.Children.Add(firstCheck);
        var extraFirstCapLabel = new TextBlock { Text = "上限", FontSize = 12, Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(extraFirstCapLabel, RuleFirstBattleMaxTooltip);
        firstGroup.Children.Add(extraFirstCapLabel);
        firstGroup.Children.Add(bottleLimit);
        scopeRow.Children.Add(firstGroup);
        scopeRow.Children.Add(secondCheck);

        var timingGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4) };
        timingGroup.Children.Add(new TextBlock { Text = "时机", VerticalAlignment = VerticalAlignment.Center });
        timingGroup.Children.Add(triggerBox);
        timingGroup.Children.Add(turnNum);
        scopeRow.Children.Add(timingGroup);

        var maxPerTurnGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 0, 4) };
        maxPerTurnGroup.Children.Add(new TextBlock { Text = "单回合最多", VerticalAlignment = VerticalAlignment.Center });
        maxPerTurnGroup.Children.Add(maxUsesPerTurnNum);
        maxPerTurnGroup.Children.Add(new TextBlock
        {
            Text = "瓶（0 = 不限）",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        maxPerTurnGroup.Children.Add(new TooltipBlock
        {
            Name = "extra_rule_max_uses_per_turn_tooltip",
            TooltipText = MaxUsesPerTurnTooltip,
            VerticalAlignment = VerticalAlignment.Center
        });
        scopeRow.Children.Add(maxPerTurnGroup);

        bodyPanel.Children.Add(scopeRow);
        bodyPanel.Children.Add(detailHost);
        container.Children.Add(bodyPanel);

        return new Border
        {
            Name = "extra_rule_card",
            Tag = ruleId,
            Child = container,
            Padding = new Thickness(10, 8),
            CornerRadius = new CornerRadius(8),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        };
    }

    private Control BuildRuleDetailEditor(string drinkName, JObject rule, string? trigger, Action onRuleMutated, bool framed, bool isExtraRule)
    {
        var ruleId = (string?)rule["id"] ?? "";
        var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
        var panel = new StackPanel { Spacing = 6 };

        panel.Children.Add(new TextBlock
        {
            Text = "战斗触发条件（全部满足时饮用）",
            FontSize = 12,
            FontWeight = FontWeight.Medium,
            Opacity = HifTheme.SecondaryOpacity
        });
        panel.Children.Add(new HifHudConditionEditor(
            conds,
            () => _profession,
            onRuleMutated,
            trigger == "hud_condition"
                ? (isExtraRule
                    ? "按战斗条件触发至少需要 1 条条件才能保存（如需停用请改为「暂停此规则」或点右上「删除规则」）。"
                    : "按战斗条件触发至少需要 1 条条件才能保存（若不自动使用请改为「不自动使用」）。")
                : "无额外战斗条件。"));

        panel.Children.Add(new Border
        {
            Height = 1,
            Background = HifTheme.LineBrush,
            Opacity = 0.65,
            Margin = new Thickness(0, 2)
        });

        var containsRow = new WrapPanel { Name = "hand_contains_row", Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var excludesRow = new WrapPanel { Name = "hand_excludes_row", Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var retrieveRow = new WrapPanel { Name = "retrieve_targets_row", Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var pickerHost = new ContentControl();

        void RenderChipRow(WrapPanel host, CardListField field, string label, string emptyText, string? tooltip)
        {
            host.Children.Clear();
            var labelGroup = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 4,
                Margin = new Thickness(0, 0, 8, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            labelGroup.Children.Add(new TextBlock
            {
                Text = label,
                FontSize = 12,
                FontWeight = FontWeight.Medium,
                VerticalAlignment = VerticalAlignment.Center
            });
            if (!string.IsNullOrEmpty(tooltip))
            {
                labelGroup.Children.Add(new TooltipBlock
                {
                    TooltipText = tooltip,
                    VerticalAlignment = VerticalAlignment.Center
                });
            }
            host.Children.Add(labelGroup);

            var ids = ReadRuleCardIds(rule, field);
            if (ids.Count == 0)
            {
                host.Children.Add(new TextBlock
                {
                    Text = emptyText,
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(0, 0, 8, 4)
                });
            }
            else
            {
                for (var i = 0; i < ids.Count; i++)
                {
                    var cardId = ids[i];
                    var idx = i;
                    var cardName = Catalog.CardName(cardId);
                    var chipInner = new StackPanel
                    {
                        Orientation = Orientation.Horizontal,
                        Spacing = 4,
                        VerticalAlignment = VerticalAlignment.Center
                    };
                    if (field == CardListField.Retrieve)
                    {
                        var orderText = new TextBlock
                        {
                            Text = $"{idx + 1}",
                            FontSize = 11,
                            FontWeight = FontWeight.SemiBold,
                            VerticalAlignment = VerticalAlignment.Center
                        };
                        orderText[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                        chipInner.Children.Add(orderText);
                    }
                    if (HifCardPicker.Icon(cardId) is { } bmp)
                        chipInner.Children.Add(new Image { Source = bmp, Width = 20, Height = 20, Stretch = Stretch.Uniform });

                    var nameBlock = new TextBlock
                    {
                        Text = cardName,
                        FontSize = 12,
                        MaxWidth = 148,
                        TextTrimming = TextTrimming.CharacterEllipsis,
                        VerticalAlignment = VerticalAlignment.Center
                    };
                    ToolTip.SetTip(nameBlock, cardName);
                    chipInner.Children.Add(nameBlock);

                    if (field == CardListField.Retrieve)
                    {
                        var upBtn = new Button
                        {
                            Content = "↑",
                            Classes = { "Basic" },
                            Padding = new Thickness(5, 1),
                            MinHeight = 0,
                            FontSize = 11,
                            IsEnabled = idx > 0
                        };
                        ToolTip.SetTip(upBtn, "上移顺位");
                        upBtn.Click += (_, _) =>
                        {
                            MoveRuleCardId(rule, field, idx, idx - 1);
                            RefreshAllChipsAndPicker();
                            onRuleMutated();
                        };
                        var downBtn = new Button
                        {
                            Content = "↓",
                            Classes = { "Basic" },
                            Padding = new Thickness(5, 1),
                            MinHeight = 0,
                            FontSize = 11,
                            IsEnabled = idx < ids.Count - 1
                        };
                        ToolTip.SetTip(downBtn, "下移顺位");
                        downBtn.Click += (_, _) =>
                        {
                            MoveRuleCardId(rule, field, idx, idx + 1);
                            RefreshAllChipsAndPicker();
                            onRuleMutated();
                        };
                        chipInner.Children.Add(upBtn);
                        chipInner.Children.Add(downBtn);
                    }

                    var removeBtn = new Button
                    {
                        Content = "×",
                        Classes = { "Basic" },
                        Padding = new Thickness(5, 1),
                        MinHeight = 0,
                        FontSize = 11
                    };
                    ToolTip.SetTip(removeBtn, "移出");
                    removeBtn.Click += (_, _) =>
                    {
                        ToggleRuleCardId(rule, field, cardId);
                        RefreshAllChipsAndPicker();
                        onRuleMutated();
                    };
                    chipInner.Children.Add(removeBtn);

                    var chip = new Border
                    {
                        Child = chipInner,
                        Padding = new Thickness(6, 2),
                        Margin = new Thickness(0, 0, 6, 4),
                        CornerRadius = new CornerRadius(6),
                        BorderBrush = HifTheme.LineBrush,
                        BorderThickness = new Thickness(1)
                    };
                    chip[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
                    host.Children.Add(chip);
                }
            }

            var isOpen = _activePick != null && _activePick.RuleId == ruleId && _activePick.Field == field;
            var toggleBtn = new Button
            {
                Content = isOpen ? "收起选卡" : "＋ 添加",
                Classes = { isOpen ? "Flat" : "Basic" },
                Padding = new Thickness(8, 2),
                MinHeight = 0,
                FontSize = 12,
                Margin = new Thickness(0, 0, 0, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            toggleBtn.Click += (_, _) => SetActivePick(isOpen ? null : new ActiveCardPick(ruleId, field));
            host.Children.Add(toggleBtn);
        }

        void RefreshChipRows()
        {
            RenderChipRow(containsRow, CardListField.HandContains, "手牌包含", "不限", HandContainsTooltip);
            RenderChipRow(excludesRow, CardListField.HandExcludes, "手牌不含", "不限", HandExcludesTooltip);
            RenderChipRow(retrieveRow, CardListField.Retrieve, "选卡目标顺位", "未指定", RetrieveTargetsTooltip);
        }

        void RefreshAllChipsAndPicker()
        {
            RefreshChipRows();
            if (_activePick != null && _activePick.RuleId == ruleId)
                _cardPicker?.RefreshTiles();
        }

        void RefreshPickerHost()
        {
            RefreshChipRows();
            if (_activePick != null && _activePick.RuleId == ruleId)
            {
                pickerHost.Content = BuildCardPickerBox(drinkName, rule, _activePick.Field, () =>
                {
                    RefreshChipRows();
                    onRuleMutated();
                });
                pickerHost.IsVisible = true;
            }
            else
            {
                pickerHost.Content = null;
                pickerHost.IsVisible = false;
            }
        }

        if (!string.IsNullOrEmpty(ruleId))
            _pickerHostRefreshers[ruleId] = RefreshPickerHost;
        RefreshPickerHost();

        panel.Children.Add(containsRow);
        panel.Children.Add(excludesRow);
        panel.Children.Add(retrieveRow);
        panel.Children.Add(pickerHost);

        var minPlayableInit = HifStrategyV2Store.IsInt(rule["min_playable_cards"], out var mpcVal) && mpcVal >= 1 ? mpcVal : 0;
        var minPlayableRow = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var minPlayableGroup = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 6,
            Margin = new Thickness(0, 0, 12, 2),
            VerticalAlignment = VerticalAlignment.Center
        };
        minPlayableGroup.Children.Add(new TextBlock
        {
            Text = "最少可出牌数",
            FontSize = 12,
            FontWeight = FontWeight.Medium,
            VerticalAlignment = VerticalAlignment.Center
        });
        var minPlayableNum = new NumericUpDown
        {
            Name = "min_playable_cards",
            Minimum = 0,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            ClipValueToMinMax = true,
            Width = 88,
            Value = minPlayableInit,
            VerticalAlignment = VerticalAlignment.Center
        };
        minPlayableNum.ValueChanged += (_, _) =>
        {
            if (minPlayableNum.Value is not { } v) return;
            var iv = Math.Clamp((int)Math.Round(v), 0, 99);
            if (iv != v) minPlayableNum.Value = iv;
            var prev = HifStrategyV2Store.IsInt(rule["min_playable_cards"], out var p) && p >= 1 ? p : 0;
            if (iv == prev) return;
            if (iv <= 0) rule.Remove("min_playable_cards");
            else rule["min_playable_cards"] = iv;
            onRuleMutated();
        };
        minPlayableGroup.Children.Add(minPlayableNum);
        minPlayableGroup.Children.Add(new TextBlock
        {
            Text = "张（0 = 不限）",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        minPlayableRow.Children.Add(minPlayableGroup);
        panel.Children.Add(minPlayableRow);

        var roomRow = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        var roomCheck = new CheckBox
        {
            Name = "make_hand_room",
            Content = new TextBlock
            {
                Text = MakeHandRoomLabel,
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap,
                VerticalAlignment = VerticalAlignment.Center
            },
            IsChecked = rule["make_hand_room"]?.Type == JTokenType.Boolean && (bool)rule["make_hand_room"]!,
            VerticalAlignment = VerticalAlignment.Center
        };
        roomCheck.IsCheckedChanged += (_, _) =>
        {
            var on = roomCheck.IsChecked == true;
            var prev = rule["make_hand_room"]?.Type == JTokenType.Boolean && (bool)rule["make_hand_room"]!;
            if (on == prev) return;
            if (on) rule["make_hand_room"] = true;
            else rule.Remove("make_hand_room");
            onRuleMutated();
        };
        roomRow.Children.Add(roomCheck);
        roomRow.Children.Add(new TooltipBlock
        {
            TooltipText = MakeHandRoomTooltip,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(4, 0, 0, 0)
        });
        panel.Children.Add(roomRow);

        if (!framed)
            return panel;

        return new Border
        {
            Child = panel,
            Padding = new Thickness(10, 8),
            CornerRadius = new CornerRadius(8),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        };
    }

    private string DescribeDrinkRule(JObject rule)
    {
        var parts = new List<string>();
        var firstOn = (bool?)rule["first_battle_enabled"] ?? true;
        var secondOn = (bool?)rule["second_battle_enabled"] ?? true;
        var firstLim = (int?)rule["first_battle_max_uses"] ?? -1;
        if (!firstOn && !secondOn) parts.Add("已停用");
        else if (!firstOn) parts.Add("仅二战");
        else if (!secondOn) parts.Add("仅一战");
        if (firstOn && firstLim >= 0) parts.Add($"一战最多 {firstLim} 瓶");

        var trigger = (string?)rule["trigger"] ?? "hud_condition";
        switch (trigger)
        {
            case "remaining_turn":
                parts.Add($"剩余回合 = {(int?)rule["turn"] ?? 4}");
                break;
            case "first_turn":
                parts.Add("每场第 1 回合");
                break;
            case "never":
                parts.Add("暂停");
                break;
            case "combo_only":
                parts.Add("仅出牌编排");
                break;
            default:
                var condSummary = HifHudConditionEditor.Summarize(rule["conditions"]);
                if (condSummary != "无条件") parts.Add(condSummary);
                break;
        }

        var contains = ReadRuleCardIds(rule, CardListField.HandContains);
        if (contains.Count > 0)
            parts.Add($"手牌包含 {SummarizeCardList(contains)}");
        var excludes = ReadRuleCardIds(rule, CardListField.HandExcludes);
        if (excludes.Count > 0)
            parts.Add($"手牌不含 {SummarizeCardList(excludes)}");
        var retrieve = ReadRuleCardIds(rule, CardListField.Retrieve);
        if (retrieve.Count > 0)
            parts.Add($"选卡 {SummarizeCardList(retrieve)}");
        if (HifStrategyV2Store.IsInt(rule["min_playable_cards"], out var mpc) && mpc >= 1)
            parts.Add($"可出牌 ≥ {mpc} 张");
        if (ReadMaxUsesPerTurn(rule) is var maxPerTurn and >= 1)
            parts.Add($"单回合最多 {maxPerTurn} 瓶");
        if (rule["make_hand_room"]?.Type == JTokenType.Boolean && (bool)rule["make_hand_room"]!)
            parts.Add("满 5 张先腾空位");
        return string.Join(" · ", parts);
    }

    private string SummarizeCardList(List<int> ids) =>
        ids.Count <= 2
            ? string.Join("、", ids.Select(Catalog.CardName))
            : $"{string.Join("、", ids.Take(2).Select(Catalog.CardName))} 等 {ids.Count} 张";

    private void RenderOtherDrinks(List<int> preferredIds)
    {
        var configured = preferredIds.ToHashSet();
        var disabledArr = DisabledIds();
        var others = Catalog.DrinksOrdered
            .Where(d => !configured.Contains(d.Id))
            .OrderBy(d => Array.IndexOf(new[] { "SSR", "SR", "R" }, d.Rarity))
            .ThenBy(d => Array.IndexOf(new[] { "free", "sense", "logic", "anomaly" }, d.Plan))
            .ThenBy(d => d.Id)
            .ToList();

        _rows.Children.Add(SectionHeader($"其他饮料（{others.Count}）",
            "按顶部默认规则处理；可「禁用」或开启「单独设置」。"));

        var grid = new HifTileGrid { Name = "others", MinTileWidth = 320 };
        foreach (var drink in others)
        {
            var id = drink.Id;
            var body = new StackPanel { Spacing = 6 };
            var head = new DockPanel { LastChildFill = true };
            if (DrinkImage(id, 36) is { } icon)
            {
                icon.Margin = new Thickness(0, 0, 8, 0);
                DockPanel.SetDock(icon, Dock.Left);
                head.Children.Add(icon);
            }
            var text = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
            text.Children.Add(new TextBlock { Text = drink.Name, TextTrimming = TextTrimming.CharacterEllipsis });
            text.Children.Add(new TextBlock { Text = $"{drink.Rarity} · {PlanName(drink.Plan)}", FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
            if (SequenceUses(_profession, id) is { } uses) text.Children.Add(uses);
            head.Children.Add(text);
            body.Children.Add(head);

            var switches = new WrapPanel { Orientation = Orientation.Horizontal };
            var (disRow, disSwitch) = LabeledSwitch("禁用", ContainsIntId(disabledArr, id));
            disRow.Margin = new Thickness(0, 0, 14, 0);
            ToolTip.SetTip(disRow, "暂停该饮料的领取、购买与自动使用");
            disSwitch.IsCheckedChanged += (_, _) =>
            {
                SetIntId(disabledArr, id, disSwitch.IsChecked == true);
                MarkChanged();
            };
            switches.Children.Add(disRow);

            var (ownRow, ownSwitch) = LabeledSwitch("单独设置", false);
            ownSwitch.IsCheckedChanged += (_, _) =>
            {
                if (ownSwitch.IsChecked != true || ContainsIntId(PreferredIds(), id)) return;
                SetIntId(disabledArr, id, false);
                PreferredIds().Add(id);
                MarkChanged();
                Dispatcher.UIThread.Post(RenderRows);
            };
            switches.Children.Add(ownRow);
            body.Children.Add(switches);

            grid.Children.Add(new Border
            {
                Child = body,
                Tag = id,
                Margin = new Thickness(0, 0, 8, 8),
                Padding = new Thickness(10, 8),
                BorderBrush = HifTheme.LineBrush,
                BorderThickness = new Thickness(1),
                CornerRadius = new CornerRadius(10)
            });
        }
        _rows.Children.Add(grid);
    }

    private TextBlock? SequenceUses(string profession, int drinkId)
    {
        if (SequenceDrinkUses?.Invoke(profession) is not { } uses || !uses.TryGetValue(drinkId, out var count) || count <= 0)
            return null;
        var text = new TextBlock { Text = $"用于出牌编排 {count} 处", FontSize = 12, Tag = "sequence-uses" };
        text[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        ToolTip.SetTip(text, "该饮料被出牌编排引用；编排用饮仍受此饮料的一/二战开关与本战 1 上限约束。");
        return text;
    }

    private static StackPanel SectionHeader(string title, string? hint = null)
    {
        var header = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            Margin = new Thickness(3, 10, 0, 2),
            VerticalAlignment = VerticalAlignment.Center
        };
        header.Children.Add(new TextBlock
        {
            Text = title,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        if (!string.IsNullOrWhiteSpace(hint))
        {
            header.Children.Add(new TooltipBlock
            {
                TooltipText = hint,
                VerticalAlignment = VerticalAlignment.Center
            });
        }
        return header;
    }

    private static (StackPanel Row, ToggleSwitch Switch) LabeledSwitch(string label, bool value)
    {
        var toggle = new ToggleSwitch { IsChecked = value, Tag = label, VerticalAlignment = VerticalAlignment.Center };
        var row = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
        row.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        row.Children.Add(toggle);
        return (row, toggle);
    }

    private ComboBox UseLimit(JObject rule, string field, Action? changed = null)
    {
        var selector = new ComboBox
        {
            Name = field,
            ItemsSource = new[] { "不限量", "最多 0 瓶", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" },
            SelectedIndex = ((int?)rule[field] ?? -1) + 1,
            Width = 110,
            VerticalAlignment = VerticalAlignment.Center
        };
        selector.SelectionChanged += (_, _) =>
        {
            if (selector.SelectedIndex < 0) return;
            rule[field] = selector.SelectedIndex - 1;
            changed?.Invoke();
            MarkChanged();
        };
        ToolTip.SetTip(selector, "本战 1 使用上限（0 瓶 = 本战 1 不喝，不影响本战 2）。");
        return selector;
    }

    private void MovePreferred(int from, int to)
    {
        var arr = PreferredIds();
        if (from < 0 || to < 0 || from >= arr.Count || to >= arr.Count || from == to) return;
        var item = arr[from].DeepClone();
        arr.RemoveAt(from);
        arr.Insert(to, item);
        MarkChanged();
        RenderRows();
    }

    private void MarkChanged()
    {
        if (_store == null) return;
        _store.MarkDirty("drinks", _profession);
        _save.IsEnabled = true;
        _status.Text = $"未保存：{_profession} 饮料配置已修改";
    }

    protected override void SaveCore()
    {
        if (!_loaded || _store == null) return;
        try
        {
            foreach (var prof in Professions)
            {
                var drinks = Drinks(prof);
                NormalizeDrinkLimits(drinks);
                NormalizeDrinkBattleRules(drinks);
            }
            _store.Save();
            _save.IsEnabled = false;
            _status.Text = $"{_profession}：饮料配置已保存；本次运行中的任务不受影响，下次重新开始任务时生效。";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store.Catalog)
                : error.Message;
            _status.Text = $"保存失败：{displayError}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifDrinkEditor");
            LoggerHelper.Error("保存 HIF 饮料配置失败", error);
        }
    }
}
