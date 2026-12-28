using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Input;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using Avalonia.Platform.Storage;
using Avalonia.Threading;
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

/// <summary>编辑 config/hif/strategy_v2.json 中的战斗出牌优先级、HUD 条件规则、授业换出卡与出牌编排（全整数 card_id/drink_id 主键）。</summary>
public sealed partial class HifPriorityPanel : HifStrategyPanel
{
    private const double OrderWidth = 26;

    private static readonly FilePickerFileType ShareFileType = new("HIF Schema v2 策略分享包") { Patterns = ["*.json"] };
    private static readonly (string Policy, string Label)[] UnconfiguredPolicies =
    [
        ("default", "默认（不偏好类型）"),
        ("smart", "智能（自动按局面评估）"),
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
    private readonly StackPanel _detail = new() { Spacing = 12, Margin = new Thickness(0, 0, 8, 0) };
    private readonly ScrollViewer _detailScroll = new() { VerticalScrollBarVisibility = ScrollBarVisibility.Auto };
    private readonly Grid _body = new() { ColumnDefinitions = new ColumnDefinitions("*,0,0") };
    private readonly WrapPanel _settings = new() { Orientation = Orientation.Horizontal };
    private readonly GridSplitter _splitter = new() { Width = 8, ResizeDirection = GridResizeDirection.Columns, Background = Brushes.Transparent, IsVisible = false };
    private string _detailLayout = "";
    private bool _loaded;
    private bool _swapOutMode;

    /// <summary>导入 v2 分享包成功后触发，通知页面刷新全部标签面板。</summary>
    public event Action? Imported;

    /// <summary>分享包导入/导出结果回调（success, message），由策略页跨页签展示可见反馈。</summary>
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
            _status.Text = $"{_profession}：已加载 strategy_v2.json（目录 {_store.Catalog.CardsById.Count} 张卡 / {_store.Catalog.DrinksById.Count} 瓶饮）";
            LoggerHelper.UserAction($"打开 {Title}", $"任务职业={_taskProfession}, 显示职业={_profession}", operation: "HifPriorityEditor");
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

    private void BuildLayout()
    {
        var root = new Grid { RowDefinitions = new RowDefinitions("Auto,*,Auto") };
        _copy.Click += (_, _) =>
        {
            if (!_loaded || _store == null) return;
            var srcIds = ReadIntIds(PriorityIds("集中"));
            Battle()["priority_card_ids"] = new JArray(srcIds);
            var validSet = srcIds.ToHashSet();
            var rules = CardRules();
            for (var i = rules.Count - 1; i >= 0; i--)
                if (rules[i] is JObject r && (!HifStrategyV2Store.IsInt(r["card_id"], out var cid) || !validSet.Contains(cid)))
                    rules.RemoveAt(i);
            LoggerHelper.UserAction("复制 HIF 集中卡表", $"目标职业={_profession}, 卡片数={srcIds.Count}", operation: "HifPriorityEditor");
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
        _status.Text = message ?? $"{_profession}：策略已保存至 strategy_v2.json，下次开始培育时生效。";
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

    /// <summary>导出当前职业的 Schema v2 模块化分享包（默认勾选 battle + sequences，可选 schedule / acquisition / drinks）。</summary>
    public async Task ExportProfessionAsync()
    {
        if (!_loaded || _store == null) return;
        var profession = _profession;
        try
        {
            var exportDoc = SnapshotForExport(profession);
            var dialog = new SukiWindow
            {
                Title = $"导出职业策略 (v2) - {profession}",
                Width = 540,
                Height = 390,
                MinWidth = 480,
                MinHeight = 350,
                WindowStartupLocation = WindowStartupLocation.CenterOwner
            };
            var body = new StackPanel { Spacing = 12, Margin = new Thickness(18) };
            body.Children.Add(new TextBlock
            {
                Text = $"选择要导出的 {profession} 模块（Schema v2，全整数 ID，自动同步校验全部 HUD 与 Fail-Safe 规则）：",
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
                Title = $"导出 {profession} 的 HIF 职业策略 (v2)",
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
            var okMsg = $"已导出 {profession} 的 Schema v2 分享包（包含：{string.Join("、", confirmed.Select(HifPriorityShare.ModuleLabel))}）";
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

    /// <summary>导入 Schema v2 模块化分享包到当前职业编辑数据（按目录解析卡名/饮名预览，支持勾选可选模块）。</summary>
    public async Task ImportProfessionAsync()
    {
        if (!_loaded || _store == null) return;
        var profession = _profession;
        try
        {
            var files = await OwnerWindow.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = $"导入 {profession} 的 HIF 职业策略 (v2)",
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
                Title = $"导入职业策略 (v2) - {profession}",
                Width = 580,
                Height = 430,
                MinWidth = 500,
                MinHeight = 360,
                WindowStartupLocation = WindowStartupLocation.CenterOwner
            };
            var body = new StackPanel { Spacing = 12, Margin = new Thickness(18) };
            body.Children.Add(new TextBlock
            {
                Text = $"校验通过！以下模块将替换 {profession} 的编辑中配置（未勾选模块与其他职业保持原样；点击顶部「保存」后写入 strategy_v2.json）：",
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
        var okMsg = $"已导入 {profession}（{string.Join("、", chosenModules.Select(HifPriorityShare.ModuleLabel))}），请核对后点击顶部「保存」";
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

    /// <summary>切换显示的内容（出牌优先级、授业换出卡或出牌编排）。同属 strategy_v2.json，切换不丢失未保存修改。</summary>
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
        ? "换出顺序\n按卡片顺序依次优先，卡图左侧的数字为顺位。空名单沿用基本卡规则。\n\n" +
          "自动清理干扰卡\n开启后自动清理「眠気」等干扰卡。\n\n" +
          "优先换出未定制版本 / 允许换出定制版本\n同名卡可按卡独立控制是否优先换出未定制版，以及是否允许换出定制版。\n\n"
        : "基础优先级（整数 card_id 排序）\n列表自上而下依次为第 1 位（基础优先级 0）、第 2 位（1）……，数字越小越优先；拖动左侧 ⋮⋮ 或点右侧 ↑/↓ 调整顺序。\n\n" +
          "兜底优先级与未配置卡策略\n未加入卡表或暂未识别的卡牌按兜底优先级参与排序，可设置智能策略、类型偏好、按剩余回合切换及优先强化卡。\n\n" +
          "动态 HUD 条件规则（card_rules）\n单张卡可添加多条规则。每条规则组内所有 HUD 条件同时满足时触发：\n" +
          "- 仅设 HUD 条件（不覆写也不加减优先级）时作为「使用限制」，同卡多条使用限制满足任一条即放行；\n" +
          "- 设「覆写优先级」或「优先级增减（正值提权、负值降权）」时动态调整排序；\n" +
          "- 可限制单场最多使用次数。\n\n" +
          "左侧 Buff Fail-Safe 铁律\n6 项左侧可滚出 Buff（好調/絶好調/集中/好印象/やる気/熱意）在下拉层面仅提供正向运算符（≥ / > / =）且阈值 ≥ 1，严禁 =0 / ≤0 / <1 / ≥0。\n\n" +
          "有额外回合时不使用 & 保留\n独立于条件规则。有待兑现 +N 额外回合时保留此卡；全力与強気职业可勾选进入保留页时优先保留的卡。\n\n") +
        "职业与保存\n各职业独立存储在 config/hif/strategy_v2.json；卡库点卡直接增删，点击顶部「保存」原子写入。";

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
        if (!show) _detail.Children.Clear();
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
                Text = "此职业目前没有独立卡表。在「卡库」中添加，或复制集中卡表后调整。",
                Margin = new Thickness(8, 16, 8, 8),
                TextWrapping = TextWrapping.Wrap
            });
            _rows.Children.Add(LibraryButton(HifLibraryTarget.Priority));
            RenderDetail(ids);
            return;
        }

        if (_selectedCardId is not { } sel || !ids.Contains(sel))
            _selectedCardId = ids[0];

        for (var index = 0; index < ids.Count; index++)
        {
            var cardId = ids[index];
            var cardName = Catalog.CardName(cardId);
            var row = new Grid { ColumnDefinitions = new ColumnDefinitions("28,58,*,Auto"), Margin = new Thickness(2) };
            var handle = new TextBlock
            {
                Text = "⋮⋮",
                FontSize = 20,
                Cursor = new Cursor(StandardCursorType.Hand),
                VerticalAlignment = VerticalAlignment.Center,
                HorizontalAlignment = HorizontalAlignment.Center
            };
            ToolTip.SetTip(handle, "按住拖到另一张卡上调整出牌顺序");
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

            var rankBadge = new TextBlock
            {
                Text = $"#{index + 1}",
                FontWeight = FontWeight.SemiBold,
                FontSize = 13,
                Opacity = HifTheme.SecondaryOpacity,
                VerticalAlignment = VerticalAlignment.Center,
                Margin = new Thickness(6, 0, 8, 0)
            };
            ToolTip.SetTip(rankBadge, $"基础优先级 {index}（越小越优先）");
            Grid.SetColumn(rankBadge, 3);
            row.Children.Add(rankBadge);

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
                if (ReferenceEquals(e.Source, handle) || cardId == _selectedCardId) return;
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
        if (_selectedCardId is not { } cardId)
        {
            _detail.Children.Add(new TextBlock
            {
                Text = "在左侧选择一张卡，查看和编辑它的 HUD 条件规则、使用限制与出牌编排。",
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
            return;
        }
        var index = ids.IndexOf(cardId);
        if (index < 0) return;
        var cardName = Catalog.CardName(cardId);
        var profession = _profession;

        // 标题行
        var identity = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 12, Margin = new Thickness(0, 0, 16, 6) };
        if (CardIconControl(cardId, 60) is { } icon) identity.Children.Add(icon);
        var title = new StackPanel { Spacing = 3, VerticalAlignment = VerticalAlignment.Center, MaxWidth = 320 };
        title.Children.Add(new TextBlock { Text = cardName, FontSize = 16, FontWeight = FontWeight.SemiBold, TextWrapping = TextWrapping.Wrap });
        title.Children.Add(new TextBlock
        {
            Text = $"第 {index + 1} 位 · 基础优先级 {index} · card_id={cardId}",
            FontSize = 12,
            Opacity = HifTheme.SecondaryOpacity,
            TextWrapping = TextWrapping.Wrap
        });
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

        // 快捷标记行（有额外回合时不使用 + 全力/強気保留）
        var flagRow = new WrapPanel { Orientation = Orientation.Horizontal };
        var noExtra = new CheckBox
        {
            Content = "有额外回合 (+N) 时不使用",
            IsChecked = ContainsIntId(NoExtraIds(), cardId),
            Margin = new Thickness(0, 0, 18, 4)
        };
        ToolTip.SetTip(noExtra, "左上角仍有待兑现的 +N 时保留此卡，+N 转入倒计时后恢复普通规则。");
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
            ToolTip.SetTip(hold, "打出卡牌或用饮后进入保留页时优先勾选保留这张卡。");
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

        // 动态 HUD 条件规则编辑器（card_rules）
        _detail.Children.Add(BuildCardRulesSection(cardId, index));

        // 出牌编排摘要与快捷跳转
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

    private Border BuildCardRulesSection(int cardId, int baseRank)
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
        headText.Children.Add(new TextBlock { Text = $"动态 HUD 条件规则（{cardRules.Count} 条）", FontWeight = FontWeight.SemiBold });
        headText.Children.Add(new TextBlock
        {
            Text = "同规则内条件全部满足时生效；未设覆写与增减时作为使用限制（多条限制满足任一条即可打出）。",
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
                Text = "尚未设置条件规则，将始终按基础优先级自由出牌。",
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

            // 规则动作行：优先级覆写 / 增减 / 单场使用上限
            var effectRow = new WrapPanel { Orientation = Orientation.Horizontal };
            var hasOverride = rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float };
            var boostVal = HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) ? bv : 0.0;
            var hasBoost = Math.Abs(boostVal) > 1e-9;

            var modeIndex = hasOverride && hasBoost ? 3 : hasOverride ? 1 : hasBoost ? 2 : 0;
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

            var overridePanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = hasOverride };
            overridePanel.Children.Add(new TextBlock { Text = "覆写为", VerticalAlignment = VerticalAlignment.Center });
            var overrideNum = new NumericUpDown
            {
                Minimum = 0,
                Maximum = 9999,
                Increment = 0.5m,
                Width = 96,
                Value = hasOverride ? (decimal)(double)rule["priority_override"]! : Math.Max(0, baseRank - 1)
            };
            overrideNum.ValueChanged += (_, _) =>
            {
                if (!overridePanel.IsVisible || overrideNum.Value is not { } v) return;
                rule["priority_override"] = v % 1 == 0 ? new JValue((int)v) : new JValue((double)v);
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                MarkChanged("battle");
            };
            overridePanel.Children.Add(overrideNum);
            effectRow.Children.Add(overridePanel);

            var boostPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 12, 4), IsVisible = hasBoost };
            boostPanel.Children.Add(new TextBlock { Text = "提权值", VerticalAlignment = VerticalAlignment.Center });
            var boostNum = new NumericUpDown
            {
                Minimum = -999,
                Maximum = 999,
                Increment = 1m,
                Width = 96,
                Value = (decimal)boostVal
            };
            ToolTip.SetTip(boostNum, "正值提权（优先级数值减小、更先打出），负值降权（优先级数值增大、延后打出）。");
            boostNum.ValueChanged += (_, _) =>
            {
                if (!boostPanel.IsVisible || boostNum.Value is not { } v) return;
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
                        rule["priority_override"] = JValue.CreateNull();
                        rule["priority_boost"] = 0;
                        overridePanel.IsVisible = false;
                        boostPanel.IsVisible = false;
                        break;
                    case 1:
                        rule["priority_override"] = (overrideNum.Value ?? 0) % 1 == 0 ? new JValue((int)(overrideNum.Value ?? 0)) : new JValue((double)(overrideNum.Value ?? 0));
                        rule["priority_boost"] = 0;
                        overridePanel.IsVisible = true;
                        boostPanel.IsVisible = false;
                        break;
                    case 2:
                        rule["priority_override"] = JValue.CreateNull();
                        if ((boostNum.Value ?? 0) == 0) boostNum.Value = 5;
                        rule["priority_boost"] = (boostNum.Value ?? 5) % 1 == 0 ? new JValue((int)(boostNum.Value ?? 5)) : new JValue((double)(boostNum.Value ?? 5));
                        overridePanel.IsVisible = false;
                        boostPanel.IsVisible = true;
                        break;
                    case 3:
                        rule["priority_override"] = (overrideNum.Value ?? 0) % 1 == 0 ? new JValue((int)(overrideNum.Value ?? 0)) : new JValue((double)(overrideNum.Value ?? 0));
                        rule["priority_boost"] = (boostNum.Value ?? 0) % 1 == 0 ? new JValue((int)(boostNum.Value ?? 0)) : new JValue((double)(boostNum.Value ?? 0));
                        overridePanel.IsVisible = true;
                        boostPanel.IsVisible = true;
                        break;
                }
                summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                MarkChanged("battle");
            };

            // 单场最多使用次数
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

            // 内联 HUD 条件编辑器
            var conds = rule["conditions"] as JArray ?? (JArray)(rule["conditions"] = new JArray());
            var editor = new HifHudConditionEditor(
                conds,
                () => _profession,
                () =>
                {
                    summary.Text = $"规则 {ruleNum} · {DescribeCardRule(rule)}";
                    MarkChanged("battle");
                },
                "暂无 HUD 条件；添加条件后仅当全部条件同时满足时触发此规则。");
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
        if (rule["priority_override"] is { Type: JTokenType.Integer or JTokenType.Float } ov)
            parts.Add($"覆写优先级={ov}");
        if (HifStrategyV2Store.IsFiniteNumber(rule["priority_boost"], out var bv) && Math.Abs(bv) > 1e-9)
            parts.Add(bv > 0 ? $"提权 +{bv:0.#}" : $"降权 {bv:0.#}");
        if (HifStrategyV2Store.IsInt(rule["max_uses_per_battle"], out var mu) && mu >= 1)
            parts.Add($"限用 {mu} 次");
        if (parts.Count == 0)
            parts.Add("使用限制");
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

        // 兜底优先级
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

        // 未配置卡策略 + 偏好联动
        var curPolicy = (string?)battle["unconfigured_card_policy"] ?? "default";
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
        var acq = Acquisition();
        var clearTrouble = new CheckBox
        {
            Content = "自动清理干扰卡（眠気等）",
            IsChecked = (bool?)acq["auto_clear_trouble"] ?? true,
            Margin = new Thickness(8, 4, 16, 6)
        };
        clearTrouble.IsCheckedChanged += (_, _) =>
        {
            acq["auto_clear_trouble"] = clearTrouble.IsChecked == true;
            MarkChanged("swap_out");
        };
        _settings.Children.Add(clearTrouble);

        var ids = ReadIntIds(SwapOutIds());
        if (ids.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业没有优先换出卡；空名单沿用基本卡规则。加入后可用 ← → 调整顺序。",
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
        var arr = PriorityIds();
        if (from < 0 || to < 0 || from >= arr.Count || to >= arr.Count || from == to) return;
        var item = arr[from].DeepClone();
        arr.RemoveAt(from);
        arr.Insert(to, item);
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
        LoggerHelper.UserAction("调整 HIF 优先换出顺序", $"职业={_profession}, 从第{from + 1}位到第{to + 1}位", operation: "HifPriorityEditor");
    }

    /// <summary>卡库用：目录内全部 489 张卡牌（整数 ID、稀有度、计划、类型、来源）。</summary>
    public IReadOnlyList<HifLibraryCard> LibraryCards()
    {
        if (!_loaded || _store == null) return [];
        return Catalog.CardsOrdered
            .Select(c => new HifLibraryCard(c.Id, c.Name, c.Rarity, c.Plan, c.Type, c.SourceType, c.PriorityOnly))
            .ToList();
    }

    /// <summary>某职业的优先获取卡整数 ID 列表（编辑中的数据）。</summary>
    public IEnumerable<int> AcquisitionCardIds(string? profession = null) =>
        !_loaded || _store == null ? Enumerable.Empty<int>() : ReadIntIds(PreferredCardIds(profession));

    /// <summary>兼容辅助：按目录解析优先获取卡名称列表。</summary>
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

    /// <summary>按整数 card_id 加入或移出当前职业的名单。</summary>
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
        SetIntId(arr, cardId, include);
        if (!include)
        {
            if (list == HifLibraryTarget.Priority)
            {
                var rules = CardRules(profession);
                for (var i = rules.Count - 1; i >= 0; i--)
                    if (rules[i] is JObject r && HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId)
                        rules.RemoveAt(i);
                SetIntId(HoldIds(profession), cardId, false);
                SetIntId(NoExtraIds(profession), cardId, false);
            }
            else if (list == HifLibraryTarget.SwapOut)
            {
                SwapOutOptions(profession).Remove(cardId.ToString(CultureInfo.InvariantCulture));
            }
        }
        var section = list switch
        {
            HifLibraryTarget.Acquisition => "acquisition",
            HifLibraryTarget.SwapOut => "swap_out",
            _ => "battle"
        };
        MarkChanged(section);
        RenderCards();
        LoggerHelper.UserAction(include ? "卡库加入 HIF 名单" : "卡库移出 HIF 名单", $"职业={profession}, 名单={list}, 卡牌={Catalog.CardName(cardId)}, ID={cardId}", operation: "HifPriorityEditor");
        return true;
    }

    public bool SetInList(HifLibraryTarget list, string name, bool include) =>
        _loaded && _store != null && Catalog.CardIdByName.TryGetValue(name, out var id) && SetInList(list, id, include);

    public string Status => _status.Text ?? "";

    private void MarkChanged(string section = "battle")
    {
        if (_store == null) return;
        _store.MarkDirty(section, _profession);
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
            _status.Text = $"已保存至 strategy_v2.json（{_profession}）；下次开始培育时生效。";
            LoggerHelper.UserAction("保存 HIF Schema v2 战斗策略", $"职业={_profession}", operation: "HifPriorityEditor");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _status.Text = $"保存失败：{error.Message}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifPriorityEditor");
            LoggerHelper.Error("保存 HIF Schema v2 战斗策略失败", error);
        }
    }
}
