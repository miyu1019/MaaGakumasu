using System.Globalization;
using System.Reflection;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 授业换出卡选项（acquisition.swap_out_card_ids / swap_out_options 整数键、无未接线 auto_clear_trouble 控件且兼容保留历史 JSON 字段）。</summary>
static class SwapOutOptionsQa
{
    static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(window)!;
    static void Invoke(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(window, null);
    static void Check(bool condition, string message) { if (!condition) throw new Exception(message); }

    public static void Run(string root)
    {
        var path = HifStrategyV2Store.StrategyPath;
        var backup = File.ReadAllBytes(path);
        var catalog = HifStrategyCatalog.Load();
        try
        {
            var id1 = catalog.CardIdByName["スポットライト+"];
            var id2 = catalog.CardIdByName["魅惑の視線+"];
            var key1 = id1.ToString(CultureInfo.InvariantCulture);
            var key2 = id2.ToString(CultureInfo.InvariantCulture);

            var before = JObject.Parse(File.ReadAllText(path));
            var acq = (JObject)before["professions"]!["集中"]!["acquisition"]!;
            acq["swap_out_card_ids"] = new JArray(id1, id2);
            acq["swap_out_options"] = new JObject();
            // 保留历史可选字段以验证向后兼容读取不报错且写回不破坏。
            acq["auto_clear_trouble"] = true;
            File.WriteAllText(path, before.ToString());

            var window = new HifPriorityPanel("集中", initialSwapOutMode: true);
            Check((bool)Field(window, "_loaded"), "Swap-out panel failed to load strategy_v2.json");
            var rows = (StackPanel)Field(window, "_rows");
            var cards = rows.Children.OfType<HifTileGrid>().Single(panel => panel.Name == "swap-out").Children.OfType<Border>().ToArray();
            Check(cards.Length == 2, "Expected two individual card tiles");
            var controls = cards.Select(card => card.GetLogicalDescendants().OfType<CheckBox>().ToArray()).ToArray();
            Check(controls.All(row => row.Length == 2 && row.All(check => check.IsChecked == true)), "New switches must default on");
            controls[0][0].IsChecked = false;
            controls[0][1].IsChecked = false;
            Check(!window.GetLogicalDescendants().OfType<CheckBox>()
                .Any(c => ((string?)c.Content ?? "").Contains("自动清理干扰卡")),
                "Removed auto_clear_trouble checkbox must not be rendered in swap-out panel");

            Invoke(window, "SaveCore");
            var saved = JObject.Parse(File.ReadAllText(path));
            var savedAcq = (JObject)saved["professions"]!["集中"]!["acquisition"]!;
            var policy = savedAcq["swap_out_options"]![key1]!;
            Check((bool)policy["prefer_uncustomized"]! == false && (bool)policy["allow_customized"]! == false,
                "Explicit false swap_out_options values were lost");
            Check((bool)savedAcq["auto_clear_trouble"]! == true, "Legacy auto_clear_trouble JSON field was mutated unexpectedly");
            Check(JToken.DeepEquals(before["professions"]!["集中"]!["battle"], saved["professions"]!["集中"]!["battle"]),
                "Saving swap-out options mutated battle configuration");
            Check(JToken.DeepEquals(before["professions"]!["全力"], saved["professions"]!["全力"]),
                "Saving swap-out options leaked to 全力");

            var reopened = new HifPriorityPanel("集中", initialSwapOutMode: true);
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            var rules = (JObject)reopenedStore.Acquisition("集中")["swap_out_options"]!;
            Check((bool)rules[key1]!["allow_customized"]! == false && (bool)rules[key1]!["prefer_uncustomized"]! == false,
                "Reopen reset saved swap-out switches");
            Check(rules[key2] == null && ((JObject)reopenedStore.Acquisition("全力")["swap_out_options"]!).Count == 0,
                "Switches leaked to another card or profession");
            QaHost.Close(window);
            QaHost.Close(reopened);
            Console.WriteLine("Swap-out panel (Schema v2) passed: integer card_id keys, per-card defaults on, explicit false save/reopen, no unwired auto_clear_trouble checkbox, legacy field compatibility preserved.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
