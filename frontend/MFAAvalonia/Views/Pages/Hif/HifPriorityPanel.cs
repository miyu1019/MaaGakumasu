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
    private static readonly (string Policy, string Label)[] UnconfiguredPolicies =
    [
        ("default", "默认（不偏好类型）"),
        ("mental", "优先 M 卡"),
        ("active", "优先 A 卡"),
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
    private readonly GridSplitter _splitter = new() { Width = 8, ResizeDirection = GridResizeDirection.Columns, Background = Brushes.Transparent, IsVisible = false };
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
            _status.Text = $"无法加载 HIF 策略配置：{error.Message}";
            _save.IsEnabled = false;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifPriorityEditor");
            LoggerHelper.Error("加载 HIF Schema v2 出牌策略失败", error);
        }
    }

    private HifStrategyCatalog Catalog => _store!.Catalog;
    private JObject Battle(string? prof = null) => _store!.Battle(prof ?? _profession);
    private JObject Acquisition(string? prof = null) => _store!.Acquisition(prof ?? _profession);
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
        var main = new Grid { RowDefinitions = new RowDefinitions("Auto,*"), RowSpacing = 6 };
        main.Children.Add(_settings);
        Grid.SetRow(_body, 1);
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
            if (_loaded) RenderCards();
        }
    }

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("battle") || _store.IsSectionDirty("sequences") || _store.IsSectionDirty("swap_out");
        _pick = null;
        RenderCards();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        if (_loaded && _store != null) RenderCards();
        _status.Text = message ?? $"{_profession}：策略已保存，下次开始培育生效。";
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
            LoggerHelper.UserAction("导出 HIF 职业策略 v2", $"职业={profession}, 模块={string.Join(',', confirmed)}", operation: "HifPriorityEditor");
        }
        catch (Exception error) when (IsShareError(error))
        {
            var errMsg = $"导出失败：{error.Message}";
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
                Text = $"校验通过，以下模块将替换 {profession} 的当前编辑（未勾选模块不变，需点顶部「保存」生效）：",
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
            var errMsg = $"导入失败：{error.Message}";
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
        RenderCards();
        Imported?.Invoke();
        var okMsg = $"已导入 {profession}（{string.Join("、", chosenModules.Select(HifPriorityShare.ModuleLabel))}），请点顶部「保存」生效";
        _status.Text = okMsg;
        ShareFeedback?.Invoke(true, okMsg);
        LoggerHelper.UserAction("导入 HIF 职业策略 v2", $"职业={profession}, 模块={string.Join(',', chosenModules)}", operation: "HifPriorityEditor");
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
        UpdateModeLabels();
        if (_loaded) RenderCards();
    }

    public override string HelpText => _sequenceMode ? SequenceHelp : (_swapOutMode
        ? "换出顺序\n按卡片顺序优先换出，数字越小越优先；空名单沿用基本卡规则。\n\n" +
          "定制版选项\n可按卡控制是否优先换出未定制版，及是否允许换出定制版。\n\n"
        : "基础优先级\n数字越小越先打出；可直接填写数字（0~9999，支持 0.5 小数、同优先级及大于兜底优先级），也支持拖动 ⋮⋮ 或点 ↑/↓ 调整，保存时按数值排序。\n\n" +
          "未配置卡策略\n未在卡表中的卡牌按兜底优先级排序，可设类型偏好、按剩余回合切换与优先强化卡。\n\n" +
          "条件规则\n单卡可设多条规则，条内条件全满足时生效；「使用限制」为条件放行门控，也可覆写/增减优先级或限用次数。\n\n" +
          "额外回合与保留\n可设定有待兑现 +N 额外回合时不出牌；全力/強気可勾选保留页优先保留。\n\n") +
        "职业与保存\n各职业独立配置；修改后请点击顶部「保存」。";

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
        _settings.Children.Clear();
        ShowDetail(!_swapOutMode);

        var ids = ReadIntIds(PriorityIds());
        _copy.IsVisible = !_swapOutMode && !_sequenceMode && ids.Count == 0 && _profession != "集中";
        if (_sequenceMode)
        {
            RenderSequences();
            return;
        }
        if (_swapOutMode)
        {
            RenderSwapOutCards();
            return;
        }
        RenderBattleSettings();

        if (ids.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业暂无独立卡表，可在「卡库」添加或复制集中卡表。",
                Margin = new Thickness(8, 16, 8, 8),
                TextWrapping = TextWrapping.Wrap
            });
            _rows.Children.Add(LibraryButton(HifLibraryTarget.Priority));
            RenderDetail(ids);
            return;
        }

        if (_selectedCardId is not { } sel || !ids.Contains(sel))
            _selectedCardId = ids[0];

        var rowProfession = _profession;
        var battle = Battle(rowProfession);
        for (var index = 0; index < ids.Count; index++)
        {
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
                var target = _rows.Children.OfType<Border>().ToList().FindIndex(item => y >= item.Bounds.Top && y < item.Bounds.Bottom);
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
            var badges = Badges(cardId);
            if (!string.IsNullOrEmpty(badges))
            {
                var badgeText = new TextBlock { Text = badges, FontSize = 11, TextWrapping = TextWrapping.Wrap };
                badgeText[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
                label.Children.Add(badgeText);
            }
            Grid.SetColumn(label, 2);
            row.Children.Add(label);

            var effectivePrio = ReadPriorityValue(battle, cardId, index);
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
                Dispatcher.UIThread.Post(RenderCards);
            };
            _rows.Children.Add(border);
        }
        RenderDetail(ids);
    }

    private string Badges(int cardId)
    {
        var marks = new List<string>();
        var rulesCount = CardRules().OfType<JObject>().Count(r => HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId);
        if (rulesCount > 0) marks.Add($"条件规则 {rulesCount}");
        if (ContainsIntId(NoExtraIds(), cardId)) marks.Add("禁额外回合");
        if (HifPlaySequenceConfig.FindBySource(PlaySequences(), cardId) != null) marks.Add("出牌编排");
        if (_profession is "全力" or "強気" && ContainsIntId(HoldIds(), cardId)) marks.Add("保留");
        return string.Join(" · ", marks);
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
        remove.Click += (_, _) =>
        {
            SetInList(HifLibraryTarget.Priority, cardId, false);
            _selectedCardId = null;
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
            Content = "有额外回合 (+N) 时不使用",
            IsChecked = ContainsIntId(NoExtraIds(), cardId),
            Margin = new Thickness(0, 0, 18, 4)
        };
        ToolTip.SetTip(noExtra, "有待兑现 +N 额外回合时暂不出此卡。");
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
            ToolTip.SetTip(hold, "进入保留页时优先勾选保留。");
            hold.IsCheckedChanged += (_, _) =>
            {
                SetIntId(HoldIds(), cardId, hold.IsChecked == true);
                MarkChanged("battle");
                RenderCards();
            };
            flagRow.Children.Add(hold);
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
        var headText = new StackPanel { Spacing = 2 };
        headText.Children.Add(new TextBlock { Text = $"条件规则（{cardRules.Count} 条）", FontWeight = FontWeight.SemiBold });
        headText.Children.Add(new TextBlock
        {
            Text = "条内条件全满足生效；不调优先级时作为放行限制（多条任一满足即放行）。",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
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
                ? new[] { "使用限制（仅条件放行）", "覆写优先级", "优先级提权/降权", "覆写 + 提权/降权" }
                : new[] { "使用限制（仅条件放行）", "覆写优先级", "优先级提权/降权" };

            var modeBox = new ComboBox
            {
                ItemsSource = modeChoices,
                SelectedIndex = modeIndex,
                Width = 175,
                Margin = new Thickness(0, 0, 10, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            effectRow.Children.Add(modeBox);

            var overridePanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = modeIndex is 1 or 3 };
            overridePanel.Children.Add(new TextBlock { Text = "覆写为", VerticalAlignment = VerticalAlignment.Center });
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
                MarkChanged("battle");
            };
            overridePanel.Children.Add(overrideNum);
            effectRow.Children.Add(overridePanel);

            var boostPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = modeIndex is 2 or 3 };
            boostPanel.Children.Add(new TextBlock { Text = "提权值", VerticalAlignment = VerticalAlignment.Center });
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
                MarkChanged("battle");
            };

            var hasMaxUses = HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var maxUsesVal) && maxUsesVal >= 1;
            var maxUsesCheck = new CheckBox
            {
                Content = "单场最多用",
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
                MarkChanged("battle");
            };
            maxUsesNum.ValueChanged += (_, _) =>
            {
                if (maxUsesCheck.IsChecked != true || maxUsesNum.Value is not { } v) return;
                var iv = Math.Clamp((int)Math.Round(v), 1, 99);
                if (iv != v) maxUsesNum.Value = iv;
                rule["max_uses_per_battle"] = iv;
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                MarkChanged("battle");
            };
            effectRow.Children.Add(maxUsesCheck);
            effectRow.Children.Add(maxUsesNum);
            effectRow.Children.Add(new TextBlock { Text = "次", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4), Opacity = HifTheme.SecondaryOpacity });
            rulePanel.Children.Add(effectRow);

            var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
            var editor = new HifHudConditionEditor(
                conds,
                () => _profession,
                () =>
                {
                    summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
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

    private static string DescribeCardRule(JObject rule)
    {
        var parts = new List<string>();
        var explicitGate = rule["gate"]?.Type == JTokenType.Boolean ? (bool?)rule["gate"] : null;
        var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
        var hasBoost = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) && Math.Abs(bv) > 1e-9;
        if (explicitGate == true || (explicitGate == null && !hasOverride && !hasBoost))
            parts.Add("使用限制");
        if (hasOverride)
            parts.Add($"覆写优先级={rule["priority_override"]}");
        if (hasBoost)
            parts.Add(bv > 0 ? $"提权 +{bv:0.#}" : $"降权 {bv:0.#}");
        else if (explicitGate == false && !hasOverride)
            parts.Add("提权 +0（无变化）");
        if (HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var mu) && mu >= 1)
            parts.Add($"限用 {mu} 次");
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
        if (text == "未设置") status.Opacity = HifTheme.SecondaryOpacity;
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

        var unknownRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(8, 4, 18, 6) };
        unknownRow.Children.Add(new TextBlock { Text = "兜底优先级", VerticalAlignment = VerticalAlignment.Center });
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
            ItemsSource = UnconfiguredPolicies.Select(p => p.Label).ToList(),
            SelectedIndex = Math.Max(0, Array.FindIndex(UnconfiguredPolicies, p => p.Policy == curPolicy)),
            Width = 195
        };
        var policyRow = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(8, 4, 16, 6) };
        policyRow.Children.Add(new TextBlock { Text = "未配置卡策略", VerticalAlignment = VerticalAlignment.Center });
        policyRow.Children.Add(policyBox);

        var upgraded = new CheckBox { Content = "优先使用强化卡", IsChecked = (bool?)pref["prefer_upgraded"] == true };
        upgraded.IsCheckedChanged += (_, _) =>
        {
            pref["prefer_upgraded"] = upgraded.IsChecked == true;
            MarkChanged("battle");
        };
        policyRow.Children.Add(upgraded);
        _settings.Children.Add(policyRow);

        var phaseModes = new[] { "none", "mental", "active" };
        var phases = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 8,
            Margin = new Thickness(8, 4, 16, 6),
            IsVisible = curPolicy == "remaining_turns"
        };
        phases.Children.Add(new TextBlock { Text = "收尾：剩余回合 ≤", VerticalAlignment = VerticalAlignment.Center });
        var turns = new NumericUpDown
        {
            Value = Math.Clamp((int?)pref["remaining_turns_lte"] ?? 3, 1, 99),
            Minimum = 1,
            Maximum = 99,
            Increment = 1,
            FormatString = "0",
            Width = 82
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
        foreach (var field in new[] { "early", "late" })
        {
            phases.Children.Add(new TextBlock { Text = field == "early" ? "前期" : "收尾", VerticalAlignment = VerticalAlignment.Center });
            var choice = new ComboBox
            {
                ItemsSource = new[] { "不偏好", "M 卡", "A 卡" },
                SelectedIndex = Math.Max(0, Array.IndexOf(phaseModes, (string?)pref[field] ?? "none")),
                Width = 96
            };
            choice.SelectionChanged += (_, _) =>
            {
                if (choice.SelectedIndex < 0) return;
                pref[field] = phaseModes[choice.SelectedIndex];
                MarkChanged("battle");
            };
            phases.Children.Add(choice);
        }
        policyBox.SelectionChanged += (_, _) =>
        {
            if (policyBox.SelectedIndex < 0) return;
            var next = UnconfiguredPolicies[policyBox.SelectedIndex].Policy;
            battle["unconfigured_card_policy"] = next;
            pref["mode"] = next is "mental" or "active" or "remaining_turns" ? next : "none";
            phases.IsVisible = next == "remaining_turns";
            MarkChanged("battle");
        };
        _settings.Children.Add(phases);

        if (_profession is "全力" or "強気")
        {
            var holdOrdered = new CheckBox
            {
                Content = "按优先级顺序保留",
                IsChecked = (bool?)battle["hold_priority_ordered"] ?? true,
                Margin = new Thickness(8, 4, 8, 6)
            };
            holdOrdered.IsCheckedChanged += (_, _) =>
            {
                battle["hold_priority_ordered"] = holdOrdered.IsChecked == true;
                MarkChanged("battle");
            };
            _settings.Children.Add(holdOrdered);
        }
    }

    private void RenderSwapOutCards()
    {
        var ids = ReadIntIds(SwapOutIds());
        if (ids.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业暂无优先换出卡（空名单沿用基本卡规则）。",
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
            foreach (var (optKey, optionLabel, defaultValue) in new[]
                     {
                         ("prefer_uncustomized", "优先换出未定制版本", true),
                         ("allow_customized", "允许换出定制版本", true)
                     })
            {
                var check = new CheckBox { Content = optionLabel, IsChecked = (bool?)options[optKey] ?? defaultValue };
                check.IsCheckedChanged += (_, _) =>
                {
                    options[optKey] = check.IsChecked == true;
                    optsRoot[key] = options;
                    MarkChanged("swap_out");
                };
                switches.Children.Add(check);
            }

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
            _status.Text = $"{_profession}：策略已保存，下次开始培育生效。";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _status.Text = $"保存失败：{error.Message}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifPriorityEditor");
            LoggerHelper.Error("保存 HIF Schema v2 战斗策略失败", error);
        }
    }
}
