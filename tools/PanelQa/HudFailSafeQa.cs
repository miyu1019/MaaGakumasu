using System.Reflection;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

/// <summary>专项 QA ②：HUD 条件编辑器与校验层 Fail-Safe 铁律（6 项左侧 Buff 严禁 ==0/!=0/&lt;=0/&lt;1/&gt;=0 及动态职业显隐）。</summary>
internal static class HudFailSafeQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;
    static void Invoke(object instance, string name) =>
        instance.GetType().GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(instance, null);
    static void Pump() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }

    public static void Run(string root)
    {
        var path = HifStrategyV2Store.StrategyPath;
        var backup = File.ReadAllBytes(path);
        var catalog = HifStrategyCatalog.Load();
        try
        {
            // 1. 校验层：全部 6 项左侧可滚出 Buff 严禁 ==0 / !=0 / <=0 / <1 / <0 / >=0 / 负值 / 小数；放行合法正向及非零阈值。
            var expectedBuffs = new[]
            {
                "buff:good_condition", "buff:great_condition", "buff:concentration",
                "buff:good_impression", "buff:enthusiasm", "buff:enthusiastic"
            };
            Check(HifStrategyV2Store.KnownBuffMetrics.SetEquals(expectedBuffs), "KnownBuffMetrics drifted from exact 6 left-side Buffs");

            foreach (var buff in expectedBuffs)
            {
                foreach (var (op, val) in new (string, JToken)[]
                         {
                             ("==", 0), ("!=", 0), ("<=", 0), ("<", 1), ("<", 0), (">=", 0), (">=", -1), (">=", 1.5), ("==", "1")
                         })
                {
                    var errs = HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = buff, ["op"] = op, ["value"] = val });
                    Check(errs.Count > 0, $"Fail-Safe violation accepted: {buff} {op} {val}");
                }
                foreach (var (op, val) in new (string, int)[]
                         {
                             (">=", 1), (">", 0), (">", 1), ("==", 2), ("!=", 2), ("<=", 3), ("<", 2)
                         })
                {
                    var errs = HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = buff, ["op"] = op, ["value"] = val });
                    Check(errs.Count == 0, $"Valid left-side Buff condition rejected: {buff} {op} {val} -> {string.Join("; ", errs)}");
                }
            }
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "buff:nonexistent", ["op"] = ">=", ["value"] = 1 }).Count > 0,
                "Unknown left-side Buff metric was accepted");

            // 2. 固定数值仪表整数约束（仅 stamina_pct 允小数 0..100）与枚举仪表校验。
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 3.5 }).Count > 0,
                "Fractional remaining_turns was accepted");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "multiplier_pct", ["op"] = ">=", ["value"] = 150.5 }).Count > 0,
                "Fractional multiplier_pct was accepted");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "genki", ["op"] = ">=", ["value"] = -1 }).Count > 0,
                "Negative genki was accepted");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "stamina_pct", ["op"] = "<=", ["value"] = 45.5 }).Count == 0,
                "Valid fractional stamina_pct was rejected");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "stamina_pct", ["op"] = "<=", ["value"] = 100.5 }).Count > 0,
                "Out-of-range stamina_pct > 100 was accepted");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "attribute", ["op"] = "in", ["value"] = new JArray("vocal", "dance") }).Count == 0,
                "Valid attribute in-list was rejected");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "attribute", ["op"] = "in", ["value"] = new JArray() }).Count > 0,
                "Empty attribute in-list was accepted");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "strong" }).Count == 0,
                "Valid pointer_state was rejected");
            Check(HifStrategyV2Store.ValidateHudCondition(new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "invalid" }).Count > 0,
                "Invalid pointer_state was accepted");

            // 3. 原生 UI 控件 HifHudConditionEditor：按 6 职业动态显隐 + 下拉层拒设左侧 Buff == 0 / <= 0 / 0 阈值。
            foreach (var prof in HifStrategyV2Store.Professions)
            {
                var keys = HifHudConditionEditor.MetricsForProfession(prof).Select(m => m.Key).ToHashSet(StringComparer.Ordinal);
                Check(keys.Contains("full_power") == (prof is "全力" or "強気"), $"{prof}: full_power visibility mismatch");
                Check(keys.Contains("pointer_state") == (prof is "全力" or "強気"), $"{prof}: pointer_state visibility mismatch");
                Check(keys.Contains("multiplier_pct") && keys.Contains("attribute"), $"{prof}: multiplier_pct/attribute missing");
            }

            var currentProf = "集中";
            var conds = new JArray();
            var changes = 0;
            var editor = new HifHudConditionEditor(conds, () => currentProf, () => changes++);
            var host = QaHost.Show(editor);
            try
            {
                // 点击「＋ 添加战斗条件」
                var addBtn = editor.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加战斗条件");
                addBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
                Pump();
                Check(conds.Count == 1 && changes > 0, "Add HUD condition button did not append condition");

                // 切换指标至「左侧 Buff · 集中」
                var metricBox = editor.GetLogicalDescendants().OfType<ComboBox>().First();
                var metricLabels = ((IList<string>)metricBox.ItemsSource!).ToList();
                var concIdx = metricLabels.FindIndex(l => l.Contains("集中"));
                Check(concIdx >= 0, "集中 profession editor missing buff:concentration choice");
                metricBox.SelectedIndex = concIdx;
                Pump();

                var condObj = (JObject)conds[0];
                Check((string?)condObj["metric"] == "buff:concentration"
                    && (string?)condObj["op"] == ">="
                    && (int?)condObj["value"] == 1,
                    "Switching to left-side Buff did not enforce Fail-Safe default (>= 1): " + condObj);

                // 核实运算符下拉仅暴露 3 个正向 Fail-Safe 运算符，且阈值 NumericUpDown 下限为 1、尝试设 0 被夹紧至 1。
                var boxes = editor.GetLogicalDescendants().OfType<ComboBox>().ToArray();
                var opBox = boxes[1];
                var opLabels = ((IList<string>)opBox.ItemsSource!).ToList();
                Check(opLabels.Count == 3 && opLabels.All(l => l.StartsWith("≥") || l.StartsWith(">") || l.StartsWith("=")),
                    "Left-side Buff operator dropdown exposed non-positive ops: " + string.Join(", ", opLabels));
                var numInput = editor.GetLogicalDescendants().OfType<NumericUpDown>().Single();
                Check(numInput.Minimum >= 1 && numInput.ClipValueToMinMax, "Left-side Buff NumericUpDown missing Minimum>=1 or ClipValueToMinMax");
                numInput.Value = 0;
                Pump();
                Check((int)condObj["value"]! >= 1, "UI allowed buff value 0 under >=");

                // 切到 "=" 运算符并再次尝试设 0：严禁产生 buff:concentration == 0！
                var eqIdx = opLabels.FindIndex(l => l.StartsWith("="));
                Check(eqIdx >= 0, "Missing '=' operator for positive buff check");
                opBox.SelectedIndex = eqIdx;
                Pump();
                numInput = editor.GetLogicalDescendants().OfType<NumericUpDown>().Single();
                Check(numInput.Minimum >= 1, "Minimum dropped below 1 under '=' for left-side Buff");
                numInput.Value = 0;
                Pump();
                Check((string?)condObj["op"] == "==" && (int)condObj["value"]! >= 1, "UI allowed buff:concentration == 0");
                Check(HifStrategyV2Store.ValidateHudCondition(condObj).Count == 0, "UI produced invalid condition: " + condObj);

                // 核实常规左侧状态安全保护文案收进同行 TooltipBlock 与指标下拉 Tooltip（不再常驻内联灰字）。
                Check(editor.GetLogicalDescendants().OfType<TooltipBlock>().Any(t => t.IsVisible && t.TooltipText.Contains("安全保护") && t.TooltipText.Contains("阈值至少为 1")),
                    "Safety note TooltipBlock was not visible or missing regular wording when left-side status condition is present");
                var currentMetricBox = editor.GetLogicalDescendants().OfType<ComboBox>().First();
                var metricBoxTip = ToolTip.GetTip(currentMetricBox) as string ?? "";
                Check(metricBoxTip.Contains("安全保护") && metricBoxTip.Contains("阈值至少为 1"),
                    "Left-side status metricBox missing safety tooltip: " + metricBoxTip);
                Check(!editor.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.IsVisible && (t.Text ?? "").Contains("安全保护")),
                    "Regular left-side status condition should not show always-on inline safety TextBlock");

                // 验证 HUD 指标标签、单位与强气统一（P0-01 / P1-01）。
                var concSpecs = HifHudConditionEditor.MetricsForProfession("集中").ToDictionary(m => m.Key, m => m);
                Check(concSpecs["is_final_attr_turn"].Label == "是否与末回合同属性", "is_final_attr_turn label mismatch: " + concSpecs["is_final_attr_turn"].Label);
                Check(concSpecs["multiplier_pct"].Label == "当前得分倍率" && concSpecs["multiplier_pct"].Unit == "%", "multiplier_pct label/unit mismatch");
                Check(concSpecs["extra_turn"].Unit == "回合", "extra_turn missing unit 回合");
                var sumSample = HifHudConditionEditor.Summarize(new JArray(
                    new JObject { ["metric"] = "multiplier_pct", ["op"] = ">=", ["value"] = 150 },
                    new JObject { ["metric"] = "extra_turn", ["op"] = ">=", ["value"] = 1 },
                    new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "strong" }));
                Check(sumSample.Contains("当前得分倍率 ≥ 150%") && !sumSample.Contains("(%)") && sumSample.Contains("1回合") && sumSample.Contains("強気") && !sumSample.Contains("强气"),
                    "HUD summary format/terminology mismatch: " + sumSample);

                // P0-13：additional_card_uses / double_card_effect 在 UI 中防呆（Minimum>=1、切 op 不出 =0/<=0/<1），导入 ==0 时显示永不触发警告。
                var iconConds = new JArray(new JObject { ["metric"] = "additional_card_uses", ["op"] = ">=", ["value"] = 1 });
                var iconEditor = new HifHudConditionEditor(iconConds, () => "集中", () => { });
                var iconHost = QaHost.Show(iconEditor);
                try
                {
                    Pump();
                    Check(iconEditor.GetLogicalDescendants().OfType<TooltipBlock>().Any(t => t.IsVisible && t.TooltipText.Contains("状态图标")),
                        "Regular additional_card_uses condition missing TooltipBlock");
                    Check(!iconEditor.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.IsVisible && (t.Text ?? "").Contains("状态图标")),
                        "Regular additional_card_uses condition should not show always-on inline TextBlock");
                    var iconNum = iconEditor.GetLogicalDescendants().OfType<NumericUpDown>().Single();
                    Check(iconNum.Minimum >= 1, "additional_card_uses NumericUpDown allowed value 0");
                    iconNum.Value = 0;
                    Pump();
                    Check((int)iconConds[0]!["value"]! >= 1, "UI allowed additional_card_uses = 0 under >=");
                    var iconOpBox = iconEditor.GetLogicalDescendants().OfType<ComboBox>().Skip(1).First();
                    var iconOpLabels = ((IList<string>)iconOpBox.ItemsSource!).ToList();
                    iconOpBox.SelectedIndex = iconOpLabels.IndexOf("<");
                    Pump();
                    Check((int)iconConds[0]!["value"]! >= 2, "Switching additional_card_uses op to < did not clamp value >= 2: " + iconConds[0]);

                    // 导入已有 double_card_effect == 0 须展示可见「永远不会触发」警告。
                    iconConds.Clear();
                    iconConds.Add(new JObject { ["metric"] = "double_card_effect", ["op"] = "==", ["value"] = 0 });
                    iconEditor.Refresh();
                    Pump();
                    Check(iconEditor.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.IsVisible && (t.Text ?? "").Contains("永远不会触发")),
                        "Imported double_card_effect == 0 did not show never-trigger warning");
                }
                finally
                {
                    QaHost.Close(iconEditor);
                }

                // 体力上限/百分比提示已收进 TooltipBlock，不再常驻内联灰字。
                conds.Clear();
                conds.Add(new JObject { ["metric"] = "stamina_max", ["op"] = ">=", ["value"] = 50 });
                editor.Refresh();
                Pump();
                Check(editor.GetLogicalDescendants().OfType<TooltipBlock>().Any(t => t.IsVisible && t.TooltipText.Contains("体力上限")),
                    "stamina_max condition missing TooltipBlock");
                Check(!editor.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.IsVisible && (t.Text ?? "").Contains("体力上限在进入本战前自动读取")),
                    "stamina_max condition should not show always-on inline TextBlock");

                // 导入左侧状态低值比较时安全保护提示须说明完整显示与折叠截断语义。
                conds.Clear();
                conds.Add(new JObject { ["metric"] = "buff:concentration", ["op"] = "<=", ["value"] = 2 });
                editor.Refresh();
                Pump();
                Check(editor.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.IsVisible && (t.Text ?? "").Contains("安全保护") && (t.Text ?? "").Contains("折叠截断")),
                    "Imported low-value buff condition missing updated truncated-bar fail-safe wording");
            }
            finally
            {
                QaHost.Close(editor);
            }

            // 4. 端到端落盘与拒收校验：合法 HUD 条件在 HifPriorityPanel & HifDrinkPanel 保存/重开往返成功；篡改 buff==0 被 Store.Save & Share 拒绝。
            var prio = new HifPriorityPanel("集中");
            var prioStore = (HifStrategyV2Store)Field(prio, "_store");
            ((JArray)prioStore.Battle("集中")["card_rules"]!).Add(new JObject
            {
                ["card_id"] = 163,
                ["priority_boost"] = 5,
                ["priority_override"] = JValue.CreateNull(),
                ["max_uses_per_battle"] = 1,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "multiplier_pct", ["op"] = ">=", ["value"] = 180 },
                    new JObject { ["metric"] = "attribute", ["op"] = "in", ["value"] = new JArray("vocal", "dance") },
                    new JObject { ["metric"] = "buff:concentration", ["op"] = ">=", ["value"] = 3 })
            });
            ((JArray)prioStore.Drinks("集中")["battle_rules"]!).Add(new JObject
            {
                ["id"] = "dr_hud_qa",
                ["drink_id"] = 26,
                ["trigger"] = "hud_condition",
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "stamina_pct", ["op"] = "<=", ["value"] = 45.5 },
                    new JObject { ["metric"] = "buff:good_condition", ["op"] = ">=", ["value"] = 2 }),
                ["retrieve_card_ids"] = new JArray()
            });
            Invoke(prio, "SaveCore");
            var savedText = File.ReadAllText(path);

            var reopenedStore = HifStrategyV2Store.Load();
            var restoredCardRules = (JArray)reopenedStore.Battle("集中")["card_rules"]!;
            var restoredDrinkRules = (JArray)reopenedStore.Drinks("集中")["battle_rules"]!;
            var qaCardRule = restoredCardRules.OfType<JObject>()
                .FirstOrDefault(r => (int?)r["card_id"] == 163 && ((JArray)r["conditions"]!).Count == 3);
            Check(qaCardRule != null, "Card HUD rule lost after save/reopen");
            Check(restoredDrinkRules.OfType<JObject>().Any(r => (string?)r["id"] == "dr_hud_qa" && (string?)r["trigger"] == "hud_condition"),
                "Drink HUD rule lost after save/reopen");

            // 篡改左侧 Buff == 0：Save 与 Share 必须双向拦截，磁盘文件保持原样。
            qaCardRule!["conditions"]![2]!["op"] = "==";
            qaCardRule["conditions"]![2]!["value"] = 0;
            try { reopenedStore.Save(); throw new Exception("HifStrategyV2Store.Save accepted buff:concentration == 0"); }
            catch (InvalidOperationException ex) { Check(ex.Message.Contains("安全保护") && ex.Message.Contains("Fail-Safe"), "Unexpected error message: " + ex.Message); }
            Check(File.ReadAllText(path) == savedText, "Rejected Save modified strategy_v2.json");

            try
            {
                HifPriorityShare.Export(reopenedStore.Document, "集中", HifPriorityShare.RequiredModules, catalog);
                throw new Exception("HifPriorityShare.Export accepted buff:concentration == 0");
            }
            catch (InvalidOperationException) { }

            QaHost.Close(prio);
            Console.WriteLine("HUD Fail-Safe QA passed: all 6 left-side Buffs reject ==0/!=0/<=0/<1/>=0 across validator, live HifHudConditionEditor UI, store Save and v2 Share; dynamic profession metrics and valid HUD roundtrip verified.");
        }
        finally
        {
            File.WriteAllBytes(path, backup);
        }
    }
}
