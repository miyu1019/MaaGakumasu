using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Controls.Templates;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using MFAAvalonia.Helper;
using SukiUI.Controls;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Threading.Tasks;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>
/// 独立侧栏「HIF 战绩」页：只读加载 <c>data/hif/run_history.jsonl</c>，
/// 展示 KPI 概览、单局倒序虚拟化列表与详情流水，支持任务运行期间随时查看、刷新与安全导出。
/// </summary>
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
        ("exam1_fail", "本战1失败"),
        ("exam2_fail", "本战2败退"),
        ("stopped", "手动停止"),
        ("error", "异常")
    ];

    private static readonly (HifHistoryTimeRange Range, string Label)[] TimeRangeFilters =
    [
        (HifHistoryTimeRange.All, "全部"),
        (HifHistoryTimeRange.Last7Days, "近7天"),
        (HifHistoryTimeRange.Last30Days, "近30天")
    ];

    private static readonly FilePickerFileType CsvFileType = new("CSV 表格") { Patterns = ["*.csv"] };
    private static readonly FilePickerFileType JsonFileType = new("JSON 数据") { Patterns = ["*.json"] };

    /// <summary>主窗口导航到本页；由主界面在加载时注册。</summary>
    public static Action? ShowPage { get; set; }

    public static HifHistoryView? Current { get; private set; }

    private readonly string? _dataRootOverride;
    private readonly ComboBox _professionBox = new() { MinWidth = 120, VerticalAlignment = VerticalAlignment.Center };
    private readonly ComboBox _outcomeBox = new() { MinWidth = 128, VerticalAlignment = VerticalAlignment.Center };
    private readonly HifSegmented _timeRange = new(TimeRangeFilters.Select(item => item.Label));
    private readonly Button _refreshButton = new() { Content = "刷新", Classes = { "Flat" }, MinWidth = 76 };
    private readonly Button _resetFilterButton = new() { Content = "重置筛选", Classes = { "Basic" }, IsVisible = false, VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _exportCsvButton = new() { Content = "导出 CSV", Classes = { "Basic" }, IsEnabled = false };
    private readonly Button _exportJsonButton = new() { Content = "导出 JSON", Classes = { "Basic" }, IsEnabled = false };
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
    private bool _fileExists;
    private string? _selectedProfession;
    private string? _selectedOutcome;
    private HifHistoryTimeRange _selectedTimeRange = HifHistoryTimeRange.All;
    private bool _updatingControls;

    public IReadOnlyList<HifRunRecord> AllRecords => _allRecords;
    public IReadOnlyList<HifRunRecord> FilteredRecords => _filteredRecords;
    public HifRunHistorySummary CurrentSummary => _summary;
    public HifRunRecord? SelectedRecord => _selected;
    public int CorruptLineCount => _corruptLineCount;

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

    /// <summary>切换到本页时自动刷新，确保挂机期间产生的新战绩即时可见。</summary>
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

    public void Refresh()
    {
        var previousRunId = _selected?.RunId;
        var loaded = HifRunHistoryStore.Load(_dataRootOverride);
        _allRecords = loaded.Records;
        _corruptLineCount = loaded.CorruptLineCount;
        _fileExists = loaded.FileExists;
        ApplyFiltersAndRender(previousRunId);
    }

    private void BuildLayout()
    {
        var root = new Grid
        {
            RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*"),
            Margin = new Thickness(20, 16, 20, 16),
            RowSpacing = 12
        };

        // 顶部栏：标题 + 操作按钮（全程不因任务运行禁用！）
        var header = new Grid
        {
            ColumnDefinitions = new ColumnDefinitions("Auto,*,Auto,Auto,Auto"),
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

        ToolTip.SetTip(_exportCsvButton, "将当前筛选结果导出为 UTF-8 BOM CSV（Excel 可直接打开，已防公式注入）");
        Grid.SetColumn(_exportCsvButton, 2);
        header.Children.Add(_exportCsvButton);

        ToolTip.SetTip(_exportJsonButton, "将当前筛选结果及统计汇总导出为 JSON 文件");
        Grid.SetColumn(_exportJsonButton, 3);
        header.Children.Add(_exportJsonButton);

        ToolTip.SetTip(_refreshButton, "立即重新读取 data/hif/run_history.jsonl；任务运行期间也可随时刷新");
        Grid.SetColumn(_refreshButton, 4);
        header.Children.Add(_refreshButton);

        root.Children.Add(header);

        // 筛选条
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

        // KPI 概览卡片区
        Grid.SetRow(_kpiWrap, 2);
        root.Children.Add(_kpiWrap);

        // 主体：左单局虚拟化列表 + 分隔条 + 右详情面板
        _runList.ItemTemplate = new FuncDataTemplate<HifRunRecord>(BuildRunListItem, supportsRecycling: false);

        _listEmptyNotice.Child = _listEmptyText;
        var leftGrid = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 8 };
        leftGrid.Children.Add(_listHeaderText);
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

    private void WireEvents()
    {
        _refreshButton.Click += (_, _) =>
        {
            LoggerHelper.UserAction("刷新 HIF 战绩", operation: "HifHistoryPage");
            Refresh();
        };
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

    private void ApplyFiltersAndRender(string? preferredRunId = null)
    {
        _filteredRecords = HifRunHistoryStore.Filter(_allRecords, _selectedProfession, _selectedOutcome, _selectedTimeRange);
        _summary = HifRunHistoryStore.Summarize(_filteredRecords);

        _exportCsvButton.IsEnabled = _filteredRecords.Count > 0;
        _exportJsonButton.IsEnabled = _filteredRecords.Count > 0;
        _resetFilterButton.IsVisible = !string.IsNullOrEmpty(_selectedProfession)
            || !string.IsNullOrEmpty(_selectedOutcome)
            || _selectedTimeRange != HifHistoryTimeRange.All;

        var statusParts = new List<string>();
        if (_allRecords.Count == 0)
        {
            statusParts.Add(_fileExists ? "暂无有效战绩记录" : "尚无战绩记录（完成一局 HIF 培育后自动生成）");
        }
        else if (_filteredRecords.Count == _allRecords.Count)
        {
            statusParts.Add($"共 {_allRecords.Count} 局 · 运行中可随时刷新");
        }
        else
        {
            statusParts.Add($"筛选显示 {_filteredRecords.Count} / {_allRecords.Count} 局 · 运行中可随时刷新");
        }
        if (_corruptLineCount > 0)
            statusParts.Add($"已跳过 {_corruptLineCount} 行损坏记录");
        _statusText.Text = string.Join(" · ", statusParts);

        RenderKpiCards();

        _listHeaderText.Text = $"单局记录（{_filteredRecords.Count}）";
        _listEmptyNotice.IsVisible = _filteredRecords.Count == 0;
        _listEmptyText.Text = _allRecords.Count == 0
            ? "还没有 HIF 培育战绩。\n完成任意一局 HIF 本战（优胜、败退或中途停止）后，记录会自动写入 data/hif/run_history.jsonl；可随时点击右上角「刷新」查看。"
            : "当前筛选条件下没有匹配的战绩记录，请放宽职业、结局或时间范围筛选。";

        HifRunRecord? targetSelection = null;
        if (!string.IsNullOrEmpty(preferredRunId))
            targetSelection = _filteredRecords.FirstOrDefault(r => string.Equals(r.RunId, preferredRunId, StringComparison.Ordinal));
        targetSelection ??= _filteredRecords.FirstOrDefault();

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

        RenderDetail(_selected);
    }

    private void RenderKpiCards()
    {
        _kpiWrap.Children.Clear();
        var s = _summary;

        _kpiWrap.Children.Add(KpiCard(
            "总局数 / 优胜率",
            s.TotalRuns > 0 ? $"{s.TotalRuns} 局 · {HifRunHistoryStore.FormatPercent(s.WinRate)}" : "0 局",
            s.TotalRuns > 0 ? $"优胜 {s.WinCount} · 重开率 {HifRunHistoryStore.FormatPercent(s.RetryRate)}" : "完成培育后统计"));

        _kpiWrap.Children.Add(KpiCard(
            "最终评价分",
            $"均 {HifRunHistoryStore.FormatScoreAvg(s.FinalScoreAvg)}",
            $"最高 {HifRunHistoryStore.FormatScore(s.FinalScoreMax)}"));

        _kpiWrap.Children.Add(KpiCard(
            "本战 1 得分",
            $"均 {HifRunHistoryStore.FormatScoreAvg(s.Exam1ScoreAvg)}",
            $"最高 {HifRunHistoryStore.FormatScore(s.Exam1ScoreMax)} · 重开 {HifRunHistoryStore.FormatPercent(s.Exam1RetryRate)}"));

        _kpiWrap.Children.Add(KpiCard(
            "本战 2 得分",
            $"均 {HifRunHistoryStore.FormatScoreAvg(s.Exam2ScoreAvg)}",
            $"最高 {HifRunHistoryStore.FormatScore(s.Exam2ScoreMax)} · 重开 {HifRunHistoryStore.FormatPercent(s.Exam2RetryRate)}"));

        _kpiWrap.Children.Add(KpiCard(
            "平均单局耗时",
            HifRunHistoryStore.FormatDuration(s.AvgDurationSec),
            $"停止 {s.StoppedCount} · 异常 {s.ErrorCount} · 总重开 {s.TotalRetries} 次"));

        _kpiWrap.Children.Add(RankDistributionCard(s.RankDistribution));
    }

    private static Border KpiCard(string title, string value, string sub)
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

    private static Control BuildRunListItem(HifRunRecord? record, INameScope _)
    {
        if (record == null)
            return new Border();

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
            bottomParts.Add($"重开 {retries} 次");
        if (record.Events.Count > 0)
            bottomParts.Add($"{record.Events.Count} 条事件");

        stack.Children.Add(new TextBlock
        {
            Text = string.Join(" · ", bottomParts),
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextTrimming = TextTrimming.CharacterEllipsis
        });

        var itemBorder = new Border
        {
            Child = stack,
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
                    ? "尚无 HIF 培育战绩记录。\n\n完成培育后，系统会自动在结算页零点击记录得分、评级、本战1/2成绩与局内关键事件至 data/hif/run_history.jsonl。"
                    : "请在左侧列表选择一条战绩记录查看详情。",
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap,
                Margin = new Thickness(8, 12)
            });
            return;
        }

        // 1. 单局摘要头 + 完结截图入口
        var headerRow = new DockPanel();
        var screenshotPath = HifRunHistoryStore.TryResolveScreenshotPath(record.FinishScreenshot, _dataRootOverride, requireFileExists: true);
        if (screenshotPath != null)
        {
            var openShot = new Button
            {
                Content = "打开完结截图",
                Classes = { "Flat" },
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(10, 0, 0, 0)
            };
            ToolTip.SetTip(openShot, $"使用系统默认看图程序打开：{record.FinishScreenshot}");
            openShot.Click += (_, _) => OpenScreenshotSafely(screenshotPath, record.RunId);
            DockPanel.SetDock(openShot, Dock.Right);
            headerRow.Children.Add(openShot);
        }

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
            Text = $"开始 {HifRunHistoryStore.FormatTimestampLocal(record.StartedAt)}  ·  结束 {HifRunHistoryStore.FormatTimestampLocal(record.FinishedAt)}  ·  耗时 {HifRunHistoryStore.FormatDuration(record.DurationSec)}",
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
            titleStack.Children.Add(new TextBlock
            {
                Text = $"完结截图不可用或已清理：{record.FinishScreenshot}",
                FontSize = 11.5,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
        }
        headerRow.Children.Add(titleStack);

        _detailPanel.Children.Add(SectionCard(headerRow));

        // 2. 成绩与重开指标
        var metricsWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        metricsWrap.Children.Add(DetailMetric("最终评价分", HifRunHistoryStore.FormatScore(record.FinalScore), record.Rank != null ? $"评级 {record.Rank}" : "未识别评级"));
        metricsWrap.Children.Add(DetailMetric("本战 1 得分", HifRunHistoryStore.FormatScore(record.Exam1Score), $"再挑战 {record.Exam1Retries} 次"));
        metricsWrap.Children.Add(DetailMetric("本战 2 得分", HifRunHistoryStore.FormatScore(record.Exam2Score), $"再挑战 {record.Exam2Retries} 次"));
        _detailPanel.Children.Add(metricsWrap);

        // 3. 局内紧凑事件流水
        var eventSection = new StackPanel { Spacing = 8 };
        eventSection.Children.Add(new TextBlock
        {
            Text = $"局内事件流水（{record.Events.Count} 条）",
            FontWeight = FontWeight.SemiBold,
            FontSize = 14
        });

        if (record.Events.Count == 0)
        {
            eventSection.Children.Add(new TextBlock
            {
                Text = "本局未记录附加事件（换卡 / 删卡 / 定制 / 购饮 / 用饮 / 再挑战等）。",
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

    private void OpenScreenshotSafely(string validatedFullPath, string runId)
    {
        try
        {
            if (!File.Exists(validatedFullPath))
            {
                _statusText.Text = "完结截图文件已不存在。";
                return;
            }
            Process.Start(new ProcessStartInfo
            {
                FileName = validatedFullPath,
                UseShellExecute = true
            });
            LoggerHelper.UserAction("打开 HIF 战绩完结截图", $"run_id={runId}", operation: "HifHistoryPage");
        }
        catch (Exception ex)
        {
            LoggerHelper.Warning($"打开 HIF 战绩截图失败：{validatedFullPath}，原因={ex.Message}");
            _statusText.Text = $"无法打开截图：{ex.Message}";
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

            _statusText.Text = $"已导出 {_filteredRecords.Count} 条战绩为 CSV（UTF-8 BOM）";
            LoggerHelper.UserAction("导出 HIF 战绩 CSV", $"条数={_filteredRecords.Count}", operation: "HifHistoryPage");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException)
        {
            _statusText.Text = $"导出 CSV 失败：{ex.Message}";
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

            _statusText.Text = $"已导出 {_filteredRecords.Count} 条战绩及汇总为 JSON";
            LoggerHelper.UserAction("导出 HIF 战绩 JSON", $"条数={_filteredRecords.Count}", operation: "HifHistoryPage");
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or NotSupportedException)
        {
            _statusText.Text = $"导出 JSON 失败：{ex.Message}";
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
