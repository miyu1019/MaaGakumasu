using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.Layout;
using Avalonia.Media;
using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>「本战流程」页签：按职业编辑 strategy_v2.json 中 schedule 分区的全部 17 项日程、本战与商店配置。</summary>
public sealed class HifSchedulePanel : HifStrategyPanel
{
    private static readonly string[] Attrs = ["Vo", "Da", "Vi"];
    private static readonly string[] AttrLabels = ["Vo（ボーカル）", "Da（ダンス）", "Vi（ビジュアル）"];
    private static readonly string[] LessonCategories = ["好调", "集中", "不限"];
    private static readonly string[] LessonCategoryLabels = ["好调/好印象/強気", "集中/元気/全力", "不限"];
    private static readonly (string Value, string Label)[] Day3Options =
    [
        ("rest", "休息（回体）"),
        ("supply", "支给（领卡/道具）")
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
    private static readonly (string Value, string Label)[] Exam2FailOptions =
    [
        ("stop", "停止任务"),
        ("retry", "再挑战"),
        ("continue", "直接继续结算"),
        ("retry_then_continue", "再挑战，仍败则继续"),
        ("retry_then_stop", "再挑战，仍败则停止")
    ];
    private static readonly (string Value, string Label)[] RecallSwapOptions =
    [
        ("skip", "跳过回忆切换"),
        ("first", "仅首次切换"),
        ("always", "每次切换"),
        ("manual_first", "首次手动确认"),
        ("manual_every", "每次手动确认")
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
            _status.Text = $"{_profession}：本战流程配置已加载（strategy_v2.json）";
            LoggerHelper.UserAction("打开 HIF 本战流程面板", $"显示职业={_profession}", operation: "HifScheduleEditor");
        }
        catch (Exception error) when (error is IOException or JsonException or InvalidOperationException)
        {
            _status.Text = $"无法加载本战流程配置：{error.Message}";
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
        "按职业独立配置\n本页全部日程、本战与商店开关均归属当前所选职业，保存在 config/hif/strategy_v2.json 的 schedule 分区。\n\n" +
        "授业与 SP 训练\n分别指定第 1 次和第 2 次授业的属性（Vo/Da/Vi）与流派分类，并设置 SP 训练出现时的三维属性优先顺位。\n\n" +
        "第 3 / 第 6 天行动与休息日\n切换第 3 天（休息/支给）或第 6 天（休息/相谈）会自动同步休息日列表（rest_days）。\n\n" +
        "本战 1 分数线再挑战\n设为大于 0 的整数时，本战 1 低于该分数自动再挑战；设为 0 表示不设分数线。\n\n" +
        "本战 2 败退处理\n可选择停止任务、再挑战、继续结算，或再挑战失败后再继续/停止。\n\n" +
        "选拔回忆与二次换卡\n控制进入选拔回忆时的自动/手动切换行为，以及第二次授业换卡或相谈删卡策略。\n\n" +
        "相谈与中场定制商店\n「启用中场技能卡定制」仅控制中场技能卡定制队列；中场低体力回血、相谈/定制后买饮、饮料满槽按优先级留饮与兜底购买以及 P 点数保留下限均独立生效。";

    public override void ReloadFromStore()
    {
        if (!_loaded || _store == null) return;
        _save.IsEnabled = _store.IsSectionDirty("schedule");
        Render();
    }

    public override void OnStoreSaved(string? message = null)
    {
        base.OnStoreSaved(message);
        _status.Text = message ?? $"{_profession}：本战流程已保存，下次开始培育生效。";
    }

    protected override void SaveCore()
    {
        if (!_loaded || _store == null) return;
        try
        {
            _store.Save();
            _save.IsEnabled = false;
            _status.Text = $"{_profession}：本战流程已保存至 strategy_v2.json，下次开始培育生效。";
            LoggerHelper.UserAction("保存 HIF 本战流程配置", $"职业={_profession}", operation: "HifScheduleEditor");
        }
        catch (Exception error) when (error is IOException or UnauthorizedAccessException or JsonException or InvalidOperationException)
        {
            _status.Text = $"保存失败：{error.Message}";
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
        var useItems = schedule["use_items"] as JObject ?? (JObject)(schedule["use_items"] = new JObject { ["support_point"] = false, ["note"] = false });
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
        _content.Children.Add(BuildExamCard(schedule));
        _content.Children.Add(BuildItemsCard(useItems));
        _content.Children.Add(BuildShopCard(shop));
    }

    private Border BuildLessonCard(JObject schedule)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("授业与 SP 训练", "设置两次授业的属性/流派方向，以及 SP 训练的三维优先顺位。"));

        var lessonWrap = new WrapPanel { Orientation = Orientation.Horizontal };
        lessonWrap.Children.Add(LabeledCombo("授业 1 属性", AttrLabels, Attrs, (string?)schedule["lesson1_attr"] ?? "Vo", v => { schedule["lesson1_attr"] = v; MarkChanged(); }, 155));
        lessonWrap.Children.Add(LabeledCombo("授业 1 分类", LessonCategoryLabels, LessonCategories, (string?)schedule["lesson1_category"] ?? "好调", v => { schedule["lesson1_category"] = v; MarkChanged(); }, 165));
        lessonWrap.Children.Add(LabeledCombo("授业 2 属性", AttrLabels, Attrs, (string?)schedule["lesson2_attr"] ?? "Vo", v => { schedule["lesson2_attr"] = v; MarkChanged(); }, 155));
        lessonWrap.Children.Add(LabeledCombo("授业 2 分类", LessonCategoryLabels, LessonCategories, (string?)schedule["lesson2_category"] ?? "好调", v => { schedule["lesson2_category"] = v; MarkChanged(); }, 165));
        body.Children.Add(lessonWrap);

        // SP 顺位：3 槽排列，选择任一槽时自动与原持有该属性的槽互换，始终保持合法排列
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
        body.Children.Add(CardHeader("日程行动、重抽与二次换卡", "控制第 3/6 天行动（自动同步休息日）、老师事件、卡池再抽选及二次换卡方式。"));

        var day3 = (string?)schedule["day3_action"] ?? "rest";
        var day6 = (string?)schedule["day6_action"] ?? "rest";
        var restSummary = new TextBlock { FontSize = 12, Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 0, 6) };

        void SyncRestDays()
        {
            var days = (schedule["rest_days"] as JArray)?.Where(t => HifStrategyV2Store.IsInt(t, out _)).Select(t => (int)t!).Where(d => d is >= 1 and <= 6 && d != 3 && d != 6).Distinct().ToList() ?? [];
            if ((string?)schedule["day3_action"] == "rest") days.Add(3);
            if ((string?)schedule["day6_action"] == "rest") days.Add(6);
            days.Sort();
            schedule["rest_days"] = new JArray(days);
            restSummary.Text = days.Count == 0 ? "当前休息日：无" : $"当前休息日：第 {string.Join("、", days)} 天";
        }
        SyncRestDays();

        var dayRow = new WrapPanel { Orientation = Orientation.Horizontal };
        dayRow.Children.Add(LabeledOptionCombo("第 3 天行动", Day3Options, day3, v => { schedule["day3_action"] = v; SyncRestDays(); MarkChanged(); }, 185));
        dayRow.Children.Add(LabeledOptionCombo("第 6 天行动", Day6Options, day6, v => { schedule["day6_action"] = v; SyncRestDays(); MarkChanged(); }, 205));
        dayRow.Children.Add(restSummary);
        body.Children.Add(dayRow);

        var toggles = new WrapPanel { Orientation = Orientation.Horizontal };
        toggles.Children.Add(LabeledSwitch("老师事件", (bool?)schedule["teacher_event"] == true, v => { schedule["teacher_event"] = v; MarkChanged(); }, "遇到老师事件时优先参与"));
        toggles.Children.Add(LabeledSwitch("授业再抽选", (bool?)schedule["lesson_redraw"] == true, v => { schedule["lesson_redraw"] = v; MarkChanged(); }, "授业选卡未命中优先获取卡时尝试再抽选"));
        toggles.Children.Add(LabeledSwitch("支给再抽选", (bool?)schedule["supply_redraw"] == true, v => { schedule["supply_redraw"] = v; MarkChanged(); }, "支给领卡未命中优先获取卡时尝试再抽选"));
        body.Children.Add(toggles);

        var swapRow = new WrapPanel { Orientation = Orientation.Horizontal };
        swapRow.Children.Add(LabeledOptionCombo("二次换卡模式", SecondSwapOptions, (string?)schedule["second_swap_mode"] ?? "none", v => { schedule["second_swap_mode"] = v; MarkChanged(); }, 215));
        body.Children.Add(swapRow);

        return SectionCard(body);
    }

    private Border BuildExamCard(JObject schedule)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("本战与选拔回忆", "配置本战 1 分数线再挑战门槛、本战 2 败退策略及选拔回忆切换模式。"));

        var wrap = new WrapPanel { Orientation = Orientation.Horizontal };

        var thrPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 20, 6) };
        thrPanel.Children.Add(new TextBlock { Text = "本战 1 再挑战分数线", VerticalAlignment = VerticalAlignment.Center });
        var thr = new NumericUpDown
        {
            Minimum = 0,
            Maximum = 9999999,
            Increment = 1000,
            FormatString = "0",
            Width = 140,
            Name = "exam1_retry_threshold",
            Value = Math.Max(0, (int?)schedule["exam1_retry_threshold"] ?? 0)
        };
        ToolTip.SetTip(thr, "本战 1 低于该分数时自动再挑战；0 表示不设分数线。");
        thr.ValueChanged += (_, _) =>
        {
            if (thr.Value is not { } v) return;
            var iv = Math.Max(0, (int)Math.Round(v));
            if (iv != v) thr.Value = iv;
            schedule["exam1_retry_threshold"] = iv;
            MarkChanged();
        };
        thrPanel.Children.Add(thr);
        thrPanel.Children.Add(new TextBlock { Text = "（0 为不限）", FontSize = 12, Opacity = HifTheme.SecondaryOpacity, VerticalAlignment = VerticalAlignment.Center });
        wrap.Children.Add(thrPanel);

        wrap.Children.Add(LabeledOptionCombo("本战 2 败退处理", Exam2FailOptions, (string?)schedule["exam2_fail_policy"] ?? "stop", v => { schedule["exam2_fail_policy"] = v; MarkChanged(); }, 205));
        wrap.Children.Add(LabeledOptionCombo("选拔回忆切换", RecallSwapOptions, (string?)schedule["recall_swap_mode"] ?? "skip", v => { schedule["recall_swap_mode"] = v; MarkChanged(); }, 175));
        body.Children.Add(wrap);

        return SectionCard(body);
    }

    private Border BuildItemsCard(JObject useItems)
    {
        var body = new StackPanel { Spacing = 8 };
        body.Children.Add(CardHeader("携带培育道具", "开局自动勾选携带的支援点数与笔记道具。"));
        var wrap = new WrapPanel { Orientation = Orientation.Horizontal };
        wrap.Children.Add(LabeledSwitch("支援点数道具 (support_point)", (bool?)useItems["support_point"] == true, v => { useItems["support_point"] = v; MarkChanged(); }));
        wrap.Children.Add(LabeledSwitch("笔记道具 (note)", (bool?)useItems["note"] == true, v => { useItems["note"] = v; MarkChanged(); }));
        body.Children.Add(wrap);
        return SectionCard(body);
    }

    private Border BuildShopCard(JObject shop)
    {
        var body = new StackPanel { Spacing = 10 };
        body.Children.Add(CardHeader("相谈与中场定制商店", "「启用中场技能卡定制」仅控制中场定制队列；回血、相谈/定制后买饮与满槽留饮均独立生效。"));

        var enabled = (bool?)shop["enabled"] ?? true;
        var topRow = new WrapPanel { Orientation = Orientation.Horizontal };
        topRow.Children.Add(LabeledSwitch("启用中场技能卡定制", enabled, v =>
        {
            shop["enabled"] = v;
            MarkChanged();
        }, "仅控制中场技能卡定制队列；不影响下方回血、相谈/定制后买饮与满槽留饮。"));
        body.Children.Add(topRow);

        var switches = new WrapPanel { Orientation = Orientation.Horizontal };
        switches.Children.Add(LabeledSwitch("中场低体力回血", (bool?)shop["interval_heal"] == true, v => { shop["interval_heal"] = v; MarkChanged(); }));
        switches.Children.Add(LabeledSwitch("相谈购买饮料", (bool?)shop["consult_buy_drink"] == true, v => { shop["consult_buy_drink"] = v; MarkChanged(); }));
        switches.Children.Add(LabeledSwitch("定制结束后购买饮料", (bool?)shop["custom_end_buy_drink"] == true, v => { shop["custom_end_buy_drink"] = v; MarkChanged(); }));
        switches.Children.Add(LabeledSwitch("饮料满槽按优先级留饮", (bool?)shop["keep_drink_by_priority"] == true, v => { shop["keep_drink_by_priority"] = v; MarkChanged(); }));
        switches.Children.Add(LabeledSwitch("买饮兜底购买", (bool?)shop["drink_fallback_buy"] == true, v => { shop["drink_fallback_buy"] = v; MarkChanged(); }, "未命中优先购买清单时仍尝试兜底买饮"));
        body.Children.Add(switches);

        var reserves = new WrapPanel { Orientation = Orientation.Horizontal };
        reserves.Children.Add(LabeledInt("回血保留 P 点数", (int?)shop["heal_reserve"] ?? 0, 0, 9999, 10, v => { shop["heal_reserve"] = v; MarkChanged(); }, "heal_reserve"));
        reserves.Children.Add(LabeledInt("买饮保留 P 点数", (int?)shop["drink_reserve"] ?? 0, 0, 9999, 10, v => { shop["drink_reserve"] = v; MarkChanged(); }, "drink_reserve"));
        body.Children.Add(reserves);

        return SectionCard(body);
    }

    private static StackPanel CardHeader(string title, string hint)
    {
        var panel = new StackPanel { Spacing = 2 };
        panel.Children.Add(new TextBlock { Text = title, FontSize = 15, FontWeight = FontWeight.SemiBold });
        panel.Children.Add(new TextBlock { Text = hint, FontSize = 12, Opacity = HifTheme.SecondaryOpacity, TextWrapping = TextWrapping.Wrap });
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

    private static StackPanel LabeledCombo(string label, string[] labels, string[] values, string current, Action<string> onChanged, double width)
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
        return panel;
    }

    private static StackPanel LabeledOptionCombo(string label, (string Value, string Label)[] options, string current, Action<string> onChanged, double width) =>
        LabeledCombo(label, options.Select(o => o.Label).ToArray(), options.Select(o => o.Value).ToArray(), current, onChanged, width);

    private static StackPanel LabeledSwitch(string label, bool value, Action<bool> onChanged, string? tip = null)
    {
        var toggle = new ToggleSwitch { IsChecked = value, Tag = label, VerticalAlignment = VerticalAlignment.Center };
        toggle.IsCheckedChanged += (_, _) => onChanged(toggle.IsChecked == true);
        var panel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 8, Margin = new Thickness(0, 0, 22, 6) };
        panel.Children.Add(new TextBlock { Text = label, VerticalAlignment = VerticalAlignment.Center });
        panel.Children.Add(toggle);
        if (!string.IsNullOrEmpty(tip)) ToolTip.SetTip(panel, tip);
        return panel;
    }

    private static StackPanel LabeledInt(string label, int value, int min, int max, int step, Action<int> onChanged, string name)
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
        return panel;
    }
}
