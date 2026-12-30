using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed partial class HifPriorityPanel
{
    private enum PickKind { NewStart, ChangeStart, Candidate, Drink }

    private sealed record SequencePick(PickKind Kind, string? Slot = null, int? TargetCardId = null);

    private static readonly Dictionary<int, Bitmap?> DrinkIcons = new();
    private static readonly string[] PolicyHints =
    [
        "未衔接时按普通优先级正常出牌；起始卡打出后仍优先衔接。",
        "首次组合完成（或等待解除）前不单独出牌，手牌仅剩此类卡时会空过等待（策略等待）；编排触发条件不满足或确认末回合无追加回合时自动放开。",
        "始终留待起始卡衔接，不单独出牌，手牌仅剩此类卡时会空过等待（策略等待）；编排触发条件不满足或确认末回合无追加回合时自动放开。"
    ];

    private static readonly string TargetPolicyTooltip = string.Join(
        "\n\n",
        HifPlaySequenceConfig.PolicyLabels.Select((label, idx) => $"• {label}：{PolicyHints[idx]}"));

    private readonly ContentControl _sequenceChain = new();
    private readonly ContentControl _sequenceSettings = new();
    private readonly ContentControl _drinkPicker = new();
    private bool _sequenceMode;
    private int? _selectedSequenceId;
    private SequencePick? _pick;
    private HifCardPicker? _cardPicker;

    public Func<string, int, string?>? DrinkHint { get; set; }

    public event Action<int>? SequenceRequested;

    public int? SelectedSequenceCardId => _selectedSequenceId;

    public string? SelectedSequence => _selectedSequenceId is { } cid && _store != null ? Catalog.CardName(cid) : null;

    private const string PullSourceMakeHandRoomTooltip =
        "仅在持有上述饮料、除手牌张数外其他条件均满足且手牌满 5 张时生效（技能卡追加发动期间不触发）；若当前技能卡使用次数 ≥ 2，也可打出不抽牌的普通技能卡。不会打出消耗关键资源导致条件失效的卡，找不到安全卡时照常出牌、不空过。";

    private const string SequenceHelp =
        "前置与后置用饮\n打出起始卡前喝前置饮，打出后若仍处同一回合则喝后置饮（不检查后续卡是否在手，仍受编排触发条件与饮料上限约束）；后续卡的前置/后置饮仅在该卡作为衔接打出时生效。不加后续卡时即为单卡用饮。\n\n" +
        "编排触发条件\n全部满足时才启用整条编排（含前置/后置用饮、后续卡锁留、等待衔接与缺起始卡用饮）；不满足时按普通出牌处理，不强行触发。\n\n" +
        "后续衔接、锁留与缺后续卡用饮\n起始卡打出后按顺位衔接首个可用后续卡。设为「首次组合前先不出」或「只用于衔接」的后续卡在锁留期间手牌仅剩此类卡时会空过等待（策略等待），触发条件不满足或确认末回合无追加回合时自动放开。若后续卡均不在手，则会喝「缺后续卡用饮」（每次进入衔接最多喝一轮，即使等待回合 = 0 或末回合也会喝；后续卡已在手时不喝，组合完成后若未勾选「再次打出起始卡仍空过等待」则不再喝）。\n\n" +
        "先拿到后续卡时 · 缺起始卡用饮\n手牌已有后续卡且不含起始卡时，若同时满足编排触发条件与附加条件，按顺位择一喝 1 瓶饮料选出起始卡并立即打出（每场最多尝试一次；唯一限 1 回起始卡已用过进除外时不触发）；可选勾选在手牌满 5 张时先打出 1 张不抽牌的「使用数+1」卡腾出空位。\n\n" +
        "循环拦截与清理\n自动拦截循环编排，保存时自动清理无后续卡且无用饮的空编排；移出全部后续卡时同步清理缺后续卡用饮与缺起始卡用饮配置。";

    private static List<int> PullSourceDrinkIds(JObject rule)
    {
        if (rule["pull_source"] is not JObject ps || ps["drink_ids"] is not JArray arr) return [];
        var ids = new List<int>(arr.Count);
        foreach (var item in arr)
            if (HifStrategyV2Store.IsInt(item, out var id) && id > 0 && !ids.Contains(id))
                ids.Add(id);
        return ids;
    }

    private static bool PullSourceMakeHandRoom(JObject rule) =>
        rule["pull_source"] is JObject ps && ps["make_hand_room"]?.Type == JTokenType.Boolean && (bool)ps["make_hand_room"]!;

    private static void CleanupPullSource(JObject rule)
    {
        if (HifPlaySequenceConfig.Targets(rule).Count == 0 || rule["pull_source"] is not JObject ps)
        {
            rule.Remove("pull_source");
            return;
        }
        var ids = PullSourceDrinkIds(rule);
        if (ids.Count == 0)
        {
            rule.Remove("pull_source");
            return;
        }
        ps["drink_ids"] = new JArray(ids);
        if (ps["conditions"] is not JArray)
            ps["conditions"] = new JArray();
        if (ps["make_hand_room"]?.Type != JTokenType.Boolean || !(bool)ps["make_hand_room"]!)
            ps.Remove("make_hand_room");
    }

    public IReadOnlyDictionary<int, int> SequenceDrinkUses(string profession)
    {
        if (!_loaded || _store == null) return new Dictionary<int, int>();
        return PlaySequences(profession)
            .OfType<JObject>()
            .SelectMany(HifPlaySequenceConfig.DrinkUses)
            .GroupBy(id => id)
            .ToDictionary(g => g.Key, g => g.Count());
    }

    private string SequenceSummary(string profession, int sourceCardId)
    {
        var rule = HifPlaySequenceConfig.FindBySource(PlaySequences(profession), sourceCardId);
        if (rule == null) return "未设置";
        if (HifPlaySequenceConfig.IsEmpty(rule)) return "未设置，保存时去掉";
        var targets = HifPlaySequenceConfig.Targets(rule);
        var parts = new List<string>();
        if (targets.Count > 0)
        {
            parts.Add("→ " + string.Join("、", targets.Take(2).Select(Catalog.CardName)) + (targets.Count > 2 ? $" 等 {targets.Count} 张" : ""));
            parts.Add($"等 {(int?)rule["wait_turns"] ?? 0} 回合");
            parts.Add(HifPlaySequenceConfig.PolicyLabels[Math.Max(0, Array.IndexOf(HifPlaySequenceConfig.Policies, (string?)rule["target_policy"]))]);
        }
        var pullDrinks = PullSourceDrinkIds(rule).Count;
        var regularDrinks = HifPlaySequenceConfig.DrinkUses(rule).Count() - pullDrinks;
        if (regularDrinks > 0) parts.Add($"编排用饮 {regularDrinks} 处");
        if (pullDrinks > 0) parts.Add($"缺起始卡候选饮 {pullDrinks} 种");
        if (rule["conditions"] is JArray { Count: > 0 } conds) parts.Add($"战斗条件 {conds.Count} 项");
        return parts.Count == 0 ? "未设置，保存时去掉" : string.Join(" · ", parts);
    }

    private void RequestSequence(int sourceCardId)
    {
        var seqs = PlaySequences();
        if (HifPlaySequenceConfig.FindBySource(seqs, sourceCardId) == null)
        {
            seqs.Add(HifPlaySequenceConfig.NewRule(sourceCardId, Catalog));
            MarkChanged("sequences");
        }
        _selectedSequenceId = sourceCardId;
        _pick = null;
        SequenceRequested?.Invoke(sourceCardId);
    }

    private List<int> OrderedSequenceSourceIds(string profession)
    {
        var prio = ReadIntIds(PriorityIds(profession));
        return PlaySequences(profession)
            .OfType<JObject>()
            .Select(HifPlaySequenceConfig.SourceCardId)
            .Where(id => id > 0)
            .Distinct()
            .OrderBy(id => prio.IndexOf(id) is var idx && idx >= 0 ? idx : int.MaxValue)
            .ThenBy(id => id)
            .ToList();
    }

    private void RenderSequences()
    {
        RenderSequenceList();
        RenderSequenceDetail();
    }

    private void OpenPick(SequencePick? pick)
    {
        _pick = pick;
        RenderCards();
    }

    private void RenderSequenceList()
    {
        _rows.Children.Clear();
        var profession = _profession;
        var create = new Button
        {
            Content = "＋ 新建编排",
            Classes = { "Flat" },
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            Margin = new Thickness(2, 0, 2, 6)
        };
        ToolTip.SetTip(create, "选择起始卡，再添加后续卡或前后置用饮");
        create.Click += (_, _) => OpenPick(new SequencePick(PickKind.NewStart));
        _rows.Children.Add(create);

        var sourceIds = OrderedSequenceSourceIds(profession);
        if (_selectedSequenceId is { } sel && !sourceIds.Contains(sel)) _selectedSequenceId = null;
        if (_selectedSequenceId == null && _pick?.Kind != PickKind.NewStart) _selectedSequenceId = sourceIds.FirstOrDefault() is > 0 and var first ? first : null;

        if (sourceIds.Count == 0)
            _rows.Children.Add(new TextBlock
            {
                Text = "暂无出牌编排，点「新建编排」选择起始卡。",
                Opacity = HifTheme.SecondaryOpacity,
                Margin = new Thickness(6, 8),
                TextWrapping = TextWrapping.Wrap
            });

        foreach (var sourceId in sourceIds)
        {
            var rule = HifPlaySequenceConfig.FindBySource(PlaySequences(profession), sourceId);
            if (rule == null) continue;
            var name = Catalog.CardName(sourceId);
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 8 };
            if (CardIconControl(sourceId, 44) is { } image) row.Children.Add(image);
            var text = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
            text.Children.Add(new TextBlock { Text = name, TextWrapping = TextWrapping.Wrap });
            var targets = HifPlaySequenceConfig.Targets(rule);
            if (targets.Count > 0)
            {
                var chain = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 3 };
                chain.Children.Add(new TextBlock { Text = "→", FontSize = 11, Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center });
                foreach (var targetId in targets.Take(4))
                    if (HifCardPicker.Icon(targetId) is { } bitmap)
                        chain.Children.Add(new Image { Source = bitmap, Width = 22, Height = 22, Stretch = Stretch.Uniform });
                text.Children.Add(chain);
            }
            if (HifPlaySequenceConfig.IsEmpty(rule))
                text.Children.Add(new TextBlock
                {
                    Text = "未设置，保存时去掉",
                    FontSize = 11,
                    Opacity = HifTheme.SecondaryOpacity,
                    TextWrapping = TextWrapping.Wrap
                });
            Grid.SetColumn(text, 1);
            row.Children.Add(text);

            var selected = sourceId == _selectedSequenceId && _pick?.Kind != PickKind.NewStart;
            var border = new Border
            {
                Child = row,
                Padding = new Thickness(6, 4),
                CornerRadius = new CornerRadius(10),
                Tag = sourceId,
                BorderThickness = new Thickness(selected ? 2 : 1),
                Cursor = new Cursor(StandardCursorType.Hand)
            };
            border[!Border.BorderBrushProperty] = new DynamicResourceExtension(selected ? "SukiPrimaryColor" : "SukiLightBorderBrush");
            if (selected) border[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor5");
            border.PointerPressed += (_, _) =>
            {
                if (selected) return;
                _selectedSequenceId = sourceId;
                _pick = null;
                Dispatcher.UIThread.Post(RenderCards);
            };
            _rows.Children.Add(border);
        }
    }

    private void RenderSequenceDetail()
    {
        _detail.Children.Clear();
        _detailSubtitle = null;
        var profession = _profession;
        if (_pick?.Kind == PickKind.NewStart)
        {
            _detail.Children.Add(SectionTitle("新建编排", "点选一张技能卡作为起始卡（标「编」的卡会直接打开已有编排）。"));
            _detail.Children.Add(PickerBox("起始卡列表", CardPicker()));
            return;
        }
        if (_selectedSequenceId is not { } sourceId || HifPlaySequenceConfig.FindBySource(PlaySequences(profession), sourceId) is not { } rule)
        {
            _detail.Children.Add(new TextBlock
            {
                Text = "在左侧选择编排，或点「新建编排」。",
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
            return;
        }

        var name = Catalog.CardName(sourceId);
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"), ColumnSpacing = 12 };
        if (CardIconControl(sourceId, 56) is { } image) header.Children.Add(image);
        var title = new StackPanel { Spacing = 3, VerticalAlignment = VerticalAlignment.Center };
        title.Children.Add(new TextBlock { Text = name, FontSize = 16, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        var prioIdx = ReadIntIds(PriorityIds(profession)).IndexOf(sourceId);
        var targets = HifPlaySequenceConfig.Targets(rule);
        var prioText = prioIdx >= 0
            ? $"卡表第 {prioIdx + 1} 位 · 基础优先级 {FormatPriority(ReadPriorityValue(Battle(profession), sourceId, prioIdx))}"
            : $"未入卡表（按未配置卡默认优先级 {FormatPriority(ReadUnknownPriority(Battle(profession), profession))}）";
        var modeText = HifPlaySequenceConfig.IsEmpty(rule)
            ? "未配置（保存时去掉）"
            : targets.Count > 0
                ? $"组合 · {targets.Count} 张后续卡"
                : "单卡用饮";
        _detailSubtitle = new TextBlock
        {
            Text = modeText + " · " + prioText,
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        };
        title.Children.Add(_detailSubtitle);
        Grid.SetColumn(title, 1);
        header.Children.Add(title);
        var change = new Button { Content = "更换起始卡", Classes = { "Basic" }, VerticalAlignment = VerticalAlignment.Center };
        change.Click += (_, _) => OpenPick(new SequencePick(PickKind.ChangeStart));
        Grid.SetColumn(change, 2);
        header.Children.Add(change);
        _detail.Children.Add(header);

        _sequenceChain.Content = BuildChain(sourceId, rule);
        _detail.Children.Add(_sequenceChain);
        if (_pick != null)
            _detail.Children.Add(PickerBox(PickTitle(sourceId), _pick.Kind == PickKind.Drink ? DrinkPicker(rule) : CardPicker()));
        _sequenceSettings.Content = BuildSequenceSettings(rule);
        _detail.Children.Add(_sequenceSettings);

        var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
        var condBox = new StackPanel { Spacing = 8 };
        condBox.Children.Add(SectionTitle("编排触发条件", "全部满足时才启用本编排（含前置/后置用饮、后续卡锁留、等待衔接与缺起始卡用饮）；不满足时按普通出牌处理。"));
        condBox.Children.Add(new HifHudConditionEditor(
            conds,
            () => _profession,
            () =>
            {
                MarkChanged("sequences");
                RenderSequenceList();
            },
            "无条件（随时生效）。"));
        _detail.Children.Add(Section(condBox));

        var remove = new Button { Content = "删除编排", Classes = { "Basic" }, HorizontalAlignment = HorizontalAlignment.Left };
        ToolTip.SetTip(remove, "从当前编辑中删除此条编排（点顶部「保存」生效）");
        remove.Click += (_, _) =>
        {
            PlaySequences(profession).Remove(rule);
            _selectedSequenceId = null;
            _pick = null;
            MarkChanged("sequences");
            RenderCards();
        };
        _detail.Children.Add(remove);
    }

    private void RefreshSequence(bool settings = true)
    {
        RenderAuditBanner();
        RenderSequenceList();
        if (_selectedSequenceId is not { } sourceId || HifPlaySequenceConfig.FindBySource(PlaySequences(), sourceId) is not { } rule) return;
        if (_detailSubtitle != null)
        {
            var profession = _profession;
            var prioIdx = ReadIntIds(PriorityIds(profession)).IndexOf(sourceId);
            var targets = HifPlaySequenceConfig.Targets(rule);
            var prioText = prioIdx >= 0
                ? $"卡表第 {prioIdx + 1} 位 · 基础优先级 {FormatPriority(ReadPriorityValue(Battle(profession), sourceId, prioIdx))}"
                : $"未入卡表（按未配置卡默认优先级 {FormatPriority(ReadUnknownPriority(Battle(profession), profession))}）";
            var modeText = HifPlaySequenceConfig.IsEmpty(rule)
                ? "未配置（保存时去掉）"
                : targets.Count > 0
                    ? $"组合 · {targets.Count} 张后续卡"
                    : "单卡用饮";
            _detailSubtitle.Text = modeText + " · " + prioText;
        }
        _sequenceChain.Content = BuildChain(sourceId, rule);
        if (settings) _sequenceSettings.Content = BuildSequenceSettings(rule);
        if (_pick?.Kind == PickKind.Drink) _drinkPicker.Content = DrinkTiles(rule);
    }

    private static StackPanel SectionTitle(string title, string? hint = null)
    {
        var panel = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            VerticalAlignment = VerticalAlignment.Center
        };
        panel.Children.Add(new TextBlock
        {
            Text = title,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        if (!string.IsNullOrWhiteSpace(hint))
        {
            panel.Children.Add(new TooltipBlock
            {
                TooltipText = hint,
                VerticalAlignment = VerticalAlignment.Center
            });
        }
        return panel;
    }

    private static StackPanel SequenceSettingLabel(string label, string tooltip)
    {
        var panel = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            VerticalAlignment = VerticalAlignment.Center
        };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(new TooltipBlock { TooltipText = tooltip, VerticalAlignment = VerticalAlignment.Center });
        return panel;
    }

    private static Border Section(Control child) => new()
    {
        Child = child,
        Padding = new Thickness(12, 10),
        CornerRadius = new CornerRadius(8),
        BorderBrush = HifTheme.LineBrush,
        BorderThickness = new Thickness(1)
    };

    private static string SlotName(string slot) => slot switch
    {
        "before" => "前置",
        "after" => "后置",
        "pull_source" => "缺起始卡用饮",
        _ => "缺后续卡用饮"
    };

    private string PickTitle(int startId)
    {
        var start = Catalog.CardName(startId);
        return _pick switch
        {
            { Kind: PickKind.ChangeStart } => $"更换「{start}」起始卡（不可选已有编排或循环卡）",
            { Kind: PickKind.Candidate } => $"选择「{start}」后续卡（点击增删）",
            { Kind: PickKind.Drink, Slot: "waiting" } => $"选择「{start}」缺后续卡用饮（仅后续卡均不在手时喝，点击增删）",
            { Kind: PickKind.Drink, Slot: "pull_source" } => $"选择「{start}」先拿到后续卡时的缺起始卡用饮（多瓶按顺位择一喝 1 瓶，点击增删）",
            { Kind: PickKind.Drink } p => $"选择「{(p.TargetCardId is { } tid ? Catalog.CardName(tid) : start)}」{SlotName(p.Slot!)}饮料（点击增删）",
            _ => ""
        };
    }

    private Border PickerBox(string title, Control content, Action? onDone = null)
    {
        var body = new StackPanel { Spacing = 8 };
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
        head.Children.Add(new TextBlock { Text = title, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center });
        var done = new Button { Content = "完成", Classes = { "Flat" } };
        done.Click += (_, _) => (onDone ?? (() => OpenPick(null)))();
        Grid.SetColumn(done, 1);
        head.Children.Add(done);
        body.Children.Add(head);
        if (content.Parent is Decorator decorator) decorator.Child = null;
        else if (content.Parent is Panel panel) panel.Children.Remove(content);
        body.Children.Add(content);
        var box = Section(body);
        box[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor5");
        return box;
    }

    private Control BuildChain(int startId, JObject rule)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(SectionTitle("出牌顺序",
            "饮料从左到右各喝一瓶（缺饮/达上限自动跳过）；后置饮仅在同回合有效。"));
        body.Children.Add(ChainRow(DrinkSlot(rule, "before", null), CardNode(startId, true), DrinkSlot(rule, "after", null)));

        var targets = HifPlaySequenceConfig.Targets(rule);
        if (targets.Count > 0)
        {
            var followHeader = new StackPanel
            {
                Orientation = Orientation.Horizontal,
                Spacing = 4,
                VerticalAlignment = VerticalAlignment.Center
            };
            followHeader.Children.Add(new TextBlock
            {
                Text = "后续卡",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                VerticalAlignment = VerticalAlignment.Center
            });
            followHeader.Children.Add(new TooltipBlock
            {
                TooltipText = "按顺位衔接首个可用项，打完即完成组合。",
                VerticalAlignment = VerticalAlignment.Center
            });
            body.Children.Add(followHeader);
            for (var index = 0; index < targets.Count; index++)
            {
                var targetId = targets[index];
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("24,*,Auto"), ColumnSpacing = 6 };
                row.Children.Add(new TextBlock { Text = $"{index + 1}", Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center });
                var chain = ChainRow(DrinkSlot(rule, "before", targetId), CardNode(targetId, false), DrinkSlot(rule, "after", targetId));
                Grid.SetColumn(chain, 1);
                row.Children.Add(chain);
                var actions = new StackPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
                var from = index;
                foreach (var (text, delta, tip) in new[] { ("↑", -1, "上移"), ("↓", 1, "下移") })
                {
                    var to = from + delta;
                    var move = new Button { Content = text, Classes = { "Basic" }, Padding = new Thickness(8, 2), IsEnabled = to >= 0 && to < targets.Count };
                    ToolTip.SetTip(move, tip);
                    move.Click += (_, _) =>
                    {
                        var array = (JArray)rule["target_card_ids"]!;
                        (array[from], array[to]) = (array[to].DeepClone(), array[from].DeepClone());
                        SequenceChanged(rule, false);
                    };
                    actions.Children.Add(move);
                }
                var remove = new Button { Content = "×", Classes = { "Basic" }, Padding = new Thickness(8, 2) };
                ToolTip.SetTip(remove, "移出这张后续卡及它的饮料");
                remove.Click += (_, _) =>
                {
                    SetIntId((JArray)rule["target_card_ids"]!, targetId, false);
                    SequenceChanged(rule, true);
                };
                actions.Children.Add(remove);
                Grid.SetColumn(actions, 2);
                row.Children.Add(actions);
                body.Children.Add(row);
            }
        }
        var add = new Button { Content = "＋ 添加后续卡", Classes = { "Basic" }, HorizontalAlignment = HorizontalAlignment.Left };
        ToolTip.SetTip(add, "点卡按顺位加入后续卡");
        add.Click += (_, _) => OpenPick(new SequencePick(PickKind.Candidate));
        body.Children.Add(add);
        return Section(body);
    }

    private void SequenceChanged(JObject rule, bool settings)
    {
        CleanupPullSource(rule);
        HifPlaySequenceConfig.Normalize(rule, Catalog);
        var targets = HifPlaySequenceConfig.Targets(rule);
        var closePick = (targets.Count == 0 && _pick is { Kind: PickKind.Drink, Slot: "waiting" or "pull_source" })
            || (_pick is { Kind: PickKind.Drink, TargetCardId: { } tid } && !targets.Contains(tid));
        if (closePick) _pick = null;
        MarkChanged("sequences");
        Dispatcher.UIThread.Post(() =>
        {
            if (closePick) RenderCards();
            else RefreshSequence(settings);
            _cardPicker?.RefreshTiles();
        });
    }

    private static WrapPanel ChainRow(Control before, Control card, Control after)
    {
        var row = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        foreach (var item in new[] { before, Arrow(), card, Arrow(), after })
        {
            item.Margin = new Thickness(0, 0, 4, 4);
            item.VerticalAlignment = VerticalAlignment.Center;
            row.Children.Add(item);
        }
        return row;
    }

    private static TextBlock Arrow() => new() { Text = "→", Opacity = HifTheme.SecondaryOpacity, FontSize = 16 };

    private Control CardNode(int cardId, bool start)
    {
        var name = Catalog.CardName(cardId);
        var body = new StackPanel { Spacing = 2, HorizontalAlignment = HorizontalAlignment.Center };
        if (HifCardPicker.Icon(cardId) is { } bitmap)
            body.Children.Add(new Image { Source = bitmap, Width = 52, Height = 52, Stretch = Stretch.Uniform, HorizontalAlignment = HorizontalAlignment.Center });
        body.Children.Add(new TextBlock { Text = name, FontSize = 11, TextTrimming = TextTrimming.CharacterEllipsis, MaxWidth = 84, HorizontalAlignment = HorizontalAlignment.Center });
        var node = new Border
        {
            Child = body,
            Width = 92,
            Padding = new Thickness(4),
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(start ? 2 : 1)
        };
        node[!Border.BorderBrushProperty] = new DynamicResourceExtension(start ? "SukiPrimaryColor" : "SukiLightBorderBrush");
        ToolTip.SetTip(node, start ? $"起始卡「{name}」· 点击更换" : $"后续卡「{name}」");
        if (start)
        {
            node.Cursor = new Cursor(StandardCursorType.Hand);
            node.PointerPressed += (_, _) => Dispatcher.UIThread.Post(() => OpenPick(new SequencePick(PickKind.ChangeStart)));
        }
        return node;
    }

    private static Bitmap? DrinkIcon(int id)
    {
        if (DrinkIcons.TryGetValue(id, out var cached)) return cached;
        Bitmap? bitmap = null;
        var path = Path.Combine(HifLayout.ImageRoot, "hif", "hif_drink_icons", $"{id}.webp");
        try { if (File.Exists(path)) bitmap = new Bitmap(path); }
        catch (Exception error) when (error is IOException or NotSupportedException) { }
        DrinkIcons[id] = bitmap;
        return bitmap;
    }

    private Control DrinkSlot(JObject rule, string slot, int? targetCardId)
    {
        var panel = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };
        if (slot is not ("waiting" or "pull_source"))
        {
            panel.Children.Add(new TextBlock
            {
                Text = SlotName(slot),
                FontSize = 11,
                Opacity = HifTheme.SecondaryOpacity,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(0, 0, 4, 2)
            });
        }
        var drinkIds = slot == "pull_source"
            ? PullSourceDrinkIds(rule)
            : ReadIntIds(HifPlaySequenceConfig.Slot(rule, slot, targetCardId));
        foreach (var drinkId in drinkIds)
        {
            var drinkName = Catalog.DrinkName(drinkId);
            var chip = new Button { Classes = { "Basic" }, Padding = new Thickness(3), MinHeight = 0, Margin = new Thickness(0, 0, 3, 2), Tag = drinkId };
            var content = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 4 };
            if (DrinkIcon(drinkId) is { } bitmap)
                content.Children.Add(new Image { Source = bitmap, Width = 28, Height = 28, Stretch = Stretch.Uniform });
            content.Children.Add(new TextBlock
            {
                Text = drinkName,
                FontSize = 11,
                MaxWidth = 96,
                TextTrimming = TextTrimming.CharacterEllipsis,
                VerticalAlignment = VerticalAlignment.Center
            });
            var hint = DrinkHint?.Invoke(_profession, drinkId);
            if (hint != null)
                content.Children.Add(new TextBlock { Text = "!", FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Top, Foreground = Brushes.OrangeRed });
            chip.Content = content;
            ToolTip.SetTip(chip, drinkName + (hint != null ? $"\n{hint}" : "") + "\n点击移出");
            chip.Click += (_, _) =>
            {
                if (slot == "pull_source")
                {
                    TogglePullSourceDrink(rule, drinkId);
                }
                else
                {
                    SetIntId(HifPlaySequenceConfig.Slot(rule, slot, targetCardId), drinkId, false);
                    SequenceChanged(rule, slot == "waiting");
                }
            };
            panel.Children.Add(chip);
        }
        var open = _pick is { Kind: PickKind.Drink } pick && pick.Slot == slot && pick.TargetCardId == targetCardId;
        var add = new Button { Content = "＋", Classes = { open ? "Flat" : "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0, Margin = new Thickness(0, 0, 0, 2), Tag = $"{slot}:{targetCardId}" };
        ToolTip.SetTip(add, slot switch
        {
            "waiting" => "添加缺后续卡用饮",
            "pull_source" => "添加缺起始卡用饮",
            _ => $"添加{SlotName(slot)}饮料"
        });
        add.Click += (_, _) => OpenPick(open ? null : new SequencePick(PickKind.Drink, slot, targetCardId));
        panel.Children.Add(add);
        return panel;
    }

    private Control DrinkPicker(JObject rule)
    {
        _drinkPicker.Content = DrinkTiles(rule);
        if (_drinkPicker.Parent is Decorator decorator) decorator.Child = null;
        else if (_drinkPicker.Parent is Panel panel) panel.Children.Remove(_drinkPicker);
        return _drinkPicker;
    }

    private Control DrinkTiles(JObject rule)
    {
        var tiles = new WrapPanel { Orientation = Orientation.Horizontal };
        if (_pick is not { Kind: PickKind.Drink } pick || pick.Slot is not { } slot) return tiles;
        var chosen = slot == "pull_source"
            ? PullSourceDrinkIds(rule)
            : ReadIntIds(HifPlaySequenceConfig.Slot(rule, slot, pick.TargetCardId));
        foreach (var drink in Catalog.DrinksOrdered)
        {
            var id = drink.Id;
            var name = drink.Name;
            var order = chosen.IndexOf(id);
            var hint = DrinkHint?.Invoke(_profession, id);
            var body = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 6 };
            var icon = new Grid { Width = 36, Height = 36 };
            if (DrinkIcon(id) is { } bitmap) icon.Children.Add(new Image { Source = bitmap, Width = 36, Height = 36, Stretch = Stretch.Uniform });
            if (order >= 0)
            {
                var badge = new Border
                {
                    CornerRadius = new CornerRadius(6),
                    Padding = new Thickness(4, 0),
                    HorizontalAlignment = HorizontalAlignment.Right,
                    VerticalAlignment = VerticalAlignment.Top,
                    Child = new TextBlock { Text = $"{order + 1}", FontSize = 10, Foreground = Brushes.White, FontWeight = FontWeight.SemiBold }
                };
                badge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                icon.Children.Add(badge);
            }
            body.Children.Add(icon);
            var text = new StackPanel { VerticalAlignment = VerticalAlignment.Center };
            text.Children.Add(new TextBlock { Text = name, FontSize = 11, TextWrapping = TextWrapping.Wrap });
            text.Children.Add(new TextBlock
            {
                Text = hint ?? $"{drink.Rarity} · {HifCardPicker.PlanName(drink.Plan)}",
                FontSize = 10,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
            Grid.SetColumn(text, 1);
            body.Children.Add(text);
            var tile = new Border
            {
                Child = body,
                Width = 150,
                Margin = new Thickness(0, 0, 6, 6),
                Padding = new Thickness(6),
                CornerRadius = new CornerRadius(10),
                BorderThickness = new Thickness(2),
                Cursor = new Cursor(StandardCursorType.Hand),
                Tag = id
            };
            if (order >= 0)
            {
                tile[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                tile[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
            }
            else
            {
                tile.BorderBrush = Brushes.Transparent;
                tile[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
            }
            var orderTip = order >= 0
                ? (slot == "pull_source" ? $"\n顺位第 {order + 1}（择一喝 1 瓶） · 点击移出" : $"\n第 {order + 1} 瓶 · 点击移出")
                : "\n点击加入";
            ToolTip.SetTip(tile, name + (hint != null ? $"\n提示：{hint}（仍可加入）" : "") + orderTip);
            tile.PointerPressed += (_, e) =>
            {
                if (!e.GetCurrentPoint(tile).Properties.IsLeftButtonPressed) return;
                ToggleDrink(rule, slot, pick.TargetCardId, id);
            };
            tiles.Children.Add(tile);
        }
        return tiles;
    }

    public bool ToggleSequenceDrink(int startCardId, string slot, int? targetCardId, int drinkId)
    {
        if (!_loaded || _store == null || !Catalog.HasDrink(drinkId)) return false;
        var rule = HifPlaySequenceConfig.FindBySource(PlaySequences(), startCardId);
        if (rule == null) return false;
        if (targetCardId is { } tid && !HifPlaySequenceConfig.Targets(rule).Contains(tid)) return false;
        if (slot is "waiting" or "pull_source" && HifPlaySequenceConfig.Targets(rule).Count == 0) return false;
        if (slot == "pull_source" && targetCardId != null) return false;
        ToggleDrink(rule, slot, targetCardId, drinkId);
        return true;
    }

    private void TogglePullSourceDrink(JObject rule, int drinkId)
    {
        if (HifPlaySequenceConfig.Targets(rule).Count == 0) return;
        var ids = PullSourceDrinkIds(rule);
        if (ids.Remove(drinkId))
        {
            if (ids.Count == 0)
            {
                rule.Remove("pull_source");
            }
            else if (rule["pull_source"] is JObject ps)
            {
                ps["drink_ids"] = new JArray(ids);
            }
        }
        else
        {
            var ps = rule["pull_source"] as JObject;
            if (ps == null)
            {
                ps = new JObject
                {
                    ["drink_ids"] = new JArray(),
                    ["conditions"] = new JArray()
                };
                rule["pull_source"] = ps;
            }
            ids.Add(drinkId);
            ps["drink_ids"] = new JArray(ids);
            if (ps["conditions"] is not JArray)
                ps["conditions"] = new JArray();
        }
        SequenceChanged(rule, settings: true);
    }

    private void ToggleDrink(JObject rule, string slot, int? targetCardId, int drinkId)
    {
        if (slot == "pull_source")
        {
            TogglePullSourceDrink(rule, drinkId);
            return;
        }
        var array = HifPlaySequenceConfig.Slot(rule, slot, targetCardId);
        var present = ContainsIntId(array, drinkId);
        SetIntId(array, drinkId, !present);
        SequenceChanged(rule, slot == "waiting");
    }

    private Control BuildSequenceSettings(JObject rule)
    {
        if (HifPlaySequenceConfig.Targets(rule).Count == 0)
            return new TextBlock
            {
                Text = "添加后续卡后可配置等待回合、再次等待、后续卡出牌方式、缺后续卡用饮与先拿到后续卡时的缺起始卡用饮。",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            };
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(SectionTitle("组合设置", "后续卡不在手牌时的等待与衔接策略。"));

        var waitRow = new Grid { ColumnDefinitions = new ColumnDefinitions("116,*"), ColumnSpacing = 10 };
        waitRow.Children.Add(SequenceSettingLabel(
            "等待回合",
            "后续卡不在手时最多空过等待回合数；0 表示不空过，手牌已有后续卡仍会衔接。"));
        var wait = new NumericUpDown
        {
            Minimum = 0,
            Maximum = 6,
            Increment = 1,
            Width = 100,
            FormatString = "0",
            Name = "wait_turns",
            Value = Math.Clamp((int?)rule["wait_turns"] ?? 3, 0, 6),
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Center
        };
        wait.ValueChanged += (_, _) =>
        {
            if (wait.Value is not { } value) return;
            var iv = Math.Clamp((int)Math.Round(value), 0, 6);
            if (iv != value) wait.Value = iv;
            if (iv == (int?)rule["wait_turns"]) return;
            rule["wait_turns"] = iv;
            MarkChanged("sequences");
            RenderSequenceList();
        };
        Grid.SetColumn(wait, 1);
        waitRow.Children.Add(wait);
        body.Children.Add(waitRow);

        var repeat = new CheckBox
        {
            Content = "组合完成后，再次打出起始卡仍空过等待",
            IsChecked = (bool?)rule["wait_after_success"] == true,
            Name = "wait_after_success"
        };
        ToolTip.SetTip(repeat, "勾选后，本场已完成过一次组合，再次打出起始卡时仍会空过等待并喝「缺后续卡用饮」；取消勾选时，手牌已有后续卡仍会衔接，仅不再空过等待也不喝缺后续卡用饮。");
        repeat.IsCheckedChanged += (_, _) =>
        {
            rule["wait_after_success"] = repeat.IsChecked == true;
            MarkChanged("sequences");
        };
        body.Children.Add(repeat);

        var policyRow = new Grid { ColumnDefinitions = new ColumnDefinitions("116,*"), ColumnSpacing = 10 };
        policyRow.Children.Add(SequenceSettingLabel("后续卡出牌", TargetPolicyTooltip));
        var policy = new HifSegmented(HifPlaySequenceConfig.PolicyLabels) { Name = "target_policy" };
        for (var i = 0; i < policy.Items.Count && i < PolicyHints.Length; i++)
            ToolTip.SetTip(policy.Items[i], PolicyHints[i]);
        policy.Select(Math.Max(0, Array.IndexOf(HifPlaySequenceConfig.Policies, (string?)rule["target_policy"])));
        policy.SelectionRequested += index =>
        {
            rule["target_policy"] = HifPlaySequenceConfig.Policies[index];
            policy.Select(index);
            MarkChanged("sequences");
            RenderSequenceList();
        };
        Grid.SetColumn(policy, 1);
        policyRow.Children.Add(policy);
        body.Children.Add(policyRow);

        var waitingRow = new Grid { ColumnDefinitions = new ColumnDefinitions("116,*"), ColumnSpacing = 10 };
        waitingRow.Children.Add(SequenceSettingLabel(
            "缺后续卡用饮",
            "仅在后续卡均不在手时喝（每次进入衔接最多喝一轮，即使等待回合 = 0 或末回合也会喝；后续卡已在手时不喝，与起始卡「后置」不看后续卡是否在手区分；组合完成后若未勾选「再次打出起始卡仍空过等待」则不再喝）；弹出选卡页时按后续卡顺位选。"));
        var waitingSlot = DrinkSlot(rule, "waiting", null);
        Grid.SetColumn(waitingSlot, 1);
        waitingRow.Children.Add(waitingSlot);
        body.Children.Add(waitingRow);

        var wrapper = new StackPanel { Spacing = 10 };
        wrapper.Children.Add(Section(body));
        wrapper.Children.Add(BuildPullSourceSection(rule));
        return wrapper;
    }

    private Border BuildPullSourceSection(JObject rule)
    {
        var pullBody = new StackPanel { Spacing = 10 };
        pullBody.Children.Add(SectionTitle(
            "先拿到后续卡时 · 缺起始卡用饮",
            "手牌已有后续卡且不含起始卡时，若同时满足编排触发条件与下方附加条件，按顺位择一喝 1 瓶饮料选出起始卡并立即打出（每场最多尝试一次；唯一限 1 回起始卡已用过进除外时不触发）。"));

        var drinkRow = new Grid { ColumnDefinitions = new ColumnDefinitions("96,*"), ColumnSpacing = 10 };
        drinkRow.Children.Add(new TextBlock { Text = "候选饮料", VerticalAlignment = VerticalAlignment.Center });
        var drinkSlot = DrinkSlot(rule, "pull_source", null);
        Grid.SetColumn(drinkSlot, 1);
        drinkRow.Children.Add(drinkSlot);
        pullBody.Children.Add(drinkRow);

        if (rule["pull_source"] is JObject pullSource && PullSourceDrinkIds(rule).Count > 0)
        {
            var pullConds = pullSource["conditions"] as JArray ?? (JArray)(pullSource["conditions"] = new JArray());
            pullBody.Children.Add(new TextBlock
            {
                Text = "缺起始卡用饮附加条件",
                FontSize = 12,
                FontWeight = FontWeight.SemiBold
            });
            pullBody.Children.Add(new HifHudConditionEditor(
                pullConds,
                () => _profession,
                () =>
                {
                    MarkChanged("sequences");
                    RenderSequenceList();
                },
                "无附加条件（仍受下方编排触发条件约束）。")
            {
                Name = "PullSourceConditionsEditor"
            });

            var makeRoomRow = new Grid
            {
                ColumnDefinitions = new ColumnDefinitions("*,Auto"),
                ColumnSpacing = 4,
                HorizontalAlignment = HorizontalAlignment.Left
            };
            var makeRoom = new CheckBox
            {
                Name = "PullSourceMakeHandRoomCheckBox",
                Content = new TextBlock
                {
                    Text = "手牌满 5 张时先打出 1 张不抽牌的「使用数+1」卡腾出空位",
                    TextWrapping = TextWrapping.Wrap
                },
                IsChecked = PullSourceMakeHandRoom(rule),
                VerticalAlignment = VerticalAlignment.Center
            };
            makeRoom.IsCheckedChanged += (_, _) =>
            {
                if (makeRoom.IsChecked == true) pullSource["make_hand_room"] = true;
                else pullSource.Remove("make_hand_room");
                MarkChanged("sequences");
                RenderSequenceList();
            };
            var makeRoomTip = new TooltipBlock
            {
                Name = "PullSourceMakeHandRoomTooltip",
                TooltipText = PullSourceMakeHandRoomTooltip,
                VerticalAlignment = VerticalAlignment.Center
            };
            makeRoomRow.Children.Add(makeRoom);
            Grid.SetColumn(makeRoomTip, 1);
            makeRoomRow.Children.Add(makeRoomTip);
            pullBody.Children.Add(makeRoomRow);
        }

        var section = Section(pullBody);
        section.Name = "PullSourceSection";
        return section;
    }

    private HifCardPicker CardPicker()
    {
        if (_cardPicker == null)
        {
            _cardPicker = new HifCardPicker(LibraryCards(), () => _profession)
            {
                Height = 460,
                PreferredSectionTitle = "当前卡表已配",
                Allowed = card => Catalog.HasCard(card.Id),
                Preferred = card => ContainsIntId(PriorityIds(), card.Id),
                Describe = DescribePick,
                Clicked = PickCard,
                Failure = () => _status.Text ?? "",
                CountText = (visible, allowed) => (_pick?.Kind is PickKind.NewStart or PickKind.ChangeStart
                    ? "选择起始卡"
                    : $"选择后续卡（已选 {HifPlaySequenceConfig.Targets(CurrentSequence() ?? new JObject()).Count} 张）") +
                    $" · 显示 {visible}/{allowed} 张"
            };
        }
        _cardPicker.Refresh();
        return _cardPicker;
    }

    private JObject? CurrentSequence() => _selectedSequenceId is { } cid ? HifPlaySequenceConfig.FindBySource(PlaySequences(), cid) : null;

    private bool CanRenameStart(int newCardId)
    {
        if (_selectedSequenceId is not { } oldId) return false;
        var seqs = PlaySequences();
        var rule = HifPlaySequenceConfig.FindBySource(seqs, oldId);
        if (rule == null) return false;
        var targets = HifPlaySequenceConfig.Targets(rule);
        if (targets.Contains(newCardId)) return false;
        if (HifPlaySequenceConfig.FindBySource(seqs, newCardId) != null) return false;
        var clone = (JArray)seqs.DeepClone();
        var moved = HifPlaySequenceConfig.FindBySource(clone, oldId)!;
        moved["source_card_id"] = newCardId;
        HifPlaySequenceConfig.Normalize(moved, Catalog);
        return targets.All(targetId => !HifPlaySequenceConfig.WouldCycle(clone, newCardId, targetId));
    }

    private HifCardPicker.TileState DescribePick(HifLibraryCard card)
    {
        var seqs = PlaySequences();
        var detail = HifCardPicker.CardDetail(card);
        if (_pick?.Kind is PickKind.NewStart or PickKind.ChangeStart)
        {
            var current = _pick.Kind == PickKind.ChangeStart && card.Id == _selectedSequenceId;
            var existing = HifPlaySequenceConfig.FindBySource(seqs, card.Id) != null;
            var isCurrentTarget = _pick.Kind == PickKind.ChangeStart
                && CurrentSequence() is { } curSeq
                && HifPlaySequenceConfig.Targets(curSeq).Contains(card.Id);
            var blocked = _pick.Kind == PickKind.ChangeStart && !current && (existing || !CanRenameStart(card.Id));
            var hint = current ? "当前起始卡"
                : existing ? (_pick.Kind == PickKind.NewStart ? "已有编排，点击打开" : "已有编排的卡不能作起始卡")
                : isCurrentTarget ? "已是当前编排的后续卡，不能同时作起始卡"
                : blocked ? "会形成循环，不能作起始卡"
                : "点击选为起始卡";
            return new HifCardPicker.TileState(current, blocked, existing ? "编" : "", detail + "\n" + hint);
        }
        if (CurrentSequence() is not { } rule || _selectedSequenceId is not { } startId)
            return new HifCardPicker.TileState(false, true, "", detail);
        var targets = HifPlaySequenceConfig.Targets(rule);
        var index = targets.IndexOf(card.Id);
        if (index >= 0) return new HifCardPicker.TileState(true, false, $"{index + 1}", detail + $"\n第 {index + 1} 张后续卡 · 点击移出");
        if (card.Id == startId) return new HifCardPicker.TileState(false, true, "起", detail + "\n起始卡本身");
        if (HifPlaySequenceConfig.WouldCycle(seqs, startId, card.Id))
            return new HifCardPicker.TileState(false, true, "", detail + "\n会形成循环，不能加入");
        return new HifCardPicker.TileState(false, false, "", detail + "\n点击加入后续卡末尾");
    }

    public bool PickCard(HifLibraryCard card)
    {
        if (!_loaded || _store == null || !Catalog.HasCard(card.Id)) return false;
        var profession = _profession;
        var seqs = PlaySequences(profession);
        switch (_pick?.Kind)
        {
            case PickKind.NewStart:
                if (HifPlaySequenceConfig.FindBySource(seqs, card.Id) == null)
                {
                    seqs.Add(HifPlaySequenceConfig.NewRule(card.Id, Catalog));
                    MarkChanged("sequences");
                }
                _selectedSequenceId = card.Id;
                _pick = new SequencePick(PickKind.Candidate);
                Dispatcher.UIThread.Post(RenderCards);
                return true;
            case PickKind.ChangeStart:
                if (_selectedSequenceId is not { } oldId || card.Id == oldId) return true;
                if (!CanRenameStart(card.Id))
                {
                    _status.Text = $"「{card.Name}」不能作起始卡：已有编排或会形成循环";
                    return false;
                }
                var moved = HifPlaySequenceConfig.FindBySource(seqs, oldId);
                if (moved == null) return false;
                moved["source_card_id"] = card.Id;
                HifPlaySequenceConfig.Normalize(moved, Catalog);
                _selectedSequenceId = card.Id;
                _pick = null;
                MarkChanged("sequences");
                Dispatcher.UIThread.Post(RenderCards);
                return true;
            case PickKind.Candidate:
                if (_selectedSequenceId is not { } startId || HifPlaySequenceConfig.FindBySource(seqs, startId) is not { } rule) return false;
                var targets = (JArray)rule["target_card_ids"]!;
                var exists = ContainsIntId(targets, card.Id);
                if (exists)
                {
                    SetIntId(targets, card.Id, false);
                }
                else
                {
                    if (card.Id == startId || HifPlaySequenceConfig.WouldCycle(seqs, startId, card.Id))
                    {
                        _status.Text = $"无法加入「{card.Name}」：起始卡本身或会形成循环";
                        return false;
                    }
                    targets.Add(card.Id);
                }
                CleanupPullSource(rule);
                HifPlaySequenceConfig.Normalize(rule, Catalog);
                MarkChanged("sequences");
                RefreshSequence();
                return true;
        }
        return false;
    }

    public void OpenSequencePick(string kind, string? slot = null, int? targetCardId = null)
    {
        var pick = kind switch
        {
            "new" => new SequencePick(PickKind.NewStart),
            "start" => new SequencePick(PickKind.ChangeStart),
            "candidate" => new SequencePick(PickKind.Candidate),
            "drink" => new SequencePick(PickKind.Drink, slot ?? "before", targetCardId),
            _ => null
        };
        OpenPick(pick);
    }

    public void SelectSequence(int? cardId)
    {
        _selectedSequenceId = cardId;
        _pick = null;
        if (_loaded) RenderCards();
    }

    public void SelectSequence(string? cardName)
    {
        var cid = cardName != null && _store != null && Catalog.CardIdByName.TryGetValue(cardName, out var found) ? found : (int?)null;
        SelectSequence(cid);
    }
}
