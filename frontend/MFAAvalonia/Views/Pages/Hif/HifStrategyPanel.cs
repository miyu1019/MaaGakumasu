using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

public enum HifLibraryTarget
{
    Priority,
    Acquisition,
    SwapOut
}

public sealed record HifLibraryCard(int Id, string Name, string Rarity, string Plan, string Type, string Source, bool PriorityOnly);

public abstract class HifStrategyPanel : UserControl
{
    public static readonly string[] Professions = HifStrategyV2Store.Professions;

    public string Title { get; protected set; } = "";

    public event EventHandler? UnsavedChanged;

    protected abstract Button SaveButton { get; }

    protected abstract void SaveCore();

    public abstract string Profession { get; set; }

    public virtual string HelpText => "";

    public IReadOnlyList<string> Incompatible => Array.Empty<string>();

    public event Action<HifLibraryTarget>? LibraryRequested;

    protected bool RequestLibrary(HifLibraryTarget target)
    {
        if (LibraryRequested == null) return false;
        LibraryRequested(target);
        return true;
    }

    protected Button LibraryButton(HifLibraryTarget target)
    {
        var button = new Button
        {
            Content = "打开卡库添加",
            Classes = { "Flat" },
            HorizontalAlignment = HorizontalAlignment.Left,
            Margin = new Thickness(8, 0)
        };
        button.Click += (_, _) => RequestLibrary(target);
        return button;
    }

    public bool HasUnsavedChanges => SaveButton.IsEnabled;

    public bool TrySave()
    {
        if (HasUnsavedChanges) SaveCore();
        return !HasUnsavedChanges;
    }

    public virtual void OnStoreSaved(string? message = null)
    {
        SaveButton.IsEnabled = false;
    }

    public virtual void ReloadFromStore()
    {
    }

    protected Window OwnerWindow => TopLevel.GetTopLevel(this) as Window ?? Instances.RootView;

    protected HifStrategyPanel()
    {
        // 子类字段初始化先于基类构造，SaveButton 此时已存在。
        SaveButton.Classes.Add("Flat");
        SaveButton.PropertyChanged += (_, e) =>
        {
            if (e.Property == IsEnabledProperty) UnsavedChanged?.Invoke(this, EventArgs.Empty);
        };
    }

    protected static Grid Footer(TextBlock status, Button save)
    {
        var footer = new Grid { Margin = new Thickness(0, 12, 0, 0) };
        status.TextWrapping = TextWrapping.Wrap;
        status.VerticalAlignment = VerticalAlignment.Center;
        status.Opacity = HifTheme.SecondaryOpacity;
        footer.Children.Add(status);
        return footer;
    }
}

public sealed class HifHudConditionEditor : UserControl
{
    public sealed record MetricSpec(string Key, string Label, string Kind, string Unit = "");

    private static readonly MetricSpec[] AllMetrics =
    [
        new("remaining_turns", "剩余回合", "int", "回合"),
        new("remaining_card_uses", "技能卡使用次数", "int", "次"),
        new("hand_card_count", "手牌张数", "int", "张"),
        new("additional_card_uses", "技能卡使用数追加", "int", "次"),
        new("double_card_effect", "技能卡追加发动", "int", "次"),
        new("turns_until_last_main_attr", "距末次主属性回合", "int", "回合"),
        new("is_final_attr_turn", "是否与末回合同属性", "bool"),
        new("stamina_pct", "体力百分比", "pct", "%"),
        new("stamina", "当前体力", "int"),
        new("stamina_max", "体力上限", "int"),
        new("genki", "元气", "int"),
        new("multiplier_pct", "当前得分倍率", "int", "%"),
        new("attribute", "当前回合属性 (Vo/Da/Vi)", "enum"),
        new("extra_turn", "剩余追加回合 (+N)", "int", "回合"),
        new("full_power", "全力值", "int"),
        new("pointer_state", "指针状态", "enum"),
        new("buff:good_condition", "左侧状态 · 好调", "buff"),
        new("buff:great_condition", "左侧状态 · 绝好调", "buff"),
        new("buff:concentration", "左侧状态 · 集中", "buff"),
        new("buff:good_impression", "左侧状态 · 好印象", "buff"),
        new("buff:enthusiasm", "左侧状态 · 干劲（やる気）", "buff"),
        new("buff:enthusiastic", "左侧状态 · 热意", "buff")
    ];

    private static readonly Dictionary<string, MetricSpec> MetricByKey =
        AllMetrics.ToDictionary(m => m.Key, StringComparer.Ordinal);

    private static readonly (string Op, string Label)[] FixedNumericOps =
    [
        ("<=", "≤"),
        (">=", "≥"),
        ("==", "="),
        ("!=", "≠"),
        ("<", "<"),
        (">", ">")
    ];

    // 左侧 Buff 仅暴露 Fail-Safe 正向运算符且阈值 >= 1，杜绝 ==0 / !=0 / <=0 / <1 / >=0。
    private static readonly (string Op, string Label)[] BuffFailSafeOps =
    [
        (">=", "≥（不少于）"),
        (">", ">（大于）"),
        ("==", "=（等于）")
    ];

    private static readonly (string Op, string Label)[] BuffLegacyExtraOps =
    [
        ("<=", "≤（不高于）"),
        ("<", "<（低于）"),
        ("!=", "≠（不等于）")
    ];

    private static readonly (string Op, string Label)[] EnumOps =
    [
        ("==", "等于"),
        ("!=", "不等于"),
        ("in", "属于其一"),
        ("not_in", "均不属于")
    ];

    private static readonly (string Op, string Label)[] BoolOps =
    [
        ("==", "等于"),
        ("!=", "不等于")
    ];

    private static readonly (bool Value, string Label)[] BoolValues =
    [
        (true, "是"),
        (false, "否")
    ];

    private static readonly (string Value, string Label)[] AttributeValues =
    [
        ("vocal", "Vo（ボーカル）"),
        ("dance", "Da（ダンス）"),
        ("visual", "Vi（ビジュアル）")
    ];

    private static readonly (string Value, string Label)[] PointerStateValues =
    [
        ("full_power", "全力"),
        ("strong", "強気"),
        ("preserve", "温存")
    ];

    private readonly JArray _conditions;
    private readonly Func<string> _professionProvider;
    private readonly Action _onChanged;
    private readonly string _emptyHint;
    private readonly StackPanel _rows = new() { Spacing = 6 };
    private readonly TextBlock _failSafeNote = new()
    {
        Text = "安全保护：左侧状态不支持直接判断「为 0 / 不存在」；导入的低值比较（≤ / < / ≠ / > 0）仅在识别到该状态或左侧状态栏完整显示时生效，状态栏被折叠截断且未识别到时视为不满足。",
        FontSize = 11,
        Opacity = HifTheme.SecondaryOpacity,
        TextWrapping = TextWrapping.Wrap,
        IsVisible = false
    };
    private readonly TextBlock _iconStatusNote = new()
    {
        Text = "警告：「技能卡使用数追加 / 追加发动」仅在界面出现对应状态图标时可读到数值（≥ 1），未生效时不会读作 0；当前配置（= 0 / ≤ 0 / < 1）永远不会触发，请改为 ≥ 1 等正向判断。",
        FontSize = 11,
        Opacity = HifTheme.SecondaryOpacity,
        TextWrapping = TextWrapping.Wrap,
        IsVisible = false
    };

    public HifHudConditionEditor(
        JArray conditions,
        Func<string> professionProvider,
        Action onChanged,
        string emptyHint = "无条件（随时生效）。")
    {
        _conditions = conditions;
        _professionProvider = professionProvider;
        _onChanged = onChanged;
        _emptyHint = emptyHint;

        var root = new StackPanel { Spacing = 6 };
        root.Children.Add(_rows);

        var add = new Button
        {
            Content = "＋ 添加战斗条件",
            Classes = { "Basic" },
            Padding = new Thickness(10, 3),
            MinHeight = 0,
            HorizontalAlignment = HorizontalAlignment.Left
        };
        add.Click += (_, _) =>
        {
            _conditions.Add(new JObject
            {
                ["metric"] = "remaining_turns",
                ["op"] = "<=",
                ["value"] = 4
            });
            _onChanged();
            Render();
        };
        root.Children.Add(add);
        root.Children.Add(_failSafeNote);
        root.Children.Add(_iconStatusNote);
        Content = root;
        Render();
    }

    public void Refresh() => Render();

    public static List<MetricSpec> MetricsForProfession(string profession, string? includeKey = null)
    {
        var keys = new List<string>
        {
            "remaining_turns",
            "remaining_card_uses",
            "hand_card_count",
            "additional_card_uses",
            "double_card_effect",
            "turns_until_last_main_attr",
            "is_final_attr_turn",
            "stamina_pct",
            "stamina",
            "stamina_max",
            "genki",
            "multiplier_pct",
            "attribute",
            "extra_turn"
        };
        switch (profession)
        {
            case "好调":
                keys.AddRange(["buff:good_condition", "buff:great_condition", "buff:concentration"]);
                break;
            case "集中":
                keys.AddRange(["buff:concentration", "buff:good_condition", "buff:great_condition"]);
                break;
            case "好印象":
                keys.AddRange(["buff:good_impression", "buff:enthusiasm"]);
                break;
            case "元気":
                keys.AddRange(["buff:enthusiasm", "buff:good_impression"]);
                break;
            case "全力":
                keys.AddRange(["full_power", "pointer_state", "buff:enthusiastic", "buff:concentration", "buff:good_condition"]);
                break;
            case "強気":
                keys.AddRange(["full_power", "pointer_state", "buff:enthusiastic", "buff:concentration", "buff:good_condition"]);
                break;
        }
        if (!string.IsNullOrEmpty(includeKey) && MetricByKey.ContainsKey(includeKey) && !keys.Contains(includeKey))
            keys.Add(includeKey);
        return keys.Select(k => MetricByKey[k]).ToList();
    }

    public static string Summarize(JToken? token)
    {
        if (token is not JArray arr || arr.Count == 0) return "无条件";
        var parts = new List<string>();
        foreach (var cond in arr.OfType<JObject>())
        {
            var metric = (string?)cond["metric"] ?? "";
            var op = (string?)cond["op"] ?? "";
            var label = MetricByKey.TryGetValue(metric, out var spec) ? spec.Label : metric;
            var opText = op switch
            {
                "<=" => "≤",
                ">=" => "≥",
                "==" => "=",
                "!=" => "≠",
                "in" => "属于",
                "not_in" => "不属于",
                _ => op
            };
            string valText;
            if (metric is "attribute" or "pointer_state")
            {
                var lookup = metric == "attribute" ? AttributeValues : PointerStateValues;
                string MapEnum(string raw) => lookup.FirstOrDefault(x => x.Value == raw).Label ?? raw;
                valText = cond["value"] is JArray list
                    ? string.Join("/", list.Values<string>().Where(v => v != null).Select(v => MapEnum(v!)))
                    : MapEnum((string?)cond["value"] ?? "");
            }
            else if (spec?.Kind == "bool" || cond["value"]?.Type == JTokenType.Boolean)
            {
                valText = cond["value"]?.Type == JTokenType.Boolean && !(bool)cond["value"]! ? "否" : "是";
            }
            else
            {
                var unit = spec?.Unit ?? "";
                valText = (cond["value"]?.ToString() ?? "") + unit;
            }
            parts.Add($"{label} {opText} {valText}");
        }
        return string.Join(" 且 ", parts);
    }

    private static (string Value, string Label)[] EnumChoices(string metric) =>
        metric == "attribute" ? AttributeValues : PointerStateValues;

    private static int BuffSafeMinimum(string op) => op switch
    {
        "<" => 2,
        ">" => 1, // UI 下拉层面对 buff:* 统一约束阈值 >= 1
        _ => 1
    };

    private static bool IsIconOnlyStatusMetric(string metric) =>
        metric is "additional_card_uses" or "double_card_effect";

    private static int IconOnlySafeMinimum(string op) => op == "<" ? 2 : 1;

    private static bool IsNeverTriggerIconZero(string op, int value) =>
        (op == "==" && value <= 0) || (op == "<=" && value <= 0) || (op == "<" && value <= 1);

    private static JObject SanitizeCondition(JObject cond, string metric)
    {
        cond["metric"] = metric;
        var spec = MetricByKey.GetValueOrDefault(metric) ?? AllMetrics[0];
        var currentOp = (string?)cond["op"] ?? "";

        if (spec.Kind == "enum")
        {
            var choices = EnumChoices(metric);
            var validSet = choices.Select(c => c.Value).ToHashSet(StringComparer.Ordinal);
            if (!HifStrategyV2Store.EnumOps.Contains(currentOp))
                currentOp = "==";
            cond["op"] = currentOp;
            if (currentOp is "in" or "not_in")
            {
                var existing = (cond["value"] as JArray)?.Values<string>().Where(v => v != null && validSet.Contains(v!)).Select(v => v!).Distinct().ToList() ?? [];
                if (existing.Count == 0 && cond["value"]?.Type == JTokenType.String && validSet.Contains((string)cond["value"]!))
                    existing.Add((string)cond["value"]!);
                if (existing.Count == 0) existing.Add(choices[0].Value);
                cond["value"] = new JArray(existing);
            }
            else
            {
                var val = cond["value"]?.Type == JTokenType.String && validSet.Contains((string)cond["value"]!)
                    ? (string)cond["value"]!
                    : (cond["value"] as JArray)?.Values<string>().FirstOrDefault(v => v != null && validSet.Contains(v!)) ?? choices[0].Value;
                cond["value"] = val;
            }
            return cond;
        }

        if (spec.Kind == "bool")
        {
            if (!HifStrategyV2Store.BoolOps.Contains(currentOp))
                currentOp = "==";
            cond["op"] = currentOp;
            cond["value"] = cond["value"]?.Type == JTokenType.Boolean ? (bool)cond["value"]! : true;
            return cond;
        }

        if (spec.Kind == "buff")
        {
            if (currentOp is not (">=" or ">" or "==" or "<=" or "<" or "!="))
                currentOp = ">=";
            cond["op"] = currentOp;
            var min = currentOp == ">" ? 1 : BuffSafeMinimum(currentOp);
            var iv = HifStrategyV2Store.IsInt(cond["value"], out var parsed) ? parsed : min;
            if (currentOp == ">" && iv == 0)
            {
                // 保留从外部导入的合法 "> 0"，否则约束为 >= 1
                cond["value"] = 0;
            }
            else
            {
                cond["value"] = Math.Max(min, iv);
            }
            return cond;
        }

        if (!HifStrategyV2Store.NumericOps.Contains(currentOp))
            currentOp = metric is "remaining_turns" or "turns_until_last_main_attr" or "hand_card_count" ? "<=" : ">=";
        cond["op"] = currentOp;
        if (spec.Kind == "pct")
        {
            var num = HifStrategyV2Store.IsFiniteNumber(cond["value"], out var parsed) ? parsed : 50.0;
            cond["value"] = Math.Clamp(Math.Round(num, 1), 0.0, 100.0);
        }
        else
        {
            var defaultVal = metric switch
            {
                "multiplier_pct" => 150,
                "hand_card_count" => 4,
                _ => 1
            };
            var iv = HifStrategyV2Store.IsInt(cond["value"], out var parsed) ? parsed : defaultVal;
            cond["value"] = Math.Max(0, iv);
        }
        return cond;
    }

    private static string? MetricTooltip(MetricSpec spec)
    {
        if (spec.Kind == "buff")
            return "安全保护：左侧状态不支持判断「为 0 / 不存在」，阈值至少为 1；未识别到该状态时视为不满足。";
        return spec.Key switch
        {
            "remaining_card_uses" => "当前回合剩余可使用的技能卡次数，普通回合为 1，有技能卡使用数追加时 ≥ 2。",
            "hand_card_count" => "当前手牌总张数（含不可打出的技能卡与烦恼卡）；满 5 张手牌无法通过饮料或效果将技能卡加入手牌。",
            "additional_card_uses" => "当前生效的技能卡使用数追加次数。仅在界面出现对应状态图标时可读到数值（≥ 1）；未生效或未识别到图标时视为不满足，请勿用于判断 = 0 / ≤ 0。",
            "double_card_effect" => "当前生效的技能卡追加发动次数。仅在界面出现对应状态图标时可读到数值（≥ 1）；未生效或未识别到图标时视为不满足，请勿用于判断 = 0 / ≤ 0。",
            "turns_until_last_main_attr" => "距离本场最后一次主属性回合还剩几回合（0 表示当前即为最后一次；已计入剩余追加回合 +N）。",
            "is_final_attr_turn" => "当前回合属性是否与本场最后一回合相同（整场所有该属性回合均为「是」；若需限定最后一次，请配合「距末次主属性回合 = 0」）。",
            "stamina_max" or "stamina_pct" => "体力上限在进入本战前自动读取；中途续跑直接进战而未读到上限时，体力上限/百分比条件默认视为不满足。",
            "genki" => "当前元气护盾值（区别于左侧状态「干劲（やる気）」）。",
            "extra_turn" => "当前剩余的追加回合数（回合数上方显示的 +N）。",
            "pointer_state" => "仅全力 / 強気职业有效：当前指针状态（全力 / 強気 / 温存）。",
            _ => null
        };
    }

    private void RefreshNotes()
    {
        var hasLowBuffOp = false;
        var hasNeverTriggerIconZero = false;

        foreach (var cond in _conditions.OfType<JObject>())
        {
            var metricKey = (string?)cond["metric"] ?? "remaining_turns";
            if (!MetricByKey.TryGetValue(metricKey, out var spec)) continue;
            var op = (string?)cond["op"] ?? "";
            if (spec.Kind == "buff"
                && (op is "<=" or "<" or "!="
                    || (op == ">" && HifStrategyV2Store.IsInt(cond["value"], out var buffVal) && buffVal == 0)))
            {
                hasLowBuffOp = true;
            }
            if (IsIconOnlyStatusMetric(metricKey)
                && HifStrategyV2Store.IsInt(cond["value"], out var iconVal)
                && IsNeverTriggerIconZero(op, iconVal))
            {
                hasNeverTriggerIconZero = true;
            }
        }

        _failSafeNote.IsVisible = hasLowBuffOp;
        _iconStatusNote.IsVisible = hasNeverTriggerIconZero;
    }

    private void Render()
    {
        _rows.Children.Clear();
        var profession = _professionProvider();

        if (_conditions.Count == 0)
        {
            _rows.Children.Add(new TextBlock
            {
                Text = _emptyHint,
                FontSize = 12,
                Opacity = HifTheme.SecondaryOpacity,
                TextWrapping = TextWrapping.Wrap
            });
            _failSafeNote.IsVisible = false;
            _iconStatusNote.IsVisible = false;
            return;
        }

        for (var i = 0; i < _conditions.Count; i++)
        {
            if (_conditions[i] is not JObject cond) continue;
            var rowIndex = i;
            var metricKey = (string?)cond["metric"] ?? "remaining_turns";
            if (!MetricByKey.ContainsKey(metricKey)) metricKey = "remaining_turns";
            SanitizeCondition(cond, metricKey);
            var spec = MetricByKey[metricKey];

            var line = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };

            var metrics = MetricsForProfession(profession, metricKey);
            var metricTip = MetricTooltip(spec);
            var metricBox = new ComboBox
            {
                ItemsSource = metrics.Select(m => m.Label).ToList(),
                SelectedIndex = metrics.FindIndex(m => m.Key == metricKey),
                Width = 192,
                Margin = metricTip == null ? new Thickness(0, 0, 6, 4) : default,
                VerticalAlignment = VerticalAlignment.Center
            };
            if (metricTip != null)
                ToolTip.SetTip(metricBox, metricTip);
            metricBox.SelectionChanged += (_, _) =>
            {
                if (metricBox.SelectedIndex < 0 || metricBox.SelectedIndex >= metrics.Count) return;
                var nextMetric = metrics[metricBox.SelectedIndex].Key;
                if (nextMetric == (string?)cond["metric"]) return;
                // 切到 buff:* 时默认强制重置为 Fail-Safe 正向 ">= 1"
                if (MetricByKey[nextMetric].Kind == "buff")
                {
                    cond["metric"] = nextMetric;
                    cond["op"] = ">=";
                    cond["value"] = 1;
                }
                else
                {
                    var nextKind = MetricByKey[nextMetric].Kind;
                    cond["op"] = nextKind is "enum" or "bool"
                        ? "=="
                        : (nextMetric is "remaining_turns" or "turns_until_last_main_attr" or "hand_card_count" ? "<=" : ">=");
                    cond.Remove("value");
                    SanitizeCondition(cond, nextMetric);
                }
                _onChanged();
                Render();
            };
            if (metricTip != null)
            {
                var metricGroup = new StackPanel
                {
                    Orientation = Orientation.Horizontal,
                    Spacing = 4,
                    Margin = new Thickness(0, 0, 6, 4),
                    VerticalAlignment = VerticalAlignment.Center
                };
                metricGroup.Children.Add(metricBox);
                metricGroup.Children.Add(new TooltipBlock
                {
                    TooltipText = metricTip,
                    VerticalAlignment = VerticalAlignment.Center
                });
                line.Children.Add(metricGroup);
            }
            else
            {
                line.Children.Add(metricBox);
            }

            var opChoices = spec.Kind switch
            {
                "enum" => EnumOps.ToList(),
                "bool" => BoolOps.ToList(),
                "buff" => BuildBuffOpsForRow((string?)cond["op"] ?? ">="),
                _ => FixedNumericOps.ToList()
            };
            var currentOp = (string?)cond["op"] ?? opChoices[0].Op;
            var opIndex = opChoices.FindIndex(x => x.Op == currentOp);
            if (opIndex < 0) opIndex = 0;

            var opBox = new ComboBox
            {
                ItemsSource = opChoices.Select(x => x.Label).ToList(),
                SelectedIndex = opIndex,
                Width = spec.Kind == "buff" ? 136 : spec.Kind is "enum" or "bool" ? 104 : 76,
                Margin = new Thickness(0, 0, 6, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            opBox.SelectionChanged += (_, _) =>
            {
                if (opBox.SelectedIndex < 0 || opBox.SelectedIndex >= opChoices.Count) return;
                var nextOp = opChoices[opBox.SelectedIndex].Op;
                if (nextOp == (string?)cond["op"]) return;
                cond["op"] = nextOp;
                if (spec.Kind == "buff")
                {
                    var min = BuffSafeMinimum(nextOp);
                    var cur = HifStrategyV2Store.IsInt(cond["value"], out var v) ? v : min;
                    cond["value"] = Math.Max(min, cur);
                }
                else if (IsIconOnlyStatusMetric(metricKey))
                {
                    var min = IconOnlySafeMinimum(nextOp);
                    var cur = HifStrategyV2Store.IsInt(cond["value"], out var v) ? v : min;
                    cond["value"] = Math.Max(min, cur);
                }
                else
                {
                    SanitizeCondition(cond, metricKey);
                }
                _onChanged();
                Render();
            };
            line.Children.Add(opBox);

            if (spec.Kind == "enum")
            {
                var choices = EnumChoices(metricKey);
                if (currentOp is "in" or "not_in")
                {
                    var selectedSet = (cond["value"] as JArray)?.Values<string>().Where(v => v != null).Select(v => v!).ToHashSet(StringComparer.Ordinal)
                        ?? new HashSet<string>(StringComparer.Ordinal) { choices[0].Value };
                    var checksPanel = new StackPanel { Orientation = Orientation.Horizontal, Spacing = 6, Margin = new Thickness(0, 0, 6, 4), VerticalAlignment = VerticalAlignment.Center };
                    foreach (var choice in choices)
                    {
                        var cb = new CheckBox { Content = choice.Label, IsChecked = selectedSet.Contains(choice.Value) };
                        cb.IsCheckedChanged += (_, _) =>
                        {
                            var checkedNow = cb.IsChecked == true;
                            if (checkedNow) selectedSet.Add(choice.Value);
                            else if (selectedSet.Count > 1) selectedSet.Remove(choice.Value);
                            else
                            {
                                cb.IsChecked = true;
                                return;
                            }
                            cond["value"] = new JArray(choices.Where(c => selectedSet.Contains(c.Value)).Select(c => c.Value));
                            _onChanged();
                        };
                        checksPanel.Children.Add(cb);
                    }
                    line.Children.Add(checksPanel);
                }
                else
                {
                    var curVal = (string?)cond["value"] ?? choices[0].Value;
                    var valBox = new ComboBox
                    {
                        ItemsSource = choices.Select(c => c.Label).ToList(),
                        SelectedIndex = Math.Max(0, Array.FindIndex(choices, c => c.Value == curVal)),
                        Width = 148,
                        Margin = new Thickness(0, 0, 6, 4),
                        VerticalAlignment = VerticalAlignment.Center
                    };
                    valBox.SelectionChanged += (_, _) =>
                    {
                        if (valBox.SelectedIndex < 0 || valBox.SelectedIndex >= choices.Length) return;
                        cond["value"] = choices[valBox.SelectedIndex].Value;
                        _onChanged();
                    };
                    line.Children.Add(valBox);
                }
            }
            else if (spec.Kind == "bool")
            {
                var curBool = cond["value"]?.Type != JTokenType.Boolean || (bool)cond["value"]!;
                var valBox = new ComboBox
                {
                    ItemsSource = BoolValues.Select(v => v.Label).ToList(),
                    SelectedIndex = curBool ? 0 : 1,
                    Width = 84,
                    Margin = new Thickness(0, 0, 6, 4),
                    VerticalAlignment = VerticalAlignment.Center
                };
                valBox.SelectionChanged += (_, _) =>
                {
                    if (valBox.SelectedIndex < 0 || valBox.SelectedIndex >= BoolValues.Length) return;
                    cond["value"] = BoolValues[valBox.SelectedIndex].Value;
                    _onChanged();
                };
                line.Children.Add(valBox);
            }
            else if (spec.Kind == "pct")
            {
                var numVal = HifStrategyV2Store.IsFiniteNumber(cond["value"], out var parsed) ? (decimal)parsed : 50m;
                var num = new NumericUpDown
                {
                    Minimum = 0,
                    Maximum = 100,
                    Increment = 5,
                    ClipValueToMinMax = true,
                    Value = Math.Clamp(numVal, 0m, 100m),
                    Width = 106,
                    Margin = new Thickness(0, 0, 4, 4),
                    VerticalAlignment = VerticalAlignment.Center
                };
                num.ValueChanged += (_, _) =>
                {
                    if (num.Value is not { } v) return;
                    var clamped = Math.Clamp((double)v, 0.0, 100.0);
                    cond["value"] = Math.Abs(clamped - Math.Round(clamped)) < 1e-6 ? new JValue((int)Math.Round(clamped)) : new JValue(Math.Round(clamped, 1));
                    _onChanged();
                };
                line.Children.Add(num);
                line.Children.Add(new TextBlock { Text = "%", VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4), Opacity = HifTheme.SecondaryOpacity });
            }
            else
            {
                var isIconOnly = IsIconOnlyStatusMetric(metricKey);
                var iconSafeMin = isIconOnly ? IconOnlySafeMinimum(currentOp) : 0;
                var hasExistingInt = HifStrategyV2Store.IsInt(cond["value"], out var existingVal);
                var min = spec.Kind == "buff"
                    ? (currentOp == ">" && hasExistingInt && existingVal == 0 ? 0 : BuffSafeMinimum(currentOp))
                    : isIconOnly
                        ? (!hasExistingInt || existingVal >= iconSafeMin ? iconSafeMin : 0)
                        : 0;
                var max = metricKey is "remaining_turns" or "turns_until_last_main_attr" or "remaining_card_uses" or "hand_card_count" or "additional_card_uses" or "double_card_effect"
                    ? 99
                    : metricKey == "multiplier_pct" ? 99999 : 9999;
                var step = metricKey == "multiplier_pct" ? 10 : 1;
                var iv = hasExistingInt ? existingVal : min;
                var num = new NumericUpDown
                {
                    Minimum = min,
                    Maximum = max,
                    Increment = step,
                    FormatString = "0",
                    ClipValueToMinMax = true,
                    Value = Math.Clamp(iv, min, max),
                    Width = 108,
                    Margin = new Thickness(0, 0, 4, 4),
                    VerticalAlignment = VerticalAlignment.Center
                };
                num.ValueChanged += (_, _) =>
                {
                    if (num.Value is not { } v) return;
                    var rounded = Math.Clamp((int)Math.Round(v), min, max);
                    if (rounded != v) num.Value = rounded;
                    cond["value"] = rounded;
                    if (spec.Kind == "buff" || isIconOnly) RefreshNotes();
                    _onChanged();
                };
                if (spec.Kind == "buff")
                    ToolTip.SetTip(num, $"最低可填 {min}（整数）");
                else if (isIconOnly)
                    ToolTip.SetTip(num, $"仅在出现对应状态图标时可读到数值（≥ 1），未生效时不会读作 0（建议至少填 {iconSafeMin}）。");
                line.Children.Add(num);
                if (!string.IsNullOrEmpty(spec.Unit))
                    line.Children.Add(new TextBlock { Text = spec.Unit, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4), Opacity = HifTheme.SecondaryOpacity });
            }

            var remove = new Button
            {
                Content = "×",
                Classes = { "Basic" },
                Padding = new Thickness(8, 2),
                MinHeight = 0,
                Margin = new Thickness(0, 0, 0, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(remove, "删除条件");
            remove.Click += (_, _) =>
            {
                if (rowIndex >= 0 && rowIndex < _conditions.Count)
                {
                    _conditions.RemoveAt(rowIndex);
                    _onChanged();
                    Render();
                }
            };
            line.Children.Add(remove);

            var rowBorder = new Border
            {
                Child = line,
                Padding = new Thickness(8, 6, 8, 2),
                CornerRadius = new CornerRadius(8),
                BorderBrush = HifTheme.LineBrush,
                BorderThickness = new Thickness(1)
            };
            _rows.Children.Add(rowBorder);
        }

        RefreshNotes();
    }

    private static List<(string Op, string Label)> BuildBuffOpsForRow(string currentOp)
    {
        var list = BuffFailSafeOps.ToList();
        if (list.All(x => x.Op != currentOp))
        {
            var extra = BuffLegacyExtraOps.FirstOrDefault(x => x.Op == currentOp);
            if (!string.IsNullOrEmpty(extra.Op)) list.Add(extra);
        }
        return list;
    }
}
