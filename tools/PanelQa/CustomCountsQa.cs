using System.Collections;
using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Media.Imaging;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.Windows;
using Newtonsoft.Json.Linq;

internal static class CustomCountsQa
{
    private static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(window)!;
    private static void Call(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(window, null);
    private static IDictionary Cards(object window, string profession) => (IDictionary)((IDictionary)Field(window, "_profiles"))[profession]!;
    private static void Assert(bool condition, string message)
    {
        if (!condition) throw new Exception(message);
    }
    private static HifCustomCardPanel Open(string profession = "全力")
    {
        var window = new HifCustomCardPanel(profession);
        Assert((bool)Field(window, "_loaded"), ((TextBlock)Field(window, "_status")).Text ?? "Failed to load");
        return window;
    }

    public static void Run(string root)
    {
        var path = Path.Combine(root, "config/hif/hif_custom_card_selection.json");
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, new JObject { ["cards"] = new JObject { ["547"] = new JArray(73, 43) } }.ToString());
        var before = File.ReadAllText(path);
        // 不分职业的旧版选择不再读取：忽略并提示，保存时去掉。
        var legacy = Open();
        Assert(legacy.Incompatible.Contains("技能卡定制"), "Old global selection was not reported");
        foreach (var profession in new[] { "好调", "集中", "好印象", "元気", "全力", "強気" })
            Assert(Cards(legacy, profession).Count == 0, "Old global selection was migrated");
        Assert(File.ReadAllText(path) == before, "Loading must not modify personal configuration");
        Call(legacy, "Save");
        var migrated = JObject.Parse(File.ReadAllText(path));
        Assert((int?)migrated["version"] == 2 && migrated["cards"] == null, "Old global selection kept after save");

        var window = Open();
        // 与其他名单一致：没有卡时才显示「打开卡库添加」，有卡后不显示。
        bool AddShown() => ((StackPanel)Field(window, "_rows")).Children.OfType<Button>().Any(button => button.Content as string == "打开卡库添加");
        Assert(Cards(window, "全力").Count == 0 && AddShown(), "Empty customization list does not offer 打开卡库添加");
        Cards(window, "全力")[547] = new Dictionary<int, decimal>();
        Cards(window, "集中")[547] = new Dictionary<int, decimal>();
        Call(window, "Render");
        var inputs = ((StackPanel)Field(window, "_rows")).GetLogicalDescendants().OfType<NumericUpDown>().ToArray();
        // 单独打开时没有卡牌面板：只显示定制项目，不显示「优先获取」开关。
        Assert(!window.GetLogicalDescendants().OfType<ToggleSwitch>().Any(), "Standalone customization panel shows the acquisition switch");
        Assert(!window.GetLogicalDescendants().OfType<TextBox>().Any(), "Customization panel still has a search box");
        Assert(!AddShown(), "Customization panel shows 打开卡库添加 while the list has cards");
        Assert(inputs.Length == 3 && inputs[0].Maximum == 3 && inputs[1].Maximum == 1, "Option controls/maxima differ");
        var untouched = File.ReadAllText(path);
        foreach (var text in new[] { "4", "1.5", "abc", "" })
        {
            inputs[0].Text = text;
            Call(window, "Save");
            Assert(File.ReadAllText(path) == untouched, "Invalid typed count was saved or silently clipped: " + text);
        }
        inputs[0].Value = 2;
        inputs[0].Text = "2";
        inputs[1].Value = 1;
        Call(window, "Save");
        var again = Open();
        Assert(((Dictionary<int, decimal>)Cards(again, "全力")[547]!)[73] == 2, "Count save/reopen failed");
        Assert(((Dictionary<int, decimal>)Cards(again, "集中")[547]!).Count == 0, "Profession isolation/empty import failed");
        // 职业由「HIF 策略」页统一切换。
        window.Profession = "集中";
        Assert((string)Field(window, "_profession") == "集中", "Profession switch failed");
        window.Profession = "全力";
        Assert(((Dictionary<int, decimal>)Cards(window, "全力")[547]!)[73] == 2, "Switch lost count edits");

        var saved = File.ReadAllText(path);
        foreach (var invalid in new decimal[] { -1, 4, 1.5m })
        {
            ((Dictionary<int, decimal>)Cards(again, "全力")[547]!)[73] = invalid;
            Call(again, "Save");
            Assert(File.ReadAllText(path) == saved, "Invalid count overwrote configuration");
        }
        ((Dictionary<int, decimal>)Cards(again, "全力")[547]!)[73] = 2;
        ((Dictionary<int, decimal>)Cards(again, "全力")[547]!)[999] = 1;
        Call(again, "Save");
        Assert(File.ReadAllText(path) == saved, "Invalid option overwrote configuration");
        File.WriteAllText(path, saved + "\n");
        Call(window, "Save");
        Assert(File.ReadAllText(path) == saved + "\n", "Concurrent edit was overwritten");
        Assert(((TextBlock)Field(window, "_status")).Text!.Contains("其他窗口"), "Conflict feedback missing");
        File.WriteAllText(path, saved);

        foreach (var value in new JToken[] { new JValue(-1), new JValue(4), new JValue(1.5), new JValue(true) })
        {
            var invalid = JObject.Parse(saved);
            invalid["profiles"]!["全力"]!["547"]!["73"] = value;
            File.WriteAllText(path, invalid.ToString());
            var rejected = new HifCustomCardPanel("全力");
            Assert(!(bool)Field(rejected, "_loaded"), "Malformed file was silently accepted");
        }
        File.WriteAllText(path, saved);
        var visual = Open();
        QaHost.Show(visual);
        Avalonia.Threading.Dispatcher.UIThread.RunJobs();
        var content = (Control)visual.Content!;
        ((Grid)content).Background = Avalonia.Media.Brushes.White;
        content.Measure(new Size(900, 670));
        content.Arrange(new Rect(0, 0, 900, 670));
        using var bitmap = new RenderTargetBitmap(new PixelSize(900, 670));
        bitmap.Render(content);
        bitmap.Save(Path.Combine(root, "custom-counts.png"), new PngBitmapEncoderOptions());
        QaHost.Close(visual);
        Console.WriteLine("Customization counts: old-config notice, controls, round trip, professions, invalid values and conflict checks passed.");
    }
}
