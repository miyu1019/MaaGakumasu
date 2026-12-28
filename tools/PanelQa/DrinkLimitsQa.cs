using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 饮料策略与上限：一/二战开关、默认回写与剪枝、购买开关联动、HUD 条件切换清理与非法小数拒绝。</summary>
internal static class DrinkLimitsQa
{
    static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(window)!;
    static void Call(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(window, null);
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static void RunJobs() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }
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

            // 首张单独设置卡（id=28 初星湯）：验证默认回写 + 剪枝、购买开关联动与 HUD 条件切离清理。
            var card28 = rows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 28);
            var switches = card28.GetLogicalDescendants().OfType<ToggleSwitch>().ToArray();
            var firstSwitch = switches.Single(c => (string?)c.Tag == "一战使用");
            var secondSwitch = switches.Single(c => (string?)c.Tag == "二战使用");
            var purchase = switches.Single(c => (string?)c.Tag == "购买");
            var bottle = card28.GetLogicalDescendants().OfType<ComboBox>().Single(p => p.Name == "first_battle_max_uses");
            var timing = card28.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name != "first_battle_max_uses");

            Check(firstSwitch.IsChecked == true && secondSwitch.IsChecked == true, "Both battles must default on");
            firstSwitch.IsChecked = false;
            Check(!bottle.IsEnabled, "Unused bottle limit remains editable");
            Check(((JArray)store.Drinks("集中")["battle_rules"]!).Any(r => (int?)r["drink_id"] == 28),
                "Disabling battle 1 did not create battle_rules entry");
            // 复归默认（一/二战全开 + 不限量 + default 时机）必须回写并剪枝纯默认条目（回归校验）。
            firstSwitch.IsChecked = true;
            Check(!((JArray)store.Drinks("集中")["battle_rules"]!).Any(r => (int?)r["drink_id"] == 28),
                "Restoring pure defaults left stale battle_rules entry behind");

            // 再配置为：一战关闭、限 1 瓶、开启购买；两战皆关时购买按钮禁用但不丢失勾选。
            bottle.SelectedIndex = 2; // 最多 1 瓶
            purchase.IsChecked = true;
            firstSwitch.IsChecked = false;
            secondSwitch.IsChecked = false;
            Check(!purchase.IsEnabled && purchase.IsChecked == true, "Turning both battles off erased purchase preference");
            secondSwitch.IsChecked = true;
            Check(purchase.IsEnabled && purchase.IsChecked == true, "Purchase preference was not restored");

            // 切到 HUD 条件触发，再切到 first_turn 应自动清空残留条件。
            timing.SelectedIndex = 5; // hud_condition
            RunJobs();
            var rule28 = ((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>().Single(r => (int)r["drink_id"]! == 28);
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

            Check(panel.HelpText.Split("\n\n").Count(part => part.Contains('\n')) >= 5 && panel.HelpText.Contains("HUD"), "Drink help text incomplete");
            Check(!panel.GetLogicalDescendants().OfType<Button>().Any(b => b.Content as string is "使用说明" or "导入饮料"),
                "Drink panel still has help or import buttons");

            Call(panel, "SaveCore");
            var saved = JObject.Parse(File.ReadAllText(path));
            var savedDrinks = (JObject)saved["professions"]!["集中"]!["drinks"]!;
            var savedRule28 = ((JArray)savedDrinks["battle_rules"]!).OfType<JObject>().Single(r => (int)r["drink_id"]! == 28);
            Check(!(bool)savedRule28["first_battle_enabled"]! && (bool)savedRule28["second_battle_enabled"]!
                && (int)savedRule28["first_battle_max_uses"]! == 1, "Switch or limit round trip failed");
            Check(((JArray)savedDrinks["shop_buy_drink_ids"]!).Select(t => (int)t!).Contains(28), "shop_buy_drink_ids not saved");
            Check((int)savedDrinks["first_battle_policy"]!["max_uses"]! == 2
                && (int)savedDrinks["first_battle_policy"]!["unconfigured_max_uses"]! == 1, "Policy not saved");
            Check(((JArray)saved["professions"]!["全力"]!["drinks"]!["preferred_drink_ids"]!).Select(t => (int)t!).SequenceEqual(new[] { 27 }),
                "Other profession changed");

            // 重开验证 + 非法小数被拒写。
            var reopened = Open();
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            Check(JToken.DeepEquals(reopenedStore.Drinks("集中")["first_battle_policy"], savedDrinks["first_battle_policy"]), "Reopen lost limits");
            reopenedStore.Drinks("集中")["first_battle_policy"]!["max_uses"] = 1.5;
            Call(reopened, "SaveCore");
            Check(JToken.DeepEquals(saved, JObject.Parse(File.ReadAllText(path))), "Fractional cap overwrote settings");

            // 视觉渲染快照。
            var visual = Open();
            QaHost.Show(visual);
            RunJobs();
            var content = (Control)visual.Content!;
            ((Grid)content).Background = Avalonia.Media.Brushes.White;
            foreach (var width in new[] { 920, 800 })
            {
                QaHost.Window(visual).Width = width;
                RunJobs();
                content.Measure(new Size(width, 680));
                content.Arrange(new Rect(0, 0, width, 680));
                using var bitmap = new RenderTargetBitmap(new PixelSize(width, 680));
                bitmap.Render(content);
                bitmap.Save(Path.Combine(root, width == 920 ? "drink-limits.png" : "drink-limits-min-width.png"), new PngBitmapEncoderOptions());
            }
            QaHost.Close(visual);
            QaHost.Close(panel);
            QaHost.Close(reopened);
            Console.WriteLine("Drink limits (Schema v2): defaults/pruning, battle & purchase switches, HUD condition cleanup, save/reopen, professions and invalid cap rejection passed.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
