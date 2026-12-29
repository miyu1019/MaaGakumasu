using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Styling;
using Avalonia.Threading;
using MFAAvalonia.Helper;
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
    private static readonly Dictionary<int, Bitmap?> DrinkIconCache = new();
    private static readonly (string Mode, string Label)[] TimingModes =
    [
        ("default", "跟随默认"),
        ("first_turn", "每场第 1 回合"),
        ("remaining_turn", "剩余回合 ="),
        ("combo_only", "只在出牌编排中使用"),
        ("never", "不自动使用"),
        ("hud_condition", "HUD 条件触发")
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
            _status.Text = $"饮料配置加载失败：{error.Message}";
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

    private static List<int> ReadIntIds(JArray arr) =>
        arr.Where(t => HifStrategyV2Store.IsInt(t, out _)).Select(t => (int)t!).ToList();

    private static bool ContainsIntId(JArray arr, int id) =>
        arr.Any(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);

    private static void SetIntId(JArray arr, int id, bool present)
    {
        var existing = arr.FirstOrDefault(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);
        if (present && existing == null) arr.Add(id);
        else if (!present && existing != null) existing.Remove();
    }

    private JObject? FindPrimaryRule(int drinkId, string? prof = null) =>
        BattleRules(prof).OfType<JObject>().FirstOrDefault(r => HifStrategyV2Store.IsInt(r["drink_id"], out var did) && did == drinkId);

    private JObject EnsurePrimaryRule(int drinkId, string? prof = null)
    {
        var rules = BattleRules(prof);
        var existing = FindPrimaryRule(drinkId, prof);
        if (existing != null) return existing;
        var def = DefaultTiming(prof);
        var defMode = (string?)def["mode"] ?? "remaining_turn";
        var usedIds = rules.OfType<JObject>().Select(r => (string?)r["id"]).Where(s => !string.IsNullOrEmpty(s)).ToHashSet(StringComparer.Ordinal);
        var ruleId = $"dr_{drinkId}";
        var suffix = 2;
        while (usedIds.Contains(ruleId))
        {
            ruleId = $"dr_{drinkId}_{suffix}";
            suffix++;
        }
        var rule = new JObject
        {
            ["id"] = ruleId,
            ["drink_id"] = drinkId,
            ["trigger"] = defMode,
            ["conditions"] = new JArray(),
            ["retrieve_card_ids"] = new JArray()
        };
        if (defMode == "remaining_turn")
            rule["turn"] = Math.Clamp((int?)def["turn"] ?? 4, 1, 99);
        rules.Add(rule);
        return rule;
    }

    private void PruneRuleIfPureDefault(int drinkId, string profession)
    {
        var rule = FindPrimaryRule(drinkId, profession);
        if (rule == null) return;
        var firstOn = (bool?)rule["first_battle_enabled"] ?? true;
        var secondOn = (bool?)rule["second_battle_enabled"] ?? true;
        var limit = (int?)rule["first_battle_max_uses"] ?? -1;
        var conds = rule["conditions"] as JArray;
        var retrieve = rule["retrieve_card_ids"] as JArray;
        if (firstOn && secondOn && limit == -1 && (conds == null || conds.Count == 0) && (retrieve == null || retrieve.Count == 0))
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
            if (_loaded) RenderRows();
        }
    }

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("drinks");
        RenderRows();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        _status.Text = message ?? $"{_profession}：饮料配置已保存，下次培育生效。";
    }

    public override string HelpText =>
        "领取顺位\n单独设置的饮料按从上到下顺序优先领取，可独立配置本战用饮规则。\n\n" +
        "一战上限与默认时机\n限制本战一合计使用瓶数；默认时机作用于未配置或设为「跟随默认」的饮料。定时「剩 1 回合」会等待至无待兑现 +N 额外回合时触发；若需在带 +N 的伪剩 1 回合使用，请改用 HUD 条件（剩余回合 = 1 且待兑现额外回合 ≥ 1）。\n\n" +
        "保留、购买与持有上限\n「保留」在饮料栏满时优先留下；「购买」在相谈或定制后优先买入。「持有上限」限制该饮料在日常、相谈、定制与领饮中的最高持有瓶数；「二战前上限」仅在本战 1 后中场商店及二战前补充时覆盖通用上限（设为 0 瓶表示一战前照常拿/买、二战前不再补）。\n\n" +
        "HUD 条件触发\n选为「HUD 条件触发」后可内联配置条件（至少保留 1 条），全部满足时自动饮用。\n\n" +
        "禁用与单独设置\n「禁用」或双战均关会暂停领取、购买与自动饮用；打开「单独设置」会自动取消禁用并加入领取顺位。";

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

    public void RefreshRows()
    {
        if (_loaded) RenderRows();
    }

    public string? SequenceHint(string profession, int drinkId)
    {
        if (!_loaded || _store == null || !Catalog.HasDrink(drinkId)) return null;
        if (ContainsIntId(DisabledIds(profession), drinkId))
            return "已禁用，不会喝";
        var policy = FirstBattlePolicy(profession);
        var drinkRules = BattleRules(profession).OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["drink_id"], out var did) && did == drinkId)
            .ToList();
        var isPreferred = ContainsIntId(PreferredIds(profession), drinkId);
        bool first;
        bool second;
        int limit;
        if (drinkRules.Count > 0)
        {
            first = drinkRules.Any(r => (bool?)r["first_battle_enabled"] ?? true);
            second = drinkRules.Any(r => (bool?)r["second_battle_enabled"] ?? true);
            var activeLimits = drinkRules
                .Where(r => ((bool?)r["first_battle_enabled"] ?? true) || ((bool?)r["second_battle_enabled"] ?? true))
                .Select(r => (int?)r["first_battle_max_uses"] ?? -1)
                .Where(v => v >= 0)
                .ToList();
            limit = activeLimits.Count > 0 ? activeLimits.Min() : -1;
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
        ToolTip.SetTip(defaultRow, "作用于未配置或「跟随默认」的饮料；单项规则优先。定时「剩 1 回合」会等待至无待兑现 +N 额外回合时触发。");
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
            "从上到下优先领取；可设保留、购买、持有上限、一/二战开关与触发时机。"));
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
        ToolTip.SetTip(keepRow, "饮料栏满时优先保留");
        keepSwitch.IsCheckedChanged += (_, _) =>
        {
            SetIntId(keepArr, id, keepSwitch.IsChecked == true);
            MarkChanged();
        };
        topControls.Children.Add(keepRow);

        var (buyRow, buySwitch) = LabeledSwitch("购买", ContainsIntId(buyArr, id));
        buyRow.Margin = new Thickness(0, 0, 10, 2);
        ToolTip.SetTip(buyRow, "相谈或定制后优先购买");
        buySwitch.IsCheckedChanged += (_, _) =>
        {
            SetIntId(buyArr, id, buySwitch.IsChecked == true);
            MarkChanged();
        };
        topControls.Children.Add(buyRow);

        var sourceIndex = index;
        var up = new Button { Classes = { "hif-drink-button", "Basic" }, Content = "↑", Width = 32, Padding = new Thickness(4), IsEnabled = index > 0, Margin = new Thickness(0, 0, 4, 2) };
        up.Click += (_, _) => MovePreferred(sourceIndex, sourceIndex - 1);
        topControls.Children.Add(up);
        var down = new Button { Classes = { "hif-drink-button", "Basic" }, Content = "↓", Width = 32, Padding = new Thickness(4), IsEnabled = index < totalCount - 1, Margin = new Thickness(0, 0, 10, 2) };
        down.Click += (_, _) => MovePreferred(sourceIndex, sourceIndex + 1);
        topControls.Children.Add(down);

        var (ownRow, ownSwitch) = LabeledSwitch("单独设置", true);
        ownRow.Margin = new Thickness(0, 0, 0, 2);
        ToolTip.SetTip(ownRow, "关闭后移回「其他饮料」并清除单项规则");
        ownSwitch.IsCheckedChanged += (_, _) =>
        {
            if (ownSwitch.IsChecked == true) return;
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
        buySwitch.IsEnabled = firstOn || secondOn;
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
        ToolTip.SetTip(turnNum, "剩余回合精确相等时饮用；设为 1 时会等待至无待兑现 +N 额外回合时触发。");

        var (currentOwnedMax, currentPreBattle2Max) = ReadDrinkLimit(Drinks(profession), id);
        var ownedMax = new ComboBox
        {
            Name = "owned_max",
            ItemsSource = OwnedMaxChoices,
            SelectedIndex = currentOwnedMax ?? 0,
            Width = 108,
            IsEnabled = firstOn || secondOn,
            VerticalAlignment = VerticalAlignment.Center
        };
        var preBattle2OwnedMax = new ComboBox
        {
            Name = "pre_battle2_owned_max",
            ItemsSource = PreBattle2OwnedMaxChoices,
            SelectedIndex = currentPreBattle2Max is { } p2 ? p2 + 1 : 0,
            Width = 128,
            IsEnabled = firstOn || secondOn,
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

        void UpdateReserveText()
        {
            var f = firstSwitch.IsChecked == true;
            var s = secondSwitch.IsChecked == true;
            var lim = bottleLimit.SelectedIndex - 1;
            reserve.Text = s
                ? (!f || lim == 0 ? "为二战保留" : "")
                : (!f ? "两战均关闭（暂停领取与购买）" : "仅一战使用");
            reserve.IsVisible = !string.IsNullOrEmpty(reserve.Text);
        }
        UpdateReserveText();

        var condHost = new ContentControl();
        void RefreshConditionHost()
        {
            var activeRule = FindPrimaryRule(id, profession);
            var trig = (string?)activeRule?["trigger"];
            var conds = activeRule?["conditions"] as JArray;
            if (activeRule != null && (trig == "hud_condition" || (conds != null && conds.Count > 0)))
            {
                conds ??= (JArray)(activeRule["conditions"] = new JArray());
                var panel = new StackPanel { Spacing = 6, Margin = new Thickness(58, 2, 0, 0) };
                panel.Children.Add(new TextBlock
                {
                    Text = "HUD 触发条件（全部满足时饮用）",
                    FontSize = 12,
                    FontWeight = FontWeight.Medium,
                    Opacity = HifTheme.SecondaryOpacity
                });
                panel.Children.Add(new HifHudConditionEditor(
                    conds,
                    () => _profession,
                    MarkChanged,
                    trig == "hud_condition"
                        ? "HUD 条件触发至少需要 1 条条件才能保存（若不自动使用请改为「不自动使用」）。"
                        : "无额外 HUD 条件。"));
                condHost.Content = panel;
                condHost.IsVisible = true;
            }
            else
            {
                condHost.Content = null;
                condHost.IsVisible = false;
            }
        }
        RefreshConditionHost();

        void ApplyRuleChanges(bool rebuildConditions = false)
        {
            var f = firstSwitch.IsChecked == true;
            var s = secondSwitch.IsChecked == true;
            var lim = bottleLimit.SelectedIndex - 1;
            var chosenMode = TimingModes[Math.Max(0, timingSelector.SelectedIndex)].Mode;

            bottleLimit.IsEnabled = f;
            timingSelector.IsEnabled = f || s;
            turnNum.IsVisible = chosenMode == "remaining_turn";
            turnNum.IsEnabled = (f || s) && chosenMode == "remaining_turn";
            buySwitch.IsEnabled = f || s;
            ownedMax.IsEnabled = f || s;
            preBattle2OwnedMax.IsEnabled = f || s;
            UpdateReserveText();

            if (chosenMode == "default" && f && s && lim == -1)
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
                    if (rebuildConditions) existing["conditions"] = new JArray();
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
                    if (rebuildConditions) r["conditions"] = new JArray();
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
                    }
                }
                r["first_battle_enabled"] = f;
                r["second_battle_enabled"] = s;
                r["first_battle_max_uses"] = lim;
            }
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

        var rulesRow = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(58, 0, 0, 0) };
        var firstGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 14, 4) };
        firstGroup.Children.Add(firstRow);
        firstGroup.Children.Add(bottleLimit);
        rulesRow.Children.Add(firstGroup);

        secondRow.Margin = new Thickness(0, 0, 16, 4);
        rulesRow.Children.Add(secondRow);

        var timingGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 0, 4) };
        timingGroup.Children.Add(new TextBlock { Text = "时机", VerticalAlignment = VerticalAlignment.Center });
        timingGroup.Children.Add(timingSelector);
        timingGroup.Children.Add(turnNum);
        rulesRow.Children.Add(timingGroup);

        var ownedRow = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(58, 0, 0, 0) };
        var ownedGroup = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 16, 4) };
        ownedGroup.Children.Add(new TextBlock { Text = "持有上限", VerticalAlignment = VerticalAlignment.Center });
        ownedGroup.Children.Add(ownedMax);
        ToolTip.SetTip(ownedGroup, "通用持有上限（1～4 瓶，不限表示不限制）；达到上限后日常、相谈、定制与领饮不再获取或购买该饮料。");
        ownedRow.Children.Add(ownedGroup);

        var preBattle2Group = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 0, 4) };
        preBattle2Group.Children.Add(new TextBlock { Text = "二战前上限", VerticalAlignment = VerticalAlignment.Center });
        preBattle2Group.Children.Add(preBattle2OwnedMax);
        ToolTip.SetTip(preBattle2Group, "本战 1 后中场商店及二战前补充时的持有上限（覆盖通用上限；0 瓶表示一战前照常拿/买、二战前不再补，例如黑醋二战前可设为 1 瓶）。");
        ownedRow.Children.Add(preBattle2Group);

        cardBody.Children.Add(rulesRow);
        cardBody.Children.Add(ownedRow);
        cardBody.Children.Add(condHost);

        return new Border
        {
            Child = cardBody,
            Tag = id,
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10)
        };
    }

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
            ToolTip.SetTip(disRow, "本战不自动使用该饮料");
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
        return text;
    }

    private static StackPanel SectionHeader(string title, string hint)
    {
        var header = new StackPanel { Spacing = 2, Margin = new Thickness(3, 10, 0, 2) };
        header.Children.Add(new TextBlock { Text = title, FontWeight = FontWeight.SemiBold });
        header.Children.Add(new TextBlock { Text = hint, FontSize = 12, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap });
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
        ToolTip.SetTip(selector, "本战一使用上限（0 瓶 = 一战不喝，不影响二战）。");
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
                NormalizeDrinkLimits(Drinks(prof));
            _store.Save();
            _save.IsEnabled = false;
            _status.Text = $"{_profession}：饮料配置已保存，下次培育生效。";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _status.Text = $"保存失败：{error.Message}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifDrinkEditor");
            LoggerHelper.Error("保存 HIF 饮料配置失败", error);
        }
    }
}
