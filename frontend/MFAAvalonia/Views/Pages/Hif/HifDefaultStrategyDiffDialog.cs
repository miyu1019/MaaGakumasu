using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using SukiUI.Controls;
using System;
using System.Collections.Generic;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>
/// 内置默认策略差异对比与选择性合入对话框。
/// 仅在内存中构造合入结果，不直接写盘；由「HIF 策略」页回填草稿后经用户点「保存」原子落盘。
/// </summary>
public sealed class HifDefaultStrategyDiffDialog : SukiWindow
{
    private static readonly string[] CanonicalSectionOrder =
    [
        HifDefaultStrategyDiff.SectionPriorityCards,
        HifDefaultStrategyDiff.SectionPlaySequences,
        HifDefaultStrategyDiff.SectionTargetCards,
        HifDefaultStrategyDiff.SectionSwapOutCards,
        HifDefaultStrategyDiff.SectionCustomCards,
        HifDefaultStrategyDiff.SectionDrinks,
        HifDefaultStrategyDiff.SectionScheduleAndShop
    ];

    private readonly Func<IReadOnlySet<string>, JObject> _applySelected;
    private readonly Dictionary<string, (HifDefaultDiffEntry Entry, CheckBox CheckBox)> _items = new(StringComparer.Ordinal);
    private readonly TextBlock _selectionSummary = new()
    {
        FontSize = 12,
        Opacity = HifTheme.SecondaryOpacity,
        VerticalAlignment = VerticalAlignment.Center,
        Margin = new Thickness(12, 0, 0, 0)
    };
    private readonly Border _errorBanner = new()
    {
        Name = "DialogErrorBanner",
        Padding = new Thickness(12, 8),
        CornerRadius = new CornerRadius(8),
        Background = new SolidColorBrush(Color.FromArgb(40, 220, 53, 69)),
        BorderBrush = new SolidColorBrush(Color.FromArgb(140, 220, 53, 69)),
        BorderThickness = new Thickness(1),
        IsVisible = false
    };
    private readonly TextBlock _errorText = new()
    {
        Name = "DialogErrorText",
        TextWrapping = TextWrapping.Wrap,
        VerticalAlignment = VerticalAlignment.Center
    };
    private readonly Button _applyButton = new()
    {
        Name = "ApplySelectedButton",
        Content = "应用所选",
        Classes = { "Flat" },
        MinWidth = 104
    };
    private bool _suppressSelectionUpdate;

    public HifDefaultDiffReport Report { get; }

    public bool Confirmed { get; private set; }

    public JObject? MergedDocument { get; private set; }

    public IReadOnlySet<string> AppliedKeys { get; private set; } = new HashSet<string>(StringComparer.Ordinal);

    public IReadOnlySet<string> SelectedKeys =>
        _items.Values
            .Where(item => item.CheckBox.IsChecked == true)
            .Select(item => item.Entry.Key)
            .ToHashSet(StringComparer.Ordinal);

    public HifDefaultStrategyDiffDialog(
        HifDefaultDiffReport report,
        Func<IReadOnlySet<string>, JObject> applySelected,
        bool hasUnsavedEdits = false)
    {
        Report = report ?? throw new ArgumentNullException(nameof(report));
        _applySelected = applySelected ?? throw new ArgumentNullException(nameof(applySelected));

        Title = $"对比内置默认策略 - {report.Profession}";
        Width = 680;
        Height = 560;
        MinWidth = 540;
        MinHeight = 420;
        ShowInTaskbar = false;
        WindowStartupLocation = WindowStartupLocation.CenterOwner;

        Content = BuildLayout(hasUnsavedEdits);
        UpdateSelectionState();
    }

    private Control BuildLayout(bool hasUnsavedEdits)
    {
        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,Auto,*,Auto,Auto"),
            Margin = new Thickness(18),
            RowSpacing = 10
        };

        var conflictAddedCount = Report.Entries.Count(e => e.Kind == HifDefaultDiffKind.Added && !e.DefaultSelected);
        var cleanAddedCount = Report.AddedCount - conflictAddedCount;
        var summaryCount = conflictAddedCount > 0
            ? $"发现 {Report.Entries.Count} 项与内置默认策略不同（新增 {cleanAddedCount} 项、冲突新增 {conflictAddedCount} 项、差异 {Report.ModifiedCount} 项）"
            : $"发现 {Report.Entries.Count} 项与内置默认策略不同（新增 {Report.AddedCount} 项、差异 {Report.ModifiedCount} 项）";
        var summaryRuleTip = conflictAddedCount > 0
            ? "无冲突的新增项默认勾选，冲突项与差异项需手动确认；应用后请点顶部「保存」生效。"
            : "无冲突的新增项默认勾选，差异项需手动确认覆盖；应用后请点顶部「保存」生效。";

        var summaryRow = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("*,Auto"),
            ColumnSpacing = 6,
            HorizontalAlignment = HorizontalAlignment.Left
        };
        summaryRow.Children.Add(new TextBlock
        {
            Text = summaryCount,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        });
        var summaryTipBlock = new TooltipBlock
        {
            Name = "DiffSummaryRuleTooltip",
            TooltipText = summaryRuleTip,
            VerticalAlignment = VerticalAlignment.Center
        };
        Grid.SetColumn(summaryTipBlock, 1);
        summaryRow.Children.Add(summaryTipBlock);

        var header = new StackPanel { Spacing = 4 };
        header.Children.Add(summaryRow);
        if (hasUnsavedEdits)
        {
            header.Children.Add(new TextBlock
            {
                Name = "UnsavedDraftHintText",
                Text = "提示：当前包含未保存修改，本次对比基于当前编辑状态；应用不会直接写盘，但点「放弃修改」会一并撤销此前所有未保存修改（如需保留请先保存后再对比）。",
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
        }
        root.Children.Add(header);

        var toolbar = new DockPanel { LastChildFill = true };
        DockPanel.SetDock(_selectionSummary, Dock.Right);
        toolbar.Children.Add(_selectionSummary);

        var quickButtons = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8 };
        var selectAddedOnly = new Button { Name = "SelectAddedOnlyButton", Content = "仅选推荐新增", Classes = { "Basic" } };
        ToolTip.SetTip(selectAddedOnly, "仅勾选无冲突的新增项，取消差异覆盖与冲突项。");
        selectAddedOnly.Click += (_, _) => SetSelection(entry => entry.DefaultSelected);

        var selectAll = new Button { Name = "SelectAllButton", Content = "全选", Classes = { "Basic" } };
        selectAll.Click += (_, _) => SetSelection(_ => true);

        var selectNone = new Button { Name = "SelectNoneButton", Content = "全不选", Classes = { "Basic" } };
        selectNone.Click += (_, _) => SetSelection(_ => false);

        quickButtons.Children.Add(selectAddedOnly);
        quickButtons.Children.Add(selectAll);
        quickButtons.Children.Add(selectNone);
        toolbar.Children.Add(quickButtons);
        Grid.SetRow(toolbar, 1);
        root.Children.Add(toolbar);

        var sectionsHost = new StackPanel { Spacing = 10, Margin = new Thickness(0, 0, 8, 0) };
        foreach (var group in GroupEntries(Report.Entries))
            sectionsHost.Children.Add(BuildSectionCard(group.Section, group.Entries));

        var scroll = new ScrollViewer
        {
            Content = sectionsHost,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            HorizontalScrollBarVisibility = ScrollBarVisibility.Disabled
        };
        Grid.SetRow(scroll, 2);
        root.Children.Add(scroll);

        _errorBanner.Child = _errorText;
        Grid.SetRow(_errorBanner, 3);
        root.Children.Add(_errorBanner);

        var footer = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 10,
            HorizontalAlignment = HorizontalAlignment.Right
        };
        var cancel = new Button { Name = "CancelButton", Content = "取消", Classes = { "Basic" }, IsCancel = true };
        cancel.Click += (_, _) => Close(false);
        _applyButton.Click += (_, _) => TryApplySelected();
        footer.Children.Add(cancel);
        footer.Children.Add(_applyButton);
        Grid.SetRow(footer, 4);
        root.Children.Add(footer);

        return root;
    }

    private static List<(string Section, List<HifDefaultDiffEntry> Entries)> GroupEntries(IReadOnlyList<HifDefaultDiffEntry> entries)
    {
        var bySection = new Dictionary<string, List<HifDefaultDiffEntry>>(StringComparer.Ordinal);
        foreach (var entry in entries)
        {
            if (!bySection.TryGetValue(entry.Section, out var list))
                bySection[entry.Section] = list = [];
            list.Add(entry);
        }

        var ordered = new List<(string Section, List<HifDefaultDiffEntry> Entries)>(bySection.Count);
        foreach (var section in CanonicalSectionOrder)
        {
            if (bySection.Remove(section, out var list))
                ordered.Add((section, list));
        }
        foreach (var (section, list) in bySection)
            ordered.Add((section, list));
        return ordered;
    }

    private Border BuildSectionCard(string section, List<HifDefaultDiffEntry> entries)
    {
        var body = new StackPanel { Spacing = 8 };
        var head = new DockPanel { LastChildFill = true };
        var countText = new TextBlock
        {
            Text = $"{entries.Count} 项",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        };
        DockPanel.SetDock(countText, Dock.Right);
        head.Children.Add(countText);
        head.Children.Add(new TextBlock
        {
            Text = section,
            FontSize = 14,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        body.Children.Add(head);
        body.Children.Add(new Border { Height = 1, Background = HifTheme.LineBrush });

        foreach (var entry in entries)
            body.Children.Add(BuildEntryRow(entry));

        return new Border
        {
            Child = body,
            Padding = new Thickness(12, 10),
            CornerRadius = new CornerRadius(10),
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1)
        };
    }

    private Control BuildEntryRow(HifDefaultDiffEntry entry)
    {
        var checkBox = new CheckBox
        {
            IsChecked = entry.DefaultSelected,
            Tag = entry.Key,
            VerticalAlignment = VerticalAlignment.Top,
            Margin = new Thickness(0, 1, 0, 0)
        };
        checkBox.IsCheckedChanged += (_, _) =>
        {
            if (_suppressSelectionUpdate) return;
            _errorBanner.IsVisible = false;
            UpdateSelectionState();
        };
        _items[entry.Key] = (entry, checkBox);

        var titleRow = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*"),
            ColumnSpacing = 6
        };
        var isConflictAdded = entry.Kind == HifDefaultDiffKind.Added && !entry.DefaultSelected;
        var badge = BuildKindBadge(entry.Kind, isConflictAdded);
        badge.VerticalAlignment = VerticalAlignment.Top;
        titleRow.Children.Add(badge);
        var nameText = new TextBlock
        {
            Text = entry.DisplayName,
            FontWeight = FontWeight.Medium,
            TextWrapping = TextWrapping.Wrap,
            VerticalAlignment = VerticalAlignment.Center
        };
        Grid.SetColumn(nameText, 1);
        titleRow.Children.Add(nameText);

        var summaryText = entry.Kind == HifDefaultDiffKind.Added && entry.DefaultSelected
            ? $"推荐：{entry.DefaultSummary}"
            : $"当前：{entry.UserSummary} → 默认：{entry.DefaultSummary}";

        var details = new StackPanel
        {
            Spacing = 3,
            Cursor = new Cursor(StandardCursorType.Hand),
            Background = Brushes.Transparent
        };
        details.Children.Add(titleRow);
        details.Children.Add(new TextBlock
        {
            Text = summaryText,
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        });
        details.PointerPressed += (_, e) =>
        {
            if (!e.GetCurrentPoint(details).Properties.IsLeftButtonPressed) return;
            checkBox.IsChecked = checkBox.IsChecked != true;
            e.Handled = true;
        };

        var row = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*"),
            ColumnSpacing = 8
        };
        row.Children.Add(checkBox);
        Grid.SetColumn(details, 1);
        row.Children.Add(details);
        return row;
    }

    private static Border BuildKindBadge(HifDefaultDiffKind kind, bool isConflictAdded)
    {
        var label = new TextBlock
        {
            Text = isConflictAdded ? "新增·冲突" : kind == HifDefaultDiffKind.Added ? "新增" : "差异",
            FontSize = 11,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        };
        var badge = new Border
        {
            CornerRadius = new CornerRadius(5),
            Padding = new Thickness(6, 1),
            BorderThickness = new Thickness(1),
            VerticalAlignment = VerticalAlignment.Center,
            Child = label
        };
        if (isConflictAdded)
        {
            badge.Background = new SolidColorBrush(Color.FromArgb(40, 220, 53, 69));
            badge.BorderBrush = new SolidColorBrush(Color.FromArgb(160, 220, 53, 69));
            label.Foreground = new SolidColorBrush(Color.FromRgb(220, 38, 38));
        }
        else if (kind == HifDefaultDiffKind.Added)
        {
            badge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
            badge[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");
            label[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        }
        else
        {
            badge.Background = new SolidColorBrush(Color.FromArgb(36, 217, 119, 6));
            badge.BorderBrush = new SolidColorBrush(Color.FromArgb(160, 217, 119, 6));
        }
        return badge;
    }

    private void SetSelection(Func<HifDefaultDiffEntry, bool> predicate)
    {
        _suppressSelectionUpdate = true;
        try
        {
            foreach (var (entry, checkBox) in _items.Values)
                checkBox.IsChecked = predicate(entry);
        }
        finally
        {
            _suppressSelectionUpdate = false;
        }
        _errorBanner.IsVisible = false;
        UpdateSelectionState();
    }

    private void UpdateSelectionState()
    {
        var selectedAdded = 0;
        var selectedConflictAdded = 0;
        var selectedModified = 0;
        var hasConflictAdded = false;
        foreach (var (entry, checkBox) in _items.Values)
        {
            var isConflict = entry.Kind == HifDefaultDiffKind.Added && !entry.DefaultSelected;
            if (isConflict) hasConflictAdded = true;
            if (checkBox.IsChecked != true) continue;
            if (isConflict) selectedConflictAdded++;
            else if (entry.Kind == HifDefaultDiffKind.Added) selectedAdded++;
            else selectedModified++;
        }

        var selectedTotal = selectedAdded + selectedConflictAdded + selectedModified;
        var breakdown = hasConflictAdded
            ? $"新增 {selectedAdded}、冲突新增 {selectedConflictAdded}、差异 {selectedModified}"
            : $"新增 {selectedAdded}、差异 {selectedModified}";
        _selectionSummary.Text = $"已选 {selectedTotal} / {_items.Count} 项（{breakdown}）";
        _applyButton.IsEnabled = selectedTotal > 0;
    }

    private void TryApplySelected()
    {
        var selected = SelectedKeys;
        if (selected.Count == 0) return;

        _errorBanner.IsVisible = false;
        try
        {
            MergedDocument = _applySelected(selected);
            AppliedKeys = selected;
            Confirmed = true;
            Close(true);
        }
        catch (Exception error) when (error is InvalidOperationException or ArgumentException or JsonException)
        {
            _errorText.Text = error.Message;
            _errorBanner.IsVisible = true;
        }
    }
}
