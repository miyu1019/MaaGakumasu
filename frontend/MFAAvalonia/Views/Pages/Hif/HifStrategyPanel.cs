using Avalonia;
using Avalonia.Controls;
using Avalonia.Layout;
using Avalonia.Markup.Xaml.MarkupExtensions;
using Avalonia.Media;
using MFAAvalonia.Helper;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Views.Pages.Hif;

/// <summary>卡库可以加入的名单。Acquisition 为「获取与定制」：优先获取名单与技能卡定制名单在同一标签中编辑。</summary>
public enum HifLibraryTarget
{
    Priority,
    Acquisition,
    SwapOut
}

/// <summary>卡库中的一张卡。PriorityOnly 表示只在出牌优先级目录中（旧条目或 T 卡），不能加入优先获取卡。</summary>
public sealed record HifLibraryCard(int Id, string Name, string Rarity, string Plan, string Type, string Source, bool PriorityOnly);

/// <summary>「HIF 策略」页中的一个编辑面板：职业由页面统一切换，保存状态由页面汇总。</summary>
public abstract class HifStrategyPanel : UserControl
{
    public static readonly string[] Professions = HifStrategyV2Store.Professions;

    /// <summary>面板名称，用于日志和说明窗口标题。</summary>
    public string Title { get; protected set; } = "";

    /// <summary>未保存状态变化时触发。</summary>
    public event EventHandler? UnsavedChanged;

    protected abstract Button SaveButton { get; }

    protected abstract void SaveCore();

    public abstract string Profession { get; set; }

    /// <summary>页面「使用说明」抽屉显示的说明：每段第一行为标题，段落之间空一行。</summary>
    public virtual string HelpText => "";

    /// <summary>Schema v2 已将旧 v1 文件原样归档至 backup/legacy_v1_*，不再逐项忽略字段。</summary>
    public IReadOnlyList<string> Incompatible => Array.Empty<string>();

    /// <summary>请求在「卡库」中为指定名单挑选卡牌。</summary>
    public event Action<HifLibraryTarget>? LibraryRequested;

    protected bool RequestLibrary(HifLibraryTarget target)
    {
        if (LibraryRequested == null) return false;
        LibraryRequested(target);
        return true;
    }

    /// <summary>名单为空时显示的「打开卡库添加」：跳到卡库并选好名单；名单有卡后不再显示。</summary>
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

    /// <summary>保存未保存的修改；保存失败时返回 false，面板状态栏显示原因。</summary>
    public bool TrySave()
    {
        if (HasUnsavedChanges) SaveCore();
        return !HasUnsavedChanges;
    }

    /// <summary>由页面统一保存或导入刷新后同步本面板的未保存标记与展示。</summary>
    public virtual void OnStoreSaved(string? message = null)
    {
        SaveButton.IsEnabled = false;
    }

    /// <summary>由页面导入配置后重新绑定并刷新本面板。</summary>
    public virtual void ReloadFromStore()
    {
    }

    /// <summary>对话框和文件选择器的所属窗口。</summary>
    protected Window OwnerWindow => TopLevel.GetTopLevel(this) as Window ?? Instances.RootView;

    protected HifStrategyPanel()
    {
        // 子类字段初始化先于本构造函数，保存按钮此时已存在。
        SaveButton.Classes.Add("Flat");
        SaveButton.PropertyChanged += (_, e) =>
        {
            if (e.Property == IsEnabledProperty) UnsavedChanged?.Invoke(this, EventArgs.Empty);
        };
    }

    /// <summary>底部状态栏：只显示状态文字。保存按钮在页面顶部，由页面调用 <see cref="TrySave"/>；面板自己的保存按钮只记录未保存状态。</summary>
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

/// <summary>
/// 按当前职业动态显隐的 HUD 条件编辑器（零弹窗内联编辑）：
/// - 固定数值仪表支持完整比较符（&lt;= / &gt;= / == / != / &lt; / &gt;），其中非 stamina_pct 严格整数约束；
/// - 枚举仪表（当前属性色环 attribute、指针状态 pointer_state）直观选择单值或多选；
/// - 左侧可滚出 Buff（6 项）在下拉选项层面即限制为 Fail-Safe 正向运算符（&gt;= / &gt; / ==）且阈值 &gt;= 1，彻底杜绝非法零值/负值条件。
/// </summary>
public sealed class HifHudConditionEditor : UserControl
{
    public sealed record MetricSpec(string Key, string Label, string Kind, string Unit = "");

    private static readonly MetricSpec[] AllMetrics =
    [
        new("remaining_turns", "剩余回合", "int", "回合"),
        new("stamina_pct", "体力百分比", "pct", "%"),
        new("stamina", "当前体力", "int"),
        new("stamina_max", "体力上限", "int"),
        new("genki", "元气 (元気)", "int"),
        new("multiplier_pct", "当前属性倍率", "int", "%"),
        new("attribute", "属性色环 (Vo/Da/Vi)", "enum"),
        new("extra_turn", "待兑现额外回合 (+N)", "int"),
        new("full_power", "全力值", "int"),
        new("pointer_state", "指针状态", "enum"),
        new("buff:good_condition", "左侧 Buff · 好調", "buff"),
        new("buff:great_condition", "左侧 Buff · 絶好調", "buff"),
        new("buff:concentration", "左侧 Buff · 集中", "buff"),
        new("buff:good_impression", "左侧 Buff · 好印象", "buff"),
        new("buff:enthusiasm", "左侧 Buff · やる気", "buff"),
        new("buff:enthusiastic", "左侧 Buff · 熱意", "buff")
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

    /// <summary>左侧 Buff 下拉仅提供 Fail-Safe 正向运算符且阈值 &gt;= 1，杜绝 ==0 / !=0 / &lt;=0 / &lt;1 / &gt;=0。</summary>
    private static readonly (string Op, string Label)[] BuffFailSafeOps =
    [
        (">=", "≥（已检出且不少于）"),
        (">", ">（已检出且大于）"),
        ("==", "=（已检出且等于）")
    ];

    private static readonly (string Op, string Label)[] BuffLegacyExtraOps =
    [
        ("<=", "≤（已检出且不高于）"),
        ("<", "<（已检出且低于）"),
        ("!=", "≠（已检出且不等于）")
    ];

    private static readonly (string Op, string Label)[] EnumOps =
    [
        ("==", "等于"),
        ("!=", "不等于"),
        ("in", "属于其一"),
        ("not_in", "均不属于")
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
        Text = "Fail-Safe 保护：左侧可滚出 Buff 仅支持正向检出（阈值 ≥ 1），不提供 =0 / ≤0 / <1 / ≥0；未识别或截断时保守视为不满足。",
        FontSize = 11,
        Opacity = HifTheme.SecondaryOpacity,
        TextWrapping = TextWrapping.Wrap,
        IsVisible = false
    };

    public HifHudConditionEditor(
        JArray conditions,
        Func<string> professionProvider,
        Action onChanged,
        string emptyHint = "无 HUD 条件（随时生效）；点击下方按钮可按当前职业添加动态 HUD 条件。")
    {
        _conditions = conditions;
        _professionProvider = professionProvider;
        _onChanged = onChanged;
        _emptyHint = emptyHint;

        var root = new StackPanel { Spacing = 6 };
        root.Children.Add(_rows);

        var add = new Button
        {
            Content = "＋ 添加 HUD 条件",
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
        Content = root;
        Render();
    }

    public void Refresh() => Render();

    /// <summary>按当前职业返回动态显隐的 HUD 指标列表；若某行已配置其他合法指标则保留显示。</summary>
    public static List<MetricSpec> MetricsForProfession(string profession, string? includeKey = null)
    {
        var keys = new List<string>
        {
            "remaining_turns",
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
                keys.AddRange(["pointer_state", "buff:enthusiastic", "buff:concentration", "buff:good_condition"]);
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
            currentOp = metric == "remaining_turns" ? "<=" : ">=";
        cond["op"] = currentOp;
        if (spec.Kind == "pct")
        {
            var num = HifStrategyV2Store.IsFiniteNumber(cond["value"], out var parsed) ? parsed : 50.0;
            cond["value"] = Math.Clamp(Math.Round(num, 1), 0.0, 100.0);
        }
        else
        {
            var iv = HifStrategyV2Store.IsInt(cond["value"], out var parsed) ? parsed : (metric == "multiplier_pct" ? 150 : 1);
            cond["value"] = Math.Max(0, iv);
        }
        return cond;
    }

    private void Render()
    {
        _rows.Children.Clear();
        var profession = _professionProvider();
        var hasBuff = false;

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
            if (spec.Kind == "buff") hasBuff = true;

            var line = new WrapPanel { Orientation = Orientation.Horizontal, VerticalAlignment = VerticalAlignment.Center };

            // 1. 指标下拉（按当前职业动态过滤）
            var metrics = MetricsForProfession(profession, metricKey);
            var metricBox = new ComboBox
            {
                ItemsSource = metrics.Select(m => m.Label).ToList(),
                SelectedIndex = metrics.FindIndex(m => m.Key == metricKey),
                Width = 178,
                Margin = new Thickness(0, 0, 6, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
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
                    cond["op"] = MetricByKey[nextMetric].Kind == "enum" ? "==" : (nextMetric == "remaining_turns" ? "<=" : ">=");
                    cond.Remove("value");
                    SanitizeCondition(cond, nextMetric);
                }
                _onChanged();
                Render();
            };
            line.Children.Add(metricBox);

            // 2. 运算符下拉
            var opChoices = spec.Kind switch
            {
                "enum" => EnumOps.ToList(),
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
                Width = spec.Kind == "buff" ? 168 : spec.Kind == "enum" ? 104 : 76,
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
                else
                {
                    SanitizeCondition(cond, metricKey);
                }
                _onChanged();
                Render();
            };
            line.Children.Add(opBox);

            // 3. 值编辑控件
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
                var min = spec.Kind == "buff"
                    ? (currentOp == ">" && HifStrategyV2Store.IsInt(cond["value"], out var existingVal) && existingVal == 0 ? 0 : BuffSafeMinimum(currentOp))
                    : 0;
                var max = metricKey == "remaining_turns" ? 99 : metricKey == "multiplier_pct" ? 99999 : 9999;
                var step = metricKey == "multiplier_pct" ? 10 : 1;
                var iv = HifStrategyV2Store.IsInt(cond["value"], out var parsed) ? parsed : min;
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
                    _onChanged();
                };
                if (spec.Kind == "buff")
                    ToolTip.SetTip(num, $"左侧 Buff Fail-Safe 约束：当前运算符最小阈值为 {min}（整数）");
                line.Children.Add(num);
                if (!string.IsNullOrEmpty(spec.Unit))
                    line.Children.Add(new TextBlock { Text = spec.Unit, VerticalAlignment = VerticalAlignment.Center, Margin = new Thickness(0, 0, 6, 4), Opacity = HifTheme.SecondaryOpacity });
            }

            // 4. 删除按钮
            var remove = new Button
            {
                Content = "×",
                Classes = { "Basic" },
                Padding = new Thickness(8, 2),
                MinHeight = 0,
                Margin = new Thickness(0, 0, 0, 4),
                VerticalAlignment = VerticalAlignment.Center
            };
            ToolTip.SetTip(remove, "删除这条 HUD 条件");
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

        _failSafeNote.IsVisible = hasBuff;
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
