using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 饮料策略与上限：一/二战开关、默认回写与剪枝、购买开关联动、单饮持有上限与归约清理、单回合最多用上限、HUD 条件切换清理与非法小数拒绝。</summary>
internal static class DrinkLimitsQa
{
    static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(window)!;
    static void Call(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(window, null);
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static void RunJobs() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }
    static void Click(Button button)
    {
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        RunJobs();
    }
    static HifDrinkPanel Open()
    {
        var panel = new HifDrinkPanel("集中");
        Check((bool)Field(panel, "_loaded"), ((TextBlock)Field(panel, "_status")).Text ?? "Load failed");
        return panel;
    }

    public static void Run(string root)
    {
        var path = HifStrategyV2Store.StrategyPath;
        var backup = File.ReadAllBytes(path);
        try
        {
            var doc = JObject.Parse(File.ReadAllText(path));
            doc["professions"]!["集中"]!["drinks"] = new JObject
            {
                ["preferred_drink_ids"] = new JArray(28, 14),
                ["keep_drink_ids"] = new JArray(28),
                ["shop_buy_drink_ids"] = new JArray(),
                ["disabled_drink_ids"] = new JArray(19),
                ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = -1, ["unconfigured_max_uses"] = -1 },
                ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 4 },
                ["battle_rules"] = new JArray()
            };
            doc["professions"]!["全力"]!["drinks"] = new JObject
            {
                ["preferred_drink_ids"] = new JArray(27),
                ["keep_drink_ids"] = new JArray(),
                ["shop_buy_drink_ids"] = new JArray(),
                ["disabled_drink_ids"] = new JArray(),
                ["first_battle_policy"] = new JObject { ["enabled"] = true, ["max_uses"] = -1, ["unconfigured_max_uses"] = -1 },
                ["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 4 },
                ["battle_rules"] = new JArray()
            };
            File.WriteAllText(path, doc.ToString());
            var before = File.ReadAllText(path);

            var panel = Open();
            var store = (HifStrategyV2Store)Field(panel, "_store");
            var rows = (StackPanel)Field(panel, "_rows");
            var policy = rows.Children.OfType<Border>().Single(p => p.Name == "unconfigured");
            var general = rows.Children.OfType<Border>().Single(p => p.Name == "general");
            var unconfiguredUse = policy.GetLogicalDescendants().OfType<ToggleSwitch>().Single(c => (string?)c.Tag == "一战使用");
            Check(unconfiguredUse.IsChecked == true, "Default first battle disabled");
            var fallbackLimit = policy.GetLogicalDescendants().OfType<ComboBox>().Single(p => p.Name == "unconfigured_max_uses");
            var totalLimit = general.GetLogicalDescendants().OfType<ComboBox>().Single(p => p.Name == "max_uses");
            foreach (var limit in new[] { fallbackLimit, totalLimit })
            {
                Check(limit.SelectedIndex == 0, "Default limits not unlimited");
                Check(((IList<string>)limit.ItemsSource!).SequenceEqual(new[] { "不限量", "最多 0 瓶", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" }),
                    "Ambiguous or invalid limit choices");
            }
            unconfiguredUse.IsChecked = false;
            Check(!fallbackLimit.IsEnabled, "Unused fallback limit remains editable");
            unconfiguredUse.IsChecked = true;

            // 首张单独设置卡（id=28 初星湯）：验证默认回写 + 剪枝、购买开关联动、持有上限双下拉与 HUD 条件切离清理。
            var card28 = rows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            var switches = card28.GetLogicalDescendants().OfType<ToggleSwitch>().ToArray();
            var firstSwitch = switches.Single(c => (string?)c.Tag == "一战使用");
            var secondSwitch = switches.Single(c => (string?)c.Tag == "二战使用");
            var purchase = switches.Single(c => (string?)c.Tag == "购买");
            var bottle = card28.GetLogicalDescendants().OfType<ComboBox>().Single(p => p.Name == "first_battle_max_uses");
            var timing = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "drink_timing");
            var ownedMax = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max");
            var preBattle2OwnedMax = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max");
            Check(ownedMax.SelectedIndex == 0 && preBattle2OwnedMax.SelectedIndex == 0, "Default owned drink limits not unlimited");
            Check(((IList<string>)ownedMax.ItemsSource!).SequenceEqual(new[] { "不限", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" }),
                "Unexpected owned_max choices");
            Check(((IList<string>)preBattle2OwnedMax.ItemsSource!).SequenceEqual(new[] { "同通用上限", "0 瓶（不补）", "最多 1 瓶", "最多 2 瓶", "最多 3 瓶", "最多 4 瓶" }),
                "Unexpected pre_battle2_owned_max choices");
            Check(store.Drinks("集中")["drink_limits"] == null, "Unedited drinks should omit drink_limits");

            Check(firstSwitch.IsChecked == true && secondSwitch.IsChecked == true, "Both battles must default on");
            firstSwitch.IsChecked = false;
            Check(!bottle.IsEnabled, "Unused bottle limit remains editable");
            Check(((JArray)store.Drinks("集中")["battle_rules"]!).Any(r => (int?)r["drink_id"] == 28),
                "Disabling battle 1 did not create battle_rules entry");
            // 复归默认（一/二战全开 + 不限量 + default 时机）必须回写并剪枝纯默认条目（回归校验）。
            firstSwitch.IsChecked = true;
            Check(!((JArray)store.Drinks("集中")["battle_rules"]!).Any(r => (int?)r["drink_id"] == 28),
                "Restoring pure defaults left stale battle_rules entry behind");

            // 持有上限：设置 28 为 max=2, pre_battle2_max=1；双战均关时两下拉同步禁用且不丢失已选值。
            ownedMax.SelectedIndex = 2; // 最多 2 瓶
            preBattle2OwnedMax.SelectedIndex = 2; // 最多 1 瓶
            Check((int?)store.Drinks("集中")["drink_limits"]?["28"]?["max"] == 2
                && (int?)store.Drinks("集中")["drink_limits"]?["28"]?["pre_battle2_max"] == 1,
                "Editing owned drink limits did not write drink_limits[28]");

            // 第二张卡（id=14 センブリソーダ）：验证 pre_battle2_max=0 归零清理 + B5 单回合最多用（0 省略/剪枝、正整数保存与附加规则）。
            var card14 = rows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            var ownedMax14 = card14.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max");
            var pre2Max14 = card14.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max");
            var maxPerTurn14 = card14.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "max_uses_per_turn");
            var maxPerTurnTip14 = card14.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "max_uses_per_turn_tooltip");
            Check(maxPerTurn14.Value == 0 && maxPerTurn14.Minimum == 0 && maxPerTurn14.Maximum == 9
                && maxPerTurnTip14.TooltipText.Contains("同一回合") && maxPerTurnTip14.TooltipText.Contains("手牌张数 ≤ 3"),
                "Unexpected default max_uses_per_turn control or tooltip on drink 14");
            // 纯默认跟随规则设 max_uses_per_turn=1 应写入规则，归 0 应完整剪枝（省略 max_uses_per_turn 与默认条目）。
            maxPerTurn14.Value = 1;
            RunJobs();
            var primary14 = ((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>()
                .Single(r => (int)r["drink_id"]! == 14);
            Check((int?)primary14["max_uses_per_turn"] == 1,
                "Setting max_uses_per_turn=1 on drink 14 did not persist in draft rule: " + primary14);
            maxPerTurn14.Value = 0;
            RunJobs();
            Check(!((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>().Any(r => (int)r["drink_id"]! == 14),
                "Resetting max_uses_per_turn to 0 did not prune pure-default rule on drink 14");
            maxPerTurn14.Value = 1; // 保持 1 用于持久化与重开验证
            RunJobs();

            pre2Max14.SelectedIndex = 1; // 0 瓶（不补）
            var limit14 = store.Drinks("集中")["drink_limits"]?["14"] as JObject;
            Check(limit14 != null && limit14["max"] == null && (int?)limit14["pre_battle2_max"] == 0,
                "Setting only pre_battle2_max=0 on drink 14 produced unexpected entry: " + limit14);
            pre2Max14.SelectedIndex = 0; // 同通用上限 -> 应移除 14 条目
            Check(store.Drinks("集中")["drink_limits"]?["14"] == null, "Resetting drink 14 limits left empty entry");
            pre2Max14.SelectedIndex = 1; // 恢复 0 瓶（不补）用于持久化验证
            Check(ownedMax14.SelectedIndex == 0 && (int?)store.Drinks("集中")["drink_limits"]?["14"]?["pre_battle2_max"] == 0,
                "Restoring pre_battle2_max=0 on drink 14 failed");

            // 附加条件规则的「单回合最多」：验证 0 省略、设为 2 更新 JSON 与摘要，并在重开后还原。
            var addCondBtn14 = card14.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "add_condition_rule");
            Click(addCondBtn14);
            card14 = rows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            var extraMaxPerTurn14 = card14.GetLogicalDescendants().OfType<NumericUpDown>()
                .Single(n => n.Name == "extra_rule_max_uses_per_turn");
            var extraMaxPerTurnTip14 = card14.GetLogicalDescendants().OfType<TooltipBlock>()
                .Single(t => t.Name == "extra_rule_max_uses_per_turn_tooltip");
            Check(extraMaxPerTurn14.Value == 0 && extraMaxPerTurnTip14.TooltipText.Contains("同一回合"),
                "Extra rule max_uses_per_turn control or tooltip mismatch");
            var extraRule14 = ((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>()
                .Last(r => (int)r["drink_id"]! == 14);
            Check(!extraRule14.ContainsKey("max_uses_per_turn"), "New extra rule must omit max_uses_per_turn when 0");
            extraMaxPerTurn14.Value = 2;
            RunJobs();
            Check((int?)extraRule14["max_uses_per_turn"] == 2,
                "Setting extra rule max_uses_per_turn=2 did not update rule JSON: " + extraRule14);
            Check(card14.GetLogicalDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains("单回合最多 2 瓶")),
                "Extra rule summary header missing 单回合最多 2 瓶");
            extraMaxPerTurn14.Value = 0;
            RunJobs();
            Check(!extraRule14.ContainsKey("max_uses_per_turn"), "Resetting extra rule max_uses_per_turn to 0 did not omit key");
            extraMaxPerTurn14.Value = 2;
            RunJobs();

            // 添加附加条件规则会重建 _rows，重新获取 card28 引用继续验证联动与单回合上限禁用保值。
            card28 = rows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            switches = card28.GetLogicalDescendants().OfType<ToggleSwitch>().ToArray();
            firstSwitch = switches.Single(c => (string?)c.Tag == "一战使用");
            secondSwitch = switches.Single(c => (string?)c.Tag == "二战使用");
            purchase = switches.Single(c => (string?)c.Tag == "购买");
            bottle = card28.GetLogicalDescendants().OfType<ComboBox>().Single(p => p.Name == "first_battle_max_uses");
            timing = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "drink_timing");
            ownedMax = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max");
            preBattle2OwnedMax = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max");
            var maxPerTurn28 = card28.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "max_uses_per_turn");

            // 再配置为：一战关闭、限 1 瓶、开启购买；两战皆关时购买按钮、持有上限与单回合最多均禁用但不丢失勾选/数值。
            bottle.SelectedIndex = 2; // 最多 1 瓶
            purchase.IsChecked = true;
            maxPerTurn28.Value = 3;
            RunJobs();
            firstSwitch.IsChecked = false;
            secondSwitch.IsChecked = false;
            Check(!purchase.IsEnabled && purchase.IsChecked == true, "Turning both battles off erased purchase preference");
            Check(!maxPerTurn28.IsEnabled && maxPerTurn28.Value == 3, "Turning both battles off failed to disable or preserve max_uses_per_turn");
            Check(!ownedMax.IsEnabled && !preBattle2OwnedMax.IsEnabled
                && ownedMax.SelectedIndex == 2 && preBattle2OwnedMax.SelectedIndex == 2
                && (int?)store.Drinks("集中")["drink_limits"]?["28"]?["max"] == 2
                && (int?)store.Drinks("集中")["drink_limits"]?["28"]?["pre_battle2_max"] == 1,
                "Turning both battles off failed to disable or preserve owned drink limits");
            secondSwitch.IsChecked = true;
            Check(purchase.IsEnabled && purchase.IsChecked == true, "Purchase preference was not restored");
            Check(ownedMax.IsEnabled && preBattle2OwnedMax.IsEnabled && maxPerTurn28.IsEnabled,
                "Owned drink limits or max_uses_per_turn were not re-enabled");

            // 切到 never / combo_only 时单回合最多禁用且保值；复归 0 后保存须省略 max_uses_per_turn。
            var timingItems = ((IList<string>)timing.ItemsSource!).ToList();
            var neverIdx = timingItems.FindIndex(l => l.Contains("不自动使用"));
            var comboOnlyIdx = timingItems.FindIndex(l => l.Contains("编排"));
            Check(neverIdx >= 0 && comboOnlyIdx >= 0, "drink_timing missing never/combo_only choices");
            timing.SelectedIndex = neverIdx;
            RunJobs();
            Check(!maxPerTurn28.IsEnabled && maxPerTurn28.Value == 3, "never timing did not disable or preserve max_uses_per_turn");
            timing.SelectedIndex = comboOnlyIdx;
            RunJobs();
            Check(!maxPerTurn28.IsEnabled && maxPerTurn28.Value == 3, "combo_only timing did not disable or preserve max_uses_per_turn");

            // 切到 HUD 条件触发，再切到 first_turn 应自动清空残留条件。
            timing.SelectedIndex = 5; // hud_condition
            RunJobs();
            Check(maxPerTurn28.IsEnabled, "hud_condition timing did not re-enable max_uses_per_turn");
            maxPerTurn28.Value = 0; // card28 归 0 以验证保存省略 max_uses_per_turn
            RunJobs();
            var rule28 = ((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>().Single(r => (int)r["drink_id"]! == 28);
            Check(!rule28.ContainsKey("max_uses_per_turn"), "Resetting card 28 max_uses_per_turn to 0 did not omit key");
            Check((string?)rule28["trigger"] == "hud_condition" && ((JArray)rule28["conditions"]!).Count == 1,
                "hud_condition did not initialize default HUD condition");
            timing.SelectedIndex = 1; // first_turn
            RunJobs();
            Check((string?)rule28["trigger"] == "first_turn" && ((JArray)rule28["conditions"]!).Count == 0,
                "Switching away from hud_condition leaked stale conditions");
            timing.SelectedIndex = 0; // default (still has first_battle_enabled=false & bottle=1 so rule stays)

            fallbackLimit.SelectedIndex = 2; // 1
            totalLimit.SelectedIndex = 3; // 2
            totalLimit.SelectedIndex = 1; // 0
            Check((int)store.Drinks("集中")["first_battle_policy"]!["max_uses"]! == 0, "Zero total did not update");
            totalLimit.SelectedIndex = 3; // 2
            Check(File.ReadAllText(path) == before, "Editing wrote before Save");

            Check(panel.HelpText.Split("\n\n").Count(part => part.Contains('\n')) >= 5
                && panel.HelpText.Contains("战斗条件") && panel.HelpText.Contains("持有上限")
                && panel.HelpText.Contains("单回合最多"), "Drink help text incomplete");
            Check(!panel.GetLogicalDescendants().OfType<Button>().Any(b => b.Content as string is "使用说明" or "导入饮料"),
                "Drink panel still has help or import buttons");

            Call(panel, "SaveCore");
            var saved = JObject.Parse(File.ReadAllText(path));
            var savedDrinks = (JObject)saved["professions"]!["集中"]!["drinks"]!;
            var savedRule28 = ((JArray)savedDrinks["battle_rules"]!).OfType<JObject>().Single(r => (int)r["drink_id"]! == 28);
            Check(!(bool)savedRule28["first_battle_enabled"]! && (bool)savedRule28["second_battle_enabled"]!
                && (int)savedRule28["first_battle_max_uses"]! == 1
                && !savedRule28.ContainsKey("max_uses_per_turn"), "Switch, limit, or 0-omitted max_uses_per_turn round trip failed");
            var savedRules14 = ((JArray)savedDrinks["battle_rules"]!).OfType<JObject>().Where(r => (int)r["drink_id"]! == 14).ToList();
            Check(savedRules14.Count == 2
                && (int?)savedRules14[0]["max_uses_per_turn"] == 1
                && (int?)savedRules14[1]["max_uses_per_turn"] == 2,
                "drink 14 primary/extra max_uses_per_turn round trip failed: " + new JArray(savedRules14));
            Check(((JArray)savedDrinks["shop_buy_drink_ids"]!).Select(t => (int)t!).Contains(28), "shop_buy_drink_ids not saved");
            var savedLimits = savedDrinks["drink_limits"] as JObject;
            Check(savedLimits != null && savedLimits.Count == 2
                && (int?)savedLimits["28"]?["max"] == 2 && (int?)savedLimits["28"]?["pre_battle2_max"] == 1
                && savedLimits["14"]?["max"] == null && (int?)savedLimits["14"]?["pre_battle2_max"] == 0,
                "drink_limits round trip failed: " + savedLimits);
            Check((int)savedDrinks["first_battle_policy"]!["max_uses"]! == 2
                && (int)savedDrinks["first_battle_policy"]!["unconfigured_max_uses"]! == 1, "Policy not saved");
            Check(((JArray)saved["professions"]!["全力"]!["drinks"]!["preferred_drink_ids"]!).Select(t => (int)t!).SequenceEqual(new[] { 27 })
                && saved["professions"]!["全力"]!["drinks"]!["drink_limits"] == null,
                "Other profession changed");

            // 重开验证（含 Row 3 双下拉复原）+ 非法小数被拒写。
            var reopened = Open();
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            Check(JToken.DeepEquals(reopenedStore.Drinks("集中")["first_battle_policy"], savedDrinks["first_battle_policy"]), "Reopen lost limits");
            Check(JToken.DeepEquals(reopenedStore.Drinks("集中")["drink_limits"], savedDrinks["drink_limits"]), "Reopen lost drink_limits");
            var reopenedRows = (StackPanel)Field(reopened, "_rows");
            var reopenedCard28 = reopenedRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            var reopenedCard14 = reopenedRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            Check(reopenedCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max").SelectedIndex == 2
                && reopenedCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max").SelectedIndex == 2
                && reopenedCard28.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "max_uses_per_turn").Value == 0,
                "Reopen did not restore drink 28 owned limits or max_uses_per_turn controls");
            Check(reopenedCard14.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max").SelectedIndex == 0
                && reopenedCard14.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max").SelectedIndex == 1
                && reopenedCard14.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "max_uses_per_turn").Value == 1
                && reopenedCard14.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "extra_rule_max_uses_per_turn").Value == 2,
                "Reopen did not restore drink 14 owned limits or max_uses_per_turn controls");
            reopenedStore.Drinks("集中")["first_battle_policy"]!["max_uses"] = 1.5;
            Call(reopened, "SaveCore");
            Check(JToken.DeepEquals(saved, JObject.Parse(File.ReadAllText(path))), "Fractional cap overwrote settings");

            // 视觉渲染快照（在保留已配持有上限状态下测 920px / 800px 双宽，确保控件可见且不溢出卡片）。
            var visual = Open();
            QaHost.Show(visual);
            RunJobs();
            var content = (Control)visual.Content!;
            ((Grid)content).Background = Avalonia.Media.Brushes.White;
            var visualRows = (StackPanel)Field(visual, "_rows");
            var visualCard28 = visualRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            var visualOwnedMax = visualCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max");
            var visualPre2Max = visualCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max");
            var visualMaxPerTurn28 = visualCard28.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "max_uses_per_turn");
            var visualCard14 = visualRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            var visualExtraMaxPerTurn14 = visualCard14.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "extra_rule_max_uses_per_turn");
            foreach (var width in new[] { 920, 800 })
            {
                QaHost.Window(visual).Width = width;
                RunJobs();
                content.Measure(new Size(width, 680));
                content.Arrange(new Rect(0, 0, width, 680));
                var ownedRight = visualOwnedMax.TranslatePoint(new Point(visualOwnedMax.Bounds.Width, 0), visualCard28);
                var pre2Right = visualPre2Max.TranslatePoint(new Point(visualPre2Max.Bounds.Width, 0), visualCard28);
                var maxPerTurnRight = visualMaxPerTurn28.TranslatePoint(new Point(visualMaxPerTurn28.Bounds.Width, 0), visualCard28);
                var extraMaxPerTurnRight = visualExtraMaxPerTurn14.TranslatePoint(new Point(visualExtraMaxPerTurn14.Bounds.Width, 0), visualCard14);
                Check(visualOwnedMax.Bounds.Width > 0 && visualPre2Max.Bounds.Width > 0
                    && visualMaxPerTurn28.Bounds.Width > 0 && visualExtraMaxPerTurn14.Bounds.Width > 0
                    && ownedRight is { } orPt && orPt.X <= visualCard28.Bounds.Width + 1
                    && pre2Right is { } prPt && prPt.X <= visualCard28.Bounds.Width + 1
                    && maxPerTurnRight is { } mptPt && mptPt.X <= visualCard28.Bounds.Width + 1
                    && extraMaxPerTurnRight is { } emptPt && emptPt.X <= visualCard14.Bounds.Width + 1,
                    $"Owned limit or max_uses_per_turn controls collapsed or overflowed card at width {width}");
                using var bitmap = new RenderTargetBitmap(new PixelSize(width, 680));
                bitmap.Render(content);
                bitmap.Save(Path.Combine(root, width == 920 ? "drink-limits.png" : "drink-limits-min-width.png"), new PngBitmapEncoderOptions());
            }

            // 验证：清空归约删除 drink_limits 键、关闭「单独设置」清除条目、null/空对象在保存时被归一化清理。
            var cleanup = Open();
            var cleanupStore = (HifStrategyV2Store)Field(cleanup, "_store");
            var cleanupRows = (StackPanel)Field(cleanup, "_rows");
            var cleanupCard14 = cleanupRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            cleanupCard14.GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "单独设置").IsChecked = false;
            RunJobs();
            Check(cleanupStore.Drinks("集中")["drink_limits"]?["14"] == null
                && cleanupStore.Drinks("集中")["drink_limits"]?["28"] != null,
                "Turning off 单独设置 did not clear drink_limits[14] cleanly");
            var cleanupCard28 = cleanupRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            cleanupCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "owned_max").SelectedIndex = 0;
            cleanupCard28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "pre_battle2_owned_max").SelectedIndex = 0;
            Check(cleanupStore.Drinks("集中")["drink_limits"] == null,
                "Clearing all drink limits did not remove drink_limits key");
            // 注入含 null 与空对象的脏条目，确认 SaveCore 归一化后省略整个 drink_limits 键。
            cleanupStore.Drinks("集中")["drink_limits"] = new JObject
            {
                ["28"] = new JObject { ["max"] = JValue.CreateNull(), ["pre_battle2_max"] = JValue.CreateNull() },
                ["14"] = new JObject()
            };
            Call(cleanup, "SaveCore");
            var cleanedSaved = JObject.Parse(File.ReadAllText(path));
            Check(cleanedSaved["professions"]!["集中"]!["drinks"]!["drink_limits"] == null,
                "SaveCore did not prune null/empty drink_limits entries and remove key");

            // 回归检查（P0-08 / P0-14 / P1-03）：多规则一战上限并集上界、一战 0 瓶+二战关状态文、附加规则空条件提示指向「暂停此规则」、手牌包含 Tooltip。
            var multiCheck = Open();
            var multiStore = (HifStrategyV2Store)Field(multiCheck, "_store");
            multiStore.Drinks("集中")["preferred_drink_ids"] = new JArray(28, 14);
            multiStore.Drinks("集中")["battle_rules"] = new JArray(
                new JObject
                {
                    ["id"] = "dr_28_p",
                    ["drink_id"] = 28,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 4,
                    ["first_battle_enabled"] = true,
                    ["second_battle_enabled"] = true,
                    ["first_battle_max_uses"] = -1,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                },
                new JObject
                {
                    ["id"] = "dr_28_e",
                    ["drink_id"] = 28,
                    ["trigger"] = "hud_condition",
                    ["first_battle_enabled"] = false,
                    ["second_battle_enabled"] = true,
                    ["first_battle_max_uses"] = 0,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                },
                new JObject
                {
                    ["id"] = "dr_14_p",
                    ["drink_id"] = 14,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 4,
                    ["first_battle_enabled"] = true,
                    ["second_battle_enabled"] = false,
                    ["first_battle_max_uses"] = 0,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                });
            multiCheck.RefreshRows();
            RunJobs();
            Check(multiCheck.SequenceHint("集中", 28) == null,
                "Multi-rule first-battle union limit wrongly blocked drink 28: " + multiCheck.SequenceHint("集中", 28));
            Check(multiCheck.SequenceHint("集中", 14) == "一战上限 0 瓶、二战关闭，不会喝",
                "Unexpected SequenceHint for 0-bottle+battle2-off drink 14: " + multiCheck.SequenceHint("集中", 14));
            var multiRows = (StackPanel)Field(multiCheck, "_rows");
            var multiCard14 = multiRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 14);
            var card14Texts = multiCard14.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
            Check(card14Texts.Any(t => t.Contains("一战上限 0 瓶且二战关闭")) && !card14Texts.Contains("仅一战使用"),
                "0-bottle+battle2-off card wrongly displayed 仅一战使用: " + string.Join(" | ", card14Texts));
            var multiCard28 = multiRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            var extraCard28 = multiCard28.GetLogicalDescendants().OfType<Border>().Single(b => b.Name == "extra_rule_card");
            Check(extraCard28.GetLogicalDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains("暂停此规则")),
                "Extra rule empty condition hint did not point to 暂停此规则");
            var containsRow28 = extraCard28.GetLogicalDescendants().OfType<WrapPanel>().Single(w => w.Name == "hand_contains_row");
            Check(containsRow28.GetLogicalDescendants().OfType<TooltipBlock>().Any(tb => tb.TooltipText.Contains("任一张") && tb.TooltipText.Contains("可打出")),
                "HandContains row missing OR/playable tooltip");
            // 双规则一战全 0 瓶且二战开 -> 必须显示「为二战保留」。
            ((JObject)((JArray)multiStore.Drinks("集中")["battle_rules"]!)[0])["first_battle_max_uses"] = 0;
            ((JObject)((JArray)multiStore.Drinks("集中")["battle_rules"]!)[1])["first_battle_enabled"] = true;
            multiCheck.RefreshRows();
            RunJobs();
            multiCard28 = multiRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            Check(multiCard28.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.Text == "为二战保留"),
                "Multi-rule all-0 first battle + battle2 on missing 为二战保留 status");
            QaHost.Close(multiCheck);

            QaHost.Close(cleanup);
            QaHost.Close(visual);
            QaHost.Close(panel);
            QaHost.Close(reopened);
            Console.WriteLine("Drink limits (Schema v2): defaults/pruning, battle & purchase switches, owned drink limits (max/pre_battle2_max), cleanup/normalization, HUD condition cleanup, save/reopen, dual-width layout, professions and invalid cap rejection passed.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
