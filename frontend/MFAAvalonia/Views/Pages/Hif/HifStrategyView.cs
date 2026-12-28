using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Data;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using SukiUI.Controls;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading.Tasks;

namespace MFAAvalonia.Views.Pages.Hif;

public enum HifStrategyTab
{
    Schedule,
    Priority,
    Customization,
    SwapOut,
    Sequences,
    Library,
    Drinks
}

/// <summary>
/// 「HIF 策略」页（Schema v2）：
/// 全部子面板共享同一份 config/hif/strategy_v2.json 内存文档，支持「本战流程」「出牌优先级」「获取与定制」「授业换出卡」「出牌编排」「卡库」「饮料」、
/// 顶部可关闭旧 v1 归档提示横幅及模块化职业配置分享（v2）。
/// </summary>
public sealed class HifStrategyView : UserControl
{
    private static readonly (HifStrategyTab Tab, string Label, string Description)[] Tabs =
    [
        (HifStrategyTab.Schedule, "本战流程", "授业属性与 SP 顺位、休息日与第 3/6 天行动、本战再挑战、选拔回忆及中场定制商店。"),
        (HifStrategyTab.Priority, "出牌优先级", "按整数 card_id 排序出牌，内联编辑按职业动态显隐的 HUD 条件规则与使用限制。"),
        (HifStrategyTab.Customization, "获取与定制", "授业换入和支给领卡的优先获取名单、定制版换出保护及技能卡定制目标次数。"),
        (HifStrategyTab.SwapOut, "授业换出卡", "授业换卡时的优先换出顺位、干扰卡自动清理与定制版换出选项。"),
        (HifStrategyTab.Sequences, "出牌编排", "以起始卡为单位编排前置/后置/等待用饮、后续候选衔接与 HUD 触发条件。"),
        (HifStrategyTab.Library, "卡库", "按职业筛选全部卡牌，点卡直接加入或移出所选名单。"),
        (HifStrategyTab.Drinks, "饮料", "饮料领取优先级、满槽保留、商店购买、禁用与支持 HUD 条件的本战用饮规则。")
    ];

    /// <summary>主窗口导航到本页；由主界面在加载时注册。</summary>
    public static Action? ShowPage { get; set; }

    public static HifStrategyView? Current { get; private set; }

    /// <summary>页面中存在未保存修改。更新安装前据此等待。</summary>
    public static bool HasUnsavedChanges =>
        Current?._store?.IsDirty == true || Current?.Panels.Any(panel => panel.HasUnsavedChanges) == true;

    private readonly HifSegmented _professions = new(HifStrategyPanel.Professions);
    private readonly HifSegmented _tabs = new(Tabs.Select(item => item.Label));
    private readonly TextBlock _description = new() { FontSize = 12, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _unsaved = new() { Text = "● 未保存", VerticalAlignment = VerticalAlignment.Center, IsVisible = false };
    private readonly Button _save = new() { Content = "保存", Classes = { "Flat" }, MinWidth = 96, IsEnabled = false };
    private readonly Button _discard = new() { Content = "放弃修改", Classes = { "Basic" }, IsVisible = false };
    private readonly Button _shareMenu = new() { Content = "职业配置 ▾", Classes = { "Basic" } };
    private readonly ToggleButton _helpToggle = new() { Content = "使用说明", Classes = { "Basic" } };
    private readonly Border _helpDrawer = new() { Width = 340, IsVisible = false, Padding = new Thickness(14), CornerRadius = new CornerRadius(12) };
    private readonly StackPanel _helpSections = new() { Spacing = 10 };
    private readonly ContentControl _host = new();

    // 旧版 v1 配置自动归档提示横幅（检测到 config/hif/.legacy_v1_archived.json 时显示，可一键关闭）
    private readonly Border _legacyBanner = new() { Name = "LegacyV1ArchiveBanner", Padding = new Thickness(14, 10), CornerRadius = new CornerRadius(10), BorderThickness = new Thickness(1), IsVisible = false };
    private readonly TextBlock _legacyBannerTitle = new() { FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap };
    private readonly TextBlock _legacyBannerBody = new() { FontSize = 12, TextWrapping = TextWrapping.Wrap };
    private readonly Border _errorBanner = new() { Padding = new Thickness(12, 8), CornerRadius = new CornerRadius(8), IsVisible = false };
    private readonly TextBlock _errorBannerText = new() { TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };
    private readonly Border _infoBanner = new() { Padding = new Thickness(12, 8), CornerRadius = new CornerRadius(8), IsVisible = false };
    private readonly TextBlock _infoBannerText = new() { TextWrapping = TextWrapping.Wrap, VerticalAlignment = VerticalAlignment.Center };

    private HifStrategyTab _tab = HifStrategyTab.Priority;
    private string _profession = "集中";
    private HifStrategyV2Store? _store;
    private HifStrategyPanel? _panel;
    private HifSchedulePanel? _schedule;
    private HifPriorityPanel? _cards;
    private HifDrinkPanel? _drinks;
    private HifCustomCardPanel? _custom;
    private HifCardLibraryView? _library;

    private IEnumerable<HifStrategyPanel> Panels =>
        new HifStrategyPanel?[] { _schedule, _cards, _drinks, _custom }.OfType<HifStrategyPanel>();

    public HifStrategyView()
    {
        Current = this;
        _unsaved[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*"), Margin = new Thickness(20, 16, 20, 16), RowSpacing = 12 };

        // 顶部：页面名称 · 职业 · 职业配置分享 · 说明 · 保存
        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto,Auto,Auto,Auto,Auto"), ColumnSpacing = 12 };
        header.Children.Add(new TextBlock { Text = "HIF 策略", FontSize = 22, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        Grid.SetColumn(_professions, 1);
        header.Children.Add(_professions);

        var export = new MenuItem { Header = "导出当前职业策略 (v2)…" };
        export.Click += async (_, _) => await EnsureCards().ExportProfessionAsync();
        var import = new MenuItem { Header = "导入职业策略 (v2)…" };
        import.Click += async (_, _) => await EnsureCards().ImportProfessionAsync();
        _shareMenu.Flyout = new MenuFlyout { Items = { export, import } };
        ToolTip.SetTip(_shareMenu, "按模块导出/导入当前职业的 Schema v2 策略包（默认 battle + sequences，可选本战流程/获取定制/饮料）。");
        _shareMenu.Bind(IsEnabledProperty, new Binding("Idle") { Source = Instances.RootViewModel });
        Grid.SetColumn(_shareMenu, 3);
        header.Children.Add(_shareMenu);

        ToolTip.SetTip(_helpToggle, "在右侧显示当前标签的使用说明");
        _helpToggle.IsCheckedChanged += (_, _) => { _helpDrawer.IsVisible = _helpToggle.IsChecked == true; UpdateHelp(); };
        Grid.SetColumn(_helpToggle, 4);
        header.Children.Add(_helpToggle);
        Grid.SetColumn(_unsaved, 5);
        header.Children.Add(_unsaved);

        ToolTip.SetTip(_save, "校验并原子保存所有标签的修改至 config/hif/strategy_v2.json；下次开始培育生效。");
        _save.Click += (_, _) => SaveAll();
        ToolTip.SetTip(_discard, "丢弃所有未保存的修改，重新读取 strategy_v2.json。");
        _discard.Click += (_, _) => DiscardAll();
        _discard.Bind(IsEnabledProperty, new Binding("Idle") { Source = Instances.RootViewModel });
        Grid.SetColumn(_discard, 6);
        header.Children.Add(_discard);
        Grid.SetColumn(_save, 7);
        header.Children.Add(_save);
        root.Children.Add(header);

        // 顶部通知区：运行中只读横幅 + 旧 v1 归档可关闭横幅 + 校验/加载错误横幅
        var running = new Border
        {
            Padding = new Thickness(12, 8),
            CornerRadius = new CornerRadius(8),
            Child = new TextBlock { Text = "任务运行中，策略只读。停止任务后可编辑和保存；运行中的任务使用开始时已保存的策略。", TextWrapping = TextWrapping.Wrap }
        };
        running[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
        running.Bind(IsVisibleProperty, new Binding("!Idle") { Source = Instances.RootViewModel });

        var legacyRow = new DockPanel { LastChildFill = true };
        var dismissLegacy = new Button
        {
            Content = "知道了（关闭提示）",
            Classes = { "Basic" },
            VerticalAlignment = VerticalAlignment.Center,
            Margin = new Thickness(12, 0, 0, 0),
            Name = "DismissLegacyBannerButton"
        };
        dismissLegacy.Click += (_, _) =>
        {
            _store?.DismissLegacyArchiveMarker();
            _legacyBanner.IsVisible = false;
        };
        DockPanel.SetDock(dismissLegacy, Dock.Right);
        legacyRow.Children.Add(dismissLegacy);
        var legacyText = new StackPanel { Spacing = 3 };
        legacyText.Children.Add(_legacyBannerTitle);
        legacyText.Children.Add(_legacyBannerBody);
        legacyRow.Children.Add(legacyText);
        _legacyBanner.Child = legacyRow;
        _legacyBanner[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
        _legacyBanner[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");

        var closeError = new Button { Content = "×", Classes = { "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 0, 0, 0) };
        closeError.Click += (_, _) => _errorBanner.IsVisible = false;
        var errorRow = new DockPanel { LastChildFill = true };
        DockPanel.SetDock(closeError, Dock.Right);
        errorRow.Children.Add(closeError);
        errorRow.Children.Add(_errorBannerText);
        _errorBanner.Child = errorRow;
        _errorBanner.Background = new SolidColorBrush(Color.FromArgb(40, 220, 53, 69));
        _errorBanner.BorderBrush = new SolidColorBrush(Color.FromArgb(140, 220, 53, 69));
        _errorBanner.BorderThickness = new Thickness(1);

        var closeInfo = new Button { Content = "×", Classes = { "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(10, 0, 0, 0) };
        closeInfo.Click += (_, _) => _infoBanner.IsVisible = false;
        var infoRow = new DockPanel { LastChildFill = true };
        DockPanel.SetDock(closeInfo, Dock.Right);
        infoRow.Children.Add(closeInfo);
        infoRow.Children.Add(_infoBannerText);
        _infoBanner.Child = infoRow;
        _infoBanner[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiPrimaryColor15");
        _infoBanner[!Border.BorderBrushProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        _infoBanner.BorderThickness = new Thickness(1);

        var notices = new StackPanel { Spacing = 8 };
        notices.Children.Add(running);
        notices.Children.Add(_legacyBanner);
        notices.Children.Add(_infoBanner);
        notices.Children.Add(_errorBanner);
        Grid.SetRow(notices, 1);
        root.Children.Add(notices);

        // 页签栏与描述
        var tabs = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,*"), ColumnSpacing = 16 };
        tabs.Children.Add(_tabs);
        Grid.SetColumn(_description, 1);
        tabs.Children.Add(_description);
        Grid.SetRow(tabs, 2);
        root.Children.Add(tabs);

        var card = new GlassCard { Padding = new Thickness(16), Content = _host };
        _host.Bind(IsEnabledProperty, new Binding("Idle") { Source = Instances.RootViewModel });
        _save.Bind(IsVisibleProperty, new Binding("Idle") { Source = Instances.RootViewModel });

        _helpDrawer[!Border.BackgroundProperty] = new DynamicResourceExtension("SukiCardBackground");
        _helpDrawer.BorderBrush = HifTheme.LineBrush;
        _helpDrawer.BorderThickness = new Thickness(1);
        _helpDrawer.Child = new ScrollViewer { Content = _helpSections, VerticalScrollBarVisibility = ScrollBarVisibility.Auto };

        var body = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
        body.Children.Add(card);
        Grid.SetColumn(_helpDrawer, 1);
        body.Children.Add(_helpDrawer);
        Grid.SetRow(body, 3);
        root.Children.Add(body);
        Content = root;

        _profession = SafeProfession(HifLayout.ActiveTaskProfession());
        _professions.Select(Array.IndexOf(HifStrategyPanel.Professions, _profession));
        _professions.SelectionRequested += index => SetProfession(HifStrategyPanel.Professions[index], true);
        _tabs.SelectionRequested += index => _ = OpenAsync(null, Tabs[index].Tab);

        EnsureStore();
        ShowTab(_tab);
    }

    private void EnsureStore()
    {
        if (_store != null) return;
        try
        {
            _store = HifStrategyV2Store.Load();
            _store.DirtyChanged += UpdateSaveState;
            _errorBanner.IsVisible = false;
            UpdateLegacyBanner();
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            _errorBannerText.Text = $"无法加载 strategy_v2.json：{error.Message}";
            _errorBanner.IsVisible = true;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifStrategyPage");
            LoggerHelper.Error("HIF 策略页加载 strategy_v2.json 失败", error);
        }
    }

    private void UpdateLegacyBanner()
    {
        var marker = _store?.LegacyArchiveMarker;
        if (marker == null)
        {
            _legacyBanner.IsVisible = false;
            return;
        }
        var filesText = marker.LegacyFiles.Count > 0 ? string.Join("、", marker.LegacyFiles) : "旧版策略文件";
        var displayPath = !string.IsNullOrWhiteSpace(marker.ArchiveDir) ? marker.ArchiveDir : marker.ArchiveRelDir;
        _legacyBannerTitle.Text = "已升级至 Schema v2（config/hif/strategy_v2.json），旧版 v1 策略已自动原样归档";
        _legacyBannerBody.Text =
            $"归档文件：{filesText}\n" +
            $"归档路径：{displayPath}（相对路径：{marker.ArchiveRelDir}）\n" +
            $"当前已从默认模板初始化 Schema v2 配置；如需参考旧配置可前往归档目录查看，重新配置并保存后生效。";
        _legacyBanner.IsVisible = true;
    }

    /// <summary>从任务设置跳转：切到指定职业并显示本页；不指定标签时停在当前标签。</summary>
    public static void Navigate(string? profession, HifStrategyTab? tab = null)
    {
        ShowPage?.Invoke();
        if (Current is { } view) _ = view.OpenAsync(profession, tab ?? view._tab);
    }

    /// <summary>进入本页时：没有未保存修改就重新读取配置，并切到任务当前选择的职业。</summary>
    public void OnPageEntered()
    {
        if (HasUnsavedChanges) return;
        ResetStoreAndPanels();
        SetProfession(SafeProfession(HifLayout.ActiveTaskProfession()), false);
        ShowTab(_tab);
    }

    private void ResetStoreAndPanels()
    {
        if (_store != null) _store.DirtyChanged -= UpdateSaveState;
        _store = null;
        _schedule = null;
        _cards = null;
        _drinks = null;
        _custom = null;
        _library = null;
        EnsureStore();
    }

    private Task OpenAsync(string? profession, HifStrategyTab tab)
    {
        if (profession != null) SetProfession(SafeProfession(profession), false);
        if (tab != _tab || _host.Content == null) ShowTab(tab);
        return Task.CompletedTask;
    }

    public void OpenLibrary(HifLibraryTarget target)
    {
        ShowTab(HifStrategyTab.Library);
        _library!.Open(target);
    }

    private void SetProfession(string profession, bool byUser)
    {
        _profession = profession;
        _professions.Select(Array.IndexOf(HifStrategyPanel.Professions, profession));
        foreach (var panel in Panels.Where(panel => panel.Profession != profession)) panel.Profession = profession;
        _library?.Refresh();
        if (byUser) LoggerHelper.UserAction("HIF 策略切换职业", $"职业={profession}, 面板={_panel?.Title}", operation: "HifStrategyPage");
    }

    private void ShowTab(HifStrategyTab tab)
    {
        _tab = tab;
        EnsureStore();
        EnsureCards();
        _schedule ??= Watch(new HifSchedulePanel(_profession, _store));
        if (_drinks == null)
        {
            _drinks = Watch(new HifDrinkPanel(_profession, _store));
            _drinks.SequenceDrinkUses = profession => _cards?.SequenceDrinkUses(profession) ?? new Dictionary<int, int>();
            _cards!.DrinkHint = (profession, drinkId) => _drinks?.SequenceHint(profession, drinkId);
        }
        _custom ??= Watch(new HifCustomCardPanel(_profession, _store));

        Control content;
        switch (tab)
        {
            case HifStrategyTab.Schedule:
                _schedule.ReloadFromStore();
                content = _panel = _schedule;
                break;
            case HifStrategyTab.Priority or HifStrategyTab.SwapOut or HifStrategyTab.Sequences:
                EnsureCards().SetMode(tab == HifStrategyTab.SwapOut, tab == HifStrategyTab.Sequences);
                content = _panel = _cards!;
                break;
            case HifStrategyTab.Drinks:
                _drinks.RefreshRows();
                content = _panel = _drinks;
                break;
            case HifStrategyTab.Library:
                _library ??= new HifCardLibraryView(EnsureCards(), _custom, () => _profession);
                _library.Refresh();
                _panel = null;
                content = _library;
                break;
            default:
                _custom.Cards = EnsureCards();
                _custom.Refresh();
                content = _panel = _custom;
                break;
        }
        UpdateSaveState();
        _host.Content = content;
        var index = Array.FindIndex(Tabs, item => item.Tab == tab);
        _tabs.Select(index);
        _description.Text = Tabs[index].Description;
        UpdateHelp();
    }

    private HifPriorityPanel EnsureCards()
    {
        if (_cards != null) return _cards;
        _cards = Watch(new HifPriorityPanel(_profession, false, _store));
        _cards.SequenceRequested += _ => ShowTab(HifStrategyTab.Sequences);
        _cards.Imported += RefreshAllPanels;
        _cards.ShareFeedback += OnShareFeedback;
        if (_drinks != null) _cards.DrinkHint = (profession, drinkId) => _drinks?.SequenceHint(profession, drinkId);
        return _cards;
    }

    private void OnShareFeedback(bool success, string message)
    {
        if (success)
        {
            _errorBanner.IsVisible = false;
            _infoBannerText.Text = message;
            _infoBanner.IsVisible = true;
        }
        else
        {
            _infoBanner.IsVisible = false;
            _errorBannerText.Text = message;
            _errorBanner.IsVisible = true;
        }
    }

    private void RefreshAllPanels()
    {
        foreach (var panel in Panels) panel.ReloadFromStore();
        _library?.Refresh();
        UpdateSaveState();
    }

    private void UpdateHelp()
    {
        if (!_helpDrawer.IsVisible) return;
        _helpSections.Children.Clear();
        var label = Tabs[Array.FindIndex(Tabs, item => item.Tab == _tab)].Label;
        _helpSections.Children.Add(new TextBlock { Text = label + " · 使用说明", FontSize = 16, FontWeight = FontWeight.SemiBold });
        var text = _tab == HifStrategyTab.Library ? HifCardLibraryView.HelpText : _panel?.HelpText ?? "";
        foreach (var paragraph in text.Split("\n\n", StringSplitOptions.RemoveEmptyEntries))
        {
            var lines = paragraph.Split('\n', 2);
            var section = new StackPanel { Spacing = 3 };
            if (lines.Length == 2) section.Children.Add(new TextBlock { Text = lines[0], FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
            section.Children.Add(new TextBlock { Text = lines[^1], FontSize = 13, LineHeight = 20, TextWrapping = TextWrapping.Wrap, Opacity = 0.85 });
            _helpSections.Children.Add(section);
        }
    }

    private T Watch<T>(T panel) where T : HifStrategyPanel
    {
        panel.UnsavedChanged += (_, _) => UpdateSaveState();
        panel.LibraryRequested += OpenLibrary;
        return panel;
    }

    /// <summary>统一校验并原子保存所有分区至 config/hif/strategy_v2.json。</summary>
    private void SaveAll()
    {
        if (_store == null) return;
        try
        {
            _store.Save();
            _errorBanner.IsVisible = false;
            _infoBanner.IsVisible = false;
            var msg = $"已保存全部策略至 config/hif/strategy_v2.json（{_profession}）；下次开始培育生效。";
            foreach (var panel in Panels) panel.OnStoreSaved(msg);
            RefreshAllPanels();
            LoggerHelper.UserAction("保存 HIF Schema v2 全部策略", $"职业={_profession}", operation: "HifStrategyPage");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _infoBanner.IsVisible = false;
            _errorBannerText.Text = $"保存失败：{error.Message}";
            _errorBanner.IsVisible = true;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifStrategyPage");
            LoggerHelper.Error("HIF 策略页统一保存失败", error);
        }
        UpdateSaveState();
    }

    /// <summary>丢弃全部未保存修改：重新读取 strategy_v2.json 并回到当前标签。</summary>
    public void DiscardAll()
    {
        LoggerHelper.UserAction("HIF 策略放弃未保存修改", $"职业={_profession}", operation: "HifStrategyPage");
        _infoBanner.IsVisible = false;
        _errorBanner.IsVisible = false;
        ResetStoreAndPanels();
        ShowTab(_tab);
    }

    private void UpdateSaveState()
    {
        var dirty = _store?.IsDirty == true || Panels.Any(panel => panel.HasUnsavedChanges);
        _unsaved.IsVisible = dirty;
        _discard.IsVisible = dirty;
        _save.IsEnabled = dirty;

        for (var i = 0; i < Tabs.Length; i++)
        {
            var changed = _store != null && Tabs[i].Tab switch
            {
                HifStrategyTab.Schedule => _store.IsSectionDirty("schedule"),
                HifStrategyTab.Priority => _store.IsSectionDirty("battle"),
                HifStrategyTab.Customization => _store.IsSectionDirty("acquisition"),
                HifStrategyTab.SwapOut => _store.IsSectionDirty("swap_out"),
                HifStrategyTab.Sequences => _store.IsSectionDirty("sequences"),
                HifStrategyTab.Drinks => _store.IsSectionDirty("drinks"),
                HifStrategyTab.Library => false,
                _ => false
            };
            _tabs.Items[i].Content = Tabs[i].Label + (changed ? " •" : "");
        }
    }

    private static string SafeProfession(string? profession) =>
        HifStrategyPanel.Professions.Contains(profession) ? profession! : "集中";
}
