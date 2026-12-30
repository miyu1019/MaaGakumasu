using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Controls.Templates;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using MFAAvalonia.Helper;
using MFAAvalonia.ViewModels.Windows;
using SukiUI.Controls;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading.Tasks;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed class HifHistoryView : UserControl
{
    private static readonly (string? Value, string Label)[] ProfessionFilters =
    [
        (null, "全部职业"),
        .. HifRunHistoryStore.Professions.Select(p => ((string?)p, p))
    ];

    private static readonly (string? Value, string Label)[] OutcomeFilters =
    [
        (null, "全部结局"),
        ("win", "优胜"),
        ("exam1_fail", "本战 1 败退"),
        ("exam2_fail", "本战 2 败退"),
        ("stopped", "手动停止"),
        ("error", "异常")
    ];

    private static readonly (HifHistoryTimeRange Range, string Label)[] TimeRangeFilters =
    [
        (HifHistoryTimeRange.All, "全部"),
        (HifHistoryTimeRange.Last7Days, "近 7 天"),
        (HifHistoryTimeRange.Last30Days, "近 30 天")
    ];

    private static readonly FilePickerFileType CsvFileType = new("CSV 表格") { Patterns = ["*.csv"] };
    private static readonly FilePickerFileType JsonFileType = new("JSON 数据") { Patterns = ["*.json"] };
    private static readonly IBrush DangerTextBrush = new SolidColorBrush(Color.FromRgb(220, 38, 38));
    private static readonly IBrush DangerFillBrush = new SolidColorBrush(Color.FromRgb(220, 38, 38));

    public static Action? ShowPage { get; set; }

    public static HifHistoryView? Current { get; private set; }

    private readonly string? _dataRootOverride;
    private readonly ComboBox _professionBox = new() { MinWidth = 120, VerticalAlignment = VerticalAlignment.Center };
    private readonly ComboBox _outcomeBox = new() { MinWidth = 128, VerticalAlignment = VerticalAlignment.Center };
    private readonly HifSegmented _timeRange = new(TimeRangeFilters.Select(item => item.Label));
    private readonly Button _batchManageButton = new() { Name = "BatchManageButton", Content = "批量管理", Classes = { "Basic" }, IsEnabled = false };
    private readonly Button _clearAllButton = new() { Name = "ClearAllButton", Content = "清空全部", Classes = { "Basic" }, Foreground = DangerTextBrush, IsEnabled = false };
    private readonly Button _refreshButton = new() { Content = "刷新", Classes = { "Flat" }, MinWidth = 76 };
    private readonly Button _resetFilterButton = new() { Content = "重置筛选", Classes = { "Basic" }, IsVisible = false, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _exportCsvButton = new() { Content = "导出 CSV", Classes = { "Basic" }, IsEnabled = false };
    private readonly Button _exportJsonButton = new() { Content = "导出 JSON", Classes = { "Basic" }, IsEnabled = false };
    private readonly Border _batchBar = new()
    {
        Name = "BatchActionBar",
        Padding = new Thickness(8, 6),
        Margin = new Thickness(0, 6, 0, 0),
        CornerRadius = new CornerRadius(8),
        BorderThickness = new Thickness(1),
        IsVisible = false
    };
    private readonly TextBlock _batchCountText = new()
    {
        Name = "BatchSelectedCountText",
        Text = "已选 0 条",
        FontSize = 12,
        FontWeight = FontWeight.SemiBold,
        VerticalAlignment = VerticalAlignment.Center
    };
    private readonly Button _selectAllVisibleButton = new()
    {
        Name = "SelectAllVisibleButton",
        Content = "全选当前",
        Classes = { "Basic" },
        FontSize = 12,
        Padding = new Thickness(7, 3)
    };
    private readonly Button _clearSelectionButton = new()
    {
        Name = "ClearSelectionButton",
        Content = "清空选择",
        Classes = { "Basic" },
        FontSize = 12,
        Padding = new Thickness(7, 3),
        IsEnabled = false
    };
    private readonly Button _deleteSelectedButton = new()
    {
        Name = "DeleteSelectedButton",
        Content = "删除所选（0）",
        Classes = { "Basic" },
        Foreground = DangerTextBrush,
        FontSize = 12,
        Padding = new Thickness(8, 3),
        HorizontalAlignment = HorizontalAlignment.Left,
        IsEnabled = false
    };
    private readonly Button _exitBatchButton = new()
    {
        Name = "ExitBatchButton",
        Content = "退出批量",
        Classes = { "Basic" },
        FontSize = 12,
        Padding = new Thickness(8, 3)
    };
    private readonly TextBlock _statusText = new()
    {
        FontSize = 12,
        Opacity = HifTheme.SecondaryOpacity,
        TextWrapping = TextWrapping.Wrap,
        VerticalAlignment = VerticalAlignment.Center
    };
    private readonly WrapPanel _kpiWrap = new() { Orientation = Orientation.Horizontal };
    private readonly ListBox _runList = new()
    {
        SelectionMode = SelectionMode.Single,
        Background = Brushes.Transparent,
        BorderThickness = new Thickness(0)
    };
    private readonly TextBlock _listHeaderText = new() { FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _listEmptyNotice = new() { Padding = new Thickness(16), IsVisible = false };
    private readonly TextBlock _listEmptyText = new() { TextWrapping = TextWrapping.Wrap, Opacity = HifTheme.SecondaryOpacity };
    private readonly StackPanel _detailPanel = new() { Spacing = 12, Margin = new Thickness(4, 0, 8, 8) };

    private IReadOnlyList<HifRunRecord> _allRecords = [];
    private IReadOnlyList<HifRunRecord> _filteredRecords = [];
    private HifRunHistorySummary _summary = HifRunHistoryStore.Summarize([]);
    private HifRunRecord? _selected;
    private int _corruptLineCount;
    private string? _selectedProfession;
    private string? _selectedOutcome;
    private HifHistoryTimeRange _selectedTimeRange = HifHistoryTimeRange.All;
    private bool _updatingControls;
    private bool _batchMode;
    private bool _updatingChecks;
    private bool _deleteBusy;
    private readonly HashSet<string> _checkedRunIds = new(StringComparer.Ordinal);
    private readonly List<WeakReference<CheckBox>> _visibleCheckBoxes = [];

    public IReadOnlyList<HifRunRecord> AllRecords => _allRecords;
    public IReadOnlyList<HifRunRecord> FilteredRecords => _filteredRecords;
    public HifRunHistorySummary CurrentSummary => _summary;
    public HifRunRecord? SelectedRecord => _selected;
    public int CorruptLineCount => _corruptLineCount;
    public bool IsBatchMode => _batchMode;
    public IReadOnlySet<string> CheckedRunIds => _checkedRunIds;

    internal Func<string, string, string, Task<bool>>? ConfirmDeleteOverrideAsync { get; set; }

    public HifHistoryView() : this(null)
    {
    }

    public HifHistoryView(string? dataRootOverride)
    {
        _dataRootOverride = dataRootOverride;
        Current = this;

        BuildLayout();
        WireEvents();
        Refresh();
    }

    public void OnPageEntered() => Refresh();

    public void SetFilters(string? profession = null, string? outcome = null, HifHistoryTimeRange? timeRange = null)
    {
        _updatingControls = true;
        try
        {
            if (profession != null)
                _selectedProfession = string.IsNullOrWhiteSpace(profession) ? null : profession;
            if (outcome != null)
                _selectedOutcome = string.IsNullOrWhiteSpace(outcome) ? null : outcome;
            if (timeRange is { } range)
                _selectedTimeRange = range;

            var profIdx = Array.FindIndex(ProfessionFilters, item => string.Equals(item.Value, _selectedProfession, StringComparison.Ordinal));
            _professionBox.SelectedIndex = profIdx >= 0 ? profIdx : 0;

            var outIdx = Array.FindIndex(OutcomeFilters, item => string.Equals(item.Value, _selectedOutcome, StringComparison.Ordinal));
            _outcomeBox.SelectedIndex = outIdx >= 0 ? outIdx : 0;

            var timeIdx = Array.FindIndex(TimeRangeFilters, item => item.Range == _selectedTimeRange);
            _timeRange.Select(timeIdx >= 0 ? timeIdx : 0);
        }
        finally
        {
            _updatingControls = false;
        }
        ApplyFiltersAndRender();
    }

    public void ResetFilters() => SetFilters(string.Empty, string.Empty, HifHistoryTimeRange.All);

    public void Refresh() => ReloadHistory(_selected?.RunId);

    private void ReloadHistory(string? preferredRunId, string? feedbackPrefix = null)
    {
        var loaded = HifRunHistoryStore.Load(_dataRootOverride);
        _allRecords = loaded.Records;
        _corruptLineCount = loaded.CorruptLineCount;
        ApplyFiltersAndRender(preferredRunId, feedbackPrefix);
    }

    private void BuildLayout()
    {
        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*"),
            Margin = new Thickness(20, 16, 20, 16),
            RowSpacing = 12
        };

        var header = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto"),
            ColumnSpacing = 10
        };
        header.Children.Add(new TextBlock
        {
            Text = "HIF 战绩",
            FontSize = 22,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        Grid.SetColumn(_statusText, 1);
        header.Children.Add(_statusText);

        var headerActions = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(_batchManageButton, "开启批量勾选模式以删除多条战绩");
        ToolTip.SetTip(_clearAllButton, "删除全部战绩记录及关联完结截图");
        ToolTip.SetTip(_exportCsvButton, "导出当前筛选结果为 CSV（Excel 可直接打开）");
        ToolTip.SetTip(_exportJsonButton, "导出当前筛选结果与汇总为 JSON");
        ToolTip.SetTip(_refreshButton, "重新读取战绩，任务运行中也可随时刷新");

        headerActions.Children.Add(_batchManageButton);
        headerActions.Children.Add(_clearAllButton);
        var actionDivider = new Border
        {
            Width = 1,
            Height = 18,
            Margin = new Thickness(2, 0),
            VerticalAlignment = VerticalAlignment.Center
        };
        actionDivider[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        headerActions.Children.Add(actionDivider);
        headerActions.Children.Add(_exportCsvButton);
        headerActions.Children.Add(_exportJsonButton);
        headerActions.Children.Add(_refreshButton);

        Grid.SetColumn(headerActions, 2);
        header.Children.Add(headerActions);

        root.Children.Add(header);

        _professionBox.ItemsSource = ProfessionFilters.Select(item => item.Label).ToArray();
        _professionBox.SelectedIndex = 0;
        _outcomeBox.ItemsSource = OutcomeFilters.Select(item => item.Label).ToArray();
        _outcomeBox.SelectedIndex = 0;
        _timeRange.Select(0);

        var filterBar = new WrapPanel { Orientation = Orientation.Horizontal };
        filterBar.Children.Add(LabeledFilter("职业", _professionBox));
        filterBar.Children.Add(LabeledFilter("结局", _outcomeBox));
        var timeContainer = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            Margin = new Thickness(0, 0, 12, 4),
            VerticalAlignment = VerticalAlignment.Center
        };
        timeContainer.Children.Add(new TextBlock
        {
            Text = "时间",
            FontSize = 13,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        timeContainer.Children.Add(_timeRange);
        filterBar.Children.Add(timeContainer);
        _resetFilterButton.Margin = new Thickness(0, 0, 0, 4);
        filterBar.Children.Add(_resetFilterButton);

        Grid.SetRow(filterBar, 1);
        root.Children.Add(filterBar);

        Grid.SetRow(_kpiWrap, 2);
        root.Children.Add(_kpiWrap);

        _runList.ItemTemplate = new FuncDataTemplate<HifRunRecord>(BuildRunListItem, supportsRecycling: false);

        BuildBatchBar();
        var leftHeader = new StackPanel { Spacing = 0 };
        leftHeader.Children.Add(_listHeaderText);
        leftHeader.Children.Add(_batchBar);

        _listEmptyNotice.Child = _listEmptyText;
        var leftGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 8 };
        leftGrid.Children.Add(leftHeader);
        var listHost = new Grid();
        listHost.Children.Add(_runList);
        listHost.Children.Add(_listEmptyNotice);
        Grid.SetRow(listHost, 1);
        leftGrid.Children.Add(listHost);

        var detailScroll = new ScrollViewer
        {
            Content = _detailPanel,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        };

        var splitter = new GridSplitter
        {
            Width = 8,
            ResizeDirection = GridResizeDirection.Columns,
            Background = Brushes.Transparent
        };

        var splitGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions
            {
                new ColumnDefinition(360, GridUnitType.Pixel) { MinWidth = 260 },
                new ColumnDefinition(GridLength.Auto),
                new ColumnDefinition(1, GridUnitType.Star) { MinWidth = 340 }
            }
        };
        splitGrid.Children.Add(leftGrid);
        Grid.SetColumn(splitter, 1);
        splitGrid.Children.Add(splitter);
        Grid.SetColumn(detailScroll, 2);
        splitGrid.Children.Add(detailScroll);

        var bodyCard = new GlassCard { Padding = new Thickness(14), Content = splitGrid };
        Grid.SetRow(bodyCard, 3);
        root.Children.Add(bodyCard);

        Content = root;
    }

    private void BuildBatchBar()
    {
        ToolTip.SetTip(_selectAllVisibleButton, "勾选当前筛选结果中的全部记录");
        var batchContent = new StackPanel { Spacing = 6 };

        var topRow = new DockPanel();
        var selectButtons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            VerticalAlignment = VerticalAlignment.Center
        };
        selectButtons.Children.Add(_selectAllVisibleButton);
        selectButtons.Children.Add(_clearSelectionButton);
        DockPanel.SetDock(selectButtons, Dock.Right);
        topRow.Children.Add(selectButtons);
        topRow.Children.Add(_batchCountText);
        batchContent.Children.Add(topRow);

        var bottomRow = new DockPanel();
        DockPanel.SetDock(_exitBatchButton, Dock.Right);
        bottomRow.Children.Add(_exitBatchButton);
        bottomRow.Children.Add(_deleteSelectedButton);
        batchContent.Children.Add(bottomRow);

        _batchBar.Child = batchContent;
        _batchBar[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        _batchBar[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
    }

    private void WireEvents()
    {
        _batchManageButton.Click += (_, _) => ToggleBatchMode();
        _clearAllButton.Click += async (_, _) => await DeleteAllRecordsAsync();
        _selectAllVisibleButton.Click += (_, _) => SelectAllVisible();
        _clearSelectionButton.Click += (_, _) => ClearBatchSelection();
        _deleteSelectedButton.Click += async (_, _) => await DeleteSelectedRecordsAsync();
        _exitBatchButton.Click += (_, _) => ExitBatchMode();

        _refreshButton.Click += (_, _) => Refresh();
        _resetFilterButton.Click += (_, _) => ResetFilters();
        _exportCsvButton.Click += async (_, _) => await ExportCsvAsync();
        _exportJsonButton.Click += async (_, _) => await ExportJsonAsync();

        _professionBox.SelectionChanged += (_, _) =>
        {
            if (_updatingControls || _professionBox.SelectedIndex < 0) return;
            _selectedProfession = ProfessionFilters[_professionBox.SelectedIndex].Value;
            ApplyFiltersAndRender(_selected?.RunId);
        };
        _outcomeBox.SelectionChanged += (_, _) =>
        {
            if (_updatingControls || _outcomeBox.SelectedIndex < 0) return;
            _selectedOutcome = OutcomeFilters[_outcomeBox.SelectedIndex].Value;
            ApplyFiltersAndRender(_selected?.RunId);
        };
        _timeRange.SelectionRequested += index =>
        {
            if (_updatingControls || index < 0 || index >= TimeRangeFilters.Length) return;
            _selectedTimeRange = TimeRangeFilters[index].Range;
            _timeRange.Select(index);
            ApplyFiltersAndRender(_selected?.RunId);
        };
        _runList.SelectionChanged += (_, _) =>
        {
            if (_updatingControls) return;
            _selected = _runList.SelectedItem as HifRunRecord;
            RenderDetail(_selected);
        };
    }

    private void ApplyFiltersAndRender(string? preferredRunId = null, string? feedbackPrefix = null)
    {
        _filteredRecords = HifRunHistoryStore.Filter(_allRecords, _selectedProfession, _selectedOutcome, _selectedTimeRange);
        _summary = HifRunHistoryStore.Summarize(_filteredRecords);

        // 切换筛选条件或刷新后自动裁掉不在当前筛选结果内的勾选 ID，防止误删不可见记录。
        if (_allRecords.Count == 0)
        {
            _batchMode = false;
            _checkedRunIds.Clear();
        }
        else if (_checkedRunIds.Count > 0)
        {
            var visibleIds = _filteredRecords.Select(r => r.RunId).ToHashSet(StringComparer.Ordinal);
            _checkedRunIds.IntersectWith(visibleIds);
        }

        _exportCsvButton.IsEnabled = _filteredRecords.Count > 0;
        _exportJsonButton.IsEnabled = _filteredRecords.Count > 0;
        _resetFilterButton.IsVisible = IsFilterActive();

        SetStatusFeedback(feedbackPrefix);

        RenderKpiCards();

        _listHeaderText.Text = $"单局记录（{_filteredRecords.Count}）";
        _listEmptyNotice.IsVisible = _filteredRecords.Count == 0;
        _listEmptyText.Text = _allRecords.Count == 0
            ? "暂无战绩记录，完成一局 HIF 培育后点「刷新」查看。"
            : "当前筛选下无匹配记录。";

        HifRunRecord? targetSelection = null;
        if (!string.IsNullOrEmpty(preferredRunId))
            targetSelection = _filteredRecords.FirstOrDefault(r => string.Equals(r.RunId, preferredRunId, StringComparison.Ordinal));
        targetSelection ??= _filteredRecords.FirstOrDefault();

        _visibleCheckBoxes.Clear();
        _updatingControls = true;
        try
        {
            _runList.ItemsSource = _filteredRecords;
            _runList.SelectedItem = targetSelection;
            _selected = targetSelection;
        }
        finally
        {
            _updatingControls = false;
        }

        UpdateBatchUiState();
        RenderDetail(_selected);
    }

    private void SetStatusFeedback(string? feedbackPrefix = null)
    {
        var statusParts = new List<string>();
        if (!string.IsNullOrWhiteSpace(feedbackPrefix))
            statusParts.Add(feedbackPrefix);
        if (_allRecords.Count == 0)
        {
            statusParts.Add(_corruptLineCount > 0 ? "暂无有效战绩" : "尚无战绩记录");
        }
        else if (_filteredRecords.Count == _allRecords.Count)
        {
            statusParts.Add($"共 {_allRecords.Count} 局");
        }
        else
        {
            statusParts.Add($"已筛选 {_filteredRecords.Count} / {_allRecords.Count} 局");
        }
        if (_corruptLineCount > 0)
            statusParts.Add($"已跳过 {_corruptLineCount} 行损坏记录");
        _statusText.Text = string.Join(" · ", statusParts);
    }

    private void RenderKpiCards()
    {
        _kpiWrap.Children.Clear();
        var s = _summary;
        var failCount = s.Exam1FailCount + s.Exam2FailCount;

        _kpiWrap.Children.Add(KpiCard(
            "总局数 / 优胜率",
            s.TotalRuns > 0 ? $"{s.TotalRuns} 局 · {HifRunHistoryStore.FormatPercent(s.WinRate)}" : "0 局",
            s.TotalRuns > 0
                ? $"优胜 {s.WinCount} · 败退 {failCount} · 手动停止 {s.StoppedCount} · 异常 {s.ErrorCount} · 再挑战率 {HifRunHistoryStore.FormatPercent(s.RetryRate)}"
                : "完成培育后统计",
            s.TotalRuns > 0
                ? $"优胜 {s.WinCount} 局 · 本战 1 败退 {s.Exam1FailCount} 局 · 本战 2 败退 {s.Exam2FailCount} 局 · 手动停止 {s.StoppedCount} 局 · 异常 {s.ErrorCount} 局 · 总再挑战 {s.TotalRetries} 次"
                : null));

        _kpiWrap.Children.Add(KpiCard(
            "最终评价分",
            s.FinalScoreAvg.HasValue ? $"均 {HifRunHistoryStore.FormatScoreAvg(s.FinalScoreAvg)}" : "—",
            s.FinalScoreMax.HasValue ? $"最高 {HifRunHistoryStore.FormatScore(s.FinalScoreMax)}" : "暂无得分记录"));

        _kpiWrap.Children.Add(KpiCard(
            "本战 1 得分",
            s.Exam1ScoreAvg.HasValue ? $"均 {HifRunHistoryStore.FormatScoreAvg(s.Exam1ScoreAvg)}" : "—",
            s.TotalRuns > 0
                ? $"最高 {HifRunHistoryStore.FormatScore(s.Exam1ScoreMax)} · 再挑战率 {HifRunHistoryStore.FormatPercent(s.Exam1RetryRate)}"
                : "暂无记录",
            s.TotalRuns > 0
                ? "得分按已有本战 1 得分的对局统计；再挑战率分母为当前筛选全部对局数。"
                : null));

        _kpiWrap.Children.Add(KpiCard(
            "本战 2 得分",
            s.Exam2ScoreAvg.HasValue ? $"均 {HifRunHistoryStore.FormatScoreAvg(s.Exam2ScoreAvg)}" : "—",
            s.TotalRuns > 0
                ? $"最高 {HifRunHistoryStore.FormatScore(s.Exam2ScoreMax)} · 再挑战率（全局） {HifRunHistoryStore.FormatPercent(s.Exam2RetryRate)}"
                : "暂无记录",
            s.TotalRuns > 0
                ? "得分按已有本战 2 得分的对局统计；再挑战率（全局）分母为当前筛选全部对局数（含未进入本战 2 的对局）。"
                : null));

        var validDurations = _filteredRecords
            .Where(r => r.DurationSec > 0 && !double.IsNaN(r.DurationSec) && !double.IsInfinity(r.DurationSec))
            .Select(r => r.DurationSec)
            .ToList();
        var durationSub = validDurations.Count > 0
            ? $"最短 {HifRunHistoryStore.FormatDuration(validDurations.Min())} · 最长 {HifRunHistoryStore.FormatDuration(validDurations.Max())} · 累计 {HifRunHistoryStore.FormatDuration(validDurations.Sum())}"
            : "暂无耗时记录";
        _kpiWrap.Children.Add(KpiCard(
            "平均单局耗时",
            s.TotalRuns > 0 ? HifRunHistoryStore.FormatDuration(s.AvgDurationSec) : "—",
            durationSub));

        _kpiWrap.Children.Add(RankDistributionCard(s.RankDistribution));
    }

    private static Border KpiCard(string title, string value, string sub, string? tooltip = null)
    {
        var stack = new StackPanel { Spacing = 4 };
        stack.Children.Add(new TextBlock { Text = title, FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
        stack.Children.Add(new TextBlock { Text = value, FontSize = 17, FontWeight = FontWeight.SemiBold });
        stack.Children.Add(new TextBlock { Text = sub, FontSize = 11.5, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap });
        var border = new Border
        {
            Child = stack,
            MinWidth = 172,
            Padding = new Thickness(12, 9),
            Margin = new Thickness(0, 0, 10, 8),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1)
        };
        border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        border[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
        if (!string.IsNullOrWhiteSpace(tooltip))
            ToolTip.SetTip(border, tooltip);
        return border;
    }

    private static Border RankDistributionCard(IReadOnlyList<KeyValuePair<string, int>> ranks)
    {
        var stack = new StackPanel { Spacing = 5 };
        stack.Children.Add(new TextBlock { Text = "评级分布", FontSize = 12, Opacity = HifTheme.SecondaryOpacity });

        if (ranks.Count == 0)
        {
            stack.Children.Add(new TextBlock { Text = "暂无评级", FontSize = 14, Opacity = HifTheme.SecondaryOpacity });
        }
        else
        {
            var pills = new WrapPanel { Orientation = Orientation.Horizontal, MaxWidth = 340 };
            foreach (var (rank, count) in ranks)
            {
                var badge = new Border
                {
                    CornerRadius = new CornerRadius(6),
                    Padding = new Thickness(6, 2),
                    Margin = new Thickness(0, 0, 5, 4),
                    Child = new TextBlock
                    {
                        Text = $"{rank} ×{count}",
                        FontSize = 12,
                        FontWeight = FontWeight.SemiBold
                    }
                };
                badge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
                pills.Children.Add(badge);
            }
            stack.Children.Add(pills);
        }

        var border = new Border
        {
            Child = stack,
            MinWidth = 190,
            Padding = new Thickness(12, 9),
            Margin = new Thickness(0, 0, 10, 8),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1)
        };
        border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        border[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
        return border;
    }

    private Control BuildRunListItem(HifRunRecord? record, INameScope _)
    {
        if (record == null)
            return new Border();

        var checkBox = new CheckBox
        {
            Name = "BatchItemCheckBox",
            Tag = record.RunId,
            IsVisible = _batchMode,
            IsChecked = _batchMode && _checkedRunIds.Contains(record.RunId),
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(0, 0, 8, 0)
        };
        checkBox.IsCheckedChanged += (_, _) =>
        {
            if (_updatingChecks) return;
            OnItemCheckedChanged(record.RunId, checkBox.IsChecked == true);
        };
        _visibleCheckBoxes.Add(new WeakReference<CheckBox>(checkBox));

        var stack = new StackPanel { Spacing = 4 };

        var topRow = new DockPanel();
        if (!string.IsNullOrEmpty(record.Rank))
        {
            var rankBadge = CreateRankBadge(record.Rank, fontSize: 12);
            DockPanel.SetDock(rankBadge, Dock.Right);
            topRow.Children.Add(rankBadge);
        }

        var leftTop = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 6,
            VerticalAlignment = VerticalAlignment.Center
        };
        leftTop.Children.Add(CreateOutcomeBadge(record.Outcome));
        leftTop.Children.Add(new TextBlock
        {
            Text = record.Profession,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        leftTop.Children.Add(new TextBlock
        {
            Text = HifRunHistoryStore.FormatTimestampLocal(record.FinishedAt, compact: true),
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        topRow.Children.Add(leftTop);
        stack.Children.Add(topRow);

        var bottomParts = new List<string>
        {
            $"最终 {HifRunHistoryStore.FormatScore(record.FinalScore)}",
            HifRunHistoryStore.FormatDuration(record.DurationSec)
        };
        var retries = record.Exam1Retries + record.Exam2Retries;
        if (retries > 0)
            bottomParts.Add($"再挑战 {retries} 次");
        if (record.Events.Count > 0)
            bottomParts.Add($"{record.Events.Count} 条事件");

        stack.Children.Add(new TextBlock
        {
            Text = string.Join(" · ", bottomParts),
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextTrimming = TextTrimming.CharacterEllipsis
        });

        var rowGrid = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*")
        };
        rowGrid.Children.Add(checkBox);
        Grid.SetColumn(stack, 1);
        rowGrid.Children.Add(stack);

        var itemBorder = new Border
        {
            Child = rowGrid,
            Padding = new Thickness(8, 6),
            Margin = new Thickness(0, 2),
            CornerRadius = new CornerRadius(8),
            BorderThickness = new Thickness(1)
        };
        itemBorder[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        return itemBorder;
    }

    private void RenderDetail(HifRunRecord? record)
    {
        _detailPanel.Children.Clear();
        if (record == null)
        {
            _detailPanel.Children.Add(new TextBlock
            {
                Text = _allRecords.Count == 0
                    ? "完成一局 HIF 培育后，系统会自动记录成绩、评级与关键事件。"
                    : "请在左侧选择一条记录查看详情。",
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(8, 12)
            });
            return;
        }

        var headerRow = new DockPanel();
        var screenshotPath = HifRunHistoryStore.TryResolveScreenshotPath(record.FinishScreenshot, _dataRootOverride, requireFileExists: true);
        var detailActions = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(10, 0, 0, 0)
        };
        if (screenshotPath != null)
        {
            var openShot = new Button
            {
                Name = "OpenScreenshotButton",
                Content = "打开完结截图",
                Classes = { "Flat" },
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(openShot, "打开本局完结截图");
            openShot.Click += (_, _) => OpenScreenshotSafely(screenshotPath);
            detailActions.Children.Add(openShot);
        }

        var deleteBtn = new Button
        {
            Name = "DeleteSingleButton",
            Content = "删除",
            Classes = { "Basic" },
            Foreground = DangerTextBrush,
            VerticalAlignment = VerticalAlignment.Center
        };
        ToolTip.SetTip(deleteBtn, "删除本条战绩及关联完结截图");
        deleteBtn.Click += async (_, _) => await DeleteSingleRecordAsync(record);
        detailActions.Children.Add(deleteBtn);

        DockPanel.SetDock(detailActions, Dock.Right);
        headerRow.Children.Add(detailActions);

        var titleStack = new StackPanel { Spacing = 4 };
        var badgesRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, VerticalAlignment = VerticalAlignment.Center };
        badgesRow.Children.Add(new TextBlock
        {
            Text = record.Profession,
            FontSize = 18,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        badgesRow.Children.Add(CreateOutcomeBadge(record.Outcome));
        if (!string.IsNullOrEmpty(record.Rank))
            badgesRow.Children.Add(CreateRankBadge(record.Rank, fontSize: 13));
        titleStack.Children.Add(badgesRow);

        titleStack.Children.Add(new TextBlock
        {
            Text = $"开始 {HifRunHistoryStore.FormatTimestampLocal(record.StartedAt)} · 结束 {HifRunHistoryStore.FormatTimestampLocal(record.FinishedAt)} · 耗时 {HifRunHistoryStore.FormatDuration(record.DurationSec)}",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        });
        titleStack.Children.Add(new TextBlock
        {
            Text = $"记录 ID：{record.RunId}",
            FontSize = 11,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        });
        if (screenshotPath == null && !string.IsNullOrWhiteSpace(record.FinishScreenshot))
        {
            var shotFileName = Path.GetFileName(record.FinishScreenshot.Replace('\\', '/'));
            var shotLabel = string.IsNullOrWhiteSpace(shotFileName) ? record.FinishScreenshot : shotFileName;
            titleStack.Children.Add(new TextBlock
            {
                Text = $"完结截图不存在或已被清理（{shotLabel}）",
                FontSize = 11.5,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
        }
        headerRow.Children.Add(titleStack);

        _detailPanel.Children.Add(SectionCard(headerRow));

        var finalScoreSub = record.Outcome is "stopped" or "error" || (record.FinalScore == null && string.IsNullOrEmpty(record.Rank))
            ? "未结算"
            : (!string.IsNullOrEmpty(record.Rank) ? "已结算" : "未识别评级");
        var metricsWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        metricsWrap.Children.Add(DetailMetric("最终评价分", HifRunHistoryStore.FormatScore(record.FinalScore), finalScoreSub));
        metricsWrap.Children.Add(DetailMetric("本战 1 得分", HifRunHistoryStore.FormatScore(record.Exam1Score), $"再挑战 {record.Exam1Retries} 次"));
        metricsWrap.Children.Add(DetailMetric("本战 2 得分", HifRunHistoryStore.FormatScore(record.Exam2Score), $"再挑战 {record.Exam2Retries} 次"));
        _detailPanel.Children.Add(metricsWrap);

        var eventSection = new StackPanel { Spacing = 8 };
        eventSection.Children.Add(new TextBlock
        {
            Text = $"局内事件记录（{record.Events.Count} 条）",
            FontWeight = FontWeight.SemiBold,
            FontSize = 14
        });

        if (record.Events.Count == 0)
        {
            eventSection.Children.Add(new TextBlock
            {
                Text = "本局无附加事件。",
                FontSize = 12.5,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
        }
        else
        {
            for (var i = 0; i < record.Events.Count; i++)
            {
                var ev = record.Events[i];
                var row = new Grid
                {
                    ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*"),
                    ColumnSpacing = 8
                };
                row.Children.Add(new TextBlock
                {
                    Text = $"{i + 1}.",
                    FontSize = 12,
                    Opacity = HifTheme.SecondaryOpacity,
                    VerticalAlignment = VerticalAlignment.Center,
                    MinWidth = 24
                });

                var kindBadge = new Border
                {
                    CornerRadius = new CornerRadius(5),
                    Padding = new Thickness(7, 2),
                    VerticalAlignment = VerticalAlignment.Center,
                    Child = new TextBlock
                    {
                        Text = HifRunHistoryStore.EventKindLabel(ev.Kind),
                        FontSize = 12,
                        FontWeight = FontWeight.SemiBold
                    }
                };
                kindBadge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
                Grid.SetColumn(kindBadge, 1);
                row.Children.Add(kindBadge);

                var summaryText = new TextBlock
                {
                    Text = HifRunHistoryStore.FormatEventSummary(ev),
                    FontSize = 12.5,
                    TextWrapping = TextWrapping.Wrap,
                    VerticalAlignment = VerticalAlignment.Center
                };
                Grid.SetColumn(summaryText, 2);
                row.Children.Add(summaryText);

                var eventRowBorder = new Border
                {
                    Child = row,
                    Padding = new Thickness(8, 5),
                    CornerRadius = new CornerRadius(6),
                    BorderThickness = new Thickness(1)
                };
                eventRowBorder[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
                eventSection.Children.Add(eventRowBorder);
            }
        }

        _detailPanel.Children.Add(SectionCard(eventSection));
    }

    private void ToggleBatchMode()
    {
        if (_allRecords.Count == 0)
        {
            ExitBatchMode();
            return;
        }
        _batchMode = !_batchMode;
        if (!_batchMode)
            _checkedRunIds.Clear();
        SyncRowCheckBoxes();
        UpdateBatchUiState();
    }

    private void ExitBatchMode()
    {
        _batchMode = false;
        _checkedRunIds.Clear();
        SyncRowCheckBoxes();
        UpdateBatchUiState();
    }

    private void SelectAllVisible()
    {
        if (!_batchMode || _filteredRecords.Count == 0)
            return;
        foreach (var record in _filteredRecords)
            _checkedRunIds.Add(record.RunId);
        SyncRowCheckBoxes();
        UpdateBatchUiState();
    }

    private void ClearBatchSelection()
    {
        if (_checkedRunIds.Count == 0)
            return;
        _checkedRunIds.Clear();
        SyncRowCheckBoxes();
        UpdateBatchUiState();
    }

    private void OnItemCheckedChanged(string runId, bool isChecked)
    {
        if (string.IsNullOrEmpty(runId))
            return;
        if (isChecked)
            _checkedRunIds.Add(runId);
        else
            _checkedRunIds.Remove(runId);
        SyncRowCheckBoxes();
        UpdateBatchUiState();
    }

    private void SyncRowCheckBoxes()
    {
        _updatingChecks = true;
        try
        {
            for (var i = _visibleCheckBoxes.Count - 1; i >= 0; i--)
            {
                if (!_visibleCheckBoxes[i].TryGetTarget(out var checkBox))
                {
                    _visibleCheckBoxes.RemoveAt(i);
                    continue;
                }
                checkBox.IsVisible = _batchMode;
                var id = checkBox.Tag as string;
                checkBox.IsChecked = _batchMode && !string.IsNullOrEmpty(id) && _checkedRunIds.Contains(id);
            }
        }
        finally
        {
            _updatingChecks = false;
        }
    }

    private void UpdateBatchUiState()
    {
        var hasAny = _allRecords.Count > 0;
        _batchManageButton.IsEnabled = hasAny;
        _clearAllButton.IsEnabled = hasAny;
        _batchManageButton.Classes.Set("Flat", _batchMode && hasAny);
        _batchManageButton.Classes.Set("Basic", !(_batchMode && hasAny));

        _batchBar.IsVisible = _batchMode && hasAny;
        var checkedCount = _checkedRunIds.Count;
        _batchCountText.Text = $"已选 {checkedCount} 条";
        _deleteSelectedButton.Content = $"删除所选（{checkedCount}）";
        _deleteSelectedButton.IsEnabled = checkedCount > 0;
        _clearSelectionButton.IsEnabled = checkedCount > 0;

        var visibleDistinctCount = _filteredRecords.Select(r => r.RunId).Distinct(StringComparer.Ordinal).Count();
        _selectAllVisibleButton.IsEnabled = visibleDistinctCount > 0 && checkedCount < visibleDistinctCount;
    }

    internal async Task<HifRunHistoryDeleteResult?> DeleteSingleRecordAsync(HifRunRecord record)
    {
        if (_deleteBusy || record == null)
            return null;
        _deleteBusy = true;
        try
        {
            var rankSuffix = string.IsNullOrEmpty(record.Rank) ? string.Empty : $"（{record.Rank}）";
            var lines = new List<string>
            {
                "确定要删除以下战绩记录吗？",
                string.Empty,
                $"职业：{record.Profession}",
                $"时间：{HifRunHistoryStore.FormatTimestampLocal(record.FinishedAt)}",
                $"结局：{HifRunHistoryStore.OutcomeLabel(record.Outcome)}{rankSuffix}",
                string.Empty,
                "将同时清理仅由本条记录引用的完结截图，此操作不可撤销。"
            };
            if (IsTaskRunning())
            {
                lines.Add(string.Empty);
                lines.Add("提示：任务运行中，仅删除已保存的历史记录，不影响当前运行中的任务。");
            }

            if (!await ConfirmDeleteAsync("确认删除战绩", string.Join("\n", lines), "确认删除"))
                return null;

            var removedSet = new HashSet<string>(StringComparer.Ordinal) { record.RunId };
            var nextRunId = PickNextSelectionAfterRemoving(removedSet);
            var result = HifRunHistoryStore.DeleteByRunIds([record.RunId], _dataRootOverride);
            _checkedRunIds.Remove(record.RunId);

            LoggerHelper.UserAction(
                "删除 HIF 战绩",
                $"方式=单条, run_id={record.RunId}, 删除={result.DeletedCount}, 清理截图={result.DeletedScreenshots}",
                operation: "HifHistoryPage");

            ReloadHistory(nextRunId, FormatDeleteFeedback("已删除", result));
            return result;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LoggerHelper.Warning($"删除 HIF 战绩失败：{ex.Message}");
            _statusText.Text = $"删除战绩失败：{ex.Message}";
            return null;
        }
        finally
        {
            _deleteBusy = false;
        }
    }

    internal async Task<HifRunHistoryDeleteResult?> DeleteSelectedRecordsAsync()
    {
        if (_deleteBusy)
            return null;

        // 仅以当前筛选可见且已勾选的记录为准，彻底避免误删筛选外的隐藏记录。
        var idsToDelete = _filteredRecords
            .Where(r => _checkedRunIds.Contains(r.RunId))
            .Select(r => r.RunId)
            .Distinct(StringComparer.Ordinal)
            .ToList();
        if (idsToDelete.Count == 0)
            return null;

        _deleteBusy = true;
        try
        {
            var lines = new List<string>
            {
                $"确定要删除已选中的 {idsToDelete.Count} 条战绩记录吗？",
                string.Empty,
                "将同时清理仅由这些记录引用的完结截图，此操作不可撤销。"
            };
            if (IsTaskRunning())
            {
                lines.Add(string.Empty);
                lines.Add("提示：任务运行中，仅删除已保存的历史记录，不影响当前运行中的任务。");
            }

            if (!await ConfirmDeleteAsync("确认批量删除战绩", string.Join("\n", lines), $"删除所选（{idsToDelete.Count}）"))
                return null;

            var removedSet = idsToDelete.ToHashSet(StringComparer.Ordinal);
            var nextRunId = PickNextSelectionAfterRemoving(removedSet);
            var result = HifRunHistoryStore.DeleteByRunIds(idsToDelete, _dataRootOverride);
            _checkedRunIds.Clear();
            if (result.RemainingCount == 0)
                _batchMode = false;

            LoggerHelper.UserAction(
                "批量删除 HIF 战绩",
                $"请求={idsToDelete.Count}, 删除={result.DeletedCount}, 清理截图={result.DeletedScreenshots}",
                operation: "HifHistoryPage");

            ReloadHistory(nextRunId, FormatDeleteFeedback("已批量删除", result));
            return result;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LoggerHelper.Warning($"批量删除 HIF 战绩失败：{ex.Message}");
            _statusText.Text = $"批量删除战绩失败：{ex.Message}";
            return null;
        }
        finally
        {
            _deleteBusy = false;
        }
    }

    internal async Task<HifRunHistoryDeleteResult?> DeleteAllRecordsAsync()
    {
        if (_deleteBusy || _allRecords.Count == 0)
            return null;

        _deleteBusy = true;
        try
        {
            var totalCount = _allRecords.Count;
            var lines = new List<string>
            {
                $"确定要清空全部 {totalCount} 条战绩记录及关联完结截图吗？",
                string.Empty,
                "此操作不可撤销。"
            };
            if (IsFilterActive())
            {
                lines.Add(string.Empty);
                lines.Add($"注意：当前处于筛选状态（仅显示 {_filteredRecords.Count} / {totalCount} 条），确认后将清空全部 {totalCount} 条记录，而非仅当前筛选结果。");
            }
            if (IsTaskRunning())
            {
                lines.Add(string.Empty);
                lines.Add("提示：任务运行中，仅删除已保存的历史记录，不影响当前运行中的任务。");
            }

            if (!await ConfirmDeleteAsync("确认清空全部战绩", string.Join("\n", lines), "确认清空"))
                return null;

            var result = HifRunHistoryStore.DeleteAll(_dataRootOverride);
            _batchMode = false;
            _checkedRunIds.Clear();

            LoggerHelper.UserAction(
                "清空全部 HIF 战绩",
                $"删除={result.DeletedCount}, 清理截图={result.DeletedScreenshots}, 删除文件={result.FileDeleted}",
                operation: "HifHistoryPage");

            ReloadHistory(null, FormatDeleteFeedback("已清空全部", result));
            return result;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LoggerHelper.Warning($"清空全部 HIF 战绩失败：{ex.Message}");
            _statusText.Text = $"清空战绩失败：{ex.Message}";
            return null;
        }
        finally
        {
            _deleteBusy = false;
        }
    }

    private async Task<bool> ConfirmDeleteAsync(string title, string message, string confirmButtonText)
    {
        if (ConfirmDeleteOverrideAsync is { } confirmOverride)
            return await confirmOverride(title, message, confirmButtonText);

        var confirmed = false;
        var dialog = new SukiWindow
        {
            Title = title,
            Width = 440,
            Height = 260,
            MinWidth = 380,
            MinHeight = 220,
            ShowInTaskbar = false,
            WindowStartupLocation = WindowStartupLocation.CenterOwner
        };

        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("*,Auto"),
            Margin = new Thickness(20, 16, 20, 16),
            RowSpacing = 14
        };

        var messageScroll = new ScrollViewer
        {
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto,
            Content = new TextBlock
            {
                Name = "ConfirmDeleteMessageText",
                Text = message,
                TextWrapping = TextWrapping.Wrap,
                LineHeight = 20
            }
        };
        root.Children.Add(messageScroll);

        var buttons = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 10,
            HorizontalAlignment = HorizontalAlignment.Right
        };
        var cancelButton = new Button
        {
            Name = "CancelDeleteButton",
            Content = "取消",
            Classes = { "Basic" },
            MinWidth = 80,
            IsCancel = true
        };
        cancelButton.Click += (_, _) => dialog.Close();

        var confirmButton = new Button
        {
            Name = "ConfirmDeleteButton",
            Content = confirmButtonText,
            Classes = { "Flat" },
            MinWidth = 96,
            Background = DangerFillBrush,
            Foreground = Brushes.White
        };
        confirmButton.Click += (_, _) =>
        {
            confirmed = true;
            dialog.Close();
        };

        buttons.Children.Add(cancelButton);
        buttons.Children.Add(confirmButton);
        Grid.SetRow(buttons, 1);
        root.Children.Add(buttons);

        dialog.Content = root;
        await dialog.ShowDialog(OwnerWindow);
        return confirmed;
    }

    private string? PickNextSelectionAfterRemoving(IReadOnlySet<string> removedIds)
    {
        if (_selected != null && !removedIds.Contains(_selected.RunId))
            return _selected.RunId;

        var selectedIdx = -1;
        if (_selected != null)
        {
            for (var i = 0; i < _filteredRecords.Count; i++)
            {
                if (string.Equals(_filteredRecords[i].RunId, _selected.RunId, StringComparison.Ordinal))
                {
                    selectedIdx = i;
                    break;
                }
            }
        }

        if (selectedIdx >= 0)
        {
            for (var i = selectedIdx + 1; i < _filteredRecords.Count; i++)
                if (!removedIds.Contains(_filteredRecords[i].RunId))
                    return _filteredRecords[i].RunId;
            for (var i = selectedIdx - 1; i >= 0; i--)
                if (!removedIds.Contains(_filteredRecords[i].RunId))
                    return _filteredRecords[i].RunId;
        }

        return _filteredRecords.FirstOrDefault(r => !removedIds.Contains(r.RunId))?.RunId;
    }

    private bool IsFilterActive() =>
        !string.IsNullOrEmpty(_selectedProfession)
        || !string.IsNullOrEmpty(_selectedOutcome)
        || _selectedTimeRange != HifHistoryTimeRange.All;

    private static bool IsTaskRunning() =>
        Instances.TryGetResolved<RootViewModel>(out var rootVm) && !rootVm.Idle;

    private static string FormatDeleteFeedback(string actionVerb, HifRunHistoryDeleteResult result)
    {
        if (result.DeletedCount == 0 && !result.FileDeleted)
            return "未删除任何战绩记录（可能已被更新或文件暂被占用）";
        var shotSuffix = result.DeletedScreenshots > 0 ? $"，清理 {result.DeletedScreenshots} 张截图" : string.Empty;
        if (result.DeletedCount == 0 && result.FileDeleted)
            return $"已清空战绩文件{shotSuffix}";
        return $"{actionVerb} {result.DeletedCount} 条战绩{shotSuffix}";
    }

    private void OpenScreenshotSafely(string validatedFullPath)
    {
        try
        {
            if (!File.Exists(validatedFullPath))
            {
                SetStatusFeedback("完结截图文件已不存在");
                return;
            }
            Process.Start(new ProcessStartInfo
            {
                FileName = validatedFullPath,
                UseShellExecute = true
            });
        }
        catch (Exception ex)
        {
            LoggerHelper.Warning($"打开 HIF 战绩截图失败：{validatedFullPath}，原因={ex.Message}");
            SetStatusFeedback($"无法打开截图：{ex.Message}");
        }
    }

    private async Task ExportCsvAsync()
    {
        if (_filteredRecords.Count == 0) return;
        try
        {
            var stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture);
            var file = await OwnerWindow.StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions
            {
                Title = "导出 HIF 战绩为 CSV",
                SuggestedFileName = $"HIF-战绩-{stamp}.csv",
                DefaultExtension = "csv",
                FileTypeChoices = [CsvFileType],
                ShowOverwritePrompt = true
            });
            if (file == null) return;
            using (file)
            await using (var stream = await file.OpenWriteAsync())
                await HifRunHistoryStore.WriteCsvAsync(stream, _filteredRecords);

            SetStatusFeedback($"已导出 {_filteredRecords.Count} 条战绩为 CSV");
            LoggerHelper.UserAction("导出 HIF 战绩 CSV", $"条数={_filteredRecords.Count}", operation: "HifHistoryPage");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException)
        {
            SetStatusFeedback($"导出 CSV 失败：{ex.Message}");
            LoggerHelper.Warning($"导出 HIF 战绩 CSV 失败：{ex.Message}");
        }
    }

    private async Task ExportJsonAsync()
    {
        if (_filteredRecords.Count == 0) return;
        try
        {
            var stamp = DateTime.Now.ToString("yyyyMMdd-HHmmss", CultureInfo.InvariantCulture);
            var file = await OwnerWindow.StorageProvider.SaveFilePickerAsync(new FilePickerSaveOptions
            {
                Title = "导出 HIF 战绩为 JSON",
                SuggestedFileName = $"HIF-战绩-{stamp}.json",
                DefaultExtension = "json",
                FileTypeChoices = [JsonFileType],
                ShowOverwritePrompt = true
            });
            if (file == null) return;
            using (file)
            await using (var stream = await file.OpenWriteAsync())
                await HifRunHistoryStore.WriteJsonAsync(stream, _filteredRecords, includeSummary: true);

            SetStatusFeedback($"已导出 {_filteredRecords.Count} 条战绩为 JSON");
            LoggerHelper.UserAction("导出 HIF 战绩 JSON", $"条数={_filteredRecords.Count}", operation: "HifHistoryPage");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException)
        {
            SetStatusFeedback($"导出 JSON 失败：{ex.Message}");
            LoggerHelper.Warning($"导出 HIF 战绩 JSON 失败：{ex.Message}");
        }
    }

    private Window OwnerWindow => TopLevel.GetTopLevel(this) as Window ?? Instances.RootView;

    private static StackPanel LabeledFilter(string label, Control control)
    {
        var row = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            Margin = new Thickness(0, 0, 14, 4),
            VerticalAlignment = VerticalAlignment.Center
        };
        row.Children.Add(new TextBlock
        {
            Text = label,
            FontSize = 13,
            Opacity = HifTheme.SecondaryOpacity,
            VerticalAlignment = VerticalAlignment.Center
        });
        row.Children.Add(control);
        return row;
    }

    private static Border DetailMetric(string title, string value, string sub)
    {
        var stack = new StackPanel { Spacing = 3 };
        stack.Children.Add(new TextBlock { Text = title, FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
        stack.Children.Add(new TextBlock { Text = value, FontSize = 16, FontWeight = FontWeight.SemiBold });
        stack.Children.Add(new TextBlock { Text = sub, FontSize = 11.5, Opacity = HifTheme.SecondaryOpacity });
        var border = new Border
        {
            Child = stack,
            MinWidth = 156,
            Padding = new Thickness(12, 8),
            Margin = new Thickness(0, 0, 10, 8),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1)
        };
        border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        return border;
    }

    private static Border SectionCard(Control content)
    {
        var border = new Border
        {
            Child = content,
            Padding = new Thickness(12, 10),
            CornerRadius = new CornerRadius(10),
            BorderThickness = new Thickness(1)
        };
        border[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiLightBorderBrush");
        return border;
    }

    private static Border CreateOutcomeBadge(string outcome)
    {
        var (bg, fg) = outcome switch
        {
            "win" => (Color.FromArgb(40, 34, 197, 94), Color.FromRgb(22, 163, 74)),
            "exam1_fail" => (Color.FromArgb(40, 249, 115, 22), Color.FromRgb(234, 88, 12)),
            "exam2_fail" => (Color.FromArgb(40, 239, 68, 68), Color.FromRgb(220, 38, 38)),
            "stopped" => (Color.FromArgb(40, 234, 179, 8), Color.FromRgb(202, 138, 4)),
            _ => (Color.FromArgb(40, 220, 38, 38), Color.FromRgb(185, 28, 28))
        };

        return new Border
        {
            CornerRadius = new CornerRadius(6),
            Padding = new Thickness(7, 2),
            Background = new SolidColorBrush(bg),
            VerticalAlignment = VerticalAlignment.Center,
            Child = new TextBlock
            {
                Text = HifRunHistoryStore.OutcomeLabel(outcome),
                FontSize = 11.5,
                FontWeight = FontWeight.SemiBold,
                Foreground = new SolidColorBrush(fg)
            }
        };
    }

    private static Border CreateRankBadge(string rank, double fontSize)
    {
        var text = new TextBlock
        {
            Text = rank,
            FontSize = fontSize,
            FontWeight = FontWeight.Bold
        };
        text[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        var badge = new Border
        {
            CornerRadius = new CornerRadius(6),
            Padding = new Thickness(7, 2),
            VerticalAlignment = VerticalAlignment.Center,
            Child = text
        };
        badge[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
        return badge;
    }
}
