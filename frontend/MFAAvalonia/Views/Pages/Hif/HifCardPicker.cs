using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Templates;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using MFAAvalonia.Helper;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed class HifCardPicker : UserControl
{
    public sealed record TileState(bool Selected, bool Disabled, string Badge, string Tooltip);

    private sealed record CardSection(string Title, List<HifLibraryCard> Cards, bool IsPreferred);

    private sealed record SectionRow(string? HeaderTitle, List<HifLibraryCard>? Cards, bool IsPreferred = false, bool IsFirstSection = false);

    private static readonly string[] Rarities = ["全部", "L", "SSR", "SR", "R", "N"];
    private static readonly string[] Types = ["全部", "A 卡", "M 卡", "T 卡"];
    private static readonly string[] Sources = ["全部", "偶像卡", "支援卡", "其他"];
    private static readonly string[] Plans = ["全部", "感性", "理性", "非凡", "不限"];
    private static readonly string[] SortModes = ["默认", "最新优先"];
    private static readonly string[] TypeKeys = ["", "active", "mental", "trouble"];
    private static readonly string[] PlanKeys = ["", "sense", "logic", "anomaly", "free"];
    private static readonly Dictionary<int, Bitmap?> Icons = new();
    private const double TileWidth = 104;

    private readonly IReadOnlyList<HifLibraryCard> _all;
    private readonly Func<string> _profession;
    private readonly HifSegmented _rarity = new(Rarities);
    private readonly HifSegmented _type = new(Types);
    private readonly HifSegmented _source = new(Sources);
    private readonly HifSegmented _plan = new(Plans);
    private readonly HifSegmented _sort = new(SortModes) { Name = "CardSortMode" };
    private readonly Dictionary<HifSegmented, HashSet<int>> _chosen = new();
    private readonly ToggleSwitch _planOnly = new() { IsChecked = true, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _planLabel = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly ToggleSwitch _preferFirst = new() { Name = "PreferFirstToggle", IsChecked = true, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _preferLabel = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly StackPanel _preferControl = new() { Orientation = Orientation.Horizontal, Spacing = 6, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBox _search = new() { PlaceholderText = "搜索卡名", Width = 200 };
    private readonly TextBlock _count = new() { VerticalAlignment = VerticalAlignment.Center, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap };
    private readonly Grid _root = new() { RowDefinitions = new RowDefinitions("Auto,Auto,*"), RowSpacing = 4 };
    private readonly WrapPanel _statusRow = new() { Name = "CardStatusRow", Orientation = Orientation.Horizontal };
    private readonly ItemsControl _rows = new();
    private readonly ScrollViewer _scroll = new() { HorizontalScrollBarVisibility = Avalonia.Controls.Primitives.ScrollBarVisibility.Disabled };
    private readonly HashSet<Border> _tiles = new();
    private double? _listViewportHeight;
    private string _preferredSectionTitle = "常用优先";
    private List<CardSection> _sections = new();
    private List<HifLibraryCard> _visible = new();
    private int _allowedCount;
    private int _columns = 6;

    public Func<HifLibraryCard, bool> Allowed { get; set; } = _ => true;

    public Func<HifLibraryCard, bool> Preferred { get; set; } = _ => false;

    public string PreferredSectionTitle
    {
        get => _preferredSectionTitle;
        set
        {
            var normalized = string.IsNullOrWhiteSpace(value) ? "常用优先" : value.Trim();
            if (_preferredSectionTitle == normalized) return;
            _preferredSectionTitle = normalized;
            UpdatePreferHeader();
        }
    }

    public bool PreferFirst
    {
        get => _preferFirst.IsChecked == true;
        set
        {
            if ((_preferFirst.IsChecked == true) == value) return;
            _preferFirst.IsChecked = value;
        }
    }

    public double? ListViewportHeight
    {
        get => _listViewportHeight;
        set
        {
            var normalized = value is { } height && double.IsFinite(height) && height > 0 ? height : (double?)null;
            if (_listViewportHeight == normalized) return;
            _listViewportHeight = normalized;
            ApplyListViewportHeight();
        }
    }

    public bool NewestFirst
    {
        get => _sort.SelectedIndex == 1;
        set
        {
            var target = value ? 1 : 0;
            if (_sort.SelectedIndex == target) return;
            _sort.Select(target);
            _scroll.Offset = default;
            Refresh();
        }
    }

    public Func<HifLibraryCard, TileState> Describe { get; set; } = card => new TileState(false, false, "", card.Name);

    public Func<HifLibraryCard, bool>? Clicked { get; set; }

    public Func<string> Failure { get; set; } = () => "";

    public Func<int, int, string> CountText { get; set; } = (visible, allowed) => $"显示 {visible}/{allowed} 张";

    public IReadOnlyList<HifLibraryCard> Visible => _visible;

    public IReadOnlyList<string> SectionTitles => _sections.Select(section => section.Title).ToList();

    public HifCardPicker(IReadOnlyList<HifLibraryCard> all, Func<string> profession)
    {
        _all = all;
        _profession = profession;
        var filters = new WrapPanel { Orientation = Orientation.Horizontal };
        foreach (var control in new Control[] { _search, Labeled("稀有度", _rarity), Labeled("类型", _type), Labeled("来源", _source), Labeled("计划", _plan) })
        {
            control.Margin = new Thickness(0, 0, 12, 4);
            filters.Children.Add(control);
        }
        var plan = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4) };
        const string planOnlyTip = "开启时仅显示当前职业所属计划与「不限」卡，并与左侧「计划」筛选取交集；查看其他计划卡牌请先关闭此开关。";
        ToolTip.SetTip(plan, planOnlyTip);
        ToolTip.SetTip(_planOnly, planOnlyTip);
        plan.Children.Add(_planLabel);
        plan.Children.Add(_planOnly);
        filters.Children.Add(plan);
        _root.Children.Add(filters);

        UpdatePreferHeader();
        _preferControl.Children.Add(_preferLabel);
        _preferControl.Children.Add(_preferFirst);

        _count.Margin = new Thickness(0, 0, 12, 2);
        _statusRow.Children.Add(_count);
        _preferControl.Margin = new Thickness(0, 0, 12, 2);
        _statusRow.Children.Add(_preferControl);

        const string sortTip = "默认仿官方 P図鑑 按稀有度与来源分区（培育/基本卡按卡种→计划→编号，支援/偶像卡按计划→编号，同系列成组紧挨）；「最新优先」在各分区内直接按新卡编号靠前排列";
        var sortControl = Labeled("排序", _sort);
        sortControl.Name = "CardSortControl";
        sortControl.VerticalAlignment = VerticalAlignment.Center;
        sortControl.Margin = new Thickness(0, 0, 0, 2);
        ToolTip.SetTip(sortControl, sortTip);
        ToolTip.SetTip(_sort, sortTip);
        _statusRow.Children.Add(sortControl);

        Grid.SetRow(_statusRow, 1);
        _root.Children.Add(_statusRow);
        // 虚拟化回收容器时会以 null 调用模板。
        _rows.ItemsPanel = new FuncTemplate<Panel?>(() => new VirtualizingStackPanel());
        _rows.ItemTemplate = new FuncDataTemplate<SectionRow>((row, _) =>
            row == null ? new Panel()
            : row.HeaderTitle != null ? BuildHeaderRow(row)
            : row.Cards != null ? BuildRow(row.Cards)
            : new Panel());
        _scroll.Content = _rows;
        Grid.SetRow(_scroll, 2);
        _root.Children.Add(_scroll);
        Content = _root;

        foreach (var segmented in new[] { _rarity, _type, _source, _plan })
        {
            _chosen[segmented] = new HashSet<int>();
            segmented.SelectMany([0]);
            segmented.SelectionRequested += index => { Toggle(segmented, index); Refresh(); };
        }
        _sort.Select(0);
        _sort.SelectionRequested += index =>
        {
            if (index == _sort.SelectedIndex) return;
            _sort.Select(index);
            _scroll.Offset = default;
            Refresh();
        };
        ToolTip.SetTip(_type.Items[1], "行动卡 (A)");
        ToolTip.SetTip(_type.Items[2], "精神卡 (M)");
        ToolTip.SetTip(_type.Items[3], "烦恼卡 (T)");
        _planOnly.IsCheckedChanged += (_, _) => Refresh();
        _preferFirst.IsCheckedChanged += (_, _) =>
        {
            _scroll.Offset = default;
            Refresh();
        };
        _search.TextChanged += (_, _) => Refresh();
        _scroll.SizeChanged += (_, _) =>
        {
            if (_scroll.Bounds.Width <= 0) return;
            var columns = Math.Max(1, (int)((_scroll.Bounds.Width - 12) / (TileWidth + 8)));
            if (columns == _columns) return;
            _columns = columns;
            Layout();
        };
    }

    private void ApplyListViewportHeight()
    {
        if (_listViewportHeight is { } height)
        {
            _scroll.Height = height;
            _root.RowDefinitions[2].Height = GridLength.Auto;
        }
        else
        {
            _scroll.ClearValue(HeightProperty);
            _root.RowDefinitions[2].Height = new GridLength(1, GridUnitType.Star);
        }
    }

    private void UpdatePreferHeader()
    {
        _preferLabel.Text = _preferredSectionTitle == "常用优先"
            ? "常用置顶"
            : $"{_preferredSectionTitle}置顶";
        var tip = $"开启时将「{_preferredSectionTitle}」卡牌作为顶部独立小节置顶（不与下方主分区重复）；关闭时所有卡牌严格按下方主分区排列。";
        ToolTip.SetTip(_preferControl, tip);
        ToolTip.SetTip(_preferFirst, tip);
    }

    private void Toggle(HifSegmented segmented, int index)
    {
        var chosen = _chosen[segmented];
        if (index == 0) chosen.Clear();
        else if (!chosen.Remove(index)) chosen.Add(index);
        segmented.SelectMany(chosen.Count == 0 ? [0] : chosen);
    }

    private bool Passes(HifSegmented segmented, Func<int, bool> matches)
    {
        var chosen = _chosen[segmented];
        return chosen.Count == 0 || chosen.Any(matches);
    }

    private static StackPanel Labeled(string label, Control control)
    {
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6 };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(control);
        return panel;
    }

    public static string PlanOf(string profession) => profession switch
    {
        "好调" or "集中" => "sense",
        "好印象" or "元気" => "logic",
        _ => "anomaly"
    };

    public static string PlanName(string plan) => plan switch
    {
        "sense" => "感性", "logic" => "理性", "anomaly" => "非凡", "free" => "不限", _ => "—"
    };

    public static string ShortTypeName(string type) => type switch
    {
        "active" => "A 卡",
        "mental" => "M 卡",
        "trouble" => "T 卡",
        _ => ""
    };

    public static string TypeName(string type) => type switch
    {
        "active" => "行动卡 (A)",
        "mental" => "精神卡 (M)",
        "trouble" => "烦恼卡 (T)",
        _ => "—"
    };

    public static string CardDetail(HifLibraryCard card)
    {
        var typeLabel = TypeName(card.Type);
        var sourceLabel = card.Source switch
        {
            "pIdol" => "偶像卡",
            "support" => "支援卡",
            "default" => "初始卡",
            "produce" => "培育卡",
            "trouble" => "烦恼卡",
            _ => ""
        };
        if (card.Type == "trouble" && card.Source == "trouble")
            sourceLabel = "";
        var parts = new[]
        {
            card.Rarity,
            string.IsNullOrEmpty(card.Plan) ? "" : PlanName(card.Plan),
            typeLabel,
            sourceLabel
        }.Where(p => p is not ("" or "—"));
        var meta = string.Join(" · ", parts);
        return string.IsNullOrEmpty(meta) ? card.Name : $"{card.Name}\n{meta}";
    }

    private static bool IsTrouble(HifLibraryCard card) =>
        card.Type == "trouble" || card.Source == "trouble";

    private static int RarityOrder(HifLibraryCard card) =>
        IsTrouble(card)
            ? 5
            : card.Rarity switch
            {
                "L" or "LR" => 0,
                "SSR" => 1,
                "SR" => 2,
                "R" => 3,
                "N" => 4,
                _ => 6
            };

    private static int SourceGroupOrder(HifLibraryCard card) =>
        IsTrouble(card)
            ? 0
            : card.Source switch
            {
                "support" => 1,
                "pIdol" => 2,
                _ => 0
            };

    private static int TypeOrder(HifLibraryCard card) => card.Type switch
    {
        "active" => 0,
        "mental" => 1,
        "trouble" => 2,
        _ => 3
    };

    private static int PlanOrder(HifLibraryCard card) => card.Plan switch
    {
        "" or "free" => 0,
        "sense" => 1,
        "logic" => 2,
        "anomaly" => 3,
        _ => 4
    };

    // 官方 P図鑑：培育/基本卡按 Type→Plan→Id，支援/偶像卡不拆 A/M，按 Plan→Id 保持成组紧挨。
    private static int IntraGroupTypeOrder(HifLibraryCard card) =>
        SourceGroupOrder(card) == 0 ? TypeOrder(card) : 0;

    private static string SectionTitle(int rarityOrder, int sourceOrder, IReadOnlyList<HifLibraryCard> cards)
    {
        if (rarityOrder == 5) return $"烦恼卡（{cards.Count}）";
        var rarityLabel = rarityOrder switch
        {
            0 => "L",
            1 => "SSR",
            2 => "SR",
            3 => "R",
            4 => "N",
            _ => "其他"
        };
        if (rarityOrder > 4) return $"{rarityLabel}（{cards.Count}）";
        var sourceLabel = sourceOrder switch
        {
            1 => "支援卡",
            2 => "偶像卡",
            _ => cards.All(card => card.Source == "default") || (rarityOrder == 4 && cards.All(card => card.Source is "default" or ""))
                ? "基本卡"
                : "培育卡"
        };
        return $"{rarityLabel} · {sourceLabel}（{cards.Count}）";
    }

    private List<HifLibraryCard> SortCards(IEnumerable<HifLibraryCard> cards)
    {
        var ordered = cards
            .OrderBy(RarityOrder)
            .ThenBy(SourceGroupOrder);
        return NewestFirst
            ? ordered.ThenByDescending(card => card.Id).ToList()
            : ordered.ThenBy(IntraGroupTypeOrder)
                .ThenBy(PlanOrder)
                .ThenBy(card => card.Id)
                .ToList();
    }

    public void Refresh()
    {
        var plan = PlanOf(_profession());
        _planLabel.Text = $"只看{PlanName(plan)}与不限";
        var query = (_search.Text ?? "").Trim().TrimEnd('+');
        var allowed = _all.Where(Allowed).ToList();
        _allowedCount = allowed.Count;
        _preferControl.IsVisible = allowed.Any(Preferred);
        var filtered = allowed
            .Where(card => query == "" || card.Name.Contains(query, StringComparison.OrdinalIgnoreCase))
            .Where(card => Passes(_rarity, i => card.Rarity == Rarities[i] || Rarities[i] == "L" && card.Rarity == "LR"))
            .Where(card => Passes(_type, i => card.Type == TypeKeys[i]))
            .Where(card => Passes(_source, i => i switch
            {
                1 => card.Source == "pIdol",
                2 => card.Source == "support",
                _ => card.Source is "default" or "produce" or "trouble" or ""
            }))
            .Where(card => Passes(_plan, i => (card.Plan == "" ? "free" : card.Plan) == PlanKeys[i]))
            .Where(card => _planOnly.IsChecked != true || card.Plan is "" or "free" || card.Plan == plan)
            .ToList();

        var sections = new List<CardSection>();
        List<HifLibraryCard> remaining;
        if (PreferFirst)
        {
            var preferred = new List<HifLibraryCard>();
            remaining = new List<HifLibraryCard>(filtered.Count);
            foreach (var card in filtered)
            {
                if (Preferred(card)) preferred.Add(card);
                else remaining.Add(card);
            }
            if (preferred.Count > 0)
                sections.Add(new CardSection($"{_preferredSectionTitle}（{preferred.Count}）", SortCards(preferred), IsPreferred: true));
        }
        else
        {
            remaining = filtered;
        }

        foreach (var group in remaining
            .GroupBy(card => (Rarity: RarityOrder(card), Source: SourceGroupOrder(card)))
            .OrderBy(group => group.Key.Rarity)
            .ThenBy(group => group.Key.Source))
        {
            var groupCards = NewestFirst
                ? group.OrderByDescending(card => card.Id).ToList()
                : group.OrderBy(IntraGroupTypeOrder)
                    .ThenBy(PlanOrder)
                    .ThenBy(card => card.Id)
                    .ToList();
            sections.Add(new CardSection(SectionTitle(group.Key.Rarity, group.Key.Source, groupCards), groupCards, IsPreferred: false));
        }

        _sections = sections;
        _visible = sections.SelectMany(section => section.Cards).ToList();
        UpdateCount();
        Layout();
    }

    public void RefreshTiles()
    {
        foreach (var tile in _tiles.ToArray()) Fill(tile, (HifLibraryCard)tile.Tag!);
        _preferControl.IsVisible = _all.Where(Allowed).Any(Preferred);
        UpdateCount();
    }

    public void UpdateCount() => _count.Text = CountText(_visible.Count, _allowedCount);

    private void Layout()
    {
        var rows = new List<SectionRow>();
        for (var s = 0; s < _sections.Count; s++)
        {
            var section = _sections[s];
            rows.Add(new SectionRow(section.Title, null, section.IsPreferred, s == 0));
            for (var index = 0; index < section.Cards.Count; index += _columns)
                rows.Add(new SectionRow(null, section.Cards.Skip(index).Take(_columns).ToList()));
        }
        _rows.ItemsSource = rows;
    }

    private static Control BuildHeaderRow(SectionRow row)
    {
        var header = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*"),
            ColumnSpacing = 8,
            Margin = new Thickness(0, row.IsFirstSection ? 2 : 10, 10, 6),
            Tag = "section-header"
        };
        var title = new TextBlock
        {
            Name = "CardSectionHeaderText",
            Text = row.HeaderTitle,
            FontSize = 12,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center,
            Tag = row.IsPreferred ? "preferred-section-header" : "section-header"
        };
        if (row.IsPreferred)
            title[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        else
            title.Opacity = 0.82;
        header.Children.Add(title);

        var line = new Border
        {
            Height = 1,
            VerticalAlignment = VerticalAlignment.Center,
            Opacity = row.IsPreferred ? 0.35 : 0.7
        };
        if (row.IsPreferred)
            line[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        else
            line.Background = HifTheme.LineBrush;
        Grid.SetColumn(line, 1);
        header.Children.Add(line);
        return header;
    }

    private Control BuildRow(List<HifLibraryCard> row)
    {
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 0, 8) };
        foreach (var card in row) panel.Children.Add(BuildTile(card));
        return panel;
    }

    private Control BuildTile(HifLibraryCard card)
    {
        var tile = new Border
        {
            Width = TileWidth, Padding = new Thickness(6), CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(2),
            Cursor = new Cursor(StandardCursorType.Hand), Tag = card
        };
        _tiles.Add(tile);
        tile.DetachedFromVisualTree += (_, _) => _tiles.Remove(tile);
        tile.AttachedToVisualTree += (_, _) => _tiles.Add(tile);
        Fill(tile, card);
        tile.PointerPressed += (_, e) =>
        {
            if (!e.GetCurrentPoint(tile).Properties.IsLeftButtonPressed || Clicked == null) return;
            var changed = Clicked(card);
            RefreshTiles();
            if (!changed) _count.Text = Failure();
        };
        return tile;
    }

    private void Fill(Border tile, HifLibraryCard card)
    {
        var state = Describe(card);
        if (state.Selected) tile[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        else tile.BorderBrush = Brushes.Transparent;
        tile[!Border.BackgroundProperty] = new DynamicResourceExtension(state.Selected ? "SukiPrimaryColor5" : "SukiCardBackground");
        tile.Opacity = state.Disabled ? 0.4 : 1;
        tile.Cursor = new Cursor(state.Disabled ? StandardCursorType.No : StandardCursorType.Hand);

        var body = new StackPanel { Spacing = 4 };
        var image = new Grid { Width = 72, Height = 72, HorizontalAlignment = HorizontalAlignment.Center };
        if (Icon(card.Id) is { } bitmap)
            image.Children.Add(new Image { Source = bitmap, Width = 72, Height = 72, Stretch = Stretch.Uniform });
        else
            image.Children.Add(new TextBlock { Text = "无图", HorizontalAlignment = HorizontalAlignment.Center, VerticalAlignment = VerticalAlignment.Center, Opacity = HifTheme.SecondaryOpacity });
        if (state.Badge != "")
        {
            var badges = new StackPanel
            {
                Orientation = Orientation.Horizontal, Spacing = 2, HorizontalAlignment = HorizontalAlignment.Right, VerticalAlignment = VerticalAlignment.Top
            };
            foreach (var mark in state.Badge.Split(' ', StringSplitOptions.RemoveEmptyEntries))
            {
                var badge = new Border
                {
                    CornerRadius = new CornerRadius(6), Padding = new Thickness(4, 1),
                    Child = new TextBlock { Text = mark, FontSize = 11, Foreground = Brushes.White, FontWeight = FontWeight.SemiBold }
                };
                badge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                badges.Children.Add(badge);
            }
            image.Children.Add(badges);
        }
        body.Children.Add(image);
        body.Children.Add(new TextBlock
        {
            Text = card.Name, FontSize = 11, TextTrimming = TextTrimming.CharacterEllipsis, HorizontalAlignment = HorizontalAlignment.Center,
            FontWeight = state.Selected ? FontWeight.SemiBold : FontWeight.Normal
        });
        tile.Child = body;
        ToolTip.SetTip(tile, state.Tooltip);
    }

    public static Bitmap? Icon(int id)
    {
        if (Icons.TryGetValue(id, out var cached)) return cached;
        Bitmap? bitmap = null;
        var path = Path.Combine(HifLayout.ImageRoot, "hif", "hif_card_icons", $"{id}.webp");
        try { if (File.Exists(path)) bitmap = new Bitmap(path); }
        catch (Exception error) when (error is IOException or NotSupportedException) { }
        Icons[id] = bitmap;
        return bitmap;
    }
}
