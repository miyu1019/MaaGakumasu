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

            // 1. 通用战斗设置条联动（自动分层/收尾回合阈值可见性 + 按剩余回合切换 + 优先强化卡）。
            var settings = (WrapPanel)Field(panel, "_settings");
            var controls = settings.Children.OfType<StackPanel>().SelectMany(row => row.Children).ToArray();
            var policyBox = controls.OfType<ComboBox>().Single(c => c.Name == "UnconfiguredPolicyComboBox");
            var policyItems = (IList<string>)policyBox.ItemsSource!;
            Check(policyItems.Count == 4
                && policyItems[0] == "自动分层（推荐：前期增益，收尾出分）"
                && policyItems.All(item => !item.Contains("智能")), "Unexpected unconfigured policy labels: " + string.Join(", ", policyItems));
            var remainingTurnsIndex = policyItems.IndexOf("按剩余回合切换");
            Check(remainingTurnsIndex == 3, "Unexpected remaining_turns policy index: " + remainingTurnsIndex);
            var phaseRow = settings.Children.OfType<StackPanel>().Single(row => row.Name == "UnconfiguredPhasePanel");
            var phaseTypesRow = phaseRow.Children.OfType<StackPanel>().Single(row => row.Name == "UnconfiguredPhaseTypesPanel");
            var turnsInput = phaseRow.Children.OfType<NumericUpDown>().Single(n => n.Name == "UnconfiguredLateTurnsInput");
            Check(phaseRow.IsVisible, "Default policy (auto-tiered) must show late-turns threshold control");
            Check(!phaseTypesRow.IsVisible, "Default policy must hide early/late card-type selectors");
            // default 模式下直接调收尾阈值：保持 policy=default / mode=none，仅更新 remaining_turns_lte。
            turnsInput.Value = 5;
            var defaultEditedPkg = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.RequiredModules, catalog);
            var defaultEditedPref = defaultEditedPkg["data"]!["battle"]!["unconfigured_card_preference"]!;
            Check((string?)defaultEditedPkg["data"]!["battle"]!["unconfigured_card_policy"] == "default"
                && (string?)defaultEditedPref["mode"] == "none"
                && (int)defaultEditedPref["remaining_turns_lte"]! == 5,
                "Default policy late-turns edit did not preserve default/none or update remaining_turns_lte");
            // 优先精神卡 / 行动卡模式隐藏阈值与前期/收尾类型下拉。
            policyBox.SelectedIndex = 1; // mental
            Check(!phaseRow.IsVisible && !phaseTypesRow.IsVisible, "Mental policy must hide phase controls");
            policyBox.SelectedIndex = 2; // active
            Check(!phaseRow.IsVisible && !phaseTypesRow.IsVisible, "Active policy must hide phase controls");
            // 按剩余回合切换模式同时展示阈值与前期/收尾类型下拉。
            policyBox.SelectedIndex = remainingTurnsIndex; // remaining_turns
            Check(phaseRow.IsVisible && phaseTypesRow.IsVisible, "Phase controls did not appear for remaining_turns");
            turnsInput.Value = 4;
            phaseTypesRow.Children.OfType<ComboBox>().First().SelectedIndex = 2; // active
            controls.OfType<CheckBox>().Single(c => (string?)c.Content == "优先使用强化卡").IsChecked = true;
            var editedPkg = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.RequiredModules, catalog);
            var editedPref = editedPkg["data"]!["battle"]!["unconfigured_card_preference"]!;
            Check((string?)editedPkg["data"]!["battle"]!["unconfigured_card_policy"] == "remaining_turns"
                && (int)editedPref["remaining_turns_lte"]! == 4
                && (string?)editedPref["early"] == "active"
                && (bool)editedPref["prefer_upgraded"]!, "Preference controls did not update strategy_v2 battle data");
            policyBox.SelectedIndex = 0; // default
            Check(phaseRow.IsVisible, "Switching back to default policy must keep late-turns threshold visible");
            Check(!phaseTypesRow.IsVisible, "Switching back to default policy must hide early/late card-type selectors");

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

            // 2b. Battle v2 新可选字段（B1 压缩插入位/排除卡、B2 安全再动开关、B4 换出强化策略、B5 饮料单回合最多）分享摘要、默认省略与导入导出往返。
            var v2Pkg = (JObject)fullExport.DeepClone();
            var v2Battle = (JObject)v2Pkg["data"]!["battle"]!;
            var v2Acq = (JObject)v2Pkg["data"]!["acquisition"]!;
            var v2Drinks = (JObject)v2Pkg["data"]!["drinks"]!;
            var v2SwapId = catalog.CardIdByName["スポットライト+"];
            var v2SwapKey = v2SwapId.ToString(CultureInfo.InvariantCulture);
            var v2ExclId = catalog.CardIdByName["衝動+"];
            v2Battle["early_deck_compression"] = new JObject
            {
                ["enabled"] = true,
                ["min_remaining_turns"] = 4,
                ["scope"] = "unconfigured_only",
                ["priority"] = 11.5m,
                ["prioritize_safe_extra_play"] = false,
                ["exclude_card_ids"] = new JArray(v2ExclId)
            };
            v2Acq["swap_out_card_ids"] = new JArray(v2SwapId);
            v2Acq["swap_out_upgrade_policy"] = "inherit_for_preferred";
            v2Acq["swap_out_options"] = new JObject
            {
                [v2SwapKey] = new JObject
                {
                    ["prefer_uncustomized"] = true,
                    ["allow_customized"] = true,
                    ["upgrade_preference"] = "prefer_upgraded"
                }
            };
            var v2DrinkRules = (JArray)v2Drinks["battle_rules"]!;
            var v2Rule14 = v2DrinkRules.OfType<JObject>().FirstOrDefault(r => (int?)r["drink_id"] == 14);
            if (v2Rule14 != null)
            {
                v2Rule14["max_uses_per_turn"] = 1;
            }
            else
            {
                v2DrinkRules.Add(new JObject
                {
                    ["id"] = "dr_14_qa_cap",
                    ["drink_id"] = 14,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 6,
                    ["max_uses_per_turn"] = 1,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                });
            }
            var v2BattleSum = HifPriorityShare.SummarizeModule(v2Pkg, "battle", catalog);
            Check(v2BattleSum.Contains("限1回卡插入位=11.5")
                  && v2BattleSum.Contains("先打安全再动卡=关")
                  && v2BattleSum.Contains("不参与早中期优先出限1回卡 1 张")
                  && !v2BattleSum.Contains("早中期压缩")
                  && !v2BattleSum.Contains("自动压缩"),
                "Battle v2 share summary mismatch: " + v2BattleSum);
            var v2AcqSum = HifPriorityShare.SummarizeModule(v2Pkg, "acquisition", catalog);
            Check(v2AcqSum.Contains("换出强化卡策略=仅优先获取卡继承 +：换出强化版（其余换未强化版）")
                  && v2AcqSum.Contains("单卡换出强化偏好 1 张"),
                "Acquisition v2 share summary mismatch: " + v2AcqSum);
            var v2DrinkSum = HifPriorityShare.SummarizeModule(v2Pkg, "drinks", catalog);
            Check(v2DrinkSum.Contains("单回合最多 1 瓶"),
                "Drinks v2 share summary mismatch: " + v2DrinkSum);

            var v2Imported = HifPriorityShare.Import(store.Document, v2Pkg, "集中", HifPriorityShare.AllModules, catalog);
            var v2Roundtrip = HifPriorityShare.Export(v2Imported, "集中", HifPriorityShare.AllModules, catalog);
            var rtEdc = (JObject)v2Roundtrip["data"]!["battle"]!["early_deck_compression"]!;
            Check((decimal)rtEdc["priority"]! == 11.5m
                  && (bool)rtEdc["prioritize_safe_extra_play"]! == false
                  && ((JArray)rtEdc["exclude_card_ids"]!).Select(t => (int)t!).SequenceEqual([v2ExclId])
                  && (string?)v2Roundtrip["data"]!["acquisition"]!["swap_out_upgrade_policy"] == "inherit_for_preferred"
                  && (string?)v2Roundtrip["data"]!["acquisition"]!["swap_out_options"]![v2SwapKey]!["upgrade_preference"] == "prefer_upgraded"
                  && ((JArray)v2Roundtrip["data"]!["drinks"]!["battle_rules"]!).OfType<JObject>()
                      .Any(r => (int?)r["drink_id"] == 14 && (int?)r["max_uses_per_turn"] == 1),
                "Battle v2 share export/import roundtrip lost optional fields");

            // 显式默认值在导入/导出后自动省略，且不污染摘要。
            var v2DefaultPkg = (JObject)v2Pkg.DeepClone();
            var v2DefEdc = (JObject)v2DefaultPkg["data"]!["battle"]!["early_deck_compression"]!;
            v2DefEdc["priority"] = JValue.CreateNull();
            v2DefEdc["prioritize_safe_extra_play"] = true;
            v2DefEdc["exclude_card_ids"] = new JArray();
            v2DefaultPkg["data"]!["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
            v2DefaultPkg["data"]!["acquisition"]!["swap_out_options"]![v2SwapKey]!["upgrade_preference"] = "inherit";
            foreach (var r in ((JArray)v2DefaultPkg["data"]!["drinks"]!["battle_rules"]!).OfType<JObject>())
                r["max_uses_per_turn"] = JValue.CreateNull();
            var v2DefImported = HifPriorityShare.Import(store.Document, v2DefaultPkg, "集中", HifPriorityShare.AllModules, catalog);
            var v2DefRoundtrip = HifPriorityShare.Export(v2DefImported, "集中", HifPriorityShare.AllModules, catalog);
            var rtDefEdc = (JObject)v2DefRoundtrip["data"]!["battle"]!["early_deck_compression"]!;
            var rtDefAcq = (JObject)v2DefRoundtrip["data"]!["acquisition"]!;
            Check(!rtDefEdc.ContainsKey("priority")
                  && !rtDefEdc.ContainsKey("prioritize_safe_extra_play")
                  && !rtDefEdc.ContainsKey("exclude_card_ids")
                  && !rtDefAcq.ContainsKey("swap_out_upgrade_policy")
                  && !((JObject)rtDefAcq["swap_out_options"]![v2SwapKey]!).ContainsKey("upgrade_preference")
                  && ((JArray)v2DefRoundtrip["data"]!["drinks"]!["battle_rules"]!).OfType<JObject>()
                      .All(r => !r.ContainsKey("max_uses_per_turn")),
                "Default Battle v2 share optional fields were not omitted on import/export");
            Check(!HifPriorityShare.SummarizeModule(v2DefRoundtrip, "battle", catalog).Contains("限1回卡插入位")
                  && !HifPriorityShare.SummarizeModule(v2DefRoundtrip, "acquisition", catalog).Contains("换出强化卡策略")
                  && !HifPriorityShare.SummarizeModule(v2DefRoundtrip, "drinks", catalog).Contains("单回合最多"),
                "Default Battle v2 values polluted module summaries");

            // 多条规则均含 max_uses_per_turn 时的汇总展示校验。
            var v2MultiCap = (JObject)v2Pkg.DeepClone();
            ((JArray)v2MultiCap["data"]!["drinks"]!["battle_rules"]!).Add(new JObject
            {
                ["id"] = "dr_12_qa_cap",
                ["drink_id"] = 12,
                ["trigger"] = "remaining_turn",
                ["turn"] = 4,
                ["max_uses_per_turn"] = 2,
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });
            Check(HifPriorityShare.SummarizeModule(v2MultiCap, "drinks", catalog).Contains("单回合最多 1/2 瓶（2 条）"),
                "Multi-rule max_uses_per_turn share summary mismatch: " + HifPriorityShare.SummarizeModule(v2MultiCap, "drinks", catalog));

            // 拒收 B1/B2/B4/B5 非法字段值。
            foreach (var badMutate in new Action<JObject>[]
            {
                p => p["data"]!["battle"]!["early_deck_compression"]!["priority"] = -0.5m,
                p => p["data"]!["battle"]!["early_deck_compression"]!["prioritize_safe_extra_play"] = "false",
                p => p["data"]!["battle"]!["early_deck_compression"]!["exclude_card_ids"] = new JArray(999999),
                p => p["data"]!["acquisition"]!["swap_out_upgrade_policy"] = "auto",
                p => p["data"]!["acquisition"]!["swap_out_options"]![v2SwapKey]!["upgrade_preference"] = "invalid",
                p => ((JArray)p["data"]!["drinks"]!["battle_rules"]!).OfType<JObject>().First(r => (int?)r["drink_id"] == 14)["max_uses_per_turn"] = 0,
                p => ((JArray)p["data"]!["drinks"]!["battle_rules"]!).OfType<JObject>().First(r => (int?)r["drink_id"] == 14)["max_uses_per_turn"] = 1.5m
            })
            {
                var badPkg = (JObject)v2Pkg.DeepClone();
                badMutate(badPkg);
                Check(HifPriorityShare.ValidateErrors(badPkg, "集中", catalog).Count > 0,
                    "Invalid Battle v2 share package accepted: " + badPkg.ToString(Newtonsoft.Json.Formatting.None));
            }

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

            // 6. 拒收各类非法分享包（旧 v1、错职业、缺必选模块、缺字段防悬空冒号、模块不匹配中文映射、字符串/未知/重复 ID、小数、循环编排、左侧 Buff Fail-Safe 违规）。
            var missingErrors = HifPriorityShare.ValidateErrors(new JObject(), "集中", catalog);
            Check(missingErrors.Any(e => e.Contains("分享包格式不受支持：缺失（"))
                  && missingErrors.Any(e => e.Contains("分享包职业无效：缺失")),
                "Missing format/profession error did not show 缺失 fallback: " + string.Join("; ", missingErrors));
            try
            {
                HifPriorityShare.Import(reopenedStore.Document, minExport, "集中", ["battle", "sequences", "drinks"], catalog);
                throw new Exception("Import accepted module missing from package");
            }
            catch (InvalidOperationException ex)
            {
                Check(ex.Message.Contains("饮料策略") && !ex.Message.Contains("drinks"),
                    "missingInPkg error did not use ModuleLabel: " + ex.Message);
            }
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
