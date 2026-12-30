using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
using Avalonia.VisualTree;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using SukiUI.Controls;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed partial class HifPriorityPanel : HifStrategyPanel
{
    private const double OrderWidth = 26;

    private static readonly FilePickerFileType ShareFileType = new("HIF 策略分享包") { Patterns = ["*.json"] };
    private const string PreferCustomizedTooltip =
        "战斗手牌出现同名卡或从未配置卡择优时，优先打出已定制（且定制次数更高）的版本；取消勾选仅影响战斗出牌（选牌、保留、复制、进弃牌堆的定制偏好始终生效）。";
    private const string EarlyCompressionTooltip =
        "剩余回合较多时，优先打出安全再动卡（勾选「先打安全再动卡」时）与带「レッスン中1回」的安全卡进除外以减少牌堆张数（如 H.I.F応援棒 塞入的基本卡），加快核心卡循环。\n\n" +
        "作用域说明：未手动调整卡表中的「限1回卡插入位」分隔线时，按右侧范围下拉生效（仅未配置卡，或含已配置卡按保前 3 张且差值 ≤ 3 规则）；一旦移动或输入了插入位数值，将统一以分隔线为准（线以上核心卡严格优先，线以下卡表卡与未配置卡均参与，基础优先级大于未配置卡默认优先级的压底卡不会被拉起）。\n\n" +
        "会自动避开关键时机卡、高消耗体力卡、技能卡追加发动期间以及已定制「レッスン中1回の制限削除」的卡。";
    private const string EarlyCompressionScopeTooltip =
        "仅在未手动调整卡表中的「限1回卡插入位」分隔线时生效：\n" +
        "• 仅未配置卡：卡表内卡牌均按原优先级出牌，仅未配置卡在早中期提前出安全再动/限1回卡；\n" +
        "• 含已配置卡：保前 3 张核心卡优先，其余卡表内安全再动/限1回卡在优先级差 ≤ 3 时提前（大于未配置默认优先级的压底卡不拉起）。\n\n" +
        "一旦通过分隔线 ↑/↓ 或输入数值设了自定义插入位，将统一以分隔线位置为准（线以上严格优先，线以下未排除的卡表卡与未配置卡均参与），此下拉不再限制卡表卡范围。";
    private const string PrioritizeSafeExtraPlayTooltip =
        "仅提前必定追加 +1 技能卡使用次数、零资源消耗、无副作用的安全再动卡，满 5 张手牌自动防抽牌溢出，绝不越过「限1回卡插入位」以上的核心卡。";
    private const string ExcludeFromCompressionTooltip =
        "勾选后，此卡在早中期不会因「早中期优先出限1回卡」被提前打出（同时不会作为安全再动卡被提前打出），仍按基础优先级与条件规则出牌（适合保留后期爆发的限 1 回卡或再动卡）。";
    private const string EarlyCompressionDividerTooltip =
        "限1回卡插入位优先级：未单独调整时默认停在「未配置卡默认优先级」位置，按顶部范围下拉生效；点 ↑/↓ 一键移动或输入数值设为自定义插入位后，将统一以本线为准——数值更小（分隔线以上）的核心卡严格优先，分隔线及以下的循环卡与未配置卡在早中期让路给安全再动卡（开启时）与安全「レッスン中1回」卡；基础优先级大于未配置卡默认优先级的压底卡不会被提前拉起。";
    private const string UnconfiguredPolicyTooltip =
        "未列入卡表的技能卡按未配置卡默认优先级出牌，按以下三步顺序执行：\n\n" +
        "① 安全避让：先避烦恼卡、塞烦恼卡、清光资源终结卡（仅确认末回合且末动/无其他可出卡时解禁）及消耗核心资源卡（如需优先耗资源卡请加入卡表）；\n\n" +
        "② 阶段分层：选「自动分层」时按「收尾：剩余回合 ≤ N」自动切换，前期按持续效果 → 安全再动 → 本职业核心增益（含带增益行动卡）→ 品质（L/SSR > SR > R > N），收尾或全力爆发按再动 → 即时出分 → 品质；选「优先精神卡 (M)」「优先行动卡 (A)」或「按剩余回合切换」时，先过安全避让再优先所选卡种，同卡种内仍按阶段分层；\n\n" +
        "③ 定制/强化加分：同档优先已定制（需勾选「同名卡优先出定制版」）与已强化（需勾选「优先使用强化卡」）版本。";
    private const string SwapOutUpgradePolicyTooltip =
        "授业换卡时，换出强化（+）卡可让新换入的技能卡直接成为强化（+）版。可按需选择保留强化版，或在换入优先获取卡/任意卡时优先换出强化版以继承强化（换入卡已强化、不可强化，或处于相谈删卡模式时会自动回退换出未强化版以避免浪费 +）；仅在同顺位内生效，绝不会为继承强化而牺牲已定制卡或受保护卡。";
    private static readonly (string Scope, string Label)[] EarlyCompressionScopes =
    [
        ("unconfigured_only", "未设分隔线：仅未配置卡"),
        ("include_configured", "未设分隔线：含已配置卡")
    ];
    private static readonly (string Policy, string Label)[] SwapOutUpgradePolicies =
    [
        ("prefer_unupgraded", "不继承 +：优先换出未强化版"),
        ("inherit_for_preferred", "仅优先获取卡继承 +：换出强化版（其余换未强化版）"),
        ("prefer_upgraded", "全部继承 +：优先换出强化版")
    ];
    private static readonly (string Pref, string Label)[] SwapOutCardUpgradePrefs =
    [
        ("inherit", "跟随全局"),
        ("prefer_unupgraded", "优先换出未强化版"),
        ("prefer_upgraded", "优先换出强化版")
    ];
    private static readonly (string Filter, string Label)[] CustomFilterChoices =
    [
        ("any", "全部版本"),
        ("customized", "仅定制版"),
        ("uncustomized", "仅未定制版")
    ];
    private static readonly (string Policy, string Label)[] UnconfiguredPolicies =
    [
        ("default", "自动分层（推荐：前期增益，收尾出分）"),
        ("mental", "优先精神卡 (M)"),
        ("active", "优先行动卡 (A)"),
        ("remaining_turns", "按剩余回合切换")
    ];

    private readonly HifStrategyV2Store? _store;
    private readonly StackPanel _rows = new() { Spacing = 7 };
    private readonly TextBlock _status = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _copy = new() { Content = "从集中复制卡表" };
    private readonly Button _save = new() { Content = "保存优先级", IsEnabled = false };
    private readonly string _taskProfession;
    private string _profession = "集中";
    private int? _dragIndex;
    private int? _selectedCardId;
    private TextBlock? _detailSubtitle;
    private readonly StackPanel _detail = new() { Spacing = 12, Margin = new Thickness(0, 0, 8, 0) };
    private readonly ScrollViewer _detailScroll = new() { VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
    private readonly Grid _body = new() { ColumnDefinitions = new ColumnDefinitions("*,0,0") };
    private readonly WrapPanel _settings = new() { Orientation = Orientation.Horizontal };
    private readonly StackPanel _auditList = new() { Spacing = 3 };
    private readonly Border _auditBanner = new()
    {
        Name = "StrategyAuditBanner",
        Padding = new Thickness(10, 7),
        Margin = new Thickness(4, 0, 4, 2),
        CornerRadius = new CornerRadius(8),
        BorderThickness = new Thickness(1),
        Background = new SolidColorBrush(Color.FromArgb(36, 245, 158, 11)),
        BorderBrush = new SolidColorBrush(Color.FromArgb(140, 217, 119, 6)),
        IsVisible = false
    };
    private sealed record CardRuleHandPick(JObject Rule, string FieldKey);

    private readonly Dictionary<int, TextBlock> _rowBadgeBlocks = new();
    private readonly Dictionary<int, TextBlock> _rowRuleSummaryBlocks = new();
    private readonly GridSplitter _splitter = new() { Width = 8, ResizeDirection = GridResizeDirection.Columns, Background = Brushes.Transparent, IsVisible = false };
    private CardRuleHandPick? _ruleHandPick;
    private HifCardPicker? _ruleHandCardPicker;
    private Action? _refreshActiveRuleHandUi;
    private string _detailLayout = "";
    private bool _loaded;
    private bool _swapOutMode;

    public event Action? Imported;

    public event Action<bool, string>? ShareFeedback;

    public HifPriorityPanel(string? initialProfession = null, bool initialSwapOutMode = false, HifStrategyV2Store? sharedStore = null)
    {
        _taskProfession = Professions.Contains(initialProfession) ? initialProfession! : "集中";
        _profession = _taskProfession;
        _swapOutMode = initialSwapOutMode;
        UpdateModeLabels();
        BuildLayout();
        try
        {
            _store = sharedStore ?? HifStrategyV2Store.Load();
            _loaded = true;
            RenderCards();
            _status.Text = $"{_profession}：策略已加载";
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            _status.Text = $"无法加载 HIF 策略配置：{displayError}";
            _save.IsEnabled = false;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifPriorityEditor");
            LoggerHelper.Error("加载 HIF 出牌策略失败", error);
        }
    }

    private HifStrategyCatalog Catalog => _store!.Catalog;
    private JObject Battle(string? prof = null) => _store!.Battle(prof ?? _profession);
    private JObject Acquisition(string? prof = null) => _store!.Acquisition(prof ?? _profession);
    private JObject Drinks(string? prof = null) => _store!.Drinks(prof ?? _profession);
    private JArray PriorityIds(string? prof = null) => Battle(prof)["priority_card_ids"] as JArray ?? (JArray)(Battle(prof)["priority_card_ids"] = new JArray());
    private JArray NoExtraIds(string? prof = null) => Battle(prof)["no_extra_turn_card_ids"] as JArray ?? (JArray)(Battle(prof)["no_extra_turn_card_ids"] = new JArray());
    private JArray HoldIds(string? prof = null) => Battle(prof)["hold_priority_card_ids"] as JArray ?? (JArray)(Battle(prof)["hold_priority_card_ids"] = new JArray());
    private JArray CardRules(string? prof = null) => Battle(prof)["card_rules"] as JArray ?? (JArray)(Battle(prof)["card_rules"] = new JArray());
    private JArray PlaySequences(string? prof = null) => Battle(prof)["play_sequences"] as JArray ?? (JArray)(Battle(prof)["play_sequences"] = new JArray());
    private JArray PreferredCardIds(string? prof = null) => Acquisition(prof)["preferred_card_ids"] as JArray ?? (JArray)(Acquisition(prof)["preferred_card_ids"] = new JArray());
    private JArray SwapOutIds(string? prof = null) => Acquisition(prof)["swap_out_card_ids"] as JArray ?? (JArray)(Acquisition(prof)["swap_out_card_ids"] = new JArray());
    private JObject SwapOutOptions(string? prof = null) => Acquisition(prof)["swap_out_options"] as JObject ?? (JObject)(Acquisition(prof)["swap_out_options"] = new JObject());

    private static List<int> ReadIntIds(JArray arr)
    {
        var list = new List<int>(arr.Count);
        foreach (var item in arr)
            if (HifStrategyV2Store.IsInt(item, out var id))
                list.Add(id);
        return list;
    }

    private static bool ContainsIntId(JArray arr, int id) => arr.Any(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);

    private static void SetIntId(JArray arr, int id, bool present)
    {
        var existing = arr.FirstOrDefault(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);
        if (present && existing == null) arr.Add(id);
        else if (!present && existing != null) existing.Remove();
    }

    private static double ReadPriorityValue(JObject battle, int cardId, int fallbackIndex) =>
        HifStrategyV2Store.ReadPriorityValue(battle, cardId, fallbackIndex);

    private static JValue ToPriorityToken(double value)
    {
        var normalized = Math.Abs(value) <= 1e-9 ? 0.0 : value;
        var rounded = Math.Round(normalized);
        return Math.Abs(normalized - rounded) <= 1e-9
            ? new JValue((long)rounded)
            : new JValue(normalized);
    }

    private static bool HasCustomPriorityValues(JObject battle, IReadOnlyList<int> ids)
    {
        for (var i = 0; i < ids.Count; i++)
        {
            if (Math.Abs(ReadPriorityValue(battle, ids[i], i) - i) > 1e-9)
                return true;
        }
        return false;
    }

    private static JObject MaterializePriorityValues(JObject battle, IReadOnlyList<int> ids)
    {
        var map = new JObject();
        for (var i = 0; i < ids.Count; i++)
            map[ids[i].ToString(CultureInfo.InvariantCulture)] = ToPriorityToken(ReadPriorityValue(battle, ids[i], i));
        battle["priority_values"] = map;
        return map;
    }

    private static void NormalizePriorityValues(JObject battle) =>
        HifStrategyV2Store.NormalizePriorityValues(battle);

    private static string FormatPriority(double value)
    {
        var normalized = Math.Abs(value) <= 1e-9 ? 0.0 : value;
        var rounded = Math.Round(normalized);
        if (Math.Abs(normalized - rounded) <= 1e-9)
            return ((long)rounded).ToString(CultureInfo.InvariantCulture);
        return normalized.ToString("0.####", CultureInfo.InvariantCulture);
    }

    private static string DetailSubtitleText(int index, double priority) =>
        $"第 {index + 1} 位 · 基础优先级 {FormatPriority(priority)}";

    private static string CompressionDividerTitleText(double priority, bool isCustom) =>
        isCustom
            ? $"—— 限1回卡插入位（自定义优先级 {FormatPriority(priority)} · 以此线为准）——"
            : $"—— 限1回卡插入位（默认跟随未配置优先级 {FormatPriority(priority)}）——";

    private static double ReadUnknownPriority(JObject battle, string profession) =>
        HifStrategyV2Store.IsFiniteNumber(battle["unknown_priority"], out var up) && up >= 0
            ? (Math.Abs(up) <= 1e-9 ? 0.0 : up)
            : (profession == "全力" ? 8.0 : 11.0);

    private static double? ReadCompressionExplicitPriority(JObject? battle)
    {
        if (battle?["early_deck_compression"] is JObject cfg
            && HifStrategyV2Store.IsFiniteNumber(cfg["priority"], out var prio)
            && prio >= 0)
            return Math.Abs(prio) <= 1e-9 ? 0.0 : prio;
        return null;
    }

    private static double EffectiveCompressionPriority(JObject battle, string profession) =>
        ReadCompressionExplicitPriority(battle) ?? ReadUnknownPriority(battle, profession);

    private static bool ReadCompressionPrioritizeSafeExtraPlay(JObject? battle) =>
        battle?["early_deck_compression"] is JObject cfg
        && cfg["prioritize_safe_extra_play"]?.Type == JTokenType.Boolean
            ? (bool)cfg["prioritize_safe_extra_play"]!
            : true;

    private static List<int> ReadCompressionExcludeCardIds(JObject? battle)
    {
        if (battle?["early_deck_compression"] is not JObject cfg || cfg["exclude_card_ids"] is not JArray arr)
            return [];
        var result = new List<int>(arr.Count);
        var seen = new HashSet<int>();
        foreach (var item in arr)
        {
            if (HifStrategyV2Store.IsInt(item, out var id) && id > 0 && seen.Add(id))
                result.Add(id);
        }
        return result;
    }

    private static bool WriteEarlyCompression(
        JObject battle,
        bool enabled,
        int minTurns,
        string scope,
        double? priority,
        bool prioritizeSafeExtraPlay,
        IReadOnlyList<int> excludeCardIds)
    {
        if (!enabled)
            return battle.Remove("early_deck_compression");

        var nextObj = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = Math.Clamp(minTurns, HifStrategyV2Store.MinEarlyCompressionTurns, HifStrategyV2Store.MaxEarlyCompressionTurns),
            ["scope"] = HifStrategyV2Store.ValidCompressionScopes.Contains(scope) ? scope : HifStrategyV2Store.DefaultEarlyCompressionScope
        };
        if (priority is { } p && double.IsFinite(p) && p >= 0)
            nextObj["priority"] = ToPriorityToken(p);
        if (!prioritizeSafeExtraPlay)
            nextObj["prioritize_safe_extra_play"] = false;
        var cleanExcluded = excludeCardIds.Where(id => id > 0).Distinct().ToList();
        if (cleanExcluded.Count > 0)
            nextObj["exclude_card_ids"] = new JArray(cleanExcluded);

        if (battle["early_deck_compression"] is JObject existing && JToken.DeepEquals(existing, nextObj))
            return false;
        battle["early_deck_compression"] = nextObj;
        return true;
    }

    private static bool SetCompressionPriority(JObject battle, double priority)
    {
        var edc = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
        if (!edc.Enabled) return false;
        var clamped = Math.Clamp(priority, 0.0, 9999.0);
        return WriteEarlyCompression(
            battle,
            true,
            edc.MinRemainingTurns,
            edc.Scope,
            clamped,
            ReadCompressionPrioritizeSafeExtraPlay(battle),
            ReadCompressionExcludeCardIds(battle));
    }

    private static bool SetCompressionExcluded(JObject battle, int cardId, bool excluded)
    {
        var edc = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
        if (!edc.Enabled) return false;
        var ids = ReadCompressionExcludeCardIds(battle);
        var changed = excluded ? (!ids.Contains(cardId) && AddAndReturnTrue(ids, cardId)) : ids.Remove(cardId);
        if (!changed) return false;
        return WriteEarlyCompression(
            battle,
            true,
            edc.MinRemainingTurns,
            edc.Scope,
            ReadCompressionExplicitPriority(battle),
            ReadCompressionPrioritizeSafeExtraPlay(battle),
            ids);
    }

    private static bool AddAndReturnTrue(List<int> list, int value)
    {
        list.Add(value);
        return true;
    }

    private static int ComputeCompressionDividerSlot(IReadOnlyList<double> priorities, double compPriority)
    {
        for (var i = 0; i < priorities.Count; i++)
        {
            if (priorities[i] >= compPriority - 1e-9)
                return i;
        }
        return priorities.Count;
    }

    private static double MidpointBetween(double low, double high)
    {
        if (high - low >= 1.0 - 1e-9)
        {
            var stepHalf = Math.Round((low + high), MidpointRounding.AwayFromZero) / 2.0;
            if (stepHalf > low + 1e-9 && stepHalf < high - 1e-9)
                return stepHalf;
            var quarter = Math.Round((low + high) * 2.0, MidpointRounding.AwayFromZero) / 4.0;
            if (quarter > low + 1e-9 && quarter < high - 1e-9)
                return quarter;
        }
        return high;
    }

    private static double ComputeMoveCompressionUpPriority(IReadOnlyList<double> priorities, int currentSlot)
    {
        var aboveIdx = Math.Clamp(currentSlot - 1, 0, priorities.Count - 1);
        var pAbove = priorities[aboveIdx];
        for (var i = aboveIdx - 1; i >= 0; i--)
        {
            if (priorities[i] < pAbove - 1e-9)
                return Math.Clamp(MidpointBetween(priorities[i], pAbove), 0.0, 9999.0);
        }
        return Math.Clamp(pAbove, 0.0, 9999.0);
    }

    private static double ComputeMoveCompressionDownPriority(IReadOnlyList<double> priorities, int currentSlot, double unknownPriority)
    {
        var belowIdx = Math.Clamp(currentSlot, 0, priorities.Count - 1);
        var pBelow = priorities[belowIdx];
        for (var i = belowIdx + 1; i < priorities.Count; i++)
        {
            if (priorities[i] > pBelow + 1e-9)
                return Math.Clamp(MidpointBetween(pBelow, priorities[i]), 0.0, 9999.0);
        }
        var pastLast = Math.Floor(pBelow) + 1.0;
        if (unknownPriority > pBelow + 1e-9 && unknownPriority < pastLast)
            pastLast = unknownPriority;
        return Math.Clamp(pastLast, 0.0, 9999.0);
    }

    private static bool IsDescendantOf(Visual? source, Visual ancestor)
    {
        for (var current = source; current != null; current = current.GetVisualParent())
        {
            if (ReferenceEquals(current, ancestor))
                return true;
        }
        return false;
    }

    private void BuildLayout()
    {
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };
        _copy.Click += (_, _) =>
        {
            if (!_loaded || _store == null) return;
            var srcBattle = Battle("集中");
            var dstBattle = Battle();
            var srcIds = ReadIntIds(PriorityIds("集中"));
            dstBattle["priority_card_ids"] = new JArray(srcIds);
            if (srcBattle["priority_values"] is JObject srcValues)
                dstBattle["priority_values"] = srcValues.DeepClone();
            else
                dstBattle.Remove("priority_values");
            NormalizePriorityValues(dstBattle);
            var validSet = srcIds.ToHashSet();
            var rules = CardRules();
            for (var i = rules.Count - 1; i >= 0; i--)
                if (rules[i] is JObject r && (!HifStrategyV2Store.IsInt(r["card_id"], out var cid) || !validSet.Contains(cid)))
                    rules.RemoveAt(i);
            MarkChanged("battle");
            RenderCards();
        };

        var toolbar = new WrapPanel { Orientation = Orientation.Horizontal, Margin = new Thickness(0, 0, 0, 6) };
        toolbar.Children.Add(_copy);
        toolbar.Bind(IsVisibleProperty, _copy.GetObservable(IsVisibleProperty));
        root.Children.Add(toolbar);

        var scroll = new ScrollViewer { Content = _rows, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
        _body.Children.Add(scroll);
        Grid.SetColumn(_splitter, 1);
        _body.Children.Add(_splitter);
        _detailScroll.Content = _detail;
        Grid.SetColumn(_detailScroll, 2);
        _body.Children.Add(_detailScroll);
        _auditBanner.Child = _auditList;
        var main = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,*"), RowSpacing = 6 };
        main.Children.Add(_settings);
        Grid.SetRow(_auditBanner, 1);
        main.Children.Add(_auditBanner);
        Grid.SetRow(_body, 2);
        main.Children.Add(_body);
        Grid.SetRow(main, 1);
        root.Children.Add(main);

        _save.Click += (_, _) => SaveCore();
        var footer = Footer(_status, _save);
        Grid.SetRow(footer, 2);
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
            _pick = null;
            _ruleHandPick = null;
            _refreshActiveRuleHandUi = null;
            if (_loaded) RenderCards();
        }
    }

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("battle") || _store.IsSectionDirty("sequences") || _store.IsSectionDirty("swap_out");
        _pick = null;
        _ruleHandPick = null;
        _refreshActiveRuleHandUi = null;
        RenderCards();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        if (_loaded && _store != null) RenderCards();
        _status.Text = message ?? $"{_profession}：策略已保存，本次运行中的任务不受影响，下次重新开始任务时生效。";
    }

    private JObject SnapshotForExport(string profession)
    {
        var clone = (JObject)_store!.Document.DeepClone();
        if (clone["professions"]?[profession]?["battle"]?["play_sequences"] is JArray seqs)
        {
            for (var i = seqs.Count - 1; i >= 0; i--)
            {
                if (seqs[i] is JObject seq && HifPlaySequenceConfig.IsEmpty(seq))
                    seqs.RemoveAt(i);
                else if (seqs[i] is JObject validSeq)
                    HifPlaySequenceConfig.Normalize(validSeq, Catalog);
            }
        }
        return clone;
    }

    public async Task ExportProfessionAsync()
    {
        if (!_loaded || _store == null) return;
        var profession = _profession;
        try
        {
            var exportDoc = SnapshotForExport(profession);
            var dialog = new SukiWindow
            {
                Title = $"导出职业策略 - {profession}",
                Width = 540,
                Height = 390,
                MinWidth = 480,
                MinHeight = 350,
                WindowStartupLocation = WindowStartupLocation.CenterOwner
            };
            var body = new StackPanel { Spacing = 12, Margin = new Thickness(18) };
            body.Children.Add(new TextBlock
            {
                Text = $"选择要导出的 {profession} 策略模块：",
                TextWrapping = TextWrapping.Wrap
            });

            var checks = new Dictionary<string, CheckBox>(StringComparer.Ordinal);
            var previewPkg = HifPriorityShare.Export(exportDoc, profession, HifPriorityShare.AllModules, Catalog);
            foreach (var mod in HifPriorityShare.AllModules)
            {
                var required = HifPriorityShare.RequiredModules.Contains(mod);
                var cb = new CheckBox
                {
                    Content = $"{HifPriorityShare.ModuleLabel(mod)}{(required ? "（必选）" : "（可选）")}",
                    IsChecked = required,
                    IsEnabled = !required
                };
                checks[mod] = cb;
                var row = new StackPanel { Spacing = 2 };
                row.Children.Add(cb);
                row.Children.Add(new TextBlock
                {
                    Text = "    " + HifPriorityShare.SummarizeModule(previewPkg, mod, Catalog),
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    TextWrapping = TextWrapping.Wrap
                });
                body.Children.Add(row);
            }

            List<string>? confirmed = null;
            var buttons = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, Margin = new Thickness(0, 6, 0, 0) };
            var ok = new Button { Content = "选择保存位置…", Classes = { "Flat" } };
            ok.Click += (_, _) =>
            {
                confirmed = HifPriorityShare.AllModules.Where(m => checks[m].IsChecked == true).ToList();
                dialog.Close();
            };
            var cancel = new Button { Content = "取消", Classes = { "Basic" } };
            cancel.Click += (_, _) => dialog.Close();
            buttons.Children.Add(ok);
            buttons.Children.Add(cancel);
            body.Children.Add(buttons);
            dialog.Content = new ScrollViewer { Content = body };
            await dialog.ShowDialog(OwnerWindow);
            if (confirmed == null) return;

            var exported = HifPriorityShare.Export(SnapshotForExport(profession), profession, confirmed, Catalog);
            var file = await OwnerWindow.StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions
            {
                Title = $"导出 {profession} 策略",
                SuggestedFileName = $"HIF-策略v2-{profession}.json",
                DefaultExtension = "json",
                FileTypeChoices = [ShareFileType],
                ShowOverwritePrompt = true
            });
            if (file == null) return;
            using (file)
            await using (var stream = await file.OpenWriteAsync())
            {
                var bytes = new UTF8Encoding(false).GetBytes(exported.ToString(Formatting.Indented) + "\n");
                stream.SetLength(0);
                await stream.WriteAsync(bytes);
            }
            var okMsg = $"已导出 {profession} 策略（{string.Join("、", confirmed.Select(HifPriorityShare.ModuleLabel))}）";
            _status.Text = okMsg;
            ShareFeedback?.Invoke(true, okMsg);
            LoggerHelper.UserAction("导出 HIF 职业策略", $"职业={profession}, 模块={string.Join(',', confirmed)}", operation: "HifPriorityEditor");
        }
        catch (Exception error) when (IsShareError(error))
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            var errMsg = $"导出失败：{displayError}";
            _status.Text = errMsg;
            ShareFeedback?.Invoke(false, errMsg);
        }
    }

    public async Task ImportProfessionAsync()
    {
        if (!_loaded || _store == null) return;
        var profession = _profession;
        try
        {
            var files = await OwnerWindow.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = $"导入 {profession} 策略",
                AllowMultiple = false,
                FileTypeFilter = [ShareFileType]
            });
            if (files.Count == 0) return;
            string content;
            using (files[0])
            await using (var stream = await files[0].OpenReadAsync())
            using (var reader = new StreamReader(stream, Encoding.UTF8))
                content = await reader.ReadToEndAsync();

            var parsed = JObject.Parse(content, new JsonLoadSettings { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            var validated = HifPriorityShare.Validate(parsed, profession, Catalog);
            if (_profession != profession) throw new InvalidOperationException("职业已切换，请重新导入");

            var pkgModules = ((JArray)validated["modules"]!).Values<string>().OfType<string>().ToList();
            var dialog = new SukiWindow
            {
                Title = $"导入职业策略 - {profession}",
                Width = 580,
                Height = 430,
                MinWidth = 500,
                MinHeight = 360,
                WindowStartupLocation = WindowStartupLocation.CenterOwner
            };
            var body = new StackPanel { Spacing = 12, Margin = new Thickness(18) };
            body.Children.Add(new TextBlock
            {
                Text = $"检查通过，以下模块将替换 {profession} 的当前编辑（未勾选模块不变，需点顶部「保存」生效）：",
                TextWrapping = TextWrapping.Wrap
            });

            var checks = new Dictionary<string, CheckBox>(StringComparer.Ordinal);
            foreach (var mod in pkgModules)
            {
                var required = HifPriorityShare.RequiredModules.Contains(mod);
                var cb = new CheckBox
                {
                    Content = $"{HifPriorityShare.ModuleLabel(mod)}{(required ? "（必选）" : "（可选）")}",
                    IsChecked = true,
                    IsEnabled = !required
                };
                checks[mod] = cb;
                var row = new StackPanel { Spacing = 2 };
                row.Children.Add(cb);
                row.Children.Add(new TextBlock
                {
                    Text = "    " + HifPriorityShare.SummarizeModule(validated, mod, Catalog),
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    TextWrapping = TextWrapping.Wrap
                });
                body.Children.Add(row);
            }

            List<string>? confirmedModules = null;
            var buttons = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10, Margin = new Thickness(0, 6, 0, 0) };
            var apply = new Button { Content = "导入所选模块", Classes = { "Flat" } };
            apply.Click += (_, _) =>
            {
                confirmedModules = pkgModules.Where(m => checks[m].IsChecked == true).ToList();
                dialog.Close();
            };
            var cancel = new Button { Content = "取消", Classes = { "Basic" } };
            cancel.Click += (_, _) => dialog.Close();
            buttons.Children.Add(apply);
            buttons.Children.Add(cancel);
            body.Children.Add(buttons);
            dialog.Content = new ScrollViewer { Content = body };
            await dialog.ShowDialog(OwnerWindow);
            if (confirmedModules == null) return;
            ApplyImportedShare(validated, profession, confirmedModules);
        }
        catch (Exception error) when (IsShareError(error))
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            var errMsg = $"导入失败：{displayError}";
            _status.Text = errMsg;
            ShareFeedback?.Invoke(false, errMsg);
        }
    }

    private void ApplyImportedShare(JObject package, string profession, List<string> chosenModules)
    {
        if (_store == null) return;
        var merged = HifPriorityShare.Import(_store.Document, package, profession, chosenModules, Catalog);
        if (_profession != profession) throw new InvalidOperationException("职业已切换，请重新导入");
        _store.Document["professions"]![profession] = merged["professions"]![profession]!.DeepClone();
        foreach (var mod in chosenModules)
        {
            var section = mod switch
            {
                "schedule" => "schedule",
                "acquisition" => "acquisition",
                "drinks" => "drinks",
                "sequences" => "sequences",
                _ => "battle"
            };
            _store.MarkDirty(section, profession);
            if (mod == "acquisition") _store.MarkDirty("swap_out", profession);
        }
        _save.IsEnabled = true;
        _selectedCardId = null;
        _selectedSequenceId = null;
        _pick = null;
        _ruleHandPick = null;
        _refreshActiveRuleHandUi = null;
        RenderCards();
        Imported?.Invoke();
        var okMsg = $"已导入 {profession}（{string.Join("、", chosenModules.Select(HifPriorityShare.ModuleLabel))}），请点顶部「保存」生效";
        _status.Text = okMsg;
        ShareFeedback?.Invoke(true, okMsg);
        LoggerHelper.UserAction("导入 HIF 职业策略", $"职业={profession}, 模块={string.Join(',', chosenModules)}", operation: "HifPriorityEditor");
    }

    private static bool IsShareError(Exception error) => error is IOException or UnauthorizedAccessException
        or JsonException or InvalidOperationException or ArgumentException or FormatException or OverflowException or NotSupportedException;

    private void UpdateModeLabels()
    {
        Title = _sequenceMode ? "HIF 出牌编排" : _swapOutMode ? "HIF 授业优先换出卡配置" : "HIF 战斗出牌优先级配置";
    }

    public void SetMode(bool swapOutMode, bool sequenceMode = false)
    {
        if (_swapOutMode == swapOutMode && _sequenceMode == sequenceMode)
        {
            if (_loaded) RenderCards();
            return;
        }
        _swapOutMode = swapOutMode;
        _sequenceMode = sequenceMode;
        _pick = null;
        _ruleHandPick = null;
        _refreshActiveRuleHandUi = null;
        UpdateModeLabels();
        if (_loaded) RenderCards();
    }

    public override string HelpText => _sequenceMode ? SequenceHelp : (_swapOutMode
        ? "换出顺序\n按卡片顺序优先换出，数字越小越优先；空名单优先换出基本卡（无基本卡时按安全兜底换出）。\n\n" +
          "换出强化卡策略（继承 +）\n授业换卡时，换出强化（+）卡可让新换入的技能卡直接变为强化（+）版。顶部可全局选择「不继承 +：优先换出未强化版」「仅优先获取卡继承 +：换出强化版（其余换未强化版）」或「全部继承 +：优先换出强化版」，逐卡也可设置「强化偏好」（跟随全局 / 优先换出未强化版 / 优先换出强化版）。若换入卡已强化、不可强化（如无强化 LR、眠気）或处于相谈删卡模式，会自动回退换出未强化版以避免浪费 +；选择「优先换出首次换入卡」的第 1 换中转卡也会按继承 + 规则生效。强化偏好仅在同顺位内生效，绝不会为继承强化而牺牲已定制卡或受保护卡。\n\n" +
          "定制版选项\n可定制卡可按卡控制是否优先换出未定制版，及是否允许换出定制版。注意：「获取与定制」页的「换出时保护定制版」优先级高于单卡「允许换出定制版」；已开启换出保护的卡牌将始终禁止换出定制版，如需换出请先关闭换出保护。\n\n"
        : "定制版偏好与早中期限1回卡\n顶部可勾选「同名卡优先出定制版」（仅影响战斗手牌同名择优与未配置卡定制加分；选牌、保留、复制、进弃牌堆的定制偏好始终生效）与「早中期优先出限1回卡」（剩余回合达到设定值时，优先打出安全再动卡与安全的「レッスン中1回」卡进除外以加快核心卡循环）。开启后卡表会出现「限1回卡插入位」分隔线：未手动调整分隔线时按顶部范围下拉生效（仅未配置卡，或含已配置卡按保前 3 张且差值 ≤ 3 规则）；通过 ↑/↓ 或输入数值设了自定义插入位后，将统一以分隔线为准（分隔线以上核心卡严格优先，分隔线以下卡表卡与未配置卡早中期让路给安全再动卡与安全限1回卡，基础优先级大于未配置卡默认优先级的压底卡不会被拉起）；可同时勾选「先打安全再动卡」（仅提前必定追加 +1 技能卡使用次数、零资源消耗、无副作用的卡，满 5 张手牌自动防抽牌溢出），并可在单卡详情勾选「不参与早中期优先出限1回卡」保留后期爆发卡。\n\n" +
          "基础优先级\n数字越小越先打出；可直接填写数字（0~9999，支持小数、步进 0.5、同优先级及大于默认优先级），也支持拖动 ⋮⋮ 或点 ↑/↓ 调整，保存时按数值排序。\n\n" +
          "未配置卡策略\n未在卡表中的卡牌按未配置卡默认优先级排序，按三步执行：① 安全避让（先避烦恼卡、塞烦恼卡、清光资源终结卡及消耗核心资源卡，清光资源终结卡仅确认末回合且末动/无其他可出卡时解禁；如需优先耗资源卡请加入卡表）；② 阶段分层（选「自动分层（推荐：前期增益，收尾出分）」时按「收尾：剩余回合 ≤ N」自动切换，前期按持续效果 → 安全再动 → 本职业核心增益（含带增益行动卡）→ 品质，收尾或全力爆发按再动 → 即时出分 → 品质；选「优先精神卡 (M)」「优先行动卡 (A)」或「按剩余回合切换」时，先过安全避让再优先所选卡种，同卡种内仍按阶段分层）；③ 定制/强化加分（同档优先已定制与已强化版本，分别受「同名卡优先出定制版」与「优先使用强化卡」开关控制）。\n\n" +
          "条件规则与定制过滤\n单卡可设多条规则，条内条件全满足时生效；多条「满足条件才出牌」规则任一满足即可出牌，多条调优先级规则按顺序叠加生效；支持配置「手牌包含（仅可打出卡）/ 手牌不含（含不可打出卡与烦恼卡）」前提、「本场限 N 次」（按整场总打出次数计，条件满足且达上限时直接禁打）与战斗条件，可定制卡还可按「全部版本 / 仅定制版 / 仅未定制版」及限定定制项生效。\n\n" +
          "追加回合与保留\n可设定有剩余追加回合 (+N) 时不出牌；全力/強気可勾选单卡「保留页优先保留」并配合顶部「按勾选顺位保留」。\n\n") +
        "职业与保存\n各职业独立配置；修改后请点击顶部「保存」（本次运行中的任务不受影响，下次重新开始任务时生效）。";

    private void ShowDetail(bool show)
    {
        var (list, listMin, detailMin) = _sequenceMode ? (300d, 220d, 360d) : (380d, 280d, 460d);
        var layout = show ? $"{list}/{detailMin}" : "";
        if (layout != _detailLayout)
        {
            _detailLayout = layout;
            _body.ColumnDefinitions = show
                ? new ColumnDefinitions
                {
                    new ColumnDefinition(list, GridUnitType.Pixel) { MinWidth = listMin },
                    new ColumnDefinition(GridLength.Auto),
                    new ColumnDefinition(1, GridUnitType.Star) { MinWidth = detailMin }
                }
                : new ColumnDefinitions("*,0,0");
        }
        _splitter.IsVisible = show;
        _detailScroll.IsVisible = show;
        if (!show)
        {
            _detail.Children.Clear();
            _detailSubtitle = null;
        }
    }

    private void RenderCards()
    {
        if (!_loaded || _store == null) return;
        _rows.Children.Clear();
        _rowBadgeBlocks.Clear();
        _rowRuleSummaryBlocks.Clear();
        _settings.Children.Clear();
        ShowDetail(!_swapOutMode);

        var ids = ReadIntIds(PriorityIds());
        _copy.IsVisible = !_swapOutMode && !_sequenceMode && ids.Count == 0 && _profession != "集中";
        if (_sequenceMode)
        {
            RenderAuditBanner();
            RenderSequences();
            return;
        }
        if (_swapOutMode)
        {
            _auditBanner.IsVisible = false;
            RenderSwapOutSettings();
            RenderSwapOutCards();
            return;
        }
        RenderBattleSettings();
        RenderAuditBanner();
        RenderPriorityRowsOnly();
        RenderDetail(ids);
    }

    private void RenderPriorityRowsOnly()
    {
        if (!_loaded || _store == null || _swapOutMode || _sequenceMode) return;
        _rows.Children.Clear();
        _rowBadgeBlocks.Clear();
        _rowRuleSummaryBlocks.Clear();

        var ids = ReadIntIds(PriorityIds());
        if (ids.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = _profession == "集中"
                    ? "当前卡表为空（所有技能卡将按「未配置卡策略」出牌），可在「卡库」添加。"
                    : "当前卡表为空（所有技能卡将按「未配置卡策略」出牌），可在「卡库」添加或点上方「从集中复制卡表」。",
                Margin = new Thickness(8, 16, 8, 8),
                TextWrapping = TextWrapping.Wrap
            });
            _rows.Children.Add(LibraryButton(HifLibraryTarget.Priority));
            return;
        }

        if (_selectedCardId is not { } sel || !ids.Contains(sel))
            _selectedCardId = ids[0];

        var rowProfession = _profession;
        var battle = Battle(rowProfession);
        var priorities = new double[ids.Count];
        for (var i = 0; i < ids.Count; i++)
            priorities[i] = ReadPriorityValue(battle, ids[i], i);

        var edc = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
        var showDivider = edc.Enabled;
        var effectiveCompPrio = showDivider ? EffectiveCompressionPriority(battle, rowProfession) : 0.0;
        var dividerSlot = showDivider ? ComputeCompressionDividerSlot(priorities, effectiveCompPrio) : -1;

        for (var index = 0; index < ids.Count; index++)
        {
            if (showDivider && index == dividerSlot)
                _rows.Children.Add(BuildCompressionDividerRow(rowProfession, ids, priorities, effectiveCompPrio, dividerSlot));

            var cardId = ids[index];
            var cardName = Catalog.CardName(cardId);
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("28,58,*,96"), Margin = new Thickness(2) };
            var handle = new TextBlock
            {
                Text = "⋮⋮",
                FontSize = 20,
                Cursor = new Cursor(StandardCursorType.Hand),
                VerticalAlignment = VerticalAlignment.Center,
                HorizontalAlignment = HorizontalAlignment.Center
            };
            ToolTip.SetTip(handle, "拖动调整出牌顺序");
            var sourceIndex = index;
            handle.PointerPressed += (_, e) =>
            {
                if (!e.GetCurrentPoint(handle).Properties.IsLeftButtonPressed) return;
                _dragIndex = sourceIndex;
                e.Pointer.Capture(handle);
            };
            handle.PointerReleased += (_, e) =>
            {
                e.Pointer.Capture(null);
                if (_dragIndex is not { } from) return;
                _dragIndex = null;
                var y = e.GetPosition(_rows).Y;
                var cardBorders = _rows.Children.OfType<Border>().Where(item => item.Tag is int).ToList();
                var target = cardBorders.FindIndex(item => y >= item.Bounds.Top && y < item.Bounds.Bottom);
                if (target >= 0) MoveCard(from, target);
            };
            row.Children.Add(handle);

            if (CardIconControl(cardId, 50) is { } icon)
            {
                Grid.SetColumn(icon, 1);
                row.Children.Add(icon);
            }

            var label = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            label.Children.Add(new TextBlock { Text = cardName, TextWrapping = TextWrapping.Wrap });
            var semanticBadges = BuildSemanticCapsulesPanel(cardId, rowProfession);
            if (semanticBadges != null)
                label.Children.Add(semanticBadges);
            var badges = Badges(cardId);
            var badgeText = new TextBlock
            {
                Text = badges,
                FontSize = 11,
                TextWrapping = TextWrapping.Wrap,
                IsVisible = !string.IsNullOrEmpty(badges)
            };
            badgeText[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
            _rowBadgeBlocks[cardId] = badgeText;
            label.Children.Add(badgeText);
            var ruleSummary = CardRowRulesSummary(cardId);
            var ruleSummaryText = new TextBlock
            {
                Name = "CardRowRuleSummary",
                Text = ruleSummary,
                FontSize = 11,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap,
                MaxLines = 2,
                TextTrimming = TextTrimming.CharacterEllipsis,
                IsVisible = !string.IsNullOrEmpty(ruleSummary)
            };
            _rowRuleSummaryBlocks[cardId] = ruleSummaryText;
            label.Children.Add(ruleSummaryText);
            Grid.SetColumn(label, 2);
            row.Children.Add(label);

            var effectivePrio = priorities[index];
            var rank = new NumericUpDown
            {
                Minimum = 0,
                Maximum = 9999,
                Increment = 0.5m,
                ClipValueToMinMax = true,
                Value = (decimal)Math.Clamp(effectivePrio, 0.0, 9999.0),
                Width = 92,
                VerticalAlignment = VerticalAlignment.Center,
                HorizontalAlignment = HorizontalAlignment.Right,
                Tag = cardId
            };
            ToolTip.SetTip(rank, "基础优先级，数字越小越先出；保存时按数值排序");
            rank.ValueChanged += (_, _) =>
            {
                if (rank.Value is not { } value) return;
                var nextVal = Math.Clamp((double)value, 0.0, 9999.0);
                var curBattle = Battle(rowProfession);
                var currentIds = ReadIntIds(PriorityIds(rowProfession));
                var currentIdx = currentIds.IndexOf(cardId);
                if (currentIdx < 0) return;
                var prevVal = ReadPriorityValue(curBattle, cardId, currentIdx);
                if (Math.Abs(nextVal - prevVal) <= 1e-9) return;
                // 先物化整表有效优先级再改单卡，防止邻卡索引漂移；不在输入中重排避免控件失焦跳行。
                var map = MaterializePriorityValues(curBattle, currentIds);
                map[cardId.ToString(CultureInfo.InvariantCulture)] = ToPriorityToken(nextVal);
                NormalizePriorityValues(curBattle);
                if (rowProfession == _profession && cardId == _selectedCardId && _detailSubtitle != null)
                    _detailSubtitle.Text = DetailSubtitleText(currentIdx, nextVal);
                MarkProfessionChanged("battle", rowProfession);
            };
            Grid.SetColumn(rank, 3);
            row.Children.Add(rank);

            var selected = cardId == _selectedCardId;
            var border = new Border
            {
                Child = row,
                BorderThickness = new Thickness(selected ? 2 : 1),
                CornerRadius = new CornerRadius(10),
                Padding = new Thickness(6, 4),
                Cursor = new Cursor(StandardCursorType.Hand),
                Tag = cardId
            };
            if (selected)
            {
                border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                border[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor5");
            }
            else border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");

            border.PointerPressed += (_, e) =>
            {
                // 点击数字框子控件树时不得重建行，否则会立刻销毁未选中行的输入框导致丢焦点。
                if (IsDescendantOf(e.Source as Visual, handle) || IsDescendantOf(e.Source as Visual, rank) || cardId == _selectedCardId) return;
                _selectedCardId = cardId;
                _ruleHandPick = null;
                _refreshActiveRuleHandUi = null;
                Dispatcher.UIThread.Post(RenderCards);
            };
            _rows.Children.Add(border);
        }

        if (showDivider && dividerSlot >= ids.Count)
            _rows.Children.Add(BuildCompressionDividerRow(rowProfession, ids, priorities, effectiveCompPrio, dividerSlot));
    }

    private Border BuildCompressionDividerRow(
        string rowProfession,
        List<int> ids,
        double[] priorities,
        double effectiveCompPrio,
        int dividerSlot)
    {
        var initBattle = Battle(rowProfession);
        var initIsCustom = ReadCompressionExplicitPriority(initBattle) != null;

        var titleBlock = new TextBlock
        {
            Name = "EarlyCompressionDividerTitle",
            Text = CompressionDividerTitleText(effectiveCompPrio, initIsCustom),
            FontSize = 12,
            FontWeight = FontWeight.SemiBold,
            TextWrapping = TextWrapping.Wrap
        };
        titleBlock[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");

        var upBtn = new Button
        {
            Name = "MoveCompressionDividerUpButton",
            Content = "↑ 上移",
            Classes = { "Basic" },
            Padding = new Thickness(8, 2),
            MinHeight = 0,
            IsEnabled = dividerSlot > 0,
            Margin = new Thickness(0, 0, 6, 0),
            VerticalAlignment = VerticalAlignment.Center
        };

        var downBtn = new Button
        {
            Name = "MoveCompressionDividerDownButton",
            Content = "↓ 下移",
            Classes = { "Basic" },
            Padding = new Thickness(8, 2),
            MinHeight = 0,
            IsEnabled = dividerSlot < ids.Count,
            Margin = new Thickness(0, 0, 8, 0),
            VerticalAlignment = VerticalAlignment.Center
        };

        var prioInput = new NumericUpDown
        {
            Name = "EarlyCompressionPriorityInput",
            Minimum = 0,
            Maximum = 9999,
            Increment = 0.5m,
            ClipValueToMinMax = true,
            Value = (decimal)Math.Clamp(effectiveCompPrio, 0.0, 9999.0),
            Width = 92,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(prioInput, "自定义限1回卡插入位优先级（支持小数，步进 0.5）；修改后将统一以本线位置划分，不再受顶部范围下拉限制。");

        var tipBlock = new TooltipBlock
        {
            Name = "EarlyCompressionDividerTooltip",
            TooltipText = EarlyCompressionDividerTooltip,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(4, 0, 0, 0)
        };

        double[] CurrentPriorities(JObject curBattle, out List<int> curIds)
        {
            curIds = ReadIntIds(PriorityIds(rowProfession));
            var arr = new double[curIds.Count];
            for (var i = 0; i < curIds.Count; i++)
                arr[i] = ReadPriorityValue(curBattle, curIds[i], i);
            return arr;
        }

        upBtn.Click += (_, _) =>
        {
            var curBattle = Battle(rowProfession);
            var curPrios = CurrentPriorities(curBattle, out var curIds);
            if (curIds.Count == 0) return;
            var curSlot = ComputeCompressionDividerSlot(curPrios, EffectiveCompressionPriority(curBattle, rowProfession));
            if (curSlot <= 0) return;
            var nextPrio = ComputeMoveCompressionUpPriority(curPrios, curSlot);
            if (SetCompressionPriority(curBattle, nextPrio))
                MarkProfessionChanged("battle", rowProfession);
            RenderPriorityRowsOnly();
        };

        downBtn.Click += (_, _) =>
        {
            var curBattle = Battle(rowProfession);
            var curPrios = CurrentPriorities(curBattle, out var curIds);
            if (curIds.Count == 0) return;
            var curSlot = ComputeCompressionDividerSlot(curPrios, EffectiveCompressionPriority(curBattle, rowProfession));
            if (curSlot >= curIds.Count) return;
            var nextPrio = ComputeMoveCompressionDownPriority(curPrios, curSlot, ReadUnknownPriority(curBattle, rowProfession));
            if (SetCompressionPriority(curBattle, nextPrio))
                MarkProfessionChanged("battle", rowProfession);
            RenderPriorityRowsOnly();
        };

        prioInput.ValueChanged += (_, _) =>
        {
            if (prioInput.Value is not { } value) return;
            var curBattle = Battle(rowProfession);
            var nextVal = Math.Clamp((double)value, 0.0, 9999.0);
            var prevVal = EffectiveCompressionPriority(curBattle, rowProfession);
            if (ReadCompressionExplicitPriority(curBattle) is { } && Math.Abs(nextVal - prevVal) <= 1e-9)
                return;
            if (SetCompressionPriority(curBattle, nextVal))
                MarkProfessionChanged("battle", rowProfession);
            var isCustomNow = ReadCompressionExplicitPriority(curBattle) != null;
            titleBlock.Text = CompressionDividerTitleText(nextVal, isCustomNow);
            var curPrios = CurrentPriorities(curBattle, out var curIds);
            var nextSlot = ComputeCompressionDividerSlot(curPrios, nextVal);
            upBtn.IsEnabled = nextSlot > 0;
            downBtn.IsEnabled = nextSlot < curIds.Count;
        };

        prioInput.LostFocus += (_, _) =>
        {
            if (rowProfession != _profession) return;
            var curBattle = Battle(rowProfession);
            if (!HifStrategyV2Store.EffectiveEarlyDeckCompression(curBattle).Enabled) return;
            var curPrios = CurrentPriorities(curBattle, out _);
            var expectedSlot = ComputeCompressionDividerSlot(curPrios, EffectiveCompressionPriority(curBattle, rowProfession));
            if (expectedSlot != dividerSlot)
                RenderPriorityRowsOnly();
        };

        var controlsRow = new WrapPanel
        {
            Orientation = Orientation.Horizontal,
            VerticalAlignment = VerticalAlignment.Center
        };
        controlsRow.Children.Add(upBtn);
        controlsRow.Children.Add(downBtn);
        controlsRow.Children.Add(prioInput);
        controlsRow.Children.Add(tipBlock);

        var content = new StackPanel { Spacing = 4 };
        content.Children.Add(titleBlock);
        content.Children.Add(controlsRow);

        return new Border
        {
            Name = "EarlyCompressionDividerRow",
            Tag = "early-compression-divider",
            Child = content,
            Padding = new Thickness(10, 6),
            Margin = new Thickness(0, 2),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1.5),
            Background = new SolidColorBrush(Color.FromArgb(28, 14, 165, 233)),
            BorderBrush = new SolidColorBrush(Color.FromArgb(145, 2, 132, 199))
        };
    }

    private string Badges(int cardId)
    {
        var marks = new List<string>();
        var cardRules = CardRules().OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId)
            .ToList();
        if (cardRules.Count > 0) marks.Add($"条件规则 {cardRules.Count}");
        if (cardRules.Any(HasCustomRuleFilter)) marks.Add("定制规则");
        if (ContainsIntId(NoExtraIds(), cardId)) marks.Add("禁追加回合");
        if (HifStrategyV2Store.EffectiveEarlyDeckCompression(Battle()).Enabled
            && ReadCompressionExcludeCardIds(Battle()).Contains(cardId))
            marks.Add("不提前出限1回");
        if (HifPlaySequenceConfig.FindBySource(PlaySequences(), cardId) is { } seq && !HifPlaySequenceConfig.IsEmpty(seq)) marks.Add("出牌编排");
        if (_profession is "全力" or "強気" && ContainsIntId(HoldIds(), cardId)) marks.Add("优先保留");
        return string.Join(" · ", marks);
    }

    private static bool HasCustomRuleFilter(JObject rule) =>
        (rule["custom_filter"]?.Type == JTokenType.String && (string)rule["custom_filter"]! is "customized" or "uncustomized")
        || (HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mcc) && mcc is >= 1 and <= 3)
        || rule["custom_option_ids"] is JArray { Count: > 0 };

    private void RefreshRowBadges(int cardId)
    {
        if (_rowBadgeBlocks.TryGetValue(cardId, out var block))
        {
            var text = Badges(cardId);
            block.Text = text;
            block.IsVisible = !string.IsNullOrEmpty(text);
        }
        if (_rowRuleSummaryBlocks.TryGetValue(cardId, out var summaryBlock))
        {
            var summary = CardRowRulesSummary(cardId);
            summaryBlock.Text = summary;
            summaryBlock.IsVisible = !string.IsNullOrEmpty(summary);
        }
    }

    private static List<int> ReadRuleCardIds(JObject rule, string fieldKey)
    {
        if (rule[fieldKey] is not JArray arr) return [];
        var list = new List<int>(arr.Count);
        foreach (var item in arr)
            if (HifStrategyV2Store.IsInt(item, out var id) && id > 0 && !list.Contains(id))
                list.Add(id);
        return list;
    }

    private static void ToggleRuleHandCard(JObject rule, string fieldKey, int targetCardId)
    {
        var ids = ReadRuleCardIds(rule, fieldKey);
        if (!ids.Remove(targetCardId))
            ids.Add(targetCardId);
        if (ids.Count == 0)
            rule.Remove(fieldKey);
        else
            rule[fieldKey] = new JArray(ids);
    }

    private string FormatCardListCompact(IReadOnlyList<int> ids) => ids.Count switch
    {
        0 => "",
        1 => Catalog.CardName(ids[0]),
        2 => $"{Catalog.CardName(ids[0])}、{Catalog.CardName(ids[1])}",
        _ => $"{Catalog.CardName(ids[0])} 等 {ids.Count} 张"
    };

    private string CardRowRulesSummary(int cardId)
    {
        var cardRules = CardRules().OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId)
            .ToList();
        if (cardRules.Count == 0) return "";
        var first = CompactCardRuleSummary(cardRules[0]);
        return cardRules.Count > 1 ? $"{first}（+{cardRules.Count - 1} 条）" : first;
    }

    private string CompactCardRuleSummary(JObject rule)
    {
        var premises = new List<string>();
        var cf = (string?)rule["custom_filter"];
        if (cf == "customized") premises.Add("仅定制");
        else if (cf == "uncustomized") premises.Add("仅未定制");
        if (HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mcc) && mcc is >= 1 and <= 3)
            premises.Add($"定制≥{mcc}项");
        if (rule["custom_option_ids"] is JArray { Count: > 0 } optArr)
        {
            var optIds = ReadIntIds(optArr);
            if (optIds.Count > 0)
            {
                var names = new List<string>();
                if (_store != null && HifStrategyV2Store.IsInt(rule["card_id"], out var cid)
                    && Catalog.CustomOptionsByCardId.TryGetValue(cid, out var catalogOpts))
                {
                    var nameById = catalogOpts.ToDictionary(o => o.Id, o => o.Name);
                    foreach (var oid in optIds)
                        if (nameById.TryGetValue(oid, out var optName)) names.Add(optName);
                }
                premises.Add(names.Count == 1
                    ? $"定制项={names[0]}"
                    : $"限定定制项 {optIds.Count} 项");
            }
        }
        var handContains = ReadRuleCardIds(rule, "hand_contains_card_ids");
        if (handContains.Count > 0)
            premises.Add($"含 {FormatCardListCompact(handContains)}");
        var handExcludes = ReadRuleCardIds(rule, "hand_excludes_card_ids");
        if (handExcludes.Count > 0)
            premises.Add($"不含 {FormatCardListCompact(handExcludes)}");
        var hudText = HifHudConditionEditor.Summarize(rule["conditions"]);
        if (hudText != "无条件")
            premises.Add(hudText.Replace("左侧状态 · ", "", StringComparison.Ordinal).Replace(" 且 ", " · ", StringComparison.Ordinal));

        var actions = new List<string>();
        var explicitGate = rule["gate"]?.Type == JTokenType.Boolean ? (bool?)rule["gate"] : null;
        var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
        var hasBoost = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) && Math.Abs(bv) > 1e-9;
        if (explicitGate == true || (explicitGate == null && !hasOverride && !hasBoost))
            actions.Add("条件才出");
        if (hasOverride)
            actions.Add($"指定优先级={rule["priority_override"]}");
        if (hasBoost)
            actions.Add(bv > 0 ? $"提前 +{bv:0.#}" : $"延后 {Math.Abs(bv):0.#}");
        else if (explicitGate == false && !hasOverride)
            actions.Add("提前 +0");
        if (HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var mu) && mu >= 1)
            actions.Add($"本场限 {mu} 次");

        if (premises.Count > 0 && actions.Count > 0)
            return $"{string.Join(" · ", premises)} → {string.Join(" · ", actions)}";
        return actions.Count > 0 ? string.Join(" · ", actions) : string.Join(" · ", premises);
    }

    private HashSet<int> PlannedCustomizationOptionIds(int cardId, string profession)
    {
        var result = new HashSet<int>();
        if (Acquisition(profession)["customizations"] is not JArray custs) return result;
        foreach (var entry in custs.OfType<JObject>())
        {
            if (!HifStrategyV2Store.IsInt(entry["card_id"], out var cid) || cid != cardId) continue;
            var (targets, errors) = Catalog.ResolveCustomOptions(cardId, entry["options"]);
            if (errors.Count == 0)
            {
                foreach (var optId in targets.Keys)
                    result.Add(optId);
            }
        }
        return result;
    }

    private WrapPanel? BuildSemanticCapsulesPanel(int cardId, string profession)
    {
        if (!Catalog.Semantics.IsAvailable) return null;
        var plannedOpts = PlannedCustomizationOptionIds(cardId, profession);
        var tags = Catalog.Semantics.GetSemanticBadges(cardId, plannedOpts);
        if (tags.Count == 0) return null;

        var panel = new WrapPanel { Name = "SemanticBadgesPanel", Orientation = Orientation.Horizontal };
        foreach (var tag in tags.Take(4))
        {
            var (bg, border) = tag switch
            {
                "L卡不追加发动" or "体力消费" => (Color.FromArgb(30, 245, 158, 11), Color.FromArgb(110, 217, 119, 6)),
                "使用数+1" or "限1回" => (Color.FromArgb(28, 14, 165, 233), Color.FromArgb(105, 2, 132, 199)),
                _ => (Color.FromArgb(26, 99, 102, 241), Color.FromArgb(85, 99, 102, 241))
            };
            var pill = new Border
            {
                CornerRadius = new CornerRadius(4),
                Padding = new Thickness(5, 1),
                Margin = new Thickness(0, 1, 4, 1),
                BorderThickness = new Thickness(1),
                Background = new SolidColorBrush(bg),
                BorderBrush = new SolidColorBrush(border),
                Child = new TextBlock { Text = tag, FontSize = 10 }
            };
            var tip = tag switch
            {
                "使用数+1" => "技能卡使用数追加 +1",
                "限1回" => "レッスン中1回，打出后进入除外",
                "L卡不追加发动" => "L 稀有度卡不会触发「技能卡追加发动」",
                "体力消费" => "无视元气，直接消耗体力",
                "回合+1" => "获得追加回合",
                "保留" => "含保留效果（自身进入保留区，或选择手牌保留）",
                "悠闲" => "悠闲（のんびり）",
                _ => null
            };
            if (tip != null) ToolTip.SetTip(pill, tip);
            panel.Children.Add(pill);
        }
        return panel;
    }

    private static bool IsGateRule(JObject rule)
    {
        if (rule["gate"]?.Type == JTokenType.Boolean)
            return (bool)rule["gate"]!;
        var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
        var hasBoost = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) && Math.Abs(bv) > 1e-9;
        return !hasOverride && !hasBoost;
    }

    private static bool HasFinalTurnCondition(JArray? conditions)
    {
        if (conditions == null) return false;
        foreach (var cond in conditions.OfType<JObject>())
        {
            var metric = (string?)cond["metric"];
            var op = (string?)cond["op"];
            if (metric == "remaining_turns" && HifStrategyV2Store.IsInt(cond["value"], out var rval))
            {
                if ((op == "==" && rval == 1) || (op == "<=" && rval <= 2) || (op == "<" && rval <= 2))
                    return true;
            }
            else if (metric == "turns_until_last_main_attr" && HifStrategyV2Store.IsInt(cond["value"], out var tval))
            {
                if ((op is "==" or "<=" && tval <= 1) || (op == "<" && tval <= 2))
                    return true;
            }
        }
        return false;
    }

    public IReadOnlyList<string> ComputeAuditWarnings(string? profession = null) =>
        ComputeAuditWarningsCore(profession ?? _profession, sequenceOnly: false);

    private IReadOnlyList<string> ComputeAuditWarningsCore(string prof, bool sequenceOnly)
    {
        var warnings = new List<string>();
        if (!_loaded || _store == null) return warnings;
        var seen = new HashSet<string>(StringComparer.Ordinal);
        void AddWarning(string message)
        {
            if (seen.Add(message)) warnings.Add(message);
        }

        bool IsLegendDoubleImmune(int cid) =>
            (Catalog.Semantics.TryGetCard(cid, out var sem) && sem.Traits.LegendDoubleImmune)
            || (Catalog.CardsById.TryGetValue(cid, out var meta) && string.Equals(meta.Rarity, "L", StringComparison.OrdinalIgnoreCase));

        bool IsDoubleNextCard(int cid) =>
            (Catalog.Semantics.TryGetCard(cid, out var sem) && sem.Traits.DoubleNextCard)
            || cid == 163;

        bool IsDoubleEffectDrink(int did) =>
            did == 25 || (Catalog.DrinksById.TryGetValue(did, out var dm)
                && dm.Actions.Contains("doubleCardEffectCards", StringComparison.Ordinal));

        bool IsRemovesLimitOption(int optId) =>
            (Catalog.Semantics.TryGetCustomization(optId, out var cSem) && cSem.Traits.RemovesLimit)
            || optId == 37;

        foreach (var seq in PlaySequences(prof).OfType<JObject>())
        {
            var srcId = HifPlaySequenceConfig.SourceCardId(seq);
            if (srcId <= 0) continue;
            var targets = HifPlaySequenceConfig.Targets(seq);
            if (IsDoubleNextCard(srcId))
            {
                foreach (var tid in targets)
                {
                    if (IsLegendDoubleImmune(tid))
                        AddWarning($"出牌编排「{Catalog.CardName(srcId)} → {Catalog.CardName(tid)}」的后续卡为 L 卡，不会触发「技能卡追加发动」，建议改用非 L 卡作为后续卡。");
                }
            }
            if (IsLegendDoubleImmune(srcId) && ReadIntIds(HifPlaySequenceConfig.Slot(seq, "before")).Any(IsDoubleEffectDrink))
                AddWarning($"「{Catalog.CardName(srcId)}」为 L 卡，不会触发「技能卡追加发动」，前置饮用追加发动类饮料可能浪费效果。");
            foreach (var tid in targets)
            {
                if (IsLegendDoubleImmune(tid) && ReadIntIds(HifPlaySequenceConfig.Slot(seq, "before", tid)).Any(IsDoubleEffectDrink))
                    AddWarning($"「{Catalog.CardName(tid)}」为 L 卡，不会触发「技能卡追加发动」，后续卡前置饮用追加发动类饮料可能浪费效果。");
            }
        }

        if (!sequenceOnly && Drinks(prof)["battle_rules"] is JArray drinkRules)
        {
            var disabledDrinkIds = Drinks(prof)["disabled_drink_ids"] is JArray disArr
                ? ReadIntIds(disArr).ToHashSet()
                : new HashSet<int>();
            foreach (var rule in drinkRules.OfType<JObject>())
            {
                if (!HifStrategyV2Store.IsInt(rule["drink_id"], out var did)) continue;
                if (disabledDrinkIds.Contains(did)) continue;
                var isBoostExtract = did == 12 || string.Equals(Catalog.DrinkName(did), "ブーストエキス", StringComparison.Ordinal);
                if (!isBoostExtract) continue;
                var trigger = (string?)rule["trigger"];
                if (trigger is "never" or "combo_only") continue;
                var atRem1 = trigger == "remaining_turn" && HifStrategyV2Store.IsInt(rule["turn"], out var tv) && tv == 1;
                if (!atRem1 && rule["conditions"] is JArray dConds)
                {
                    atRem1 = dConds.OfType<JObject>().Any(c =>
                        (string?)c["metric"] == "remaining_turns"
                        && (string?)c["op"] is "==" or "<="
                        && HifStrategyV2Store.IsInt(c["value"], out var cv) && cv <= 1);
                }
                if (atRem1)
                    AddWarning("饮料「ブーストエキス」持续 3 回合，当前触发时机位于剩余回合 ≤ 1 会浪费 2 回合效果，建议提前至剩余回合 3–4。");
            }
        }

        if (!sequenceOnly)
        {
            foreach (var rule in CardRules(prof).OfType<JObject>())
            {
                if (!HifStrategyV2Store.IsInt(rule["card_id"], out var cid) || !Catalog.HasCard(cid)) continue;
                var cardName = Catalog.CardName(cid);
                var cf = (string?)rule["custom_filter"] ?? "any";
                var ruleOptIds = rule["custom_option_ids"] is JArray optArr ? ReadIntIds(optArr) : [];
                var hasMinCount = HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mcc) && mcc >= 1;
                if (cf == "uncustomized" && (hasMinCount || ruleOptIds.Count > 0))
                    AddWarning($"「{cardName}」的条件规则同时选择了「仅未定制版」与「限定定制项 / 最少定制数」条件，该规则不会生效。");
                if (HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var mu) && mu == 1)
                {
                    var plannedOpts = PlannedCustomizationOptionIds(cid, prof);
                    if (plannedOpts.Any(IsRemovesLimitOption) || ruleOptIds.Any(IsRemovesLimitOption))
                        AddWarning($"「{cardName}」已在「获取与定制」规划或在此规则限定了「レッスン中1回の制限削除」定制，条件规则仍设置为本场限 1 次，请确认是否符合预期。");
                }
            }
        }

        var rulesByCard = CardRules(prof).OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["card_id"], out _))
            .GroupBy(r => (int)r["card_id"]!)
            .ToDictionary(g => g.Key, g => g.ToList());
        var checkedWipeCards = new HashSet<int>();
        var seqTargetIds = PlaySequences(prof).OfType<JObject>().SelectMany(HifPlaySequenceConfig.Targets);
        var candidateIds = sequenceOnly
            ? PlaySequences(prof).OfType<JObject>().Select(HifPlaySequenceConfig.SourceCardId).Where(id => id > 0).Concat(seqTargetIds)
            : ReadIntIds(PriorityIds(prof)).Concat(seqTargetIds);
        foreach (var cid in candidateIds)
        {
            if (!checkedWipeCards.Add(cid)) continue;
            var hasSem = Catalog.Semantics.TryGetCard(cid, out var sem);
            var consumesAllGenki = (hasSem && sem.Traits.ConsumesAllGenki) || cid == 153;
            var consumesAllResource = (hasSem && (sem.Traits.ConsumesAllResource || sem.Traits.ConsumesAllGenki))
                || cid is 153 or 619 or 787;
            if (!consumesAllResource) continue;
            var hasFinalTurnGate = rulesByCard.TryGetValue(cid, out var list)
                && list.Any(r => IsGateRule(r) && HasFinalTurnCondition(r["conditions"] as JArray));
            if (!hasFinalTurnGate)
            {
                var effectText = consumesAllGenki
                    ? "消耗全部元气"
                    : cid == 619
                        ? "消耗全部好调"
                        : cid == 787
                            ? "消耗全部体力"
                            : "消耗全部关键数值或体力";
                AddWarning($"「{Catalog.CardName(cid)}」使用后会{effectText}，建议添加仅在末回合使用的条件（如剩余回合 ≤ 1 或距末次主属性回合 = 0）。");
            }
        }

        return warnings;
    }

    private void RenderAuditBanner()
    {
        _auditList.Children.Clear();
        if (!_loaded || _store == null || _swapOutMode)
        {
            _auditBanner.IsVisible = false;
            return;
        }
        var warnings = ComputeAuditWarningsCore(_profession, sequenceOnly: _sequenceMode);
        if (warnings.Count == 0)
        {
            _auditBanner.IsVisible = false;
            return;
        }
        _auditList.Children.Add(new TextBlock
        {
            Text = $"配置提示（{warnings.Count} 条，仅提醒不阻止保存）",
            FontWeight = FontWeight.SemiBold,
            FontSize = 12
        });
        foreach (var msg in warnings)
        {
            _auditList.Children.Add(new TextBlock
            {
                Text = "• " + msg,
                FontSize = 12,
                TextWrapping = TextWrapping.Wrap
            });
        }
        _auditBanner.IsVisible = true;
    }

    private void RenderDetail(List<int> ids)
    {
        _detail.Children.Clear();
        _detailSubtitle = null;
        if (_selectedCardId is not { } cardId)
        {
            _detail.Children.Add(new TextBlock
            {
                Text = "在左侧选择一张卡编辑规则与编排。",
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
            return;
        }
        var index = ids.IndexOf(cardId);
        if (index < 0) return;
        var cardName = Catalog.CardName(cardId);
        var profession = _profession;
        var effectivePrio = ReadPriorityValue(Battle(profession), cardId, index);

        var identity = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, Margin = new Thickness(0, 0, 16, 6) };
        if (CardIconControl(cardId, 60) is { } icon) identity.Children.Add(icon);
        var title = new StackPanel { Spacing = 3, VerticalAlignment = VerticalAlignment.Center, MaxWidth = 320 };
        title.Children.Add(new TextBlock { Text = cardName, FontSize = 16, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        _detailSubtitle = new TextBlock
        {
            Text = DetailSubtitleText(index, effectivePrio),
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        };
        title.Children.Add(_detailSubtitle);
        identity.Children.Add(title);

        var actions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 0, 6) };
        var up = new Button { Content = "↑ 上移", Classes = { "Basic" }, IsEnabled = index > 0, Margin = new Thickness(0, 0, 6, 0) };
        up.Click += (_, _) => MoveCard(index, index - 1);
        var down = new Button { Content = "↓ 下移", Classes = { "Basic" }, IsEnabled = index < ids.Count - 1, Margin = new Thickness(0, 0, 6, 0) };
        down.Click += (_, _) => MoveCard(index, index + 1);
        var remove = new Button { Content = "从卡表移出", Classes = { "Basic" }, Margin = new Thickness(0, 0, 6, 0) };
        ToolTip.SetTip(remove, "移出卡表并清除该卡的条件规则、禁追加回合、保留优先与限1回排除设置（不影响出牌编排）。");
        remove.Click += (_, _) =>
        {
            SetInList(HifLibraryTarget.Priority, cardId, false);
            _selectedCardId = null;
            _ruleHandPick = null;
            _refreshActiveRuleHandUi = null;
            RenderCards();
        };
        actions.Children.Add(up);
        actions.Children.Add(down);
        actions.Children.Add(remove);

        var header = new WrapPanel { Orientation = Orientation.Horizontal };
        header.Children.Add(identity);
        header.Children.Add(actions);
        _detail.Children.Add(header);

        var flagRow = new WrapPanel { Orientation = Orientation.Horizontal };
        var noExtra = new CheckBox
        {
            Content = "有追加回合 (+N) 时不使用",
            IsChecked = ContainsIntId(NoExtraIds(), cardId),
            Margin = new Thickness(0, 0, 18, 4)
        };
        ToolTip.SetTip(noExtra, "有剩余追加回合 (+N) 或未确认到追加回合状态时暂不出此卡。");
        noExtra.IsCheckedChanged += (_, _) =>
        {
            SetIntId(NoExtraIds(), cardId, noExtra.IsChecked == true);
            MarkChanged("battle");
            RenderCards();
        };
        flagRow.Children.Add(noExtra);

        if (profession is "全力" or "強気")
        {
            var hold = new CheckBox
            {
                Content = "保留页优先保留",
                IsChecked = ContainsIntId(HoldIds(), cardId),
                Margin = new Thickness(0, 0, 12, 4)
            };
            ToolTip.SetTip(hold, "勾选后加入优先保留名单（按勾选先后顺序记录，非卡表出牌优先级顺序）；配合顶部「按勾选顺位保留」决定按顺位择优或扫到即选。");
            hold.IsCheckedChanged += (_, _) =>
            {
                SetIntId(HoldIds(), cardId, hold.IsChecked == true);
                MarkChanged("battle");
                RenderCards();
            };
            flagRow.Children.Add(hold);
        }

        var detailEdc = HifStrategyV2Store.EffectiveEarlyDeckCompression(Battle(profession));
        if (detailEdc.Enabled)
        {
            var excludePanel = new StackPanel
            {
                Name = "ExcludeFromCompressionPanel",
                Orientation = Orientation.Horizontal,
                Spacing = 4,
                Margin = new Thickness(0, 0, 12, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            var excludeCheck = new CheckBox
            {
                Name = "ExcludeFromCompressionCheckBox",
                Content = "不参与早中期优先出限1回卡",
                IsChecked = ReadCompressionExcludeCardIds(Battle(profession)).Contains(cardId),
                VerticalAlignment = VerticalAlignment.Center
            };
            var excludeTip = new TooltipBlock
            {
                Name = "ExcludeFromCompressionTooltip",
                TooltipText = ExcludeFromCompressionTooltip,
                VerticalAlignment = VerticalAlignment.Center
            };
            excludeCheck.IsCheckedChanged += (_, _) =>
            {
                var curBattle = Battle(profession);
                if (!HifStrategyV2Store.EffectiveEarlyDeckCompression(curBattle).Enabled) return;
                if (SetCompressionExcluded(curBattle, cardId, excludeCheck.IsChecked == true))
                {
                    MarkProfessionChanged("battle", profession);
                    RefreshRowBadges(cardId);
                }
            };
            excludePanel.Children.Add(excludeCheck);
            excludePanel.Children.Add(excludeTip);
            flagRow.Children.Add(excludePanel);
        }

        _detail.Children.Add(new Border
        {
            Child = flagRow,
            Padding = new Thickness(12, 8),
            CornerRadius = new CornerRadius(10),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        });

        _detail.Children.Add(BuildCardRulesSection(cardId, effectivePrio));

        var hasSeq = HifPlaySequenceConfig.FindBySource(PlaySequences(), cardId) != null;
        var seqBtn = new Button
        {
            Content = hasSeq ? "编辑出牌编排" : "为这张卡新建出牌编排",
            Classes = { "Basic" },
            Padding = new Thickness(10, 3),
            MinHeight = 0,
            VerticalAlignment = VerticalAlignment.Center
        };
        seqBtn.Click += (_, _) => RequestSequence(cardId);
        var seqRow = new DockPanel();
        DockPanel.SetDock(seqBtn, Dock.Right);
        seqRow.Children.Add(seqBtn);
        var seqTitle = new TextBlock { Text = "出牌编排", FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 10, 0) };
        DockPanel.SetDock(seqTitle, Dock.Left);
        seqRow.Children.Add(seqTitle);
        seqRow.Children.Add(RuleStatus(SequenceSummary(profession, cardId), HorizontalAlignment.Left));
        _detail.Children.Add(new Border
        {
            Child = seqRow,
            Padding = new Thickness(12, 8),
            CornerRadius = new CornerRadius(10),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        });
    }

    private Border BuildCardRulesSection(int cardId, double basePriority)
    {
        var allRules = CardRules();
        var cardRules = allRules.OfType<JObject>()
            .Where(r => HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId)
            .ToList();
        if (_ruleHandPick != null && !cardRules.Any(r => ReferenceEquals(r, _ruleHandPick.Rule)))
            _ruleHandPick = null;
        _refreshActiveRuleHandUi = null;

        var body = new StackPanel { Spacing = 10 };
        var head = new DockPanel();
        var addRule = new Button
        {
            Content = "＋ 添加条件规则",
            Classes = { "Flat" },
            Padding = new Thickness(10, 3),
            MinHeight = 0
        };
        addRule.Click += (_, _) =>
        {
            allRules.Add(new JObject
            {
                ["card_id"] = cardId,
                ["gate"] = true,
                ["priority_boost"] = 0,
                ["priority_override"] = JValue.CreateNull(),
                ["max_uses_per_battle"] = JValue.CreateNull(),
                ["conditions"] = new JArray
                {
                    new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 4 }
                }
            });
            MarkChanged("battle");
            RenderCards();
        };
        DockPanel.SetDock(addRule, Dock.Right);
        head.Children.Add(addRule);
        var headText = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
        headText.Children.Add(new TextBlock
        {
            Text = $"条件规则（{cardRules.Count} 条）",
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        headText.Children.Add(new TooltipBlock
        {
            TooltipText = "单条规则内所有条件全满足时生效；多条「满足条件才出牌」规则任一满足即可出牌，多条调优先级规则按顺序叠加生效（后写覆盖同类项）。",
            VerticalAlignment = VerticalAlignment.Center
        });
        head.Children.Add(headText);
        body.Children.Add(head);

        if (cardRules.Count == 0)
        {
            body.Children.Add(new TextBlock
            {
                Text = "无规则，按基础优先级出牌。",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
        }

        for (var i = 0; i < cardRules.Count; i++)
        {
            var rule = cardRules[i];
            var ruleNum = i + 1;
            var rulePanel = new StackPanel { Spacing = 8 };

            var ruleHead = new DockPanel();
            var del = new Button { Content = "删除规则", Classes = { "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0 };
            del.Click += (_, _) =>
            {
                if (_ruleHandPick != null && ReferenceEquals(_ruleHandPick.Rule, rule))
                {
                    _ruleHandPick = null;
                    _refreshActiveRuleHandUi = null;
                }
                allRules.Remove(rule);
                MarkChanged("battle");
                RenderCards();
            };
            DockPanel.SetDock(del, Dock.Right);
            ruleHead.Children.Add(del);
            var summary = new TextBlock
            {
                Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}",
                FontWeight = FontWeight.Medium,
                FontSize = 13,
                VerticalAlignment = VerticalAlignment.Center,
                TextWrapping = TextWrapping.Wrap
            };
            summary[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
            ruleHead.Children.Add(summary);
            rulePanel.Children.Add(ruleHead);

            var effectRow = new WrapPanel { Orientation = Orientation.Horizontal };
            var explicitGate = rule["gate"]?.Type == JTokenType.Boolean ? (bool?)rule["gate"] : null;
            var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
            var boostVal = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) ? bv : 0.0;
            var hasBoost = Math.Abs(boostVal) > 1e-9;

            var modeIndex = hasOverride && hasBoost
                ? 3
                : hasOverride
                    ? 1
                    : (hasBoost || explicitGate == false)
                        ? 2
                        : 0;
            var modeChoices = modeIndex == 3
                ? new[] { "满足条件才出牌", "指定优先级", "提前/延后出牌", "指定优先级 + 提前/延后" }
                : new[] { "满足条件才出牌", "指定优先级", "提前/延后出牌" };

            var modeBox = new ComboBox
            {
                ItemsSource = modeChoices,
                SelectedIndex = modeIndex,
                Width = 185,
                Margin = new Thickness(0, 0, 10, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            effectRow.Children.Add(modeBox);

            var overridePanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = modeIndex is 1 or 3 };
            overridePanel.Children.Add(new TextBlock { Text = "改为", VerticalAlignment = VerticalAlignment.Center });
            var overrideNum = new NumericUpDown
            {
                Minimum = 0,
                Maximum = 9999,
                Increment = 0.5m,
                Width = 96,
                Value = hasOverride ? (decimal)(double)rule["priority_override"]! : (decimal)Math.Clamp(Math.Max(0.0, basePriority - 1.0), 0.0, 9999.0)
            };
            overrideNum.ValueChanged += (_, _) =>
            {
                if (!overridePanel.IsVisible || overrideNum.Value is not { } v) return;
                if (rule["gate"] == null) rule["gate"] = false;
                rule["priority_override"] = v % 1 == 0 ? new JValue((int)v) : new JValue((double)v);
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                MarkChanged("battle");
            };
            overridePanel.Children.Add(overrideNum);
            effectRow.Children.Add(overridePanel);

            var boostPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = modeIndex is 2 or 3 };
            boostPanel.Children.Add(new TextBlock { Text = "提前量（负值延后）", VerticalAlignment = VerticalAlignment.Center });
            var boostNum = new NumericUpDown
            {
                Minimum = -999,
                Maximum = 999,
                Increment = 1m,
                Width = 96,
                Value = (decimal)boostVal
            };
            ToolTip.SetTip(boostNum, "正值提前出牌，负值延后出牌。");
            boostNum.ValueChanged += (_, _) =>
            {
                if (!boostPanel.IsVisible || boostNum.Value is not { } v) return;
                rule["gate"] = false;
                rule["priority_boost"] = v % 1 == 0 ? new JValue((int)v) : new JValue((double)v);
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                MarkChanged("battle");
            };
            boostPanel.Children.Add(boostNum);
            effectRow.Children.Add(boostPanel);

            modeBox.SelectionChanged += (_, _) =>
            {
                switch (modeBox.SelectedIndex)
                {
                    case 0:
                        rule["gate"] = true;
                        rule["priority_override"] = JValue.CreateNull();
                        rule["priority_boost"] = 0;
                        overridePanel.IsVisible = false;
                        boostPanel.IsVisible = false;
                        break;
                    case 1:
                        rule["gate"] = false;
                        rule["priority_override"] = (overrideNum.Value ?? 0) % 1 == 0 ? new JValue((int)(overrideNum.Value ?? 0)) : new JValue((double)(overrideNum.Value ?? 0));
                        rule["priority_boost"] = 0;
                        overridePanel.IsVisible = true;
                        boostPanel.IsVisible = false;
                        break;
                    case 2:
                        rule["gate"] = false;
                        rule["priority_override"] = JValue.CreateNull();
                        if ((boostNum.Value ?? 0) == 0) boostNum.Value = 5;
                        rule["priority_boost"] = (boostNum.Value ?? 5) % 1 == 0 ? new JValue((int)(boostNum.Value ?? 5)) : new JValue((double)(boostNum.Value ?? 5));
                        overridePanel.IsVisible = false;
                        boostPanel.IsVisible = true;
                        break;
                    case 3:
                        rule["gate"] = false;
                        rule["priority_override"] = (overrideNum.Value ?? 0) % 1 == 0 ? new JValue((int)(overrideNum.Value ?? 0)) : new JValue((double)(overrideNum.Value ?? 0));
                        rule["priority_boost"] = (boostNum.Value ?? 0) % 1 == 0 ? new JValue((int)(boostNum.Value ?? 0)) : new JValue((double)(boostNum.Value ?? 0));
                        overridePanel.IsVisible = true;
                        boostPanel.IsVisible = true;
                        break;
                }
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                RenderAuditBanner();
                MarkChanged("battle");
            };

            var hasMaxUses = HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var maxUsesVal) && maxUsesVal >= 1;
            var maxUsesCheck = new CheckBox
            {
                Content = "本场限",
                IsChecked = hasMaxUses,
                Margin = new Thickness(0, 0, 4, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            var maxUsesNum = new NumericUpDown
            {
                Minimum = 1,
                Maximum = 99,
                Increment = 1,
                FormatString = "0",
                Width = 84,
                Value = hasMaxUses ? maxUsesVal : 1,
                IsEnabled = hasMaxUses,
                Margin = new Thickness(0, 0, 4, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            maxUsesCheck.IsCheckedChanged += (_, _) =>
            {
                var on = maxUsesCheck.IsChecked == true;
                maxUsesNum.IsEnabled = on;
                rule["max_uses_per_battle"] = on ? new JValue(Math.Max(1, (int)Math.Round(maxUsesNum.Value ?? 1))) : JValue.CreateNull();
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                RenderAuditBanner();
                MarkChanged("battle");
            };
            maxUsesNum.ValueChanged += (_, _) =>
            {
                if (maxUsesCheck.IsChecked != true || maxUsesNum.Value is not { } v) return;
                var iv = Math.Clamp((int)Math.Round(v), 1, 99);
                if (iv != v) maxUsesNum.Value = iv;
                rule["max_uses_per_battle"] = iv;
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                RenderAuditBanner();
                MarkChanged("battle");
            };
            effectRow.Children.Add(maxUsesCheck);
            effectRow.Children.Add(maxUsesNum);
            effectRow.Children.Add(new TextBlock { Text = "次", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 4, 4), Opacity = HifTheme.SecondaryOpacity });
            effectRow.Children.Add(new TooltipBlock
            {
                Name = "RuleMaxUsesTooltip",
                TooltipText = "按该卡整场累计打出次数统计：当本条规则条件满足且该卡本场累计打出次数已达上限时，直接禁止继续打出（含「指定优先级」与「提前/延后出牌」模式）；条件不满足时不生效。",
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 6, 4)
            });
            rulePanel.Children.Add(effectRow);

            if (Catalog.IsCustomizable(cardId) && Catalog.CustomOptionsByCardId.TryGetValue(cardId, out var customOpts))
            {
                var curFilter = (string?)rule["custom_filter"] ?? "any";
                if (!HifStrategyV2Store.ValidCustomFilters.Contains(curFilter)) curFilter = "any";
                var curMinCount = HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mccInit) && mccInit is >= 1 and <= 3 ? mccInit : 0;
                var selectedOptSet = rule["custom_option_ids"] is JArray initOptArr
                    ? ReadIntIds(initOptArr).ToHashSet()
                    : new HashSet<int>();

                var customRow = new WrapPanel
                {
                    Name = "CustomFilterRow",
                    Orientation = Orientation.Horizontal,
                    VerticalAlignment = VerticalAlignment.Center
                };
                customRow.Children.Add(new TextBlock
                {
                    Text = "生效版本",
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(0, 0, 6, 4)
                });
                var filterBox = new ComboBox
                {
                    Name = "CustomFilterComboBox",
                    ItemsSource = CustomFilterChoices.Select(c => c.Label).ToList(),
                    SelectedIndex = Math.Max(0, Array.FindIndex(CustomFilterChoices, c => c.Filter == curFilter)),
                    Width = 128,
                    Margin = new Thickness(0, 0, 10, 4),
                    VerticalAlignment = VerticalAlignment.Center
                };
                customRow.Children.Add(filterBox);

                var minCountPanel = new StackPanel
                {
                    Name = "MinCustomCountPanel",
                    Orientation = Orientation.Horizontal,
                    Spacing = 6,
                    Margin = new Thickness(0, 0, 10, 4),
                    IsVisible = curFilter == "customized" || curMinCount > 0
                };
                minCountPanel.Children.Add(new TextBlock { Text = "最少定制数", VerticalAlignment = VerticalAlignment.Center });
                var minCountBox = new ComboBox
                {
                    Name = "MinCustomCountComboBox",
                    ItemsSource = new[] { "不限", "≥ 1 项", "≥ 2 项", "≥ 3 项" },
                    SelectedIndex = curMinCount,
                    Width = 92,
                    VerticalAlignment = VerticalAlignment.Center
                };
                minCountPanel.Children.Add(minCountBox);
                customRow.Children.Add(minCountPanel);
                rulePanel.Children.Add(customRow);

                var optionsPanel = new WrapPanel
                {
                    Name = "CustomOptionsPanel",
                    Orientation = Orientation.Horizontal,
                    VerticalAlignment = VerticalAlignment.Center,
                    IsVisible = curFilter != "uncustomized"
                };
                optionsPanel.Children.Add(new TextBlock
                {
                    Text = "限定定制项",
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(0, 0, 4, 2)
                });
                optionsPanel.Children.Add(new TooltipBlock
                {
                    Name = "CustomOptionsTooltip",
                    TooltipText = "多选时需同时具备所有勾选定制项（且关系），且仅对运行时已确认定制版本的卡生效；勾选后即使上方选「全部版本」也仅匹配已定制版。",
                    VerticalAlignment = VerticalAlignment.Center,
                    Margin = new Thickness(0, 0, 8, 2)
                });
                var optChecks = new List<CheckBox>();
                var syncingCustomControls = false;
                foreach (var opt in customOpts)
                {
                    var optId = opt.Id;
                    var optCheck = new CheckBox
                    {
                        Content = opt.Name,
                        Tag = optId,
                        IsChecked = selectedOptSet.Contains(optId),
                        Margin = new Thickness(0, 0, 10, 2),
                        VerticalAlignment = VerticalAlignment.Center
                    };
                    optCheck.IsCheckedChanged += (_, _) =>
                    {
                        if (syncingCustomControls) return;
                        if (optCheck.IsChecked == true) selectedOptSet.Add(optId);
                        else selectedOptSet.Remove(optId);
                        var ordered = customOpts.Select(o => o.Id).Where(selectedOptSet.Contains).ToList();
                        if (ordered.Count == 0) rule.Remove("custom_option_ids");
                        else rule["custom_option_ids"] = new JArray(ordered);
                        summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                        RefreshRowBadges(cardId);
                        RenderAuditBanner();
                        MarkChanged("battle");
                    };
                    optChecks.Add(optCheck);
                    optionsPanel.Children.Add(optCheck);
                }
                rulePanel.Children.Add(optionsPanel);

                minCountBox.SelectionChanged += (_, _) =>
                {
                    if (syncingCustomControls || minCountBox.SelectedIndex < 0) return;
                    if (minCountBox.SelectedIndex == 0) rule.Remove("min_custom_count");
                    else rule["min_custom_count"] = minCountBox.SelectedIndex;
                    summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                    RefreshRowBadges(cardId);
                    RenderAuditBanner();
                    MarkChanged("battle");
                };

                filterBox.SelectionChanged += (_, _) =>
                {
                    if (filterBox.SelectedIndex < 0 || filterBox.SelectedIndex >= CustomFilterChoices.Length) return;
                    var nextFilter = CustomFilterChoices[filterBox.SelectedIndex].Filter;
                    if (nextFilter == "any") rule.Remove("custom_filter");
                    else rule["custom_filter"] = nextFilter;

                    if (nextFilter == "uncustomized")
                    {
                        syncingCustomControls = true;
                        rule.Remove("min_custom_count");
                        rule.Remove("custom_option_ids");
                        selectedOptSet.Clear();
                        minCountBox.SelectedIndex = 0;
                        foreach (var cb in optChecks) cb.IsChecked = false;
                        syncingCustomControls = false;
                    }
                    minCountPanel.IsVisible = nextFilter == "customized";
                    optionsPanel.IsVisible = nextFilter != "uncustomized";
                    summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                    RefreshRowBadges(cardId);
                    RenderAuditBanner();
                    MarkChanged("battle");
                };
            }

            void RefreshRuleSummaryAndRow()
            {
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                RefreshRowBadges(cardId);
                RenderAuditBanner();
            }

            Action? refreshContainsChips = null;
            Action? refreshExcludesChips = null;
            foreach (var (fieldKey, rowLabel, tipText, panelName, addBtnName) in new[]
                     {
                         ("hand_contains_card_ids", "手牌包含", "可打出的手牌中包含上述任一张技能卡时才生效（不含不可打出的灰卡；多选满足其一即可，留空则不限制）。", "HandContainsChipsPanel", "AddHandContainsButton"),
                         ("hand_excludes_card_ids", "手牌不含", "手牌中（含不可打出的技能卡与烦恼卡）不包含上述任一张卡时才生效（留空则不限制）。", "HandExcludesChipsPanel", "AddHandExcludesButton")
                     })
            {
                var handRow = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 8 };
                var labelPanel = new StackPanel
                {
                    Orientation = Orientation.Horizontal,
                    Spacing = 4,
                    VerticalAlignment = VerticalAlignment.Center,
                    MinWidth = 74
                };
                labelPanel.Children.Add(new TextBlock
                {
                    Text = rowLabel,
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    VerticalAlignment = VerticalAlignment.Center
                });
                labelPanel.Children.Add(new TooltipBlock
                {
                    TooltipText = tipText,
                    VerticalAlignment = VerticalAlignment.Center
                });
                handRow.Children.Add(labelPanel);

                var chipsPanel = new WrapPanel
                {
                    Name = panelName,
                    Orientation = Orientation.Horizontal,
                    VerticalAlignment = VerticalAlignment.Center
                };
                var fk = fieldKey;
                var btnName = addBtnName;
                var lbl = rowLabel;
                void RebuildHandChips()
                {
                    chipsPanel.Children.Clear();
                    foreach (var cid in ReadRuleCardIds(rule, fk))
                    {
                        var targetCid = cid;
                        var targetName = Catalog.CardName(targetCid);
                        var chip = new Button
                        {
                            Classes = { "Basic" },
                            Padding = new Thickness(5, 2),
                            MinHeight = 0,
                            Margin = new Thickness(0, 0, 4, 4),
                            Tag = targetCid
                        };
                        var content = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
                        if (HifCardPicker.Icon(targetCid) is { } bmp)
                            content.Children.Add(new Image { Source = bmp, Width = 20, Height = 20, Stretch = Stretch.Uniform });
                        content.Children.Add(new TextBlock
                        {
                            Text = targetName,
                            FontSize = 11,
                            MaxWidth = 120,
                            TextTrimming = TextTrimming.CharacterEllipsis,
                            VerticalAlignment = VerticalAlignment.Center
                        });
                        content.Children.Add(new TextBlock
                        {
                            Text = "×",
                            FontSize = 11,
                            Opacity = HifTheme.SecondaryOpacity,
                            VerticalAlignment = VerticalAlignment.Center
                        });
                        chip.Content = content;
                        ToolTip.SetTip(chip, $"{targetName}\n点击移出");
                        chip.Click += (_, _) =>
                        {
                            ToggleRuleHandCard(rule, fk, targetCid);
                            RebuildHandChips();
                            RefreshRuleSummaryAndRow();
                            MarkChanged("battle");
                            if (_ruleHandPick != null && ReferenceEquals(_ruleHandPick.Rule, rule) && _ruleHandPick.FieldKey == fk)
                                _ruleHandCardPicker?.RefreshTiles();
                        };
                        chipsPanel.Children.Add(chip);
                    }
                    var isOpen = _ruleHandPick != null && ReferenceEquals(_ruleHandPick.Rule, rule) && _ruleHandPick.FieldKey == fk;
                    var addBtn = new Button
                    {
                        Name = btnName,
                        Content = "＋",
                        Classes = { isOpen ? "Flat" : "Basic" },
                        Padding = new Thickness(8, 2),
                        MinHeight = 0,
                        Margin = new Thickness(0, 0, 4, 4)
                    };
                    ToolTip.SetTip(addBtn, $"选择{lbl}的技能卡（点击增删）");
                    addBtn.Click += (_, _) =>
                    {
                        _ruleHandPick = isOpen ? null : new CardRuleHandPick(rule, fk);
                        RenderDetail(ReadIntIds(PriorityIds()));
                    };
                    chipsPanel.Children.Add(addBtn);
                }
                RebuildHandChips();
                if (fk == "hand_contains_card_ids") refreshContainsChips = RebuildHandChips;
                else refreshExcludesChips = RebuildHandChips;

                Grid.SetColumn(chipsPanel, 1);
                handRow.Children.Add(chipsPanel);
                rulePanel.Children.Add(handRow);
            }

            if (_ruleHandPick != null && ReferenceEquals(_ruleHandPick.Rule, rule))
            {
                var pickField = _ruleHandPick.FieldKey;
                _refreshActiveRuleHandUi = () =>
                {
                    if (pickField == "hand_contains_card_ids") refreshContainsChips?.Invoke();
                    else refreshExcludesChips?.Invoke();
                    RefreshRuleSummaryAndRow();
                };
                var pickLabel = pickField == "hand_excludes_card_ids" ? "手牌不含" : "手牌包含";
                rulePanel.Children.Add(PickerBox(
                    $"选择「{Catalog.CardName(cardId)}」规则 {ruleNum} · {pickLabel}的技能卡（点击增删）",
                    RuleHandCardPicker(),
                    () =>
                    {
                        _ruleHandPick = null;
                        _refreshActiveRuleHandUi = null;
                        RenderDetail(ReadIntIds(PriorityIds()));
                    }));
            }

            var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
            var editor = new HifHudConditionEditor(
                conds,
                () => _profession,
                () =>
                {
                    RefreshRuleSummaryAndRow();
                    MarkChanged("battle");
                },
                "无条件；添加后全部满足时触发。");
            rulePanel.Children.Add(editor);

            body.Children.Add(new Border
            {
                Child = rulePanel,
                Padding = new Thickness(10, 8),
                CornerRadius = new CornerRadius(8),
                BorderBrush = HifTheme.LineBrush,
                BorderThickness = new Thickness(1)
            });
        }

        return new Border
        {
            Child = body,
            Padding = new Thickness(12, 10),
            CornerRadius = new CornerRadius(10),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        };
    }

    private HifCardPicker RuleHandCardPicker()
    {
        if (_ruleHandCardPicker == null)
        {
            _ruleHandCardPicker = new HifCardPicker(LibraryCards(), () => _profession)
            {
                ListViewportHeight = 260,
                PreferredSectionTitle = "当前卡表已配",
                Allowed = card => Catalog.HasCard(card.Id),
                Preferred = card => ContainsIntId(PriorityIds(), card.Id),
                Describe = card =>
                {
                    var detail = HifCardPicker.CardDetail(card);
                    if (_ruleHandPick is not { } pick)
                        return new HifCardPicker.TileState(false, true, "", detail);
                    var selected = ReadRuleCardIds(pick.Rule, pick.FieldKey).Contains(card.Id);
                    var isExclude = pick.FieldKey == "hand_excludes_card_ids";
                    var badge = selected ? (isExclude ? "不含" : "含") : "";
                    var hint = selected ? "已选中 · 点击移出" : (isExclude ? "点击加入手牌不含" : "点击加入手牌包含");
                    return new HifCardPicker.TileState(selected, false, badge, detail + "\n" + hint);
                },
                Clicked = card =>
                {
                    if (!_loaded || _store == null || !Catalog.HasCard(card.Id) || _ruleHandPick is not { } pick)
                        return false;
                    ToggleRuleHandCard(pick.Rule, pick.FieldKey, card.Id);
                    _refreshActiveRuleHandUi?.Invoke();
                    MarkChanged("battle");
                    return true;
                },
                Failure = () => _status.Text ?? "",
                CountText = (visible, allowed) =>
                {
                    var count = _ruleHandPick is { } pick ? ReadRuleCardIds(pick.Rule, pick.FieldKey).Count : 0;
                    var title = _ruleHandPick?.FieldKey == "hand_excludes_card_ids" ? "选择手牌不含技能卡" : "选择手牌包含技能卡";
                    return $"{title}（已选 {count} 张） · 显示 {visible}/{allowed} 张";
                }
            };
        }
        _ruleHandCardPicker.Refresh();
        return _ruleHandCardPicker;
    }

    private string DescribeCardRule(JObject rule)
    {
        var parts = new List<string>();
        var cf = (string?)rule["custom_filter"];
        if (cf == "customized") parts.Add("仅定制版");
        else if (cf == "uncustomized") parts.Add("仅未定制版");
        if (HifStrategyV2Store.IsInt(rule["min_custom_count"], out var mcc) && mcc is >= 1 and <= 3)
            parts.Add($"定制≥{mcc}项");
        if (rule["custom_option_ids"] is JArray { Count: > 0 } optArr)
        {
            var optIds = ReadIntIds(optArr);
            if (optIds.Count > 0)
            {
                var names = new List<string>();
                if (_store != null && HifStrategyV2Store.IsInt(rule["card_id"], out var cid)
                    && Catalog.CustomOptionsByCardId.TryGetValue(cid, out var catalogOpts))
                {
                    var nameById = catalogOpts.ToDictionary(o => o.Id, o => o.Name);
                    foreach (var oid in optIds)
                        if (nameById.TryGetValue(oid, out var optName)) names.Add(optName);
                }
                parts.Add(names.Count > 0 && names.Count <= 2
                    ? $"定制项={string.Join("/", names)}"
                    : $"指定定制项 {optIds.Count} 项");
            }
        }
        var handContains = ReadRuleCardIds(rule, "hand_contains_card_ids");
        if (handContains.Count > 0)
            parts.Add($"手牌包含 {FormatCardListCompact(handContains)}");
        var handExcludes = ReadRuleCardIds(rule, "hand_excludes_card_ids");
        if (handExcludes.Count > 0)
            parts.Add($"手牌不含 {FormatCardListCompact(handExcludes)}");
        var explicitGate = rule["gate"]?.Type == JTokenType.Boolean ? (bool?)rule["gate"] : null;
        var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
        var hasBoost = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) && Math.Abs(bv) > 1e-9;
        if (explicitGate == true || (explicitGate == null && !hasOverride && !hasBoost))
            parts.Add("满足条件才出牌");
        if (hasOverride)
            parts.Add($"指定优先级={rule["priority_override"]}");
        if (hasBoost)
            parts.Add(bv > 0 ? $"提前 +{bv:0.#}" : $"延后 {Math.Abs(bv):0.#}");
        else if (explicitGate == false && !hasOverride)
            parts.Add("提前 +0（无变化）");
        if (HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var mu) && mu >= 1)
            parts.Add($"本场限 {mu} 次");
        var condText = HifHudConditionEditor.Summarize(rule["conditions"]);
        if (condText != "无条件") parts.Add(condText);
        return string.Join(" · ", parts);
    }

    private static TextBlock RuleStatus(string text, HorizontalAlignment alignment)
    {
        var status = new TextBlock
        {
            Text = text,
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center,
            HorizontalAlignment = alignment,
            TextAlignment = alignment == HorizontalAlignment.Right ? TextAlignment.Right : TextAlignment.Left
        };
        if (text is "未设置" or "未设置，保存时去掉") status.Opacity = HifTheme.SecondaryOpacity;
        else status[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        return status;
    }

    private void RenderBattleSettings()
    {
        var battle = Battle();
        var pref = battle["unconfigured_card_preference"] as JObject ?? (JObject)(battle["unconfigured_card_preference"] = new JObject
        {
            ["mode"] = "none",
            ["early"] = "mental",
            ["late"] = "active",
            ["remaining_turns_lte"] = 3,
            ["prefer_upgraded"] = false
        });

        var modeRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, Margin = new Thickness(8, 4, 14, 6) };
        var preferCustom = new CheckBox
        {
            Name = "PreferCustomizedCheckBox",
            Content = "同名卡优先出定制版",
            IsChecked = HifStrategyV2Store.EffectivePreferCustomized(battle),
            VerticalAlignment = VerticalAlignment.Center
        };
        preferCustom.IsCheckedChanged += (_, _) =>
        {
            var nextPrefer = preferCustom.IsChecked != false;
            if (nextPrefer == HifStrategyV2Store.EffectivePreferCustomized(battle)) return;
            if (nextPrefer) battle.Remove("prefer_customized");
            else battle["prefer_customized"] = false;
            MarkChanged("battle");
        };
        var preferCustomTip = new TooltipBlock
        {
            Name = "PreferCustomizedTooltip",
            TooltipText = PreferCustomizedTooltip,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(2, 0, 12, 0)
        };
        modeRow.Children.Add(preferCustom);
        modeRow.Children.Add(preferCustomTip);

        var edc = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
        var compressCheck = new CheckBox
        {
            Name = "EarlyDeckCompressionCheckBox",
            Content = "早中期优先出限1回卡",
            IsChecked = edc.Enabled,
            VerticalAlignment = VerticalAlignment.Center
        };
        var compressTip = new TooltipBlock
        {
            Name = "EarlyDeckCompressionTooltip",
            TooltipText = EarlyCompressionTooltip,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(2, 0, 0, 0)
        };
        modeRow.Children.Add(compressCheck);
        modeRow.Children.Add(compressTip);
        _settings.Children.Add(modeRow);

        var compressionParams = new StackPanel
        {
            Name = "EarlyDeckCompressionParamsPanel",
            Orientation = Orientation.Horizontal,
            Spacing = 6,
            Margin = new Thickness(8, 4, 16, 6),
            IsVisible = edc.Enabled
        };
        compressionParams.Children.Add(new TextBlock { Text = "剩余回合 ≥", VerticalAlignment = VerticalAlignment.Center });
        var minTurnsInput = new NumericUpDown
        {
            Name = "EarlyCompressionMinTurnsInput",
            Minimum = HifStrategyV2Store.MinEarlyCompressionTurns,
            Maximum = HifStrategyV2Store.MaxEarlyCompressionTurns,
            Increment = 1,
            FormatString = "0",
            ClipValueToMinMax = true,
            Value = edc.MinRemainingTurns,
            Width = 76,
            VerticalAlignment = VerticalAlignment.Center
        };
        var scopeBox = new ComboBox
        {
            Name = "EarlyCompressionScopeComboBox",
            ItemsSource = EarlyCompressionScopes.Select(s => s.Label).ToList(),
            SelectedIndex = Math.Max(0, Array.FindIndex(EarlyCompressionScopes, s => s.Scope == edc.Scope)),
            Width = 220,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(scopeBox, EarlyCompressionScopeTooltip);
        var scopeTip = new TooltipBlock
        {
            Name = "EarlyCompressionScopeTooltip",
            TooltipText = EarlyCompressionScopeTooltip,
            VerticalAlignment = VerticalAlignment.Center
        };
        var safeExtraPlayPanel = new StackPanel
        {
            Name = "EarlyCompressionSafeExtraPlayPanel",
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            Margin = new Thickness(8, 4, 16, 6),
            IsVisible = edc.Enabled
        };
        var safeExtraPlayCheck = new CheckBox
        {
            Name = "PrioritizeSafeExtraPlayCheckBox",
            Content = "先打安全再动卡",
            IsChecked = ReadCompressionPrioritizeSafeExtraPlay(battle),
            IsEnabled = edc.Enabled,
            VerticalAlignment = VerticalAlignment.Center
        };
        var safeExtraPlayTip = new TooltipBlock
        {
            Name = "PrioritizeSafeExtraPlayTooltip",
            TooltipText = PrioritizeSafeExtraPlayTooltip,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(2, 0, 0, 0)
        };
        safeExtraPlayPanel.Children.Add(safeExtraPlayCheck);
        safeExtraPlayPanel.Children.Add(safeExtraPlayTip);

        var syncingCompression = false;
        void SyncEarlyCompression(bool refreshListAndDetail = false)
        {
            if (syncingCompression) return;
            var enabled = compressCheck.IsChecked == true;
            var wasEnabled = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle).Enabled;
            compressionParams.IsVisible = enabled;
            safeExtraPlayPanel.IsVisible = enabled;
            safeExtraPlayCheck.IsEnabled = enabled;
            if (!enabled)
            {
                if (WriteEarlyCompression(battle, false, HifStrategyV2Store.DefaultEarlyCompressionMinTurns, HifStrategyV2Store.DefaultEarlyCompressionScope, null, true, []))
                    MarkChanged("battle");
                if (refreshListAndDetail || wasEnabled)
                {
                    RenderPriorityRowsOnly();
                    RenderDetail(ReadIntIds(PriorityIds()));
                }
                return;
            }
            if (!wasEnabled && safeExtraPlayCheck.IsChecked != true)
            {
                syncingCompression = true;
                safeExtraPlayCheck.IsChecked = true;
                syncingCompression = false;
            }
            var minTurns = Math.Clamp(
                (int)Math.Round(minTurnsInput.Value ?? HifStrategyV2Store.DefaultEarlyCompressionMinTurns),
                HifStrategyV2Store.MinEarlyCompressionTurns,
                HifStrategyV2Store.MaxEarlyCompressionTurns);
            if (minTurnsInput.Value != minTurns)
                minTurnsInput.Value = minTurns;
            var scopeIdx = scopeBox.SelectedIndex;
            var scope = scopeIdx >= 0 && scopeIdx < EarlyCompressionScopes.Length
                ? EarlyCompressionScopes[scopeIdx].Scope
                : HifStrategyV2Store.DefaultEarlyCompressionScope;
            var prioSafeExtra = safeExtraPlayCheck.IsChecked != false;
            var changed = WriteEarlyCompression(
                battle,
                true,
                minTurns,
                scope,
                ReadCompressionExplicitPriority(battle),
                prioSafeExtra,
                ReadCompressionExcludeCardIds(battle));
            if (changed)
                MarkChanged("battle");
            if (refreshListAndDetail || !wasEnabled)
            {
                RenderPriorityRowsOnly();
                RenderDetail(ReadIntIds(PriorityIds()));
            }
        }
        compressCheck.IsCheckedChanged += (_, _) => SyncEarlyCompression(refreshListAndDetail: true);
        minTurnsInput.ValueChanged += (_, _) =>
        {
            if (compressCheck.IsChecked != true || minTurnsInput.Value is not { } v) return;
            var clamped = Math.Clamp((int)Math.Round(v), HifStrategyV2Store.MinEarlyCompressionTurns, HifStrategyV2Store.MaxEarlyCompressionTurns);
            if (clamped != v) minTurnsInput.Value = clamped;
            SyncEarlyCompression();
        };
        scopeBox.SelectionChanged += (_, _) =>
        {
            if (compressCheck.IsChecked != true || scopeBox.SelectedIndex < 0) return;
            SyncEarlyCompression();
            if (ReadCompressionExplicitPriority(battle) == null)
                RenderPriorityRowsOnly();
        };
        safeExtraPlayCheck.IsCheckedChanged += (_, _) =>
        {
            if (syncingCompression || compressCheck.IsChecked != true) return;
            SyncEarlyCompression();
        };
        compressionParams.Children.Add(minTurnsInput);
        compressionParams.Children.Add(scopeBox);
        compressionParams.Children.Add(scopeTip);
        _settings.Children.Add(compressionParams);
        _settings.Children.Add(safeExtraPlayPanel);

        var unknownRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(8, 4, 18, 6) };
        unknownRow.Children.Add(new TextBlock { Text = "未配置卡默认优先级", VerticalAlignment = VerticalAlignment.Center });
        unknownRow.Children.Add(new TooltipBlock
        {
            Name = "UnknownPriorityTooltip",
            TooltipText = "未列入卡表的技能卡统一按此数值参与排序；卡表中基础优先级大于此数值的卡会排在未配置卡之后（压底卡，且不会被早中期限 1 回卡拉起）；未手动调整「限1回卡插入位」时也默认停在此数值。",
            VerticalAlignment = VerticalAlignment.Center
        });
        var unknownNum = new NumericUpDown
        {
            Value = HifStrategyV2Store.IsFiniteNumber(battle["unknown_priority"], out var up) ? (decimal)up : (_profession == "全力" ? 8m : 11m),
            Minimum = 0,
            Maximum = 9999,
            Increment = 0.5m,
            Width = 90
        };
        unknownNum.ValueChanged += (_, _) =>
        {
            if (unknownNum.Value is not { } v) return;
            battle["unknown_priority"] = v % 1 == 0 ? new JValue((int)v) : new JValue((double)v);
            MarkChanged("battle");
            if (HifStrategyV2Store.EffectiveEarlyDeckCompression(battle).Enabled
                && ReadCompressionExplicitPriority(battle) == null)
                RenderPriorityRowsOnly();
        };
        unknownRow.Children.Add(unknownNum);
        _settings.Children.Add(unknownRow);

        var curPolicy = (string?)battle["unconfigured_card_policy"] ?? "default";
        if (curPolicy == "smart") curPolicy = "default";
        var curPrefMode = (string?)pref["mode"] ?? "none";
        if (curPolicy == "default" && curPrefMode is "mental" or "active" or "remaining_turns")
            curPolicy = curPrefMode;

        var policyBox = new ComboBox
        {
            Name = "UnconfiguredPolicyComboBox",
            ItemsSource = UnconfiguredPolicies.Select(p => p.Label).ToList(),
            SelectedIndex = Math.Max(0, Array.FindIndex(UnconfiguredPolicies, p => p.Policy == curPolicy)),
            MinWidth = 305,
            VerticalAlignment = VerticalAlignment.Center
        };
        var policyRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(8, 4, 16, 6) };
        policyRow.Children.Add(new TextBlock { Text = "未配置卡策略", VerticalAlignment = VerticalAlignment.Center });
        policyRow.Children.Add(new TooltipBlock
        {
            Name = "UnconfiguredPolicyTooltip",
            TooltipText = UnconfiguredPolicyTooltip,
            VerticalAlignment = VerticalAlignment.Center
        });
        policyRow.Children.Add(policyBox);

        var upgraded = new CheckBox { Content = "优先使用强化卡", IsChecked = (bool?)pref["prefer_upgraded"] == true };
        upgraded.IsCheckedChanged += (_, _) =>
        {
            pref["prefer_upgraded"] = upgraded.IsChecked == true;
            MarkChanged("battle");
        };
        policyRow.Children.Add(upgraded);
        policyRow.Children.Add(new TooltipBlock
        {
            Name = "UnconfiguredPreferUpgradedTooltip",
            TooltipText = "仅对未列入卡表的技能卡生效：同档内优先打出已强化（+）版本；已列入卡表的同名卡始终优先强化版，不受此开关影响。",
            VerticalAlignment = VerticalAlignment.Center
        });
        _settings.Children.Add(policyRow);

        var phaseModes = new[] { "none", "mental", "active" };
        var phases = new StackPanel
        {
            Name = "UnconfiguredPhasePanel",
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            Margin = new Thickness(8, 4, 16, 6),
            IsVisible = curPolicy is "default" or "remaining_turns"
        };
        phases.Children.Add(new TextBlock { Text = "收尾：剩余回合 ≤", VerticalAlignment = VerticalAlignment.Center });
        var turns = new NumericUpDown
        {
            Name = "UnconfiguredLateTurnsInput",
            Value = Math.Clamp((int?)pref["remaining_turns_lte"] ?? 3, 1, 99),
            Minimum = 1,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            ClipValueToMinMax = true,
            Width = 82,
            VerticalAlignment = VerticalAlignment.Center
        };
        turns.ValueChanged += (_, _) =>
        {
            if (turns.Value is not { } v) return;
            var iv = Math.Clamp((int)Math.Round(v), 1, 99);
            if (iv != v) turns.Value = iv;
            pref["remaining_turns_lte"] = iv;
            MarkChanged("battle");
        };
        phases.Children.Add(turns);
        var phaseTypes = new StackPanel
        {
            Name = "UnconfiguredPhaseTypesPanel",
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            IsVisible = curPolicy == "remaining_turns"
        };
        foreach (var field in new[] { "early", "late" })
        {
            phaseTypes.Children.Add(new TextBlock { Text = field == "early" ? "前期" : "收尾", VerticalAlignment = VerticalAlignment.Center });
            var choice = new ComboBox
            {
                ItemsSource = new[] { "不偏好", "精神卡 (M)", "行动卡 (A)" },
                SelectedIndex = Math.Max(0, Array.IndexOf(phaseModes, (string?)pref[field] ?? "none")),
                Width = 116,
                VerticalAlignment = VerticalAlignment.Center
            };
            choice.SelectionChanged += (_, _) =>
            {
                if (choice.SelectedIndex < 0) return;
                pref[field] = phaseModes[choice.SelectedIndex];
                MarkChanged("battle");
            };
            phaseTypes.Children.Add(choice);
        }
        phases.Children.Add(phaseTypes);
        policyBox.SelectionChanged += (_, _) =>
        {
            if (policyBox.SelectedIndex < 0) return;
            var next = UnconfiguredPolicies[policyBox.SelectedIndex].Policy;
            battle["unconfigured_card_policy"] = next;
            pref["mode"] = next is "mental" or "active" or "remaining_turns" ? next : "none";
            phases.IsVisible = next is "default" or "remaining_turns";
            phaseTypes.IsVisible = next == "remaining_turns";
            MarkChanged("battle");
        };
        _settings.Children.Add(phases);

        if (_profession is "全力" or "強気")
        {
            var holdOrderedRow = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 4,
                Margin = new Thickness(8, 4, 8, 6),
                VerticalAlignment = VerticalAlignment.Center
            };
            var holdOrdered = new CheckBox
            {
                Content = "按勾选顺位保留",
                IsChecked = (bool?)battle["hold_priority_ordered"] ?? true,
                VerticalAlignment = VerticalAlignment.Center
            };
            holdOrdered.IsCheckedChanged += (_, _) =>
            {
                battle["hold_priority_ordered"] = holdOrdered.IsChecked == true;
                MarkChanged("battle");
            };
            holdOrderedRow.Children.Add(holdOrdered);
            holdOrderedRow.Children.Add(new TooltipBlock
            {
                Name = "HoldPriorityOrderedTooltip",
                TooltipText = "勾选时：进入保留页会扫全候选，按单卡「保留页优先保留」的勾选先后顺位择优保留（非卡表出牌优先级顺位）；取消勾选时：扫描到任一已勾选「保留页优先保留」的卡即直接选中。",
                VerticalAlignment = VerticalAlignment.Center
            });
            _settings.Children.Add(holdOrderedRow);
        }
    }

    private void RenderSwapOutSettings()
    {
        var swapProf = _profession;
        var acq = Acquisition(swapProf);
        var curPolicy = (string?)acq["swap_out_upgrade_policy"] ?? "prefer_unupgraded";
        var curIdx = Array.FindIndex(SwapOutUpgradePolicies, p => p.Policy == curPolicy);
        if (curIdx < 0) curIdx = 0;

        var row = new StackPanel
        {
            Name = "SwapOutUpgradePolicyPanel",
            Orientation = Orientation.Horizontal,
            Spacing = 6,
            Margin = new Thickness(8, 4, 16, 6),
            VerticalAlignment = VerticalAlignment.Center
        };
        row.Children.Add(new TextBlock
        {
            Text = "换出强化卡策略",
            VerticalAlignment = VerticalAlignment.Center
        });
        row.Children.Add(new TooltipBlock
        {
            Name = "SwapOutUpgradePolicyTooltip",
            TooltipText = SwapOutUpgradePolicyTooltip,
            VerticalAlignment = VerticalAlignment.Center
        });
        var policyBox = new ComboBox
        {
            Name = "SwapOutUpgradePolicyComboBox",
            ItemsSource = SwapOutUpgradePolicies.Select(p => p.Label).ToList(),
            SelectedIndex = curIdx,
            MinWidth = 330,
            VerticalAlignment = VerticalAlignment.Center
        };
        policyBox.SelectionChanged += (_, _) =>
        {
            if (policyBox.SelectedIndex < 0 || policyBox.SelectedIndex >= SwapOutUpgradePolicies.Length) return;
            var nextPolicy = SwapOutUpgradePolicies[policyBox.SelectedIndex].Policy;
            var prevPolicy = (string?)acq["swap_out_upgrade_policy"] ?? "prefer_unupgraded";
            if (nextPolicy == prevPolicy) return;
            if (nextPolicy == "prefer_unupgraded")
                acq.Remove("swap_out_upgrade_policy");
            else
                acq["swap_out_upgrade_policy"] = nextPolicy;
            MarkProfessionChanged("swap_out", swapProf);
        };
        row.Children.Add(policyBox);
        _settings.Children.Add(row);
    }

    private void RenderSwapOutCards()
    {
        var ids = ReadIntIds(SwapOutIds());
        if (ids.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业暂无优先换出卡（空名单优先换出基本卡，无基本卡时按安全兜底换出）。",
                Margin = new Thickness(8, 16, 8, 8),
                TextWrapping = TextWrapping.Wrap
            });
            _rows.Children.Add(LibraryButton(HifLibraryTarget.SwapOut));
            return;
        }

        var grid = new HifTileGrid { Name = "swap-out", MinTileWidth = HifTileGrid.CardTileWidth };
        var optsRoot = SwapOutOptions();
        for (var index = 0; index < ids.Count; index++)
        {
            var cardId = ids[index];
            var key = cardId.ToString(CultureInfo.InvariantCulture);
            var sourceIndex = index;

            var actions = new StackPanel { Orientation = Orientation.Horizontal };
            foreach (var (text, delta, tip) in new[] { ("←", -1, "前移"), ("→", 1, "后移") })
            {
                var to = sourceIndex + delta;
                var move = TileButton(text, tip);
                move.IsEnabled = to >= 0 && to < ids.Count;
                move.Click += (_, _) => MoveSwapOutCard(sourceIndex, to);
                actions.Children.Add(move);
            }
            var remove = TileButton("×", "移出");
            remove.Click += (_, _) =>
            {
                SetInList(HifLibraryTarget.SwapOut, cardId, false);
                RenderCards();
            };
            actions.Children.Add(remove);

            var options = optsRoot[key] as JObject ?? new JObject { ["prefer_uncustomized"] = true, ["allow_customized"] = true };
            var switches = new StackPanel { Margin = new Thickness(OrderWidth + 62, 0, 0, 0) };
            if (Catalog.IsCustomizable(cardId))
            {
                var allowCustomInit = (bool?)options["allow_customized"] ?? true;
                var preferUncustomCheck = new CheckBox
                {
                    Content = "优先换出未定制版",
                    IsChecked = (bool?)options["prefer_uncustomized"] ?? true,
                    IsEnabled = allowCustomInit
                };
                ToolTip.SetTip(preferUncustomCheck, "同时持有已定制与未定制版本时，优先换出未定制版（仅在允许换出定制版时生效）。");
                preferUncustomCheck.IsCheckedChanged += (_, _) =>
                {
                    options["prefer_uncustomized"] = preferUncustomCheck.IsChecked == true;
                    optsRoot[key] = options;
                    MarkChanged("swap_out");
                };
                switches.Children.Add(preferUncustomCheck);

                var allowCustomRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4, VerticalAlignment = VerticalAlignment.Center };
                var allowCustomCheck = new CheckBox
                {
                    Content = "允许换出定制版",
                    IsChecked = allowCustomInit,
                    VerticalAlignment = VerticalAlignment.Center
                };
                const string allowCustomTipText =
                    "取消勾选则禁止换出此卡的已定制版。注意：「获取与定制」页的「换出时保护定制版」优先级高于此项，已开启换出保护的卡牌将始终禁止换出定制版；如需换出定制版请先关闭换出保护。";
                ToolTip.SetTip(allowCustomCheck, allowCustomTipText);
                allowCustomCheck.IsCheckedChanged += (_, _) =>
                {
                    var allow = allowCustomCheck.IsChecked == true;
                    preferUncustomCheck.IsEnabled = allow;
                    options["allow_customized"] = allow;
                    optsRoot[key] = options;
                    MarkChanged("swap_out");
                };
                allowCustomRow.Children.Add(allowCustomCheck);
                allowCustomRow.Children.Add(new TooltipBlock
                {
                    Name = "SwapOutAllowCustomizedTooltip",
                    TooltipText = allowCustomTipText,
                    VerticalAlignment = VerticalAlignment.Center
                });
                switches.Children.Add(allowCustomRow);
            }

            var curUpgradePref = (string?)options["upgrade_preference"] ?? "inherit";
            var curUpgradePrefIdx = Array.FindIndex(SwapOutCardUpgradePrefs, p => p.Pref == curUpgradePref);
            if (curUpgradePrefIdx < 0) curUpgradePrefIdx = 0;
            var upgradePrefRow = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 6,
                Margin = new Thickness(0, 4, 0, 0),
                VerticalAlignment = VerticalAlignment.Center
            };
            upgradePrefRow.Children.Add(new TextBlock
            {
                Text = "强化偏好",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                VerticalAlignment = VerticalAlignment.Center
            });
            var upgradePrefBox = new ComboBox
            {
                Name = "SwapOutUpgradePreferenceComboBox",
                Tag = cardId,
                ItemsSource = SwapOutCardUpgradePrefs.Select(p => p.Label).ToList(),
                SelectedIndex = curUpgradePrefIdx,
                Width = 168,
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(upgradePrefBox, "覆盖全局换出强化卡策略：选「优先换出强化版」时，换入任意未强化且可强化的卡均会优先换出此卡的强化版继承 +（换入卡已强化/不可强化或处于相谈删卡模式时自动回退换出未强化版）。");
            upgradePrefBox.SelectionChanged += (_, _) =>
            {
                if (upgradePrefBox.SelectedIndex < 0 || upgradePrefBox.SelectedIndex >= SwapOutCardUpgradePrefs.Length) return;
                var nextPref = SwapOutCardUpgradePrefs[upgradePrefBox.SelectedIndex].Pref;
                var prevPref = (string?)options["upgrade_preference"] ?? "inherit";
                if (nextPref == prevPref) return;
                if (nextPref == "inherit")
                {
                    options.Remove("upgrade_preference");
                    var preferUncustom = (bool?)options["prefer_uncustomized"] ?? true;
                    var allowCustom = (bool?)options["allow_customized"] ?? true;
                    if (preferUncustom && allowCustom && options.Properties().All(p => p.Name is "prefer_uncustomized" or "allow_customized"))
                        optsRoot.Remove(key);
                    else
                        optsRoot[key] = options;
                }
                else
                {
                    options["upgrade_preference"] = nextPref;
                    optsRoot[key] = options;
                }
                MarkChanged("swap_out");
            };
            upgradePrefRow.Children.Add(upgradePrefBox);
            switches.Children.Add(upgradePrefRow);

            var body = new StackPanel { Spacing = 4 };
            body.Children.Add(TileHeader(cardId, index + 1, actions));
            body.Children.Add(switches);
            grid.Children.Add(ListTile(body));
        }
        _rows.Children.Add(grid);
    }

    private static Button TileButton(string text, string tip)
    {
        var button = new Button { Content = text, Classes = { "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0 };
        ToolTip.SetTip(button, tip);
        return button;
    }

    private static Border ListTile(Control child) => new()
    {
        Child = child,
        Margin = new Thickness(0, 0, 8, 8),
        Padding = new Thickness(10, 8),
        BorderBrush = HifTheme.LineBrush,
        BorderThickness = new Thickness(1),
        CornerRadius = new CornerRadius(10)
    };

    private Control TileHeader(int cardId, int? order, Control actions)
    {
        Catalog.CardsById.TryGetValue(cardId, out var meta);
        var name = meta?.Name ?? $"#{cardId}";
        var header = new DockPanel();
        actions.VerticalAlignment = VerticalAlignment.Top;
        DockPanel.SetDock(actions, Dock.Right);
        header.Children.Add(actions);
        if (order is { } position)
        {
            var number = new TextBlock
            {
                Text = $"{position}",
                Width = OrderWidth,
                FontSize = 15,
                FontWeight = FontWeight.SemiBold,
                VerticalAlignment = VerticalAlignment.Center
            };
            number[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
            ToolTip.SetTip(number, $"第 {position} 位");
            DockPanel.SetDock(number, Dock.Left);
            header.Children.Add(number);
        }
        var picture = new Grid { Width = 52, Height = 52, Margin = new Thickness(0, 0, 10, 0), VerticalAlignment = VerticalAlignment.Top };
        if (HifCardPicker.Icon(cardId) is { } bitmap)
            picture.Children.Add(new Image { Source = bitmap, Width = 52, Height = 52, Stretch = Stretch.Uniform });
        else
            picture.Children.Add(new TextBlock
            {
                Text = "无图",
                HorizontalAlignment = HorizontalAlignment.Center,
                VerticalAlignment = VerticalAlignment.Center,
                Opacity = HifTheme.SecondaryOpacity
            });
        DockPanel.SetDock(picture, Dock.Left);
        header.Children.Add(picture);
        var text = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        text.Children.Add(new TextBlock { Text = name, TextWrapping = TextWrapping.Wrap, MaxLines = 2, TextTrimming = TextTrimming.CharacterEllipsis });
        var summary = CardSummary(meta);
        if (!string.IsNullOrEmpty(summary))
            text.Children.Add(new TextBlock { Text = summary, FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
        header.Children.Add(text);
        return header;
    }

    private static string CardSummary(HifCardMeta? meta) => meta == null || meta.PriorityOnly ? "" : string.Join(" · ", new[]
    {
        meta.Rarity,
        string.IsNullOrEmpty(meta.Plan) ? "" : HifCardPicker.PlanName(meta.Plan),
        meta.Type switch { "active" => "A 卡", "mental" => "M 卡", "trouble" => "T 卡", _ => "" }
    }.Where(part => part is not ("" or "—")));

    private static Control? CardIconControl(int cardId, double size)
    {
        if (HifCardPicker.Icon(cardId) is not { } bitmap) return null;
        return new Image { Source = bitmap, Width = size, Height = size, Stretch = Stretch.Uniform };
    }

    private void MoveCard(int from, int to)
    {
        var battle = Battle();
        var arr = PriorityIds();
        var ids = ReadIntIds(arr);
        if (from < 0 || to < 0 || from >= ids.Count || to >= ids.Count || from == to) return;

        if (!HasCustomPriorityValues(battle, ids))
        {
            var item = arr[from].DeepClone();
            arr.RemoveAt(from);
            arr.Insert(to, item);
            battle.Remove("priority_values");
            MarkChanged("battle");
            RenderCards();
            return;
        }

        var valueById = new Dictionary<int, double>(ids.Count);
        for (var i = 0; i < ids.Count; i++)
            valueById[ids[i]] = ReadPriorityValue(battle, ids[i], i);

        var movedId = ids[from];
        var movedItem = arr[from].DeepClone();
        arr.RemoveAt(from);
        arr.Insert(to, movedItem);

        if (Math.Abs(from - to) == 1)
        {
            var otherId = ids[to];
            (valueById[movedId], valueById[otherId]) = (valueById[otherId], valueById[movedId]);
        }
        else
        {
            ids.RemoveAt(from);
            ids.Insert(to, movedId);
            double newVal;
            if (to == 0)
            {
                var nextVal = valueById[ids[1]];
                newVal = nextVal >= 1.0 ? nextVal - 1.0 : 0.0;
            }
            else if (to == ids.Count - 1)
            {
                var prevVal = valueById[ids[to - 1]];
                newVal = Math.Min(9999.0, prevVal + 1.0);
            }
            else
            {
                var prevVal = valueById[ids[to - 1]];
                var nextVal = valueById[ids[to + 1]];
                if (Math.Abs(prevVal - nextVal) <= 1e-9)
                    newVal = prevVal;
                else if (nextVal - prevVal >= 2.0 - 1e-9)
                    newVal = Math.Floor(prevVal) + 1.0;
                else if (nextVal - prevVal >= 0.5 - 1e-9)
                    newVal = Math.Round(prevVal + nextVal, MidpointRounding.AwayFromZero) / 2.0;
                else
                    newVal = nextVal;
            }
            valueById[movedId] = Math.Clamp(newVal, 0.0, 9999.0);
        }

        var updatedMap = new JObject();
        foreach (var id in ReadIntIds(arr))
            updatedMap[id.ToString(CultureInfo.InvariantCulture)] = ToPriorityToken(valueById[id]);
        battle["priority_values"] = updatedMap;
        NormalizePriorityValues(battle);
        MarkChanged("battle");
        RenderCards();
    }

    private void MoveSwapOutCard(int from, int to)
    {
        var arr = SwapOutIds();
        if (from < 0 || to < 0 || from >= arr.Count || to >= arr.Count || from == to) return;
        var item = arr[from].DeepClone();
        arr.RemoveAt(from);
        arr.Insert(to, item);
        MarkChanged("swap_out");
        RenderCards();
    }

    public IReadOnlyList<HifLibraryCard> LibraryCards()
    {
        if (!_loaded || _store == null) return [];
        return Catalog.CardsOrdered
            .Select(c => new HifLibraryCard(c.Id, c.Name, c.Rarity, c.Plan, c.Type, c.SourceType, c.PriorityOnly))
            .ToList();
    }

    public IEnumerable<int> AcquisitionCardIds(string? profession = null) =>
        !_loaded || _store == null ? Enumerable.Empty<int>() : ReadIntIds(PreferredCardIds(profession));

    public IEnumerable<string> AcquisitionNames(string? profession = null) =>
        !_loaded || _store == null ? Enumerable.Empty<string>() : ReadIntIds(PreferredCardIds(profession)).Select(Catalog.CardName);

    public bool InList(HifLibraryTarget list, int cardId, string? profession = null)
    {
        if (!_loaded || _store == null) return false;
        var arr = list switch
        {
            HifLibraryTarget.Acquisition => PreferredCardIds(profession),
            HifLibraryTarget.SwapOut => SwapOutIds(profession),
            _ => PriorityIds(profession)
        };
        return ContainsIntId(arr, cardId);
    }

    public bool InList(HifLibraryTarget list, string name, string? profession = null) =>
        _loaded && _store != null && Catalog.CardIdByName.TryGetValue(name, out var id) && InList(list, id, profession);

    public bool CanAdd(HifLibraryTarget list, HifLibraryCard card) => _loaded && _store != null && Catalog.HasCard(card.Id) && list switch
    {
        HifLibraryTarget.Acquisition => !card.PriorityOnly,
        _ => true
    };

    public bool SetInList(HifLibraryTarget list, int cardId, bool include)
    {
        if (!_loaded || _store == null || !Catalog.HasCard(cardId)) return false;
        if (InList(list, cardId) == include) return true;
        var profession = _profession;
        var arr = list switch
        {
            HifLibraryTarget.Acquisition => PreferredCardIds(profession),
            HifLibraryTarget.SwapOut => SwapOutIds(profession),
            _ => PriorityIds(profession)
        };
        if (list == HifLibraryTarget.Priority)
        {
            var battle = Battle(profession);
            var existingIds = ReadIntIds(arr);
            var hadCustom = HasCustomPriorityValues(battle, existingIds);
            if (include)
            {
                double? appendedPrio = null;
                if (hadCustom && existingIds.Count > 0)
                {
                    var maxPrio = 0.0;
                    for (var i = 0; i < existingIds.Count; i++)
                        maxPrio = Math.Max(maxPrio, ReadPriorityValue(battle, existingIds[i], i));
                    MaterializePriorityValues(battle, existingIds);
                    appendedPrio = Math.Min(9999.0, Math.Floor(maxPrio) + 1.0);
                }
                SetIntId(arr, cardId, true);
                if (appendedPrio is { } prio)
                    ((JObject)battle["priority_values"]!)[cardId.ToString(CultureInfo.InvariantCulture)] = ToPriorityToken(prio);
                NormalizePriorityValues(battle);
            }
            else
            {
                if (hadCustom)
                    MaterializePriorityValues(battle, existingIds);
                SetIntId(arr, cardId, false);
                if (battle["priority_values"] is JObject pv)
                    pv.Remove(cardId.ToString(CultureInfo.InvariantCulture));
                NormalizePriorityValues(battle);
                var rules = CardRules(profession);
                for (var i = rules.Count - 1; i >= 0; i--)
                    if (rules[i] is JObject r && HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId)
                        rules.RemoveAt(i);
                SetIntId(HoldIds(profession), cardId, false);
                SetIntId(NoExtraIds(profession), cardId, false);
                SetCompressionExcluded(battle, cardId, false);
            }
        }
        else
        {
            SetIntId(arr, cardId, include);
            if (!include && list == HifLibraryTarget.SwapOut)
                SwapOutOptions(profession).Remove(cardId.ToString(CultureInfo.InvariantCulture));
        }
        var section = list switch
        {
            HifLibraryTarget.Acquisition => "acquisition",
            HifLibraryTarget.SwapOut => "swap_out",
            _ => "battle"
        };
        MarkChanged(section);
        RenderCards();
        return true;
    }

    public bool SetInList(HifLibraryTarget list, string name, bool include) =>
        _loaded && _store != null && Catalog.CardIdByName.TryGetValue(name, out var id) && SetInList(list, id, include);

    public string Status => _status.Text ?? "";

    private void MarkChanged(string section = "battle") => MarkProfessionChanged(section, _profession);

    private void MarkProfessionChanged(string section, string profession)
    {
        if (_store == null) return;
        _store.MarkDirty(section, profession);
        _save.IsEnabled = true;
        _status.Text = $"未保存：{string.Join("、", _store.DirtyProfessions.OrderBy(p => Array.IndexOf(Professions, p)))}";
    }

    protected override void SaveCore()
    {
        if (!_loaded || _store == null) return;
        try
        {
            _store.Save();
            _save.IsEnabled = false;
            RenderCards();
            _status.Text = $"{_profession}：策略已保存，本次运行中的任务不受影响，下次重新开始任务时生效。";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store.Catalog)
                : error.Message;
            _status.Text = $"保存失败：{displayError}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifPriorityEditor");
            LoggerHelper.Error("保存 HIF 战斗策略失败", error);
        }
    }
}
