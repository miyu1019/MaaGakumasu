using System.Globalization;
using System.Reflection;
using Avalonia.Controls;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 模块化职业配置分享（HifPriorityShare v2）：整数主键、模块选择、预览解析、职业隔离与非法包拒绝。</summary>
static class PriorityShareQa
{
    static object Field(object target, string name) =>
        target.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(target)!;
    static object? Invoke(object target, string method, params object[] args) =>
        target.GetType().GetMethod(method, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(target, args);
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }

    public static void Run(string root)
    {
        var path = HifStrategyV2Store.StrategyPath;
        var before = File.ReadAllText(path);
        var backupBytes = File.ReadAllBytes(path);
        var original = JObject.Parse(before);
        var catalog = HifStrategyCatalog.Load();
        var panel = new HifPriorityPanel("集中");
        HifPriorityPanel? reopened = null;
        try
        {
            Check((bool)Field(panel, "_loaded"), "HifPriorityPanel failed to load strategy_v2.json");
            var store = (HifStrategyV2Store)Field(panel, "_store");

            // 1. 通用战斗设置条联动（未配置卡策略 + 按剩余回合切换 + 优先强化卡）。
            var settings = (WrapPanel)Field(panel, "_settings");
            var controls = settings.Children.OfType<StackPanel>().SelectMany(row => row.Children).ToArray();
            var policyBox = controls.OfType<ComboBox>().First(c => ((IList<string>)c.ItemsSource!)[0].StartsWith("默认"));
            var policyItems = (IList<string>)policyBox.ItemsSource!;
            Check(policyItems.Count == 4 && policyItems.All(item => !item.Contains("智能")), "Removed smart policy still exposed in policyBox");
            var remainingTurnsIndex = policyItems.IndexOf("按剩余回合切换");
            Check(remainingTurnsIndex == 3, "Unexpected remaining_turns policy index: " + remainingTurnsIndex);
            var phaseRow = settings.Children.OfType<StackPanel>().First(row => row.Children.OfType<TextBlock>().Any(t => t.Text == "收尾：剩余回合 ≤"));
            Check(!phaseRow.IsVisible, "Default policy shows phase controls");
            policyBox.SelectedIndex = remainingTurnsIndex; // remaining_turns
            Check(phaseRow.IsVisible, "Phase controls did not appear for remaining_turns");
            phaseRow.Children.OfType<NumericUpDown>().Single().Value = 4;
            phaseRow.Children.OfType<ComboBox>().First().SelectedIndex = 2; // active
            controls.OfType<CheckBox>().Single(c => (string?)c.Content == "优先使用强化卡").IsChecked = true;
            var editedPkg = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.RequiredModules, catalog);
            var editedPref = editedPkg["data"]!["battle"]!["unconfigured_card_preference"]!;
            Check((string?)editedPkg["data"]!["battle"]!["unconfigured_card_policy"] == "remaining_turns"
                && (int)editedPref["remaining_turns_lte"]! == 4
                && (string?)editedPref["early"] == "active"
                && (bool)editedPref["prefer_upgraded"]!, "Preference controls did not update strategy_v2 battle data");
            policyBox.SelectedIndex = 0;
            Check(!phaseRow.IsVisible, "Phase controls did not hide");

            // 2. 模块化导出：默认仅含 battle + sequences；全模块导出含 5 模块且 SummarizeModule 解析正式日文名。
            var minExport = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.RequiredModules, catalog);
            Check((string?)minExport["format"] == HifPriorityShare.Format && (int?)minExport["version"] == 2, "Share header mismatch");
            Check(minExport["data"]!["schedule"] == null && minExport["data"]!["acquisition"] == null && minExport["data"]!["drinks"] == null,
                "Optional modules leaked into required-only export");
            var fullExport = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.AllModules, catalog);
            foreach (var mod in HifPriorityShare.AllModules)
            {
                var summary = HifPriorityShare.SummarizeModule(fullExport, mod, catalog);
                Check(!string.IsNullOrWhiteSpace(summary), "Module summary empty: " + mod);
            }
            var scheduleSummary = HifPriorityShare.SummarizeModule(fullExport, "schedule", catalog);
            Check(scheduleSummary.Contains("授业1=") && scheduleSummary.Contains("授业2=")
                  && scheduleSummary.Contains("第3/6天=") && scheduleSummary.Contains("二次换卡="),
                "Schedule summary missing active profession workflow fields: " + scheduleSummary);
            Check(!scheduleSummary.Contains("本战1分数线") && !scheduleSummary.Contains("本战2败退") && !scheduleSummary.Contains("选拔回忆"),
                "Schedule summary still shows removed task-level fields: " + scheduleSummary);
            Check(HifPriorityShare.SummarizeModule(fullExport, "sequences", catalog).Contains("国民的アイドル+"),
                "Sequence summary did not resolve Japanese card name from catalog");
            Check(HifPriorityShare.SummarizeModule(fullExport, "drinks", catalog).Contains("初星黒酢"),
                "Drinks summary did not resolve Japanese drink name from catalog");

            // 含 schedule 模块（及历史可选字段与 heal_reserve/drink_reserve）的完整分享包导入导出正常通过。
            var fullWithLegacy = (JObject)fullExport.DeepClone();
            var fullSched = (JObject)fullWithLegacy["data"]!["schedule"]!;
            fullSched["day3_action"] = "supply";
            fullSched["day6_action"] = "consult";
            fullSched["rest_days"] = new JArray();
            fullSched["second_swap_mode"] = "consult_delete";
            fullSched["exam1_retry_threshold"] = 750000;
            ((JObject)fullSched["custom_shop"]!)["heal_reserve"] = 140;
            ((JObject)fullSched["custom_shop"]!)["drink_reserve"] = 90;
            var legacySummary = HifPriorityShare.SummarizeModule(fullWithLegacy, "schedule", catalog);
            Check(legacySummary.Contains("第3/6天=支给/相谈") && legacySummary.Contains("二次换卡=相谈删卡")
                  && !legacySummary.Contains("本战1分数线") && !legacySummary.Contains("本战2败退"),
                "Updated schedule summary mismatch: " + legacySummary);
            var importedFull = HifPriorityShare.Import(store.Document, fullWithLegacy, "集中", HifPriorityShare.AllModules, catalog);
            Check((int)importedFull["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"]! == 140
                  && (int)importedFull["professions"]!["集中"]!["schedule"]!["custom_shop"]!["drink_reserve"]! == 90,
                "Full share import lost heal_reserve / drink_reserve");

            // day3_action="go_out"（外出）分享摘要、校验与导入导出无损往返。
            var goOutPkg = (JObject)fullExport.DeepClone();
            var goOutSched = (JObject)goOutPkg["data"]!["schedule"]!;
            goOutSched["day3_action"] = "go_out";
            goOutSched["day6_action"] = "rest";
            goOutSched["rest_days"] = new JArray(6);
            var goOutSummary = HifPriorityShare.SummarizeModule(goOutPkg, "schedule", catalog);
            Check(goOutSummary.Contains("第3/6天=外出/休息"), "go_out schedule summary mismatch: " + goOutSummary);
            var importedGoOut = HifPriorityShare.Import(store.Document, goOutPkg, "集中", HifPriorityShare.AllModules, catalog);
            Check((string?)importedGoOut["professions"]!["集中"]!["schedule"]!["day3_action"] == "go_out"
                  && JToken.DeepEquals(importedGoOut["professions"]!["集中"]!["schedule"]!["rest_days"], new JArray(6)),
                "go_out share import lost day3_action or rest_days");
            var roundtripGoOut = HifPriorityShare.Export(importedGoOut, "集中", HifPriorityShare.AllModules, catalog);
            Check(JToken.DeepEquals(goOutPkg, roundtripGoOut), "go_out share export/import roundtrip mismatch");
            goOutSched["day6_action"] = "consult";
            goOutSched["rest_days"] = new JArray();
            Check(HifPriorityShare.SummarizeModule(goOutPkg, "schedule", catalog).Contains("第3/6天=外出/相谈"),
                "go_out + consult schedule summary mismatch");
            var invalidDay3Pkg = (JObject)goOutPkg.DeepClone();
            invalidDay3Pkg["data"]!["schedule"]!["day3_action"] = "invalid_action";
            Check(HifPriorityShare.ValidateErrors(invalidDay3Pkg, "集中", catalog).Any(e => e.Contains("day3_action")),
                "Invalid day3_action was accepted by HifPriorityShare.ValidateErrors");

            foreach (var profession in HifStrategyV2Store.Professions)
                HifPriorityShare.Validate(HifPriorityShare.Export(store.Document, profession, HifPriorityShare.AllModules, catalog), profession, catalog);

            // 3. 区域性（de-DE 小数点）无关性。
            var data = HifPriorityShare.Validate(JObject.Parse(minExport.ToString()), "集中", catalog);
            var oldCulture = CultureInfo.CurrentCulture;
            try
            {
                CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
                data["data"]!["battle"]!["unknown_priority"] = 7.5m;
                Check((decimal)HifPriorityShare.Validate(data, "集中", catalog)["data"]!["battle"]!["unknown_priority"]! == 7.5m,
                    "Culture altered numeric priority");
            }
            finally { CultureInfo.CurrentCulture = oldCulture; }

            // 4. 仅导入 battle+sequences 时，不覆盖本职业未保存的 acquisition/drinks 及其他职业未保存编辑，且点保存前不写盘。
            var firstCardId = (int)data["data"]!["battle"]!["priority_card_ids"]![0]!;
            store.Battle("全力")["unknown_priority"] = 8.5m;
            store.Acquisition("集中")["preferred_card_ids"] = new JArray(firstCardId);
            store.Acquisition("集中")["swap_out_card_ids"] = new JArray(firstCardId);
            store.Schedule("集中")["day3_action"] = "supply";
            store.Schedule("集中")["rest_days"] = new JArray(6);

            data["data"]!["battle"]!["unknown_priority"] = 7.5m;
            data["data"]!["battle"]!["no_extra_turn_card_ids"] = new JArray(firstCardId);
            data["data"]!["battle"]!["card_rules"] = new JArray(new JObject
            {
                ["card_id"] = firstCardId,
                ["priority_override"] = 1.5m,
                ["priority_boost"] = 0,
                ["max_uses_per_battle"] = 2,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 4 },
                    new JObject { ["metric"] = "buff:concentration", ["op"] = ">=", ["value"] = 2 })
            });

            Invoke(panel, "ApplyImportedShare", data, "集中", new List<string> { "battle", "sequences" });
            Check(JToken.DeepEquals(store.Acquisition("集中")["preferred_card_ids"], new JArray(firstCardId))
                && JToken.DeepEquals(store.Acquisition("集中")["swap_out_card_ids"], new JArray(firstCardId)),
                "battle+sequences import overwrote unsaved acquisition/swap lists");
            Check((string?)store.Schedule("集中")["day3_action"] == "supply", "battle+sequences import overwrote unsaved schedule");
            Check((decimal)store.Battle("全力")["unknown_priority"]! == 8.5m, "Import overwrote another profession's unsaved edit");
            Check(File.ReadAllText(path) == before, "Import wrote to disk before user pressed Save");

            Invoke(panel, "SaveCore");
            var saved = JObject.Parse(File.ReadAllText(path));
            Check((decimal)saved["professions"]!["集中"]!["battle"]!["unknown_priority"]! == 7.5m, "Imported unknown_priority lost on save");
            Check((decimal)saved["professions"]!["全力"]!["battle"]!["unknown_priority"]! == 8.5m, "Other profession edit lost on save");
            Check(JToken.DeepEquals(saved["professions"]!["集中"]!["acquisition"]!["preferred_card_ids"], new JArray(firstCardId)),
                "Unsaved acquisition lost on save");
            foreach (var prof in HifStrategyV2Store.Professions.Where(p => p is not ("集中" or "全力")))
                Check(JToken.DeepEquals(original["professions"]![prof], saved["professions"]![prof]),
                    "Unrelated profession changed: " + prof);

            // 5. 重开往返一致。
            reopened = new HifPriorityPanel("集中");
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            var roundtrip = HifPriorityShare.Export(reopenedStore.Document, "集中", HifPriorityShare.RequiredModules, catalog);
            var expected = HifPriorityShare.Validate(data, "集中", catalog);
            Check(JToken.DeepEquals(expected, roundtrip), "Share/save/reopen lost v2 strategy values");

            // 6. 拒收各类非法分享包（旧 v1、错职业、缺必选模块、字符串/未知/重复 ID、小数、循环编排、左侧 Buff Fail-Safe 违规）。
            foreach (var mutate in new Action<JObject>[]
            {
                d => d["format"] = "legacy-v1",
                d => d["version"] = 1,
                d => d["profession"] = "全力",
                d => d["modules"] = new JArray("battle"),
                d => d["modules"] = new JArray("battle", "sequences", "drinks"), // missing data.drinks
                d => d["data"]!["battle"]!["priority_card_ids"]![0] = 999999,
                d => d["data"]!["battle"]!["priority_card_ids"]![0] = "国民的アイドル+",
                d => ((JArray)d["data"]!["battle"]!["priority_card_ids"]!).Add(firstCardId),
                d => d["data"]!["battle"]!["unknown_priority"] = "7.5",
                d => d["data"]!["battle"]!["unconfigured_card_preference"]!["mode"] = "invalid",
                d => d["data"]!["battle"]!["unconfigured_card_preference"]!["remaining_turns_lte"] = 3.5,
                d => d["data"]!["battle"]!["unconfigured_card_preference"]!["prefer_upgraded"] = "true",
                d => d["data"]!["battle"]!["card_rules"]![0]!["conditions"]![0]!["value"] = 2.5,
                d => d["data"]!["battle"]!["card_rules"]![0]!["conditions"]![1] = new JObject { ["metric"] = "buff:concentration", ["op"] = "==", ["value"] = 0 },
                d => d["data"]!["battle"]!["card_rules"]![0]!["conditions"]![1] = new JObject { ["metric"] = "buff:good_condition", ["op"] = "<=", ["value"] = 0 },
                d => d["data"]!["sequences"] = new JArray(new JObject
                {
                    ["id"] = "seq_cycle",
                    ["source_card_id"] = firstCardId,
                    ["target_card_ids"] = new JArray(firstCardId),
                    ["wait_turns"] = 2,
                    ["wait_after_success"] = false,
                    ["target_policy"] = "normal",
                    ["drinks"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray(), ["waiting"] = new JArray(), ["targets"] = new JObject() }
                }),
                d => d["data"]!["sequences"] = new JArray(new JObject
                {
                    ["id"] = "seq_bad_drink",
                    ["source_card_id"] = firstCardId,
                    ["target_card_ids"] = new JArray(),
                    ["wait_turns"] = 0,
                    ["wait_after_success"] = false,
                    ["target_policy"] = "normal",
                    ["drinks"] = new JObject { ["before"] = new JArray(99999), ["after"] = new JArray(), ["waiting"] = new JArray(), ["targets"] = new JObject() }
                })
            })
            {
                var invalid = (JObject)expected.DeepClone();
                mutate(invalid);
                var unchanged = HifPriorityShare.Export(reopenedStore.Document, "集中", HifPriorityShare.AllModules, catalog);
                try
                {
                    Invoke(reopened, "ApplyImportedShare", invalid, "集中", new List<string> { "battle", "sequences" });
                    throw new Exception("Invalid v2 share package accepted: " + invalid.ToString(Newtonsoft.Json.Formatting.None));
                }
                catch (TargetInvocationException error) when (error.InnerException is InvalidOperationException) { }
                Check(JToken.DeepEquals(unchanged, HifPriorityShare.Export(reopenedStore.Document, "集中", HifPriorityShare.AllModules, catalog)),
                    "Failed import mutated editor document");
            }

            Console.WriteLine("Priority sharing (Schema v2) passed: modular export/import, catalog name summaries, culture, profession isolation, save/reopen and invalid/Fail-Safe rejection.");
        }
        finally
        {
            QaHost.Close(panel);
            if (reopened != null) QaHost.Close(reopened);
            File.WriteAllBytes(path, backupBytes);
        }
    }
}
