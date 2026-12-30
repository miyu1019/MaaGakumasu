using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public sealed class HifSchedulePanel : HifStrategyPanel
{
    private const string HealReserveTip = "当前 P 点低于或等于此值（或读取失败）时跳过恢复体力；0 表示不限。";
    private const string DrinkReserveTip = "买饮时确保购买后剩余 P 点不低于此值（价格或 P 点读取失败则跳过；中场刷新同样遵守下限）；0 表示不限。";
    private const string RevertRandomUpgradeTip = "开启后，随机强化卡事件结果页出现右上角「戻す」时自动点击撤回（取消强化）；默认关闭。";
    private const string RevertRandomChangeTip = "开启后，随机换卡事件结果页出现右上角「戻す」时自动点击撤回（取消换卡，不影响授业主动换卡）；默认关闭。";
    private const string SecondSwapModeTip =
        "• 不做额外处理：两次授业正常按「优先获取」选卡。\n" +
        "• 优先换出首次换入卡：第 1 次授业跳过优先获取并记录换入卡，第 2 次授业优先将其换出。\n" +
        "• 相谈删卡：前两次授业均跳过优先获取并记录换入卡，供第 6 天「相谈」删除（需将「第 6 天行动」设为「相谈」并预留 200 P 点）。";

    private static readonly string[] Attrs = ["Vo", "Da", "Vi"];
    private static readonly string[] AttrLabels = ["Vo（ボーカル）", "Da（ダンス）", "Vi（ビジュアル）"];
    private static readonly string[] LessonCategories = ["好调", "集中", "不限"];
    private static readonly string[] LessonCategoryLabels = ["好调/好印象/強気", "集中/元気/全力", "不限"];
    private static readonly (string Value, string Label)[] Day3Options =
    [
        ("rest", "休息（回体）"),
        ("supply", "支给（领卡/道具）"),
        ("go_out", "外出（おでかけ）")
    ];
    private static readonly (string Value, string Label)[] Day6Options =
    [
        ("rest", "休息（回体）"),
        ("consult", "相谈（商店/删卡/买饮）")
    ];
    private static readonly (string Value, string Label)[] SecondSwapOptions =
    [
        ("none", "不做额外处理"),
        ("prefer_first_out", "优先换出首次换入卡"),
        ("consult_delete", "相谈删卡")
    ];

    private readonly HifStrategyV2Store? _store;
    private readonly StackPanel _content = new() { Spacing = 12, Margin = new Thickness(0, 0, 8, 8) };
    private readonly TextBlock _status = new() { VerticalAlignment = VerticalAlignment.Center };
    private readonly Button _save = new() { Content = "保存本战流程", IsEnabled = false };
    private string _profession;
    private bool _loaded;

    public HifSchedulePanel(string? initialProfession = null, HifStrategyV2Store? sharedStore = null)
    {
        _profession = Professions.Contains(initialProfession) ? initialProfession! : "集中";
        Title = "HIF 本战流程配置";
        BuildLayout();
        try
        {
            _store = sharedStore ?? HifStrategyV2Store.Load();
            _loaded = true;
            Render();
            _status.Text = $"{_profession}：本战流程配置已加载";
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store?.Catalog)
                : error.Message;
            _status.Text = $"无法加载本战流程配置：{displayError}";
            _save.IsEnabled = false;
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifScheduleEditor");
            LoggerHelper.Error("加载 HIF 本战流程配置失败", error);
        }
    }

    private void BuildLayout()
    {
        var root = new Grid { RowDefinitions = new RowDefinitions("*,Auto") };
        root.Children.Add(new ScrollViewer
        {
            Content = _content,
            VerticalScrollBarVisibility = ScrollBarVisibility.Auto
        });
        _save.Click += (_, _) => SaveCore();
        var footer = Footer(_status, _save);
        Grid.SetRow(footer, 1);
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
            if (_loaded) Render();
        }
    }

    public override string HelpText =>
        "按职业生效\n本页设置仅作用于当前所选职业，各职业互不影响。\n\n" +
        "授业与 SP 训练\n设置两次授业的属性与分类，以及 SP 训练的三维优先顺位。\n\n" +
        "日程行动、事件与再抽选\n配置第 3/6 天行动、老师活动（4 选 1 候选卡，仅限时活动期间开启，平时请保持关闭）、授业/支给再抽选、二次换卡，以及随机强化/随机换卡事件结果页的右上角「戻す」自动撤回（默认关闭，不影响授业主动换卡）。\n\n" +
        "相谈与中场定制商店\n「启用中场技能卡定制」仅控制是否执行中场技能卡定制，不影响下方回体、购饮、留饮与 P 点下限（0 表示不限）。\n\n" +
        "其他单局任务选项\n培育次数、道具、选拔回忆与本战再挑战/败退等请在「HIF本战」任务设置中调整。";

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("schedule");
        Render();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        _status.Text = message ?? $"{_profession}：本战流程已保存；本次运行中的任务不受影响，下次重新开始任务时生效。";
    }

    protected override void SaveCore()
    {
        if (!_loaded || _store == null) return;
        try
        {
            _store.Save();
            _save.IsEnabled = false;
            _status.Text = $"{_profession}：本战流程已保存；本次运行中的任务不受影响，下次重新开始任务时生效。";
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            var displayError = error is InvalidOperationException
                ? HifStrategyV2Store.FormatValidationErrorForUser(error.Message, _store.Catalog)
                : error.Message;
            _status.Text = $"保存失败：{displayError}";
            using var _ = LoggerHelper.PushContext(source: "UI", operation: "HifScheduleEditor");
            LoggerHelper.Error("保存 HIF 本战流程配置失败", error);
        }
    }

    private void MarkChanged()
    {
        if (_store == null) return;
        _store.MarkDirty("schedule", _profession);
        _save.IsEnabled = true;
        _status.Text = $"未保存：{_profession} 本战流程已修改";
    }

    private void Render()
    {
        _content.Children.Clear();
        if (_store == null) return;
        var schedule = _store.Schedule(_profession);
        var shop = schedule["custom_shop"] as JObject ?? (JObject)(schedule["custom_shop"] = new JObject
        {
            ["enabled"] = true,
            ["interval_heal"] = false,
            ["consult_buy_drink"] = false,
            ["custom_end_buy_drink"] = false,
            ["keep_drink_by_priority"] = false,
            ["drink_fallback_buy"] = false,
            ["heal_reserve"] = 0,
            ["drink_reserve"] = 0
        });

        _content.Children.Add(BuildLessonCard(schedule));
        _content.Children.Add(BuildDailyActionCard(schedule));
        _content.Children.Add(BuildShopCard(shop));
    }

    private Border BuildLessonCard(JObject schedule)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("授业与 SP 训练"));

        var lessonWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        lessonWrap.Children.Add(LabeledCombo("授业 1 属性", AttrLabels, Attrs, (string?)schedule["lesson1_attr"] ?? "Vo", v => { schedule["lesson1_attr"] = v; MarkChanged(); }, 155));
        lessonWrap.Children.Add(LabeledCombo("授业 1 分类", LessonCategoryLabels, LessonCategories, (string?)schedule["lesson1_category"] ?? "好调", v => { schedule["lesson1_category"] = v; MarkChanged(); }, 165, "用于授业结束后的三选一技能卡分类选择。"));
        lessonWrap.Children.Add(LabeledCombo("授业 2 属性", AttrLabels, Attrs, (string?)schedule["lesson2_attr"] ?? "Vo", v => { schedule["lesson2_attr"] = v; MarkChanged(); }, 155));
        lessonWrap.Children.Add(LabeledCombo("授业 2 分类", LessonCategoryLabels, LessonCategories, (string?)schedule["lesson2_category"] ?? "好调", v => { schedule["lesson2_category"] = v; MarkChanged(); }, 165, "用于授业结束后的三选一技能卡分类选择。"));
        body.Children.Add(lessonWrap);

        // SP 顺位：3 槽互换保持合法排列
        var sp = (schedule["sp_priority"] as JArray)?.Values<string>().Where(v => v != null && Attrs.Contains(v!)).Select(v => v!).Distinct().ToList() ?? [];
        foreach (var a in Attrs) if (!sp.Contains(a)) sp.Add(a);
        schedule["sp_priority"] = new JArray(sp);

        var spRow = new WrapPanel { Orientation = Orientation.Horizontal };
        spRow.Children.Add(new TextBlock { Text = "SP 训练属性优先顺位", FontWeight = FontWeight.Medium, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 14, 6) });
        for (var slot = 0; slot < 3; slot++)
        {
            var idx = slot;
            var box = new ComboBox
            {
                ItemsSource = AttrLabels,
                SelectedIndex = Math.Max(0, Array.IndexOf(Attrs, sp[idx])),
                Width = 148,
                Name = $"sp_priority_{idx}"
            };
            box.SelectionChanged += (_, _) =>
            {
                if (box.SelectedIndex < 0 || box.SelectedIndex >= Attrs.Length) return;
                var chosen = Attrs[box.SelectedIndex];
                var current = ((JArray)schedule["sp_priority"]!).Values<string>().OfType<string>().ToList();
                if (current.Count != 3 || current[idx] == chosen) return;
                var otherIdx = current.IndexOf(chosen);
                if (otherIdx >= 0) (current[idx], current[otherIdx]) = (current[otherIdx], current[idx]);
                schedule["sp_priority"] = new JArray(current);
                MarkChanged();
                Render();
            };
            var group = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 14, 6) };
            group.Children.Add(new TextBlock { Text = $"第 {idx + 1} 优先", VerticalAlignment = VerticalAlignment.Center, Opacity = HifTheme.SecondaryOpacity });
            group.Children.Add(box);
            spRow.Children.Add(group);
        }
        body.Children.Add(spRow);
        return SectionCard(body);
    }

    private Border BuildDailyActionCard(JObject schedule)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("日程行动、事件与再抽选"));

        var day3 = (string?)schedule["day3_action"] ?? "rest";
        var day6 = (string?)schedule["day6_action"] ?? "rest";

        void SyncRestDays() => HifStrategyV2Store.SyncScheduleRestDays(schedule);
        SyncRestDays();

        var consultWarning = new TextBlock
        {
            Name = "second_swap_consult_warning",
            Text = "提示：「相谈删卡」需配合「第 6 天行动 = 相谈」（并预留 200 P 点）；当前第 6 天未设为相谈，前两次授业仍会跳过优先获取卡且第 6 天不会进相谈删卡。",
            FontSize = 12,
            TextWrapping = TextWrapping.Wrap
        };
        consultWarning[!TextBlock.ForegroundProperty] = new DynamicResourceExtension("SukiPrimaryColor");
        void UpdateConsultWarning()
        {
            var curDay6 = (string?)schedule["day6_action"] ?? "rest";
            var curSwap = (string?)schedule["second_swap_mode"] ?? "none";
            consultWarning.IsVisible = curSwap == "consult_delete" && curDay6 != "consult";
        }
        UpdateConsultWarning();

        var dayRow = new WrapPanel { Orientation = Orientation.Horizontal };
        dayRow.Children.Add(LabeledOptionCombo("第 3 天行动", Day3Options, day3, v => { schedule["day3_action"] = v; SyncRestDays(); MarkChanged(); }, 185));
        dayRow.Children.Add(LabeledOptionCombo("第 6 天行动", Day6Options, day6, v => { schedule["day6_action"] = v; SyncRestDays(); UpdateConsultWarning(); MarkChanged(); }, 205));
        body.Children.Add(dayRow);

        var toggles = new WrapPanel { Orientation = Orientation.Horizontal };
        toggles.Children.Add(LabeledSwitch("老师活动（4 选 1 候选卡）", (bool?)schedule["teacher_event"] == true, v => { schedule["teacher_event"] = v; MarkChanged(); }, "仅在游戏开启老师活动（授业与支给候选卡由 3 张变为 4 张）期间开启；平时请保持关闭，否则会点偏候选卡位置。"));
        toggles.Children.Add(LabeledSwitch("授业再抽选", (bool?)schedule["lesson_redraw"] == true, v => { schedule["lesson_redraw"] = v; MarkChanged(); }, "授业候选卡未命中「获取与定制」中的优先获取名单时自动再抽选（名单为空或次数用尽时跳过）。"));
        toggles.Children.Add(LabeledSwitch("支给再抽选", (bool?)schedule["supply_redraw"] == true, v => { schedule["supply_redraw"] = v; MarkChanged(); }, "支给候选卡未命中「获取与定制」中的优先获取名单时自动再抽选（名单为空或次数用尽时跳过）。"));
        body.Children.Add(toggles);

        var swapRow = new WrapPanel { Orientation = Orientation.Horizontal };
        swapRow.Children.Add(LabeledOptionCombo("二次换卡模式", SecondSwapOptions, (string?)schedule["second_swap_mode"] ?? "none", v => { schedule["second_swap_mode"] = v; UpdateConsultWarning(); MarkChanged(); }, 215, SecondSwapModeTip));
        body.Children.Add(swapRow);
        body.Children.Add(consultWarning);

        var revertRow = new WrapPanel { Orientation = Orientation.Horizontal };
        revertRow.Children.Add(LabeledSwitch(
            "随机强化事件自动撤回",
            (bool?)schedule["revert_random_upgrade"] == true,
            v =>
            {
                if (v) schedule["revert_random_upgrade"] = true;
                else schedule.Remove("revert_random_upgrade");
                MarkChanged();
            },
            RevertRandomUpgradeTip,
            "revert_random_upgrade"));
        revertRow.Children.Add(LabeledSwitch(
            "随机换卡事件自动撤回",
            (bool?)schedule["revert_random_change"] == true,
            v =>
            {
                if (v) schedule["revert_random_change"] = true;
                else schedule.Remove("revert_random_change");
                MarkChanged();
            },
            RevertRandomChangeTip,
            "revert_random_change"));
        body.Children.Add(revertRow);

        return SectionCard(body);
    }

    private Border BuildShopCard(JObject shop)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("相谈与中场定制商店", "「启用中场技能卡定制」仅控制是否执行中场技能卡定制，不影响下方回体、购饮、留饮与 P 点下限。"));

        var enabled = (bool?)shop["enabled"] ?? true;
        var topRow = new WrapPanel { Orientation = Orientation.Horizontal };
        topRow.Children.Add(LabeledSwitch("启用中场技能卡定制", enabled, v =>
        {
            shop["enabled"] = v;
            MarkChanged();
        }, "仅控制是否执行中场技能卡定制，不影响下方回体、购饮、留饮与 P 点下限。"));
        body.Children.Add(topRow);

        var switches = new WrapPanel { Orientation = Orientation.Horizontal };
        switches.Children.Add(LabeledSwitch("中场未满体力自动回体", (bool?)shop["interval_heal"] == true, v => { shop["interval_heal"] = v; MarkChanged(); }, "开启后，中场商店定制前与离店前只要体力未满且当前 P 点高于「回体保留 P 点数」，就会自动回满体力。"));
        switches.Children.Add(LabeledSwitch("相谈购买饮料", (bool?)shop["consult_buy_drink"] == true, v => { shop["consult_buy_drink"] = v; MarkChanged(); }, "开启后，在第 6 天「相谈」商店购买「饮料」页勾选了「购买」的饮料（需将「第 6 天行动」设为「相谈」，并受「买饮保留 P 点数」约束）。"));
        switches.Children.Add(LabeledSwitch("定制结束后购买饮料", (bool?)shop["custom_end_buy_drink"] == true, v => { shop["custom_end_buy_drink"] = v; MarkChanged(); }, "开启后，在本战 1 后的中场定制商店离店前购买「饮料」页勾选了「购买」的饮料（受「买饮保留 P 点数」与各饮料「二战前上限」约束）。"));
        switches.Children.Add(LabeledSwitch("饮料栏满按优先级留饮", (bool?)shop["keep_drink_by_priority"] == true, v => { shop["keep_drink_by_priority"] = v; MarkChanged(); }, "开启后，饮料栏满弹出舍弃弹窗时优先保留「饮料」页勾选了「保留」的饮料（若未勾选任何「保留」，则按「领取顺位」保留）。"));
        body.Children.Add(switches);

        var reserves = new WrapPanel { Orientation = Orientation.Horizontal };
        reserves.Children.Add(LabeledInt("回体保留 P 点数", (int?)shop["heal_reserve"] ?? 0, 0, 9999, 10, v => { shop["heal_reserve"] = v; MarkChanged(); }, "heal_reserve", HealReserveTip));
        reserves.Children.Add(LabeledInt("买饮保留 P 点数", (int?)shop["drink_reserve"] ?? 0, 0, 9999, 10, v => { shop["drink_reserve"] = v; MarkChanged(); }, "drink_reserve", DrinkReserveTip));
        body.Children.Add(reserves);

        return SectionCard(body);
    }

    private static StackPanel CardHeader(string title, string? hint = null)
    {
        var panel = new StackPanel
        {
            Orientation = Orientation.Horizontal,
            Spacing = 4,
            VerticalAlignment = VerticalAlignment.Center
        };
        panel.Children.Add(new TextBlock
        {
            Text = title,
            FontSize = 15,
            FontWeight = FontWeight.SemiBold,
            VerticalAlignment = VerticalAlignment.Center
        });
        if (!string.IsNullOrWhiteSpace(hint))
        {
            panel.Children.Add(new TooltipBlock
            {
                TooltipText = hint,
                VerticalAlignment = VerticalAlignment.Center
            });
        }
        return panel;
    }

    private static Border SectionCard(Control child) => new()
    {
        Child = child,
        Padding = new Thickness(14, 12),
        CornerRadius = new CornerRadius(10),
        BorderBrush = HifTheme.LineBrush,
        BorderThickness = new Thickness(1)
    };

    private static StackPanel LabeledCombo(string label, string[] labels, string[] values, string current, Action<string> onChanged, double width, string? tip = null)
    {
        var box = new ComboBox
        {
            ItemsSource = labels,
            SelectedIndex = Math.Max(0, Array.IndexOf(values, current)),
            Width = width
        };
        box.SelectionChanged += (_, _) =>
        {
            if (box.SelectedIndex >= 0 && box.SelectedIndex < values.Length)
                onChanged(values[box.SelectedIndex]);
        };
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 18, 6) };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(box);
        if (!string.IsNullOrEmpty(tip))
        {
            ToolTip.SetTip(panel, tip);
            ToolTip.SetTip(box, tip);
        }
        return panel;
    }

    private static StackPanel LabeledOptionCombo(string label, (string Value, string Label)[] options, string current, Action<string> onChanged, double width, string? tip = null) =>
        LabeledCombo(label, options.Select(o => o.Label).ToArray(), options.Select(o => o.Value).ToArray(), current, onChanged, width, tip);

    private static StackPanel LabeledSwitch(string label, bool value, Action<bool> onChanged, string? tip = null, string? name = null)
    {
        var toggle = new ToggleSwitch { IsChecked = value, Tag = label, VerticalAlignment = VerticalAlignment.Center };
        if (!string.IsNullOrEmpty(name)) toggle.Name = name;
        toggle.IsCheckedChanged += (_, _) => onChanged(toggle.IsChecked == true);
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 22, 6) };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(toggle);
        if (!string.IsNullOrEmpty(tip))
        {
            ToolTip.SetTip(panel, tip);
            ToolTip.SetTip(toggle, tip);
        }
        return panel;
    }

    private static StackPanel LabeledInt(string label, int value, int min, int max, int step, Action<int> onChanged, string name, string? tip = null)
    {
        var num = new NumericUpDown
        {
            Minimum = min,
            Maximum = max,
            Increment = step,
            FormatString = "0",
            Width = 115,
            Name = name,
            Value = Math.Clamp(value, min, max)
        };
        num.ValueChanged += (_, _) =>
        {
            if (num.Value is not { } v) return;
            var iv = Math.Clamp((int)Math.Round(v), min, max);
            if (iv != v) num.Value = iv;
            onChanged(iv);
        };
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 22, 6) };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(num);
        if (!string.IsNullOrEmpty(tip))
        {
            ToolTip.SetTip(panel, tip);
            ToolTip.SetTip(num, tip);
        }
        return panel;
    }
}
