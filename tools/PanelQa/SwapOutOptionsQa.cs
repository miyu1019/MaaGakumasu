using System.Globalization;
using System.Reflection;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 授业换出卡选项（acquisition.swap_out_card_ids / swap_out_options / swap_out_upgrade_policy 整数键、逐卡强化偏好与默认值省略、无未接线 auto_clear_trouble 控件且兼容保留历史 JSON 字段）。</summary>
static class SwapOutOptionsQa
{
    static object Field(object window, string name) => window.GetType()
        .GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(window)!;
    static void Invoke(object window, string name) => window.GetType()
        .GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(window, null);
    static void Check(bool condition, string message) { if (!condition) throw new Exception(message); }
    static void Pump(int rounds = 3)
    {
        for (var i = 0; i < rounds; i++)
            Dispatcher.UIThread.RunJobs(DispatcherPriority.Loaded);
    }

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
            acq.Remove("swap_out_upgrade_policy");
            // 保留历史可选字段以验证向后兼容读取不报错且写回不破坏。
            acq["auto_clear_trouble"] = true;
            File.WriteAllText(path, before.ToString());

            var window = new HifPriorityPanel("集中", initialSwapOutMode: true);
            Check((bool)Field(window, "_loaded"), "Swap-out panel failed to load strategy_v2.json");
            var store = (HifStrategyV2Store)Field(window, "_store");
            var settings = (WrapPanel)Field(window, "_settings");
            var rows = (StackPanel)Field(window, "_rows");

            // B4 全局「换出强化卡策略」下拉与说明 Tooltip（默认 prefer_unupgraded 且省略 JSON 键）。
            var globalPolicyTip = settings.GetLogicalDescendants().OfType<TooltipBlock>()
                .Single(t => t.Name == "SwapOutUpgradePolicyTooltip");
            var globalPolicyBox = settings.GetLogicalDescendants().OfType<ComboBox>()
                .Single(c => c.Name == "SwapOutUpgradePolicyComboBox");
            Check(globalPolicyTip.TooltipText.Contains("继承强化") && globalPolicyTip.TooltipText.Contains("已定制"),
                "SwapOutUpgradePolicyTooltip text mismatch: " + globalPolicyTip.TooltipText);
            Check(globalPolicyBox.SelectedIndex == 0
                && ((IList<string>)globalPolicyBox.ItemsSource!).SequenceEqual([
                    "不继承 +：优先换出未强化版",
                    "仅优先获取卡继承 +：换出强化版（其余换未强化版）",
                    "全部继承 +：优先换出强化版"
                ]),
                "SwapOutUpgradePolicyComboBox default or labels mismatch");
            Check(!store.Acquisition("集中").ContainsKey("swap_out_upgrade_policy"),
                "Default swap_out_upgrade_policy should stay omitted initially");

            var cards = rows.Children.OfType<HifTileGrid>().Single(panel => panel.Name == "swap-out").Children.OfType<Border>().ToArray();
            Check(cards.Length == 2, "Expected two individual card tiles");
            var controls = cards.Select(card => card.GetLogicalDescendants().OfType<CheckBox>().ToArray()).ToArray();
            Check(controls.All(row => row.Length == 2 && row.All(check => check.IsChecked == true)), "New switches must default on");
            var upgradePrefBoxes = cards.Select(card =>
                card.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "SwapOutUpgradePreferenceComboBox")).ToArray();
            Check(upgradePrefBoxes.All(box => box.SelectedIndex == 0
                && ((IList<string>)box.ItemsSource!).SequenceEqual(["跟随全局", "优先换出未强化版", "优先换出强化版"])),
                "Per-card SwapOutUpgradePreferenceComboBox default or labels mismatch");
            var allowTips = cards.Select(card =>
                card.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "SwapOutAllowCustomizedTooltip")).ToArray();
            Check(allowTips.All(tip => tip.TooltipText.Contains("换出时保护定制版")),
                "SwapOutAllowCustomizedTooltip missing protect_from_swap_out precedence note");

            controls[0][0].IsChecked = false;
            controls[0][1].IsChecked = false;
            Pump();
            Check(!controls[0][0].IsEnabled, "Unchecking 允许换出定制版 should disable 优先换出未定制版");
            globalPolicyBox.SelectedIndex = 1; // inherit_for_preferred
            upgradePrefBoxes[0].SelectedIndex = 2; // prefer_upgraded
            upgradePrefBoxes[1].SelectedIndex = 1; // prefer_unupgraded
            Pump();
            Check(!window.GetLogicalDescendants().OfType<CheckBox>()
                .Any(c => ((string?)c.Content ?? "").Contains("自动清理干扰卡")),
                "Removed auto_clear_trouble checkbox must not be rendered in swap-out panel");
            Check(window.HelpText.Contains("换出强化卡策略") && window.HelpText.Contains("继承"),
                "Swap-out HelpText missing B4 upgrade policy documentation");

            Invoke(window, "SaveCore");
            var saved = JObject.Parse(File.ReadAllText(path));
            var savedAcq = (JObject)saved["professions"]!["集中"]!["acquisition"]!;
            var policy = savedAcq["swap_out_options"]![key1]!;
            var policy2 = savedAcq["swap_out_options"]![key2]!;
            Check((string?)savedAcq["swap_out_upgrade_policy"] == "inherit_for_preferred",
                "Global swap_out_upgrade_policy did not persist: " + savedAcq["swap_out_upgrade_policy"]);
            Check((bool)policy["prefer_uncustomized"]! == false && (bool)policy["allow_customized"]! == false
                && (string?)policy["upgrade_preference"] == "prefer_upgraded",
                "Explicit false or upgrade_preference swap_out_options values were lost: " + policy);
            Check((string?)policy2["upgrade_preference"] == "prefer_unupgraded",
                "Card 2 upgrade_preference was lost: " + policy2);
            Check((bool)savedAcq["auto_clear_trouble"]! == true, "Legacy auto_clear_trouble JSON field was mutated unexpectedly");
            Check(JToken.DeepEquals(before["professions"]!["集中"]!["battle"], saved["professions"]!["集中"]!["battle"]),
                "Saving swap-out options mutated battle configuration");
            Check(JToken.DeepEquals(before["professions"]!["全力"], saved["professions"]!["全力"]),
                "Saving swap-out options leaked to 全力");

            var reopened = new HifPriorityPanel("集中", initialSwapOutMode: true);
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            var reopenedSettings = (WrapPanel)Field(reopened, "_settings");
            var reopenedRows = (StackPanel)Field(reopened, "_rows");
            var reopenedGlobalBox = reopenedSettings.GetLogicalDescendants().OfType<ComboBox>()
                .Single(c => c.Name == "SwapOutUpgradePolicyComboBox");
            var reopenedCards = reopenedRows.Children.OfType<HifTileGrid>()
                .Single(panel => panel.Name == "swap-out").Children.OfType<Border>().ToArray();
            var reopenedPrefBoxes = reopenedCards.Select(card =>
                card.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "SwapOutUpgradePreferenceComboBox")).ToArray();
            var rules = (JObject)reopenedStore.Acquisition("集中")["swap_out_options"]!;
            Check(reopenedGlobalBox.SelectedIndex == 1
                && (string?)reopenedStore.Acquisition("集中")["swap_out_upgrade_policy"] == "inherit_for_preferred",
                "Reopen did not restore global swap_out_upgrade_policy");
            Check((bool)rules[key1]!["allow_customized"]! == false
                && (bool)rules[key1]!["prefer_uncustomized"]! == false
                && (string?)rules[key1]!["upgrade_preference"] == "prefer_upgraded"
                && reopenedPrefBoxes[0].SelectedIndex == 2
                && (string?)rules[key2]!["upgrade_preference"] == "prefer_unupgraded"
                && reopenedPrefBoxes[1].SelectedIndex == 1,
                "Reopen reset saved swap-out switches or per-card upgrade_preference");
            Check(((JObject)reopenedStore.Acquisition("全力")["swap_out_options"]!).Count == 0
                && !reopenedStore.Acquisition("全力").ContainsKey("swap_out_upgrade_policy"),
                "Switches or swap_out_upgrade_policy leaked to another profession");

            // 复归默认值（全局=prefer_unupgraded、卡2=inherit）保存后必须省略默认键并清理空选项条目。
            reopenedGlobalBox.SelectedIndex = 0;
            reopenedPrefBoxes[1].SelectedIndex = 0;
            Pump();
            Invoke(reopened, "SaveCore");
            var cleanedDiskAcq = (JObject)JObject.Parse(File.ReadAllText(path))["professions"]!["集中"]!["acquisition"]!;
            var cleanedOpts = (JObject)cleanedDiskAcq["swap_out_options"]!;
            Check(!cleanedDiskAcq.ContainsKey("swap_out_upgrade_policy")
                && cleanedOpts[key2] == null
                && (string?)cleanedOpts[key1]?["upgrade_preference"] == "prefer_upgraded",
                "Resetting global policy or card 2 upgrade_preference did not omit defaults cleanly: " + cleanedDiskAcq);

            QaHost.Close(window);
            QaHost.Close(reopened);
            Console.WriteLine("Swap-out panel (Schema v2) passed: integer card_id keys, per-card defaults on, explicit false save/reopen, B4 global swap_out_upgrade_policy & per-card upgrade_preference roundtrip & default omission, no unwired auto_clear_trouble checkbox, legacy field compatibility preserved.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
