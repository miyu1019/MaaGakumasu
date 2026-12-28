using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>
/// 「出牌编排」标签（Schema v2）：
/// 以整数 source_card_id 为起始卡单位，设置整数 drink_id 前置/后置/等待用饮、后续候选 target_card_ids、等待策略及 HUD 触发条件。
/// </summary>
public sealed partial class HifPriorityPanel
{
    private enum PickKind { NewStart, ChangeStart, Candidate, Drink }

    /// <summary>右侧打开的选择区：选起始卡、更换起始卡、加后续卡，或为某个位置选饮料（全部按整数 ID）。</summary>
    private sealed record SequencePick(PickKind Kind, string? Slot = null, int? TargetCardId = null);

    private static readonly Dictionary<int, Bitmap?> DrinkIcons = new();
    private static readonly string[] PolicyHints =
    [
        "后续卡也按普通优先级单独出牌。",
        "首次组合完成前，后续卡留给衔接，不单独出牌。",
        "后续卡只用于衔接，完成组合或等待超时后也不单独出牌。"
    ];

    private readonly ContentControl _sequenceChain = new();
    private readonly ContentControl _sequenceSettings = new();
    private readonly ContentControl _drinkPicker = new();
    private bool _sequenceMode;
    private int? _selectedSequenceId;
    private SequencePick? _pick;
    private HifCardPicker? _cardPicker;

    /// <summary>饮料在该职业按当前设置不会被喝时的说明（来自饮料面板的编辑数据）；参数为职业、整数 drink_id。</summary>
    public Func<string, int, string?>? DrinkHint { get; set; }

    /// <summary>出牌优先级详情中点「编辑出牌编排」；页面切到「出牌编排」标签。</summary>
    public event Action<int>? SequenceRequested;

    /// <summary>当前选中的编排起始卡 ID。</summary>
    public int? SelectedSequenceCardId => _selectedSequenceId;

    /// <summary>当前选中的编排起始卡名称（目录解析）。</summary>
    public string? SelectedSequence => _selectedSequenceId is { } cid && _store != null ? Catalog.CardName(cid) : null;

    private const string SequenceHelp =
        "出牌编排（Schema v2）\n以起始卡为入口，存储为整数 card_id 与 drink_id。起始卡被选中出牌时先喝前置饮料、打出起始卡、仍在同一回合时再喝后置饮料；没有后续卡的编排只给该卡前后用饮。\n\n" +
        "HUD 触发条件\n每条编排可内联配置 HUD 条件（例如属性色环、绝对倍率、剩余回合或左侧 Buff 正向检出），条件不满足时按普通出牌处理，不强行触发组合。\n\n" +
        "后续候选与等待用饮\n起始卡打出后按顺序衔接第一张可用候选，打完即完成组合；候选都不在手牌且准备空过等待前喝等待用饮，用饮后选卡按候选顺位。\n\n" +
        "禁止循环与空编排\n编辑器自动拦截循环引用，保存时清理没有任何后续卡和用饮的空编排。";

    /// <summary>饮料面板用：该职业各饮料（drink_id）被出牌编排引用的次数。</summary>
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
        var targets = HifPlaySequenceConfig.Targets(rule);
        var parts = new List<string>();
        if (targets.Count > 0)
        {
            parts.Add("→ " + string.Join("、", targets.Take(2).Select(Catalog.CardName)) + (targets.Count > 2 ? $" 等 {targets.Count} 张" : ""));
            parts.Add($"等 {(int?)rule["wait_turns"] ?? 0} 回合");
            parts.Add(HifPlaySequenceConfig.PolicyLabels[Math.Max(0, Array.IndexOf(HifPlaySequenceConfig.Policies, (string?)rule["target_policy"]))]);
        }
        var drinks = HifPlaySequenceConfig.DrinkUses(rule).Count();
        if (drinks > 0) parts.Add($"用饮 {drinks} 处");
        if (rule["conditions"] is JArray { Count: > 0 } conds) parts.Add($"HUD条件 {conds.Count} 项");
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
            Content = "＋ 新建组合",
            Classes = { "Flat" },
            HorizontalAlignment = HorizontalAlignment.Stretch,
            HorizontalContentAlignment = HorizontalAlignment.Center,
            Margin = new Thickness(2, 0, 2, 6)
        };
        ToolTip.SetTip(create, "点卡选择起始卡；之后添加后续卡，或只给这张卡设置前置、后置饮料");
        create.Click += (_, _) => OpenPick(new SequencePick(PickKind.NewStart));
        _rows.Children.Add(create);

        var sourceIds = OrderedSequenceSourceIds(profession);
        if (_selectedSequenceId is { } sel && !sourceIds.Contains(sel)) _selectedSequenceId = null;
        if (_selectedSequenceId == null && _pick?.Kind != PickKind.NewStart) _selectedSequenceId = sourceIds.FirstOrDefault() is > 0 and var first ? first : null;

        if (sourceIds.Count == 0)
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业还没有出牌编排。点「新建组合」选择起始卡。",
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
            var summary = new TextBlock { Text = SequenceSummary(profession, sourceId), FontSize = 11, TextWrapping = TextWrapping.Wrap };
            summary[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
            text.Children.Add(summary);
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
        var profession = _profession;
        if (_pick?.Kind == PickKind.NewStart)
        {
            _detail.Children.Add(SectionTitle("新建组合", "点卡选择起始卡；已有编排的卡（标「编」）会直接打开它的编排。"));
            _detail.Children.Add(PickerBox("选择起始卡", CardPicker()));
            return;
        }
        if (_selectedSequenceId is not { } sourceId || HifPlaySequenceConfig.FindBySource(PlaySequences(profession), sourceId) is not { } rule)
        {
            _detail.Children.Add(new TextBlock
            {
                Text = "在左侧选择一条出牌编排，或点「新建组合」。",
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
        title.Children.Add(new TextBlock
        {
            Text = (targets.Count > 0 ? $"组合 · {targets.Count} 张后续候选" : "单卡用饮 · 没有后续卡") + " · " +
                   (prioIdx >= 0 ? $"出牌卡表第 {prioIdx + 1} 位" : "不在出牌卡表中，按兜底优先级出牌"),
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        });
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

        // 内联编排 HUD 触发条件编辑器
        var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
        var condBox = new StackPanel { Spacing = 8 };
        condBox.Children.Add(SectionTitle("编排触发条件（HUD 条件）", "仅当下列 HUD 条件全部满足时触发此出牌编排；留空则随时生效。"));
        condBox.Children.Add(new HifHudConditionEditor(
            conds,
            () => _profession,
            () =>
            {
                MarkChanged("sequences");
                RenderSequenceList();
            },
            "未设置 HUD 触发条件（打出起始卡即按编排执行）。"));
        _detail.Children.Add(Section(condBox));

        var remove = new Button { Content = "删除编排", Classes = { "Basic" }, HorizontalAlignment = HorizontalAlignment.Left };
        ToolTip.SetTip(remove, "删除这张起始卡的后续卡、饮料、等待设置与 HUD 条件");
        remove.Click += (_, _) =>
        {
            PlaySequences(profession).Remove(rule);
            _selectedSequenceId = null;
            _pick = null;
            MarkChanged("sequences");
            RenderCards();
            LoggerHelper.UserAction("删除 HIF 出牌编排", $"职业={profession}, 起始卡={name}, ID={sourceId}", operation: "HifPriorityEditor");
        };
        _detail.Children.Add(remove);
    }

    private void RefreshSequence(bool settings = true)
    {
        RenderSequenceList();
        if (_selectedSequenceId is not { } sourceId || HifPlaySequenceConfig.FindBySource(PlaySequences(), sourceId) is not { } rule) return;
        _sequenceChain.Content = BuildChain(sourceId, rule);
        if (settings) _sequenceSettings.Content = BuildSequenceSettings(rule);
        if (_pick?.Kind == PickKind.Drink) _drinkPicker.Content = DrinkTiles(rule);
    }

    private static StackPanel SectionTitle(string title, string hint)
    {
        var panel = new StackPanel { Spacing = 2 };
        panel.Children.Add(new TextBlock { Text = title, FontWeight = FontWeight.SemiBold });
        panel.Children.Add(new TextBlock { Text = hint, FontSize = 12, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap });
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

    private static string SlotName(string slot) => slot switch { "before" => "前置", "after" => "后置", _ => "等待" };

    private string PickTitle(int startId)
    {
        var start = Catalog.CardName(startId);
        return _pick switch
        {
            { Kind: PickKind.ChangeStart } => $"更换「{start}」的起始卡 · 已有编排的卡和会形成循环的卡不能选",
            { Kind: PickKind.Candidate } => $"为「{start}」选择后续卡 · 点卡按顺序加入，再点一次移出",
            { Kind: PickKind.Drink, Slot: "waiting" } => $"「{start}」的等待用饮 · 后续卡都不在手牌、准备空过等待前喝；按点选顺序，再点一次移出",
            { Kind: PickKind.Drink } p => $"「{(p.TargetCardId is { } tid ? Catalog.CardName(tid) : start)}」的{SlotName(p.Slot!)}饮料 · 按点选顺序喝，再点一次移出",
            _ => ""
        };
    }

    private Border PickerBox(string title, Control content)
    {
        var body = new StackPanel { Spacing = 8 };
        var head = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 8 };
        head.Children.Add(new TextBlock { Text = title, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center });
        var done = new Button { Content = "完成", Classes = { "Flat" } };
        done.Click += (_, _) => OpenPick(null);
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
            "饮料按从左到右的顺序各喝一瓶；饮料栏里没有、已达上限或该场关闭的饮料跳过，照常出牌。后置饮料只在打出后仍是同一回合时喝。"));
        body.Children.Add(ChainRow(DrinkSlot(rule, "before", null), CardNode(startId, true), DrinkSlot(rule, "after", null)));

        var targets = HifPlaySequenceConfig.Targets(rule);
        if (targets.Count > 0)
        {
            body.Children.Add(new TextBlock
            {
                Text = "后续候选 · 起始卡打出后按顺序衔接第一张可用的，打完这一张组合完成",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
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
        ToolTip.SetTip(add, "在下方选择区点卡，按顺序加入后续候选");
        add.Click += (_, _) => OpenPick(new SequencePick(PickKind.Candidate));
        body.Children.Add(add);
        return Section(body);
    }

    private void SequenceChanged(JObject rule, bool settings)
    {
        HifPlaySequenceConfig.Normalize(rule, Catalog);
        MarkChanged("sequences");
        Dispatcher.UIThread.Post(() =>
        {
            RefreshSequence(settings);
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
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 3 };
        panel.Children.Add(new TextBlock
        {
            Text = SlotName(slot),
            FontSize = 11,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 2, 0)
        });
        var array = HifPlaySequenceConfig.Slot(rule, slot, targetCardId);
        foreach (var drinkId in ReadIntIds(array))
        {
            var drinkName = Catalog.DrinkName(drinkId);
            var chip = new Button { Classes = { "Basic" }, Padding = new Thickness(3), MinHeight = 0, Tag = drinkId };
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
                SetIntId(array, drinkId, false);
                SequenceChanged(rule, slot == "waiting");
            };
            panel.Children.Add(chip);
        }
        var open = _pick is { Kind: PickKind.Drink } pick && pick.Slot == slot && pick.TargetCardId == targetCardId;
        var add = new Button { Content = "＋", Classes = { open ? "Flat" : "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0, Tag = $"{slot}:{targetCardId}" };
        ToolTip.SetTip(add, $"添加{SlotName(slot)}饮料");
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
        var array = HifPlaySequenceConfig.Slot(rule, slot, pick.TargetCardId);
        var chosen = ReadIntIds(array);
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
            ToolTip.SetTip(tile, name + (hint != null ? $"\n{hint}，仍可加入" : "") + (order >= 0 ? $"\n第 {order + 1} 瓶 · 点击移出" : "\n点击加入"));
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
        if (slot == "waiting" && HifPlaySequenceConfig.Targets(rule).Count == 0) return false;
        ToggleDrink(rule, slot, targetCardId, drinkId);
        return true;
    }

    private void ToggleDrink(JObject rule, string slot, int? targetCardId, int drinkId)
    {
        var array = HifPlaySequenceConfig.Slot(rule, slot, targetCardId);
        var present = ContainsIntId(array, drinkId);
        SetIntId(array, drinkId, !present);
        SequenceChanged(rule, slot == "waiting");
        LoggerHelper.UserAction(present ? "出牌编排移出饮料" : "出牌编排加入饮料",
            $"职业={_profession}, 起始卡ID={_selectedSequenceId}, 后续卡ID={targetCardId}, 位置={slot}, 饮料={Catalog.DrinkName(drinkId)}({drinkId})",
            operation: "HifPriorityEditor");
    }

    private Control BuildSequenceSettings(JObject rule)
    {
        if (HifPlaySequenceConfig.Targets(rule).Count == 0)
            return new TextBlock
            {
                Text = "加入后续卡后可设置等待回合、再次等待、后续卡出牌方式和等待用饮。",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            };
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(SectionTitle("组合设置", "起始卡打出后，候选都不在手牌时的等待方式。"));

        var waitRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        waitRow.Children.Add(new TextBlock { Text = "等待回合", Width = 84, VerticalAlignment = VerticalAlignment.Center });
        var wait = new NumericUpDown
        {
            Minimum = 0,
            Maximum = 6,
            Increment = 1,
            Width = 100,
            FormatString = "0",
            Name = "wait_turns",
            Value = Math.Clamp((int?)rule["wait_turns"] ?? 3, 0, 6),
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
        waitRow.Children.Add(wait);
        waitRow.Children.Add(new TextBlock
        {
            Text = "0 表示不空过等待；同手有候选时仍会衔接",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center,
            TextWrapping = TextWrapping.Wrap
        });
        body.Children.Add(waitRow);

        var repeat = new CheckBox
        {
            Content = "再次等待：完成一次组合后，再遇到起始卡继续等待",
            IsChecked = (bool?)rule["wait_after_success"] == true,
            Name = "wait_after_success"
        };
        repeat.IsCheckedChanged += (_, _) =>
        {
            rule["wait_after_success"] = repeat.IsChecked == true;
            MarkChanged("sequences");
        };
        body.Children.Add(repeat);

        var policyRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        policyRow.Children.Add(new TextBlock { Text = "后续卡出牌", Width = 84, VerticalAlignment = VerticalAlignment.Center });
        var policy = new HifSegmented(HifPlaySequenceConfig.PolicyLabels) { Name = "target_policy" };
        var policyHint = new TextBlock { FontSize = 12, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap, Margin = new Thickness(94, 0, 0, 0) };
        void ShowPolicy(int index)
        {
            policy.Select(index);
            policyHint.Text = PolicyHints[index];
        }
        ShowPolicy(Math.Max(0, Array.IndexOf(HifPlaySequenceConfig.Policies, (string?)rule["target_policy"])));
        policy.SelectionRequested += index =>
        {
            rule["target_policy"] = HifPlaySequenceConfig.Policies[index];
            ShowPolicy(index);
            MarkChanged("sequences");
            RenderSequenceList();
        };
        policyRow.Children.Add(policy);
        body.Children.Add(policyRow);
        body.Children.Add(policyHint);

        var waitingRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 10 };
        waitingRow.Children.Add(new TextBlock { Text = "等待用饮", Width = 84, VerticalAlignment = VerticalAlignment.Center });
        waitingRow.Children.Add(DrinkSlot(rule, "waiting", null));
        body.Children.Add(waitingRow);
        body.Children.Add(new TextBlock
        {
            Text = "后续卡都不在手牌、准备空过等待前喝，每次衔接一轮；用饮后出现选卡页时按后续候选顺序选卡。",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap,
            Margin = new Thickness(94, 0, 0, 0)
        });
        return Section(body);
    }

    private HifCardPicker CardPicker()
    {
        if (_cardPicker == null)
        {
            _cardPicker = new HifCardPicker(LibraryCards(), () => _profession)
            {
                Height = 460,
                Allowed = card => Catalog.HasCard(card.Id),
                Preferred = card => ContainsIntId(PriorityIds(), card.Id),
                Describe = DescribePick,
                Clicked = PickCard,
                Failure = () => _status.Text ?? "",
                CountText = (visible, allowed) => (_pick?.Kind is PickKind.NewStart or PickKind.ChangeStart
                    ? "点卡选择起始卡"
                    : $"点卡按顺序加入后续卡，再点一次移出 · 已有 {HifPlaySequenceConfig.Targets(CurrentSequence() ?? new JObject()).Count} 张") +
                    $" · 显示 {visible} / {allowed} 张"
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
            var blocked = _pick.Kind == PickKind.ChangeStart && !current && (existing || !CanRenameStart(card.Id));
            var hint = current ? "当前起始卡"
                : existing ? (_pick.Kind == PickKind.NewStart ? "已有编排，点击打开" : "已有编排的卡不能作起始卡")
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
                    LoggerHelper.UserAction("新建 HIF 出牌编排", $"职业={profession}, 起始卡={card.Name}, ID={card.Id}", operation: "HifPriorityEditor");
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
                LoggerHelper.UserAction("更换 HIF 出牌编排起始卡", $"职业={profession}, 原ID={oldId}, 新ID={card.Id}", operation: "HifPriorityEditor");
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
                HifPlaySequenceConfig.Normalize(rule, Catalog);
                MarkChanged("sequences");
                RefreshSequence();
                LoggerHelper.UserAction(exists ? "出牌编排移出后续卡" : "出牌编排加入后续卡", $"职业={profession}, 起始ID={startId}, 后续卡={card.Name}({card.Id})", operation: "HifPriorityEditor");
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
