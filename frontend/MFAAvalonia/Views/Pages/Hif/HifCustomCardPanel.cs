using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>
/// 「获取与定制」（Schema v2）：
/// 统一读写 config/hif/strategy_v2.json 的 acquisition.preferred_card_ids 与 acquisition.customizations（全整数 card_id 主键），
/// 支持「优先获取」「换出时保护定制版 (protect_from_swap_out)」及逐项定制累计目标次数。
/// </summary>
public sealed class HifCustomCardPanel : HifStrategyPanel
{
    private readonly HifStrategyV2Store? _store;
    private readonly string _taskProfession;
    private string _profession;
    private readonly StackPanel _rows = new() { Spacing = 7 };
    private readonly TextBlock _status = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _save = new() { Content = "保存配置", IsEnabled = false };
    private bool _loaded;

    public HifCustomCardPanel(string? initialProfession = null, HifStrategyV2Store? sharedStore = null)
    {
        _taskProfession = Professions.Contains(initialProfession) ? initialProfession! : "集中";
        _profession = _taskProfession;
        Title = "HIF 获取与定制";
        BuildLayout();
        try
        {
            _store = sharedStore ?? HifStrategyV2Store.Load();
            _loaded = true;
            Render();
            _status.Text = StatusSummary();
            LoggerHelper.UserAction("打开 HIF 获取与定制面板",
                $"任务职业={_taskProfession}, 显示职业={_profession}, 可定制目录={_store.Catalog.CustomOptionsByCardId.Count}, 数据版本={_store.Catalog.CustomizationRevision}",
                operation: "HifCustomCardEditor");
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            _status.Text = $"无法加载获取与定制配置：{error.Message}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifCustomCardEditor");
            LoggerHelper.Error("加载 HIF 获取与定制面板失败", error);
        }
    }

    private HifStrategyCatalog Catalog => _store!.Catalog;
    private JObject Acquisition(string? prof = null) => _store!.Acquisition(prof ?? _profession);
    private JArray PreferredIds(string? prof = null) => Acquisition(prof)["preferred_card_ids"] as JArray ?? (JArray)(Acquisition(prof)["preferred_card_ids"] = new JArray());
    private JArray Customizations(string? prof = null) => Acquisition(prof)["customizations"] as JArray ?? (JArray)(Acquisition(prof)["customizations"] = new JArray());

    private static bool ContainsIntId(JArray arr, int id) => arr.Any(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);

    private static void SetIntId(JArray arr, int id, bool present)
    {
        var existing = arr.FirstOrDefault(item => HifStrategyV2Store.IsInt(item, out var v) && v == id);
        if (present && existing == null) arr.Add(id);
        else if (!present && existing != null) existing.Remove();
    }

    private JObject? FindCustomEntry(int cardId, string? prof = null) =>
        Customizations(prof).OfType<JObject>().FirstOrDefault(e => HifStrategyV2Store.IsInt(e["card_id"], out var cid) && cid == cardId);

    private JObject EnsureCustomEntry(int cardId, string? prof = null)
    {
        var existing = FindCustomEntry(cardId, prof);
        if (existing != null)
        {
            NormalizeEntryOptions(cardId, existing);
            return existing;
        }
        var created = new JObject
        {
            ["card_id"] = cardId,
            ["options"] = new JObject(),
            ["protect_from_swap_out"] = true
        };
        Customizations(prof).Add(created);
        return created;
    }

    private void NormalizeEntryOptions(int cardId, JObject entry)
    {
        if (entry["options"] is JObject) return;
        var (targets, _) = Catalog.ResolveCustomOptions(cardId, entry["options"]);
        var obj = new JObject();
        foreach (var (optId, count) in targets.OrderBy(kv => kv.Key))
            if (count > 0) obj[optId.ToString(CultureInfo.InvariantCulture)] = count;
        entry["options"] = obj;
    }

    private void BuildLayout()
    {
        var root = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        root.Children.Add(new ScrollViewer { Content = _rows, VerticalScrollBarVisibility = ScrollBarVisibility.Auto });
        _save.Click += (_, _) => SaveCore();
        var footer = Footer(_status, _save);
        Grid.SetRow(footer, 1);
        root.Children.Add(footer);
        Content = root;
    }

    /// <summary>卡牌面板引用（由页面注入，保持兼容；实际共享同一 HifStrategyV2Store）。</summary>
    public HifPriorityPanel? Cards { get; set; }

    public void Refresh()
    {
        if (_loaded) Render();
    }

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("acquisition");
        Render();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        _status.Text = message ?? StatusSummary(saved: true);
    }

    public override string HelpText =>
        "职业与统一存储（Schema v2）\n每个职业的优先获取名单与技能卡定制均以整数 card_id 保存在 config/hif/strategy_v2.json 的 acquisition 分区。\n\n" +
        "添加卡牌\n在「卡库」标签选择「获取与定制」后点卡加入，再点一次移出。新加入的可定制卡「优先获取」默认关闭；没有定制项目的卡加入后直接开启优先获取。\n\n" +
        "优先获取\n开启后，授业换入和支给领卡时优先选择这张卡。只想定制、不想主动获取的卡保持关闭。\n\n" +
        "换出时保护定制版（protect_from_swap_out）\n默认开启：该卡已定制的版本在授业换出时自动跳过保护，避免误换掉辛苦定制的卡。\n\n" +
        "累计目标次数\n技能卡定制各项目的目标，包含卡牌已有的定制次数。0 表示不执行该项；达到目标后停止该项定制，不能超过目录上限。\n\n" +
        "移出\n点卡片右上角的 × 同时移出当前职业的优先获取名单和定制名单，不影响其他职业。";

    protected override Button SaveButton => _save;

    public override string Profession
    {
        get => _profession;
        set
        {
            if (!Professions.Contains(value) || value == _profession) return;
            _profession = value;
            if (!_loaded) return;
            Render();
            _status.Text = (_save.IsEnabled ? "未保存；" : "") + StatusSummary();
        }
    }

    /// <summary>卡库用：这张卡是否有定制项目。</summary>
    public bool Customizable(int id) => _loaded && _store != null && Catalog.IsCustomizable(id);

    /// <summary>卡库用：这张卡是否在当前职业（或指定职业）的定制名单中。</summary>
    public bool InList(int id, string? profession = null) => _loaded && _store != null && FindCustomEntry(id, profession) != null;

    /// <summary>加入或移出当前职业的定制名单。</summary>
    public void SetInList(int id, bool include)
    {
        if (!_loaded || _store == null || !Catalog.IsCustomizable(id) || InList(id) == include) return;
        if (include) EnsureCustomEntry(id);
        else FindCustomEntry(id)?.Remove();
        MarkChanged();
        Render();
        LoggerHelper.UserAction(include ? "卡库加入 HIF 技能卡定制" : "卡库移出 HIF 技能卡定制",
            $"职业={_profession}, 卡牌={Catalog.CardName(id)}, ID={id}", operation: "HifCustomCardEditor");
    }

    private string StatusSummary(bool saved = false)
    {
        if (_store == null) return "";
        var prefCount = PreferredIds().Count;
        var custCount = Customizations().Count;
        var active = Customizations().OfType<JObject>().Count(e =>
        {
            if (!HifStrategyV2Store.IsInt(e["card_id"], out var cid)) return false;
            var (targets, _) = Catalog.ResolveCustomOptions(cid, e["options"]);
            return targets.Values.Any(v => v > 0);
        });
        var queueNote = active > 6 ? "；当前执行队列最多处理前 6 张" : "";
        var prefix = saved ? "已保存；" : "";
        return $"{prefix}{_profession}：优先获取 {prefCount} 张，定制名单 {custCount} 张（已配置目标 {active} 张{queueNote}）";
    }

    private void Render()
    {
        _rows.Children.Clear();
        if (_store == null) return;
        var acquiredIds = PreferredIds().Where(t => HifStrategyV2Store.IsInt(t, out _)).Select(t => (int)t!).ToHashSet();
        var customIds = Customizations().OfType<JObject>()
            .Where(e => HifStrategyV2Store.IsInt(e["card_id"], out _))
            .Select(e => (int)e["card_id"]!)
            .ToHashSet();

        var grid = new HifTileGrid { Name = "cards", MinTileWidth = HifTileGrid.CardTileWidth };
        foreach (var meta in Catalog.CardsOrdered)
        {
            if (!acquiredIds.Contains(meta.Id) && !customIds.Contains(meta.Id)) continue;
            grid.Children.Add(BuildTile(meta, acquiredIds.Contains(meta.Id)));
        }

        if (grid.Children.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = "此职业还没有优先获取或定制的卡牌。",
                Margin = new Thickness(8, 16, 8, 8),
                TextWrapping = Avalonia.Media.TextWrapping.Wrap
            });
            _rows.Children.Add(LibraryButton(HifLibraryTarget.Acquisition));
            return;
        }
        _rows.Children.Add(grid);
    }

    private Border BuildTile(HifCardMeta meta, bool acquired)
    {
        var id = meta.Id;
        var name = meta.Name;
        var hasOptions = Catalog.CustomOptionsByCardId.TryGetValue(id, out var options);
        var summary = string.Join(" · ", new[]
        {
            meta.Rarity,
            string.IsNullOrEmpty(meta.Plan) ? "" : HifCardPicker.PlanName(meta.Plan),
            meta.Type switch { "active" => "A 卡", "mental" => "M 卡", "trouble" => "T 卡", _ => "" }
        }.Where(p => p is not ("" or "—")));

        var body = new StackPanel { Spacing = 6 };
        var header = new DockPanel();
        var remove = new Button { Content = "×", Classes = { "Basic" }, Padding = new Thickness(8, 2), MinHeight = 0, VerticalAlignment = VerticalAlignment.Top };
        ToolTip.SetTip(remove, "移出当前职业的优先获取名单和定制名单");
        remove.Click += (_, _) =>
        {
            var changed = false;
            if (FindCustomEntry(id) is { } entry) { entry.Remove(); changed = true; }
            if (ContainsIntId(PreferredIds(), id)) { SetIntId(PreferredIds(), id, false); changed = true; }
            if (changed) MarkChanged();
            Render();
            LoggerHelper.UserAction("从 HIF 获取与定制移出卡牌", $"职业={_profession}, 卡牌={name}, ID={id}", operation: "HifCustomCardEditor");
        };
        DockPanel.SetDock(remove, Dock.Right);
        header.Children.Add(remove);

        var picture = new Grid { Width = 52, Height = 52, Margin = new Thickness(0, 0, 10, 0), VerticalAlignment = VerticalAlignment.Top };
        if (HifCardPicker.Icon(id) is { } bitmap)
            picture.Children.Add(new Image { Source = bitmap, Width = 52, Height = 52, Stretch = Avalonia.Media.Stretch.Uniform });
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

        var title = new StackPanel { Spacing = 2, VerticalAlignment = VerticalAlignment.Center };
        title.Children.Add(new TextBlock { Text = name, TextWrapping = Avalonia.Media.TextWrapping.Wrap, MaxLines = 2, TextTrimming = Avalonia.Media.TextTrimming.CharacterEllipsis });
        if (!string.IsNullOrEmpty(summary))
            title.Children.Add(new TextBlock { Text = summary, FontSize = 12, Opacity = HifTheme.SecondaryOpacity });
        header.Children.Add(title);
        body.Children.Add(header);

        // 优先获取开关
        var acqToggle = new ToggleSwitch { IsChecked = acquired, Tag = "优先获取", IsEnabled = hasOptions, VerticalAlignment = VerticalAlignment.Center };
        ToolTip.SetTip(acqToggle, hasOptions
            ? "开启后，授业换入和支给领卡时优先选择这张卡"
            : "这张卡没有定制项目，只用于优先获取；不需要时点 × 移出");
        acqToggle.IsCheckedChanged += (_, _) =>
        {
            var include = acqToggle.IsChecked == true;
            if (!include && hasOptions) EnsureCustomEntry(id);
            SetIntId(PreferredIds(), id, include);
            MarkChanged();
            Dispatcher.UIThread.Post(Render);
        };
        var acqRow = new DockPanel();
        DockPanel.SetDock(acqToggle, Dock.Right);
        acqRow.Children.Add(acqToggle);
        acqRow.Children.Add(new TextBlock { Text = "优先获取", VerticalAlignment = VerticalAlignment.Center });
        body.Children.Add(acqRow);

        if (!hasOptions || options == null)
        {
            body.Children.Add(new TextBlock { Text = "这张卡没有定制项目", FontSize = 12, Opacity = HifTheme.SecondaryOpacity, Margin = new Thickness(0, 4, 0, 0) });
        }
        else
        {
            var existingEntry = FindCustomEntry(id);
            var protectChecked = existingEntry != null && (bool?)existingEntry["protect_from_swap_out"] != false;
            var protectToggle = new ToggleSwitch { IsChecked = protectChecked, Tag = "保护定制版", VerticalAlignment = VerticalAlignment.Center };
            ToolTip.SetTip(protectToggle, "开启后，该卡的已定制版本在授业换出时自动保护跳过（protect_from_swap_out）；仅对已加入定制名单的卡牌生效。");
            protectToggle.IsCheckedChanged += (_, _) =>
            {
                var entry = EnsureCustomEntry(id);
                entry["protect_from_swap_out"] = protectToggle.IsChecked == true;
                MarkChanged();
            };
            var protectRow = new DockPanel();
            DockPanel.SetDock(protectToggle, Dock.Right);
            protectRow.Children.Add(protectToggle);
            protectRow.Children.Add(new TextBlock { Text = "换出时保护定制版", VerticalAlignment = VerticalAlignment.Center });
            body.Children.Add(protectRow);

            body.Children.Add(new Border { Height = 1, Background = HifTheme.LineBrush, Margin = new Thickness(0, 2) });
            var caption = new TextBlock { Text = "定制 · 累计目标次数", FontSize = 12, Opacity = HifTheme.SecondaryOpacity };
            ToolTip.SetTip(caption, "含卡牌已有的定制次数；0 为不执行");
            body.Children.Add(caption);

            var existingTargets = existingEntry != null
                ? Catalog.ResolveCustomOptions(id, existingEntry["options"]).Targets
                : new Dictionary<int, int>();

            foreach (var option in options)
            {
                var optId = option.Id;
                var maximum = option.Max;
                var row = new Grid { ColumnDefinitions = new ColumnDefinitions("*,Auto"), ColumnSpacing = 12 };
                var label = new StackPanel { Spacing = 1, VerticalAlignment = VerticalAlignment.Center };
                label.Children.Add(new TextBlock { Text = option.Name, TextWrapping = Avalonia.Media.TextWrapping.Wrap });
                label.Children.Add(new TextBlock { Text = $"上限 {maximum} 次", FontSize = 11, Opacity = HifTheme.SecondaryOpacity });
                row.Children.Add(label);

                var initialVal = existingTargets.GetValueOrDefault(optId, 0);
                var count = new NumericUpDown
                {
                    Minimum = 0,
                    Maximum = maximum,
                    Increment = 1,
                    FormatString = "0",
                    Width = 100,
                    VerticalAlignment = VerticalAlignment.Center,
                    Value = initialVal,
                    Tag = optId
                };
                count.ValueChanged += (_, _) =>
                {
                    if (count.Value is not { } raw) return;
                    var iv = Math.Clamp((int)Math.Round(raw), 0, maximum);
                    if (iv != raw) count.Value = iv;
                    var entry = EnsureCustomEntry(id);
                    var optsObj = (JObject)entry["options"]!;
                    var optKey = optId.ToString(CultureInfo.InvariantCulture);
                    var prev = HifStrategyV2Store.IsInt(optsObj[optKey], out var p) ? p : 0;
                    if (prev == iv) return;
                    if (iv > 0) optsObj[optKey] = iv;
                    else optsObj.Remove(optKey);
                    MarkChanged();
                };
                Grid.SetColumn(count, 1);
                row.Children.Add(count);
                body.Children.Add(row);
            }
        }

        return new Border
        {
            Child = body,
            Tag = id,
            Margin = new Thickness(0, 0, 8, 8),
            Padding = new Thickness(10, 8),
            VerticalAlignment = VerticalAlignment.Top,
            BorderBrush = HifTheme.LineBrush,
            BorderThickness = new Thickness(1),
            CornerRadius = new CornerRadius(10)
        };
    }

    private void MarkChanged()
    {
        if (_store == null) return;
        _store.MarkDirty("acquisition", _profession);
        _save.IsEnabled = true;
        _status.Text = "未保存；" + StatusSummary();
    }

    protected override void SaveCore()
    {
        if (!_loaded || _store == null) return;
        try
        {
            _store.Save();
            _save.IsEnabled = false;
            _status.Text = StatusSummary(saved: true);
            LoggerHelper.UserAction("保存 HIF 获取与定制配置", $"职业={_profession}", operation: "HifCustomCardEditor");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _status.Text = $"保存失败：{error.Message}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifCustomCardEditor");
            LoggerHelper.Error("保存 HIF 获取与定制配置失败", error);
        }
    }
}
