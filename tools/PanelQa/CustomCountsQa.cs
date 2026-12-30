using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 技能卡定制与换出保护（acquisition.customizations，整数 card_id / option_id）。</summary>
internal static class CustomCountsQa
{
    private static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(window)!;
    private static void Call(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(window, null);
    private static HifStrategyV2Store Store(object panel) => (HifStrategyV2Store)Field(panel, "_store");
    private static void Assert(bool condition, string message) { if (!condition) throw new Exception(message); }
    private static HifCustomCardPanel Open(string profession = "全力")
    {
        var panel = new HifCustomCardPanel(profession);
        Assert((bool)Field(panel, "_loaded"), ((TextBlock)Field(panel, "_status")).Text ?? "Failed to load");
        return panel;
    }

    public static void Run(string root)
    {
        var path = HifStrategyV2Store.StrategyPath;
        var backup = File.ReadAllBytes(path);
        try
        {
            // 回归检查：默认集中仅 preferred_card_ids=[111]、customizations=[] 时，「换出时保护定制版」初始态必须为 false，且提示明确优先于换出页。
            var defaultPanel = Open("集中");
            var defaultGrid = ((StackPanel)Field(defaultPanel, "_rows")).Children.OfType<HifTileGrid>().Single(g => g.Name == "cards");
            var tile111 = defaultGrid.Children.OfType<Border>().Single(b => b.Tag is int id && id == 111);
            var protect111 = tile111.GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "保护定制版");
            Assert(protect111.IsChecked == false, "Card only in preferred_card_ids falsely showed protect_from_swap_out=true");
            Assert((ToolTip.GetTip(protect111) as string ?? "").Contains("允许换出定制版"),
                "protect_from_swap_out tooltip did not clarify priority over swap-out allow-customized");
            var defaultStatus = ((TextBlock)Field(defaultPanel, "_status")).Text ?? "";
            Assert(defaultStatus.Contains("共 ") && defaultStatus.Contains("已设定定制次数"),
                "Custom card status summary did not use deduplicated total format: " + defaultStatus);
            QaHost.Close(defaultPanel);

            // 空列表（全力）提供「打开卡库添加」，加入卡 547 后隐藏该按钮并展示 3 项定制次数与保护开关。
            var panel = Open("全力");
            bool AddShown() => ((StackPanel)Field(panel, "_rows")).Children.OfType<Button>().Any(button => button.Content as string == "打开卡库添加");
            Assert(!panel.InList(547) && AddShown(), "Empty customization list does not offer 打开卡库添加");
            panel.SetInList(547, true);
            panel.Profession = "集中";
            panel.SetInList(547, true);
            panel.Profession = "全力";
            var inputs = ((StackPanel)Field(panel, "_rows")).GetLogicalDescendants().OfType<NumericUpDown>().ToArray();
            Assert(!panel.GetLogicalDescendants().OfType<TextBox>().Any(), "Customization panel still has a search box");
            Assert(!AddShown(), "Customization panel shows 打开卡库添加 while the list has cards");
            Assert(inputs.Length == 3 && inputs[0].Maximum == 3 && inputs[1].Maximum == 1, "Option controls/maxima differ");

            var tile547 = ((StackPanel)Field(panel, "_rows")).Children.OfType<HifTileGrid>().Single(g => g.Name == "cards")
                .Children.OfType<Border>().Single(b => b.Tag is int id && id == 547);
            var protect547 = tile547.GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "保护定制版");
            Assert(protect547.IsChecked == true, "Newly added customization card did not default protect_from_swap_out=true");
            protect547.IsChecked = false;

            inputs[0].Value = 2;
            inputs[1].Value = 1;
            Call(panel, "SaveCore");

            var again = Open("全力");
            var againStore = Store(again);
            var entryFull = ((JArray)againStore.Acquisition("全力")["customizations"]!).OfType<JObject>()
                .Single(e => (int)e["card_id"]! == 547);
            Assert((int?)entryFull["options"]!["73"] == 2 && (int?)entryFull["options"]!["43"] == 1
                && (bool?)entryFull["protect_from_swap_out"] == false,
                "Customization counts or protect_from_swap_out save/reopen failed");
            var entryConc = ((JArray)againStore.Acquisition("集中")["customizations"]!).OfType<JObject>()
                .Single(e => (int)e["card_id"]! == 547);
            Assert(((JObject)entryConc["options"]!).Count == 0, "Profession isolation failed");

            // 职业切换不丢修改。
            panel.Profession = "集中";
            Assert((string)Field(panel, "_profession") == "集中", "Profession switch failed");
            panel.Profession = "全力";
            Assert((int?)((JArray)Store(panel).Acquisition("全力")["customizations"]!).OfType<JObject>()
                .Single(e => (int)e["card_id"]! == 547)["options"]!["73"] == 2, "Switch lost count edits");

            // 越界次数、小数、未知 option_id 均被校验拒绝且不覆写磁盘。
            var saved = File.ReadAllText(path);
            foreach (var invalid in new JToken[] { new JValue(-1), new JValue(4), new JValue(1.5), new JValue(true) })
            {
                entryFull["options"]!["73"] = invalid;
                Call(again, "SaveCore");
                Assert(File.ReadAllText(path) == saved, "Invalid count overwrote strategy_v2.json: " + invalid);
            }
            entryFull["options"]!["73"] = 2;
            entryFull["options"]!["999"] = 1;
            Call(again, "SaveCore");
            Assert(File.ReadAllText(path) == saved, "Unknown option_id overwrote strategy_v2.json");

            // 外部并发修改冲突检测。
            File.WriteAllText(path, saved + "\n");
            Call(panel, "SaveCore");
            Assert(File.ReadAllText(path) == saved + "\n", "Concurrent edit was overwritten");
            var conflictStatus = ((TextBlock)Field(panel, "_status")).Text ?? "";
            Assert(conflictStatus.Contains("外部"), "Conflict feedback missing: " + conflictStatus);
            File.WriteAllText(path, saved);

            // 损坏的磁盘 JSON 加载失败而非静默放行。
            foreach (var badValue in new JToken[] { new JValue(-1), new JValue(4), new JValue(1.5), new JValue(true) })
            {
                var malformed = JObject.Parse(saved);
                var badEntry = ((JArray)malformed["professions"]!["全力"]!["acquisition"]!["customizations"]!).OfType<JObject>()
                    .Single(e => (int)e["card_id"]! == 547);
                badEntry["options"]!["73"] = badValue;
                File.WriteAllText(path, malformed.ToString());
                var rejected = new HifCustomCardPanel("全力");
                Assert(!(bool)Field(rejected, "_loaded"), "Malformed strategy_v2 customization was silently accepted: " + badValue);
            }
            File.WriteAllText(path, saved);

            var visual = Open("全力");
            QaHost.Show(visual);
            Dispatcher.UIThread.RunJobs();
            var content = (Control)visual.Content!;
            ((Grid)content).Background = Avalonia.Media.Brushes.White;
            content.Measure(new Size(900, 670));
            content.Arrange(new Rect(0, 0, 900, 670));
            using var bitmap = new RenderTargetBitmap(new PixelSize(900, 670));
            bitmap.Render(content);
            bitmap.Save(Path.Combine(root, "custom-counts.png"), new PngBitmapEncoderOptions());
            QaHost.Close(visual);
            QaHost.Close(panel);
            QaHost.Close(again);
            Console.WriteLine("Customization counts (Schema v2): protect_from_swap_out initial state, controls, round trip, professions, invalid values and conflict checks passed.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
