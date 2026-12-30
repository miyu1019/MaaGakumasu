using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Data;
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
using System.IO;
using System.Linq;
using System.Text;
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

public sealed class HifStrategyView : UserControl
{
    private static readonly (HifStrategyTab Tab, string Label, string Description)[] Tabs =
    [
        (HifStrategyTab.Schedule, "本战流程", "授业与 SP 顺位、第 3/6 天行动、再抽选、二次换卡、随机事件撤回与商店设置。"),
        (HifStrategyTab.Priority, "出牌优先级", "设置出牌顺序、条件规则与使用限制。"),
        (HifStrategyTab.Customization, "获取与定制", "设置优先获取名单、换出保护与定制目标次数。"),
        (HifStrategyTab.SwapOut, "授业换出卡", "设置授业换出顺位与定制版换出选项。"),
        (HifStrategyTab.Sequences, "出牌编排", "编排连招衔接、前后置/缺后续卡用饮与触发条件。"),
        (HifStrategyTab.Library, "卡库", "筛选全部卡牌，点卡加入或移出名单。"),
        (HifStrategyTab.Drinks, "饮料", "设置领取顺位、留饮/购买、持有上限、禁用与本战用饮规则。")
    ];

    public static Action? ShowPage { get; set; }

    public static HifStrategyView? Current { get; private set; }

    /// <summary>更新安装前据此等待未保存修改。</summary>
    public static bool HasUnsavedChanges =>
        Current?._store?.IsDirty == true || Current?.Panels.Any(panel => panel.HasUnsavedChanges) == true;

    private readonly HifSegmented _professions = new(HifStrategyPanel.Professions);
    private readonly HifSegmented _tabs = new(Tabs.Select(item => item.Label));
    private readonly TooltipBlock _tabDescriptionTip = new() { Name = "TabDescriptionTooltip", VerticalAlignment = VerticalAlignment.Center };
    private readonly TextBlock _unsaved = new() { Text = "● 未保存", VerticalAlignment = VerticalAlignment.Center, IsVisible = false };
    private readonly Button _save = new() { Content = "保存", Classes = { "Flat" }, MinWidth = 96, IsEnabled = false };
    private readonly Button _discard = new() { Content = "放弃修改", Classes = { "Basic" }, IsVisible = false };
    private readonly Button _shareMenu = new() { Content = "职业配置 ▾", Classes = { "Basic" } };
    private readonly ToggleButton _helpToggle = new() { Content = "使用说明", Classes = { "Basic" } };
    private readonly Border _helpDrawer = new() { Width = 340, IsVisible = false, Padding = new Thickness(14), CornerRadius = new CornerRadius(12) };
    private readonly StackPanel _helpSections = new() { Spacing = 10 };
    private readonly ContentControl _host = new();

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
    private bool _comparingDefault;

    private IEnumerable<HifStrategyPanel> Panels =>
        new HifStrategyPanel?[] { _schedule, _cards, _drinks, _custom }.OfType<HifStrategyPanel>();

    public HifStrategyView()
    {
        Current = this;
        _unsaved[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");

        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,Auto,Auto,*"), Margin = new Thickness(20, 16, 20, 16), RowSpacing = 12 };

        var header = new Grid { ColumnDefinitions = new ColumnDefinitions("Auto,Auto,*,Auto,Auto,Auto,Auto,Auto"), ColumnSpacing = 12 };
        header.Children.Add(new TextBlock { Text = "HIF 策略", FontSize = 22, FontWeight = FontWeight.SemiBold, VerticalAlignment = VerticalAlignment.Center });
        Grid.SetColumn(_professions, 1);
        header.Children.Add(_professions);

        var export = new MenuItem { Header = "导出当前职业策略…" };
        export.Click += async (_, _) => await EnsureCards().ExportProfessionAsync();
        var import = new MenuItem { Header = "导入当前职业策略…" };
        import.Click += async (_, _) => await EnsureCards().ImportProfessionAsync();
        var compareDefault = new MenuItem { Name = "CompareDefaultStrategyMenuItem", Header = "对比内置默认策略…" };
        compareDefault.Click += async (_, _) => await CompareDefaultStrategyAsync();
        _shareMenu.Flyout = new MenuFlyout { Items = { export, import, compareDefault } };
        ToolTip.SetTip(_shareMenu, "导出/导入当前职业策略，或对比应用内置默认策略。");
        Grid.SetColumn(_shareMenu, 3);
        header.Children.Add(_shareMenu);

        ToolTip.SetTip(_helpToggle, "显示当前标签的使用说明");
        _helpToggle.IsCheckedChanged += (_, _) => { _helpDrawer.IsVisible = _helpToggle.IsChecked == true; UpdateHelp(); };
        Grid.SetColumn(_helpToggle, 4);
        header.Children.Add(_helpToggle);
        Grid.SetColumn(_unsaved, 5);
        header.Children.Add(_unsaved);

        ToolTip.SetTip(_save, "保存全部职业与全部标签的策略修改；本次运行中的任务不受影响，下次重新开始任务时生效。");
        _save.Click += (_, _) => SaveAll();
        ToolTip.SetTip(_discard, "放弃所有未保存修改。");
        _discard.Click += (_, _) => DiscardAll();
        Grid.SetColumn(_discard, 6);
        header.Children.Add(_discard);
        Grid.SetColumn(_save, 7);
        header.Children.Add(_save);
        root.Children.Add(header);

        var running = new Border
        {
            Name = "RunningEditHintBanner",
            Padding = new Thickness(12, 8),
            CornerRadius = new CornerRadius(8),
            Child = new TextBlock
            {
                Text = "任务运行中：可正常修改并保存策略，本次运行中的任务不受影响，下次重新开始任务时生效。",
                TextWrapping = TextWrapping.Wrap
            }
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

        for (var i = 0; i < Tabs.Length; i++)
            ToolTip.SetTip(_tabs.Items[i], Tabs[i].Description);

        var tabs = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            HorizontalAlignment = HorizontalAlignment.Left,
            VerticalAlignment = VerticalAlignment.Center
        };
        tabs.Children.Add(_tabs);
        tabs.Children.Add(_tabDescriptionTip);
        Grid.SetRow(tabs, 2);
        root.Children.Add(tabs);

        var card = new GlassCard { Padding = new Thickness(16), Content = _host };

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
        _professions.SelectionRequested += index => SetProfession(HifStrategyPanel.Professions[index]);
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
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            _errorBannerText.Text = $"无法加载策略配置：{displayError}";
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
        _legacyBannerTitle.Text = "已升级至新版策略格式，旧版策略已自动归档";
        _legacyBannerBody.Text =
            $"归档文件：{filesText}\n" +
            $"归档路径：{marker.ArchiveRelDir}\n" +
            $"旧配置已原样保留。如需迁入旧版配置，可关闭程序后运行根目录的「convert_legacy_config_转换旧版配置.bat」；也可直接在新版中重新配置并保存。";
        _legacyBanner.IsVisible = true;
    }

    public static void Navigate(string? profession, HifStrategyTab? tab = null)
    {
        ShowPage?.Invoke();
        if (Current is { } view) _ = view.OpenAsync(profession, tab ?? view._tab);
    }

    public void OnPageEntered()
    {
        if (HasUnsavedChanges) return;
        ResetStoreAndPanels();
        SetProfession(SafeProfession(HifLayout.ActiveTaskProfession()));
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
        if (profession != null) SetProfession(SafeProfession(profession));
        if (tab != _tab || _host.Content == null) ShowTab(tab);
        return Task.CompletedTask;
    }

    public void OpenLibrary(HifLibraryTarget target)
    {
        ShowTab(HifStrategyTab.Library);
        _library!.Open(target);
    }

    private void SetProfession(string profession)
    {
        _profession = profession;
        _professions.Select(Array.IndexOf(HifStrategyPanel.Professions, profession));
        foreach (var panel in Panels.Where(panel => panel.Profession != profession)) panel.Profession = profession;
        _library?.Refresh();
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
        _tabDescriptionTip.TooltipText = $"{Tabs[index].Label}：{Tabs[index].Description}";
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

    private async Task CompareDefaultStrategyAsync()
    {
        if (_comparingDefault) return;
        EnsureStore();
        if (_store == null) return;

        var profession = _profession;
        _comparingDefault = true;
        try
        {
            var defaultPath = HifStrategyV2Store.DefaultStrategyPath;
            if (!File.Exists(defaultPath))
            {
                OnShareFeedback(false, "未找到内置默认策略文件，无法进行对比。");
                return;
            }

            var defaultBytes = HifStrategyV2Store.ReadAllBytesShared(defaultPath);
            var defaultDoc = JObject.Parse(
                Encoding.UTF8.GetString(defaultBytes),
                new JsonLoadSettings { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            var defaultErrors = HifStrategyV2Store.ValidateStrategyV2(defaultDoc, _store.Catalog);
            if (defaultErrors.Count > 0)
            {
                OnShareFeedback(false, "内置默认策略检查失败：" + HifStrategyV2Store.FormatValidationErrorsForUser(defaultErrors, _store.Catalog, maxCount: 3));
                return;
            }

            var currentDoc = BuildCurrentDocumentForDiff(_store, profession);
            var report = HifDefaultStrategyDiff.BuildDiff(
                currentDoc,
                defaultDoc,
                profession,
                _store.Catalog.CardName,
                _store.Catalog.DrinkName,
                _store.Catalog.CustomOptionName);

            if (report.IsDefaultEmpty)
            {
                OnShareFeedback(true, "当前职业暂未内置默认策略，不会改动你的现有配置");
                return;
            }
            if (!report.HasChanges)
            {
                OnShareFeedback(true, "当前职业与内置默认策略一致，无需更新");
                return;
            }

            var owner = TopLevel.GetTopLevel(this) as Window ?? Instances.RootView;
            if (owner == null)
            {
                OnShareFeedback(false, "无法打开对比窗口，请重试。");
                return;
            }

            var hasUnsaved = _store.IsDirty || Panels.Any(panel => panel.HasUnsavedChanges);
            var dialog = new HifDefaultStrategyDiffDialog(
                report,
                selectedKeys => BuildValidatedMergedDocument(_store, currentDoc, defaultDoc, profession, selectedKeys),
                hasUnsaved);
            await dialog.ShowDialog(owner);

            if (!dialog.Confirmed || dialog.MergedDocument == null || dialog.AppliedKeys.Count == 0)
                return;
            if (_store == null || _profession != profession)
            {
                OnShareFeedback(false, "职业已切换，未应用所选内置默认策略，请重新对比。");
                return;
            }
            if (dialog.MergedDocument["professions"]?[profession] is not JObject mergedProf)
            {
                OnShareFeedback(false, $"应用失败：缺少 {profession} 职业配置。");
                return;
            }

            _store.Document["professions"]![profession] = mergedProf.DeepClone();
            var markedAny = false;
            foreach (var entry in report.Entries)
            {
                if (!dialog.AppliedKeys.Contains(entry.Key)) continue;
                _store.MarkDirty(DirtySectionForDiffEntry(entry), profession);
                markedAny = true;
            }
            if (!markedAny)
                _store.MarkDirty("battle", profession);

            RefreshAllPanels();
            OnShareFeedback(true, $"已应用 {dialog.AppliedKeys.Count} 项内置默认策略（{profession}），请点顶部「保存」生效。");
            LoggerHelper.UserAction("应用 HIF 内置默认策略", $"职业={profession}, 项数={dialog.AppliedKeys.Count}", operation: "HifStrategyPage");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException or ArgumentException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            OnShareFeedback(false, $"对比内置默认策略失败：{displayError}");
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifStrategyPage");
            LoggerHelper.Error("对比或应用 HIF 内置默认策略失败", error);
        }
        finally
        {
            _comparingDefault = false;
        }
    }

    private static JObject BuildCurrentDocumentForDiff(HifStrategyV2Store store, string profession)
    {
        var clone = (JObject)store.Document.DeepClone();
        if (clone["professions"]?[profession] is JObject profObj)
        {
            if (profObj["battle"] is JObject battle)
            {
                if ((string?)battle["unconfigured_card_policy"] == "smart")
                    battle["unconfigured_card_policy"] = "default";
                if (battle["play_sequences"] is JArray seqs)
                {
                    for (var i = seqs.Count - 1; i >= 0; i--)
                    {
                        if (seqs[i] is JObject seq && HifPlaySequenceConfig.IsEmpty(seq))
                            seqs.RemoveAt(i);
                    }
                }
            }
            if (profObj["drinks"] is JObject drinks)
                HifStrategyV2Store.SyncFollowDefaultDrinkRules(drinks);
            if (profObj["schedule"] is JObject schedule)
                HifStrategyV2Store.SyncScheduleRestDays(schedule);
        }
        return clone;
    }

    private static JObject BuildValidatedMergedDocument(
        HifStrategyV2Store store,
        JObject currentDoc,
        JObject defaultDoc,
        string profession,
        IReadOnlySet<string> selectedKeys)
    {
        var merged = HifDefaultStrategyDiff.ApplySelected(currentDoc, defaultDoc, profession, selectedKeys);
        if (merged["professions"]?[profession] is not JObject mergedProf)
            throw new InvalidOperationException($"应用结果缺少 {profession} 职业配置。");
        var errors = HifStrategyV2Store.ValidateProfessionStrategy(mergedProf, store.Catalog, $"professions.{profession}");
        if (errors.Count > 0)
            throw new InvalidOperationException("应用后的配置检查失败：" + HifStrategyV2Store.FormatValidationErrorsForUser(errors, store.Catalog, maxCount: 3));
        return merged;
    }

    private static string DirtySectionForDiffEntry(HifDefaultDiffEntry entry) => entry.Section switch
    {
        HifDefaultStrategyDiff.SectionPriorityCards => "battle",
        HifDefaultStrategyDiff.SectionPlaySequences => "sequences",
        HifDefaultStrategyDiff.SectionTargetCards => "acquisition",
        HifDefaultStrategyDiff.SectionCustomCards => "acquisition",
        HifDefaultStrategyDiff.SectionSwapOutCards => "swap_out",
        HifDefaultStrategyDiff.SectionDrinks => "drinks",
        HifDefaultStrategyDiff.SectionScheduleAndShop => "schedule",
        _ => "battle"
    };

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

    private void SaveAll()
    {
        if (_store == null) return;
        try
        {
            var dirtyProfs = _store.DirtyProfessions
                .OrderBy(p => Array.IndexOf(HifStrategyPanel.Professions, p))
                .ToList();
            _store.Save();
            _errorBanner.IsVisible = false;
            _infoBanner.IsVisible = false;
            var savedLabel = dirtyProfs.Count > 0 ? string.Join("、", dirtyProfs) : _profession;
            var isRunning = !Instances.RootViewModel.Idle;
            var msg = isRunning
                ? $"已保存（{savedLabel}）；本次运行中的任务不受影响，下次重新开始任务时生效。"
                : $"已保存（{savedLabel}）；下次重新开始任务时生效。";
            foreach (var panel in Panels) panel.OnStoreSaved(msg);
            RefreshAllPanels();
            LoggerHelper.UserAction("保存 HIF 全部策略", $"职业={savedLabel}", operation: "HifStrategyPage");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _infoBanner.IsVisible = false;
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store.Catalog)
                : error.Message;
            _errorBannerText.Text = $"保存失败：{displayError}";
            _errorBanner.IsVisible = true;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifStrategyPage");
            LoggerHelper.Error("HIF 策略页统一保存失败", error);
        }
        UpdateSaveState();
    }

    public void DiscardAll()
    {
        _infoBanner.IsVisible = false;
        _errorBanner.IsVisible = false;
        ResetStoreAndPanels();
        ShowTab(_tab);
    }

    public bool ReloadFromDisk()
    {
        _infoBanner.IsVisible = false;
        _errorBanner.IsVisible = false;
        ResetStoreAndPanels();
        if (_store == null)
        {
            UpdateSaveState();
            return false;
        }
        ShowTab(_tab);
        return true;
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
