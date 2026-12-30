using System.Reflection;
using System.Text;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

internal static class CustomRulesUiQa
{
    static void Check(bool valid, string message)
    {
        if (!valid) throw new Exception("CustomRulesUiQa: " + message);
    }

    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;

    static void SetField(object instance, string name, object? value) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(instance, value);

    static void Invoke(object instance, string name) =>
        instance.GetType().GetMethod(name, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(instance, null);

    static void Pump(int rounds = 4)
    {
        for (var i = 0; i < rounds; i++)
            Dispatcher.UIThread.RunJobs();
    }

    static void Click(Button button)
    {
        button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
        Pump();
    }

    public static void Run(string root)
    {
        var strategyPath = HifStrategyV2Store.StrategyPath;
        var backup = File.ReadAllBytes(strategyPath);
        var semanticsPath = HifLayout.CatalogPath("hif_card_semantics.json");
        var semanticsExisted = File.Exists(semanticsPath);
        byte[]? semanticsBackup = semanticsExisted ? File.ReadAllBytes(semanticsPath) : null;

        try
        {
            var catalog = HifStrategyCatalog.Load();
            var customizableId = catalog.CustomOptionsByCardId.ContainsKey(762)
                ? 762
                : catalog.CustomOptionsByCardId.Keys.OrderBy(k => k).First();
            var customOpts = catalog.CustomOptionsByCardId[customizableId];
            var nonCustomizableId = catalog.CardsById.Keys
                .OrderBy(k => k)
                .First(id => !catalog.IsCustomizable(id) && !catalog.CardsById[id].PriorityOnly);
            var legendCardId = catalog.CardsById.Values
                .OrderBy(c => c.Id)
                .First(c => string.Equals(c.Rarity, "L", StringComparison.OrdinalIgnoreCase)).Id;
            var foreignOptId = catalog.CustomOptionsByCardId
                .Where(kv => kv.Key != customizableId)
                .SelectMany(kv => kv.Value.Select(o => o.Id))
                .First(oid => customOpts.All(o => o.Id != oid));

            var missingSem = HifCardSemanticsCatalog.LoadOptional(Path.Combine(root, "temp", "nonexistent_semantics.json"));
            Check(!missingSem.IsAvailable && missingSem.GetSemanticBadges(customizableId).Count == 0,
                "Missing semantics file did not degrade cleanly to empty catalog");

            var tempSemPath = Path.Combine(root, "temp", $"qa_semantics_{Guid.NewGuid():N}.json");
            var sampleSemJson = new JObject
            {
                ["schema_version"] = 1,
                ["cards"] = new JObject
                {
                    [customizableId.ToString()] = new JObject
                    {
                        ["rarity"] = "SSR",
                        ["traits"] = new JObject
                        {
                            ["extra_play"] = true,
                            ["immediate_extra_play"] = true,
                            ["has_limit"] = true,
                            ["retain_hold"] = true,
                            ["legend_double_immune"] = false,
                            ["direct_stamina_cost"] = true,
                            ["stance_change"] = "strong",
                            ["consumes_all_resource"] = false,
                            ["adds_deck_cards"] = false,
                            ["compression_tier"] = "timing_sensitive"
                        }
                    },
                    [nonCustomizableId.ToString()] = new JObject
                    {
                        ["rarity"] = "SR",
                        ["traits"] = new JObject
                        {
                            ["stance_change"] = "leisure",
                            ["compression_tier"] = "none"
                        }
                    },
                    [legendCardId.ToString()] = new JObject
                    {
                        ["rarity"] = "L",
                        ["traits"] = new JObject
                        {
                            ["legend_double_immune"] = true,
                            ["compression_tier"] = "none"
                        }
                    }
                },
                ["customizations"] = new JObject
                {
                    [customOpts[0].Id.ToString()] = new JObject
                    {
                        ["traits"] = new JObject
                        {
                            ["removes_limit"] = true,
                            ["grants_extra_play"] = true,
                            ["adds_retain"] = false,
                            ["adds_extra_turn"] = false
                        }
                    }
                }
            };
            File.WriteAllText(tempSemPath, sampleSemJson.ToString(), new UTF8Encoding(false));
            try
            {
                var loadedSem = HifCardSemanticsCatalog.LoadOptional(tempSemPath);
                Check(loadedSem.IsAvailable, "Valid semantics file failed to load");
                var baseBadges = loadedSem.GetSemanticBadges(customizableId);
                Check(baseBadges.Contains("使用数+1") && baseBadges.Contains("限1回")
                    && baseBadges.Contains("保留") && baseBadges.Contains("体力消费") && baseBadges.Contains("強気"),
                    "Base semantic badges mismatch: " + string.Join(", ", baseBadges));
                var afterOptBadges = loadedSem.GetSemanticBadges(customizableId, [customOpts[0].Id]);
                Check(!afterOptBadges.Contains("限1回") && afterOptBadges.Contains("使用数+1"),
                    "Customization removes_limit did not clear 限1回: " + string.Join(", ", afterOptBadges));
                var legendBadges = loadedSem.GetSemanticBadges(legendCardId);
                Check(legendBadges.Contains("L卡不追加发动"), "Legend card missing L卡不追加发动 badge");
                var leisureBadges = loadedSem.GetSemanticBadges(nonCustomizableId);
                Check(leisureBadges.Contains("悠闲"), "Leisure stance card missing 悠闲 badge");
            }
            finally
            {
                if (File.Exists(tempSemPath)) File.Delete(tempSemPath);
            }

            Check(semanticsExisted, "Real extensions/hif/catalog/hif_card_semantics.json must exist");
            var realSem = HifCardSemanticsCatalog.LoadOptional(semanticsPath);
            Check(realSem.IsAvailable && realSem.CardsById.Count >= 480,
                $"Real hif_card_semantics.json load failed or incomplete: count={realSem.CardsById.Count}");

            Check(realSem.TryGetCard(99, out var sem99) && sem99.Traits.ImmediateExtraPlay && sem99.Traits.CompressionTier == "safe_free",
                "Card #99 アイドル宣言+ should be immediate_extra_play + safe_free");
            var badges99 = realSem.GetSemanticBadges(99);
            Check(badges99.Contains("使用数+1") && badges99.Contains("限1回") && !badges99.Contains("0动压缩") && !badges99.Contains("再行动"),
                "Card #99 badges mismatch: " + string.Join(", ", badges99));

            var badges722 = realSem.GetSemanticBadges(722);
            Check(badges722.Contains("L卡不追加发动") && badges722.Contains("使用数+1") && badges722.Contains("限1回") && !badges722.Contains("L卡免双发"),
                "Card #722 L card badges mismatch: " + string.Join(", ", badges722));

            Check(realSem.TryGetCard(111, out var sem111) && sem111.Traits.CompressionTier == "safe_normal",
                "Card #111 静かな意志+ should be safe_normal");
            var badges111 = realSem.GetSemanticBadges(111);
            Check(badges111.Contains("限1回") && !badges111.Contains("可压缩(1回)"),
                "Card #111 badges mismatch: " + string.Join(", ", badges111));

            var badges79Base = realSem.GetSemanticBadges(79);
            var badges79NoLim = realSem.GetSemanticBadges(79, [37]);
            Check(badges79Base.Contains("限1回") && !badges79NoLim.Contains("限1回"),
                "Card #79 removes_limit badge transition mismatch: " + string.Join(", ", badges79NoLim));
            var badges155Extra = realSem.GetSemanticBadges(155, [38]);
            Check(badges155Extra.Contains("使用数+1") && badges155Extra.Contains("限1回"),
                "Card #155 grants_extra_play badge mismatch: " + string.Join(", ", badges155Extra));
            var badges219Timing = realSem.GetSemanticBadges(219, [94, 38]);
            Check(badges219Timing.Contains("使用数+1") && badges219Timing.Contains("回合+1") && badges219Timing.Contains("限1回"),
                "Card #219 [94, 38] badge mismatch: " + string.Join(", ", badges219Timing));

            Check(realSem.TryGetCard(599, out var sem599) && sem599.Traits.ExtraPlay && !sem599.Traits.ImmediateExtraPlay,
                "Card #599 天賦の才+ should have extra_play=true, immediate_extra_play=false");
            var badges599 = realSem.GetSemanticBadges(599);
            Check(!badges599.Contains("使用数+1") && !badges599.Contains("再行动") && badges599.Contains("限1回"),
                "Card #599 delayed extra_play mislabeled: " + string.Join(", ", badges599));
            var badges509 = realSem.GetSemanticBadges(509);
            Check(!badges509.Contains("使用数+1") && badges509.Contains("限1回"),
                "Card #509 conditional extra_play mislabeled: " + string.Join(", ", badges509));

            Check(realSem.TryGetCard(705, out var sem705) && sem705.Traits.AddsDeckCards && sem705.Traits.CompressionTier == "risky",
                "Card #705 should have adds_deck_cards=true and compression_tier=risky");
            Check(!realSem.GetSemanticBadges(705).Contains("0动压缩"),
                "Card #705 must not show jargon badge 0动压缩");
            foreach (var wipeId in new[] { 153, 619, 787 })
            {
                Check(realSem.TryGetCard(wipeId, out var semWipe) && semWipe.Traits.ConsumesAllResource,
                    $"Card #{wipeId} should have consumes_all_resource=true");
            }
            Check(realSem.TryGetCard(619, out var sem619) && !sem619.Traits.ConsumesAllGenki
                && realSem.TryGetCard(787, out var sem787) && !sem787.Traits.ConsumesAllGenki,
                "Cards #619 and #787 should not be consumes_all_genki");

            Check(HifStrategyV2Store.HudMetricLabels["remaining_card_uses"] == "技能卡使用次数"
                && HifStrategyV2Store.HudMetricLabels["additional_card_uses"] == "技能卡使用数追加"
                && HifStrategyV2Store.HudMetricLabels["double_card_effect"] == "技能卡追加发动"
                && HifStrategyV2Store.HudMetricLabels["turns_until_last_main_attr"] == "距末次主属性回合"
                && HifStrategyV2Store.HudMetricLabels["is_final_attr_turn"] == "是否与末回合同属性"
                && HifStrategyV2Store.HudMetricLabels["attribute"] == "当前回合属性 (Vo/Da/Vi)"
                && HifStrategyV2Store.HudMetricLabels["extra_turn"] == "剩余追加回合 (+N)"
                && HifStrategyV2Store.HudMetricLabels["buff:good_condition"] == "左侧状态 · 好调",
                "HudMetricLabels mismatch with authoritative terminology");

            foreach (var prof in HifStrategyV2Store.Professions)
            {
                var specs = HifHudConditionEditor.MetricsForProfession(prof).ToDictionary(m => m.Key, m => m.Label, StringComparer.Ordinal);
                Check(specs.TryGetValue("remaining_card_uses", out var rcuLbl) && rcuLbl == "技能卡使用次数"
                    && specs.TryGetValue("additional_card_uses", out var acuLbl) && acuLbl == "技能卡使用数追加"
                    && specs.TryGetValue("double_card_effect", out var dceLbl) && dceLbl == "技能卡追加发动"
                    && specs.TryGetValue("turns_until_last_main_attr", out var tlmLbl) && tlmLbl == "距末次主属性回合"
                    && specs.TryGetValue("is_final_attr_turn", out var ifaLbl) && ifaLbl == "是否与末回合同属性"
                    && specs.TryGetValue("attribute", out var attrLbl) && attrLbl == "当前回合属性 (Vo/Da/Vi)"
                    && specs.TryGetValue("extra_turn", out var extLbl) && extLbl == "剩余追加回合 (+N)"
                    && (prof is not ("好调" or "集中") || (specs.TryGetValue("buff:good_condition", out var gcLbl) && gcLbl == "左侧状态 · 好调")),
                    $"HifHudConditionEditor missing extended battle condition metrics for {prof}");
            }

            foreach (var validCond in new[]
            {
                new JObject { ["metric"] = "remaining_card_uses", ["op"] = ">=", ["value"] = 2 },
                new JObject { ["metric"] = "remaining_card_uses", ["op"] = "==", ["value"] = 1 },
                new JObject { ["metric"] = "remaining_card_uses", ["op"] = "==", ["value"] = 0 },
                new JObject { ["metric"] = "additional_card_uses", ["op"] = ">=", ["value"] = 1 },
                new JObject { ["metric"] = "double_card_effect", ["op"] = "==", ["value"] = 0 },
                new JObject { ["metric"] = "turns_until_last_main_attr", ["op"] = "<=", ["value"] = 2 },
                new JObject { ["metric"] = "is_final_attr_turn", ["op"] = "==", ["value"] = true },
                new JObject { ["metric"] = "is_final_attr_turn", ["op"] = "!=", ["value"] = false }
            })
            {
                var errs = HifStrategyV2Store.ValidateHudCondition(validCond);
                Check(errs.Count == 0, $"Valid extended HUD condition rejected: {validCond} -> {string.Join("; ", errs)}");
            }
            foreach (var invalidCond in new[]
            {
                new JObject { ["metric"] = "remaining_card_uses", ["op"] = ">=", ["value"] = -1 },
                new JObject { ["metric"] = "remaining_card_uses", ["op"] = "==", ["value"] = 1.5 },
                new JObject { ["metric"] = "additional_card_uses", ["op"] = ">=", ["value"] = -1 },
                new JObject { ["metric"] = "is_final_attr_turn", ["op"] = "==", ["value"] = 1 },
                new JObject { ["metric"] = "is_final_attr_turn", ["op"] = ">=", ["value"] = true }
            })
            {
                Check(HifStrategyV2Store.ValidateHudCondition(invalidCond).Count > 0,
                    "Invalid extended HUD condition accepted: " + invalidCond);
            }

            // Legacy decision_mode must be silently ignored by validator and stripped on normalize/share.
            foreach (var legacyVal in new JToken[] { "hybrid", "legacy", "smart" })
            {
                var legacyModeDoc = HifStrategyV2Store.BlankStrategyV2();
                legacyModeDoc["professions"]!["集中"]!["battle"]!["decision_mode"] = legacyVal;
                Check(HifStrategyV2Store.ValidateStrategyV2(legacyModeDoc, catalog).Count == 0,
                    $"Legacy decision_mode={legacyVal} should be silently ignored without validation error");
                HifStrategyV2Store.NormalizeBattleOptionalFields((JObject)legacyModeDoc["professions"]!["集中"]!["battle"]!);
                Check(!((JObject)legacyModeDoc["professions"]!["集中"]!["battle"]!).ContainsKey("decision_mode"),
                    "NormalizeBattleOptionalFields did not strip legacy decision_mode");
            }

            // early_deck_compression validation boundaries & omit-when-disabled normalization.
            foreach (var validEdc in new JObject[]
            {
                new() { ["enabled"] = true, ["min_remaining_turns"] = 4, ["scope"] = "unconfigured_only" },
                new() { ["enabled"] = true, ["min_remaining_turns"] = 2, ["scope"] = "include_configured" },
                new() { ["enabled"] = true, ["min_remaining_turns"] = 12 },
                new() { ["enabled"] = true },
                new() { ["enabled"] = false }
            })
            {
                var doc = HifStrategyV2Store.BlankStrategyV2();
                doc["professions"]!["集中"]!["battle"]!["early_deck_compression"] = validEdc;
                var errs = HifStrategyV2Store.ValidateStrategyV2(doc, catalog);
                Check(errs.Count == 0, $"Valid early_deck_compression rejected: {validEdc} -> {string.Join("; ", errs)}");
            }
            var partialOnBattle = (JObject)HifStrategyV2Store.BlankStrategyV2()["professions"]!["集中"]!["battle"]!;
            partialOnBattle["early_deck_compression"] = new JObject { ["enabled"] = true };
            HifStrategyV2Store.NormalizeBattleOptionalFields(partialOnBattle);
            Check((bool?)partialOnBattle["early_deck_compression"]?["enabled"] == true
                && (int?)partialOnBattle["early_deck_compression"]?["min_remaining_turns"] == 4
                && (string?)partialOnBattle["early_deck_compression"]?["scope"] == "unconfigured_only",
                "NormalizeBattleOptionalFields did not fill defaults for enabled early_deck_compression: " + partialOnBattle["early_deck_compression"]);
            partialOnBattle["early_deck_compression"] = new JObject { ["enabled"] = false, ["min_remaining_turns"] = 6, ["scope"] = "include_configured" };
            HifStrategyV2Store.NormalizeBattleOptionalFields(partialOnBattle);
            Check(!partialOnBattle.ContainsKey("early_deck_compression"),
                "NormalizeBattleOptionalFields did not omit disabled early_deck_compression");

            foreach (var badEdc in new JToken[]
            {
                new JValue("invalid"),
                new JObject { ["enabled"] = "true" },
                new JObject { ["enabled"] = true, ["min_remaining_turns"] = 1 },
                new JObject { ["enabled"] = true, ["min_remaining_turns"] = 13 },
                new JObject { ["enabled"] = true, ["min_remaining_turns"] = 4.5 },
                new JObject { ["enabled"] = true, ["scope"] = "all" },
                new JObject { ["enabled"] = true, ["extra_field"] = 1 }
            })
            {
                var doc = HifStrategyV2Store.BlankStrategyV2();
                doc["professions"]!["集中"]!["battle"]!["early_deck_compression"] = badEdc;
                Check(HifStrategyV2Store.ValidateStrategyV2(doc, catalog).Any(e => e.Contains("early_deck_compression")),
                    "Invalid early_deck_compression accepted: " + badEdc);
            }

            var badOptionDoc = HifStrategyV2Store.BlankStrategyV2();
            badOptionDoc["professions"]!["集中"]!["battle"]!["card_rules"] = new JArray(new JObject
            {
                ["card_id"] = customizableId,
                ["custom_option_ids"] = new JArray(foreignOptId)
            });
            Check(HifStrategyV2Store.ValidateStrategyV2(badOptionDoc, catalog).Any(e => e.Contains("custom_option_ids")),
                "Foreign custom_option_id accepted by C# validator");

            var badNonCustomDoc = HifStrategyV2Store.BlankStrategyV2();
            badNonCustomDoc["professions"]!["集中"]!["battle"]!["card_rules"] = new JArray(new JObject
            {
                ["card_id"] = nonCustomizableId,
                ["custom_option_ids"] = new JArray(customOpts[0].Id)
            });
            Check(HifStrategyV2Store.ValidateStrategyV2(badNonCustomDoc, catalog).Any(e => e.Contains("不在可定制卡牌目录中")),
                "custom_option_ids on non-customizable card accepted by C# validator");

            var badPrefNestDoc = HifStrategyV2Store.BlankStrategyV2();
            ((JObject)badPrefNestDoc["professions"]!["集中"]!["battle"]!["unconfigured_card_preference"]!)["prefer_customized"] = true;
            Check(HifStrategyV2Store.ValidateStrategyV2(badPrefNestDoc, catalog).Any(e => e.Contains("unconfigured_card_preference")),
                "prefer_customized inside unconfigured_card_preference accepted");

            var badDrinkDoc = HifStrategyV2Store.BlankStrategyV2();
            badDrinkDoc["professions"]!["集中"]!["drinks"]!["battle_rules"] = new JArray(new JObject
            {
                ["id"] = "dr_bad_mpc",
                ["drink_id"] = 18,
                ["trigger"] = "first_turn",
                ["hand_contains_card_ids"] = new JArray(customizableId),
                ["min_playable_cards"] = 0
            });
            Check(HifStrategyV2Store.ValidateStrategyV2(badDrinkDoc, catalog).Any(e => e.Contains("min_playable_cards")),
                "min_playable_cards=0 accepted by C# validator");

            if (!semanticsExisted)
                File.WriteAllText(semanticsPath, sampleSemJson.ToString(), new UTF8Encoding(false));

            // Seed disk strategy_v2.json with legacy decision_mode="hybrid" to verify smooth load + strip on save.
            var seedDoc = JObject.Parse(Encoding.UTF8.GetString(backup));
            var focusBattle = (JObject)seedDoc["professions"]!["集中"]!["battle"]!;
            focusBattle["decision_mode"] = "hybrid";
            var prioIds = (JArray)focusBattle["priority_card_ids"]!;
            if (!prioIds.Any(t => (int)t! == customizableId)) prioIds.Add(customizableId);
            if (!prioIds.Any(t => (int)t! == nonCustomizableId)) prioIds.Add(nonCustomizableId);
            focusBattle["card_rules"] = new JArray();
            File.WriteAllText(strategyPath, seedDoc.ToString(), new UTF8Encoding(false));

            var panel = new HifPriorityPanel("集中");
            var host = QaHost.Show(panel);
            try
            {
                Pump();
                Check((bool)Field(panel, "_loaded"), "HifPriorityPanel failed to load strategy_v2.json with legacy decision_mode");
                var store = (HifStrategyV2Store)Field(panel, "_store");
                Check(!store.Battle("集中").ContainsKey("decision_mode"),
                    "HifStrategyV2Store.Load did not strip legacy decision_mode in memory");
                Check(!panel.HelpText.Contains("防呆"), "HifPriorityPanel.HelpText still mentions 防呆");

                var rowsPanel = (StackPanel)Field(panel, "_rows");
                Check(rowsPanel.GetLogicalDescendants().OfType<WrapPanel>().Any(p => p.Name == "SemanticBadgesPanel"),
                    "SemanticBadgesPanel was not rendered on card rows");
                List<string> RowSemanticTags(int cid)
                {
                    var rowBorder = rowsPanel.Children.OfType<Border>().Single(b => b.Tag is int tid && tid == cid);
                    var semPanel = rowBorder.GetLogicalDescendants().OfType<WrapPanel>().FirstOrDefault(p => p.Name == "SemanticBadgesPanel");
                    return semPanel == null
                        ? []
                        : semPanel.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                }
                var row99Tags = RowSemanticTags(99);
                Check(row99Tags.Contains("使用数+1") && row99Tags.Contains("限1回") && !row99Tags.Contains("0动压缩"),
                    "Row #99 rendered unexpected semantic capsules: " + string.Join(", ", row99Tags));
                var row111Tags = RowSemanticTags(111);
                Check(row111Tags.Contains("限1回") && !row111Tags.Contains("可压缩(1回)"),
                    "Row #111 rendered unexpected semantic capsules: " + string.Join(", ", row111Tags));
                var row599Tags = RowSemanticTags(599);
                Check(!row599Tags.Contains("使用数+1") && row599Tags.Contains("限1回"),
                    "Row #599 天賦の才+ rendered unexpected semantic capsules: " + string.Join(", ", row599Tags));
                var auditBanner = (Border)Field(panel, "_auditBanner");
                Check(!auditBanner.IsVisible, "Clean default strategy should not show audit warnings");

                var settings = (WrapPanel)Field(panel, "_settings");
                Check(!settings.GetLogicalDescendants().OfType<ComboBox>().Any(c => c.Name == "DecisionModeComboBox"),
                    "Removed DecisionModeComboBox must not be rendered");
                Check(!settings.GetLogicalDescendants().OfType<CheckBox>().Any(c => c.Name == "DecisionModeHybridCheckBox" || ((string?)c.Content ?? "").Contains("防呆")),
                    "Removed 防呆 checkbox must not be rendered");
                var preferCheck = settings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "PreferCustomizedCheckBox");
                var preferTip = settings.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "PreferCustomizedTooltip");
                var compressCheck = settings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "EarlyDeckCompressionCheckBox");
                var compressTip = settings.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "EarlyDeckCompressionTooltip");
                var compressParams = settings.GetLogicalDescendants().OfType<StackPanel>().Single(p => p.Name == "EarlyDeckCompressionParamsPanel");
                var minTurnsInput = compressParams.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "EarlyCompressionMinTurnsInput");
                var scopeBox = compressParams.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "EarlyCompressionScopeComboBox");

                Check((string?)preferCheck.Content == "同名卡优先出定制版"
                    && preferTip.TooltipText.Contains("优先打出已定制")
                    && preferTip.TooltipText.Contains("仅影响战斗出牌")
                    && (string?)compressCheck.Content == "早中期优先出限1回卡"
                    && compressTip.TooltipText.Contains("レッスン中1回")
                    && compressTip.TooltipText.Contains("H.I.F応援棒")
                    && compressTip.TooltipText.Contains("レッスン中1回の制限削除")
                    && !compressTip.TooltipText.Contains("防呆"),
                    "Top checkbox labels or TooltipBlock texts mismatch");
                Check(preferCheck.IsChecked == true && compressCheck.IsChecked == false && !compressParams.IsVisible,
                    "Default prefer_customized/early_deck_compression UI state mismatch");
                Check(!store.Battle("集中").ContainsKey("prefer_customized") && !store.Battle("集中").ContainsKey("early_deck_compression"),
                    "Default prefer_customized/early_deck_compression keys should stay omitted initially");

                var scopeLabels = ((IList<string>)scopeBox.ItemsSource!).ToList();
                Check(scopeLabels.SequenceEqual(["未设分隔线：仅未配置卡", "未设分隔线：含已配置卡"]),
                    "EarlyCompressionScopeComboBox labels mismatch: " + string.Join(", ", scopeLabels));

                compressCheck.IsChecked = true;
                Pump();
                Check(compressParams.IsVisible && minTurnsInput.Value == 4 && scopeBox.SelectedIndex == 0,
                    "Enabling early_deck_compression did not reveal default params (4, unconfigured_only)");
                Check((bool?)store.Battle("集中")["early_deck_compression"]?["enabled"] == true
                    && (int?)store.Battle("集中")["early_deck_compression"]?["min_remaining_turns"] == 4
                    && (string?)store.Battle("集中")["early_deck_compression"]?["scope"] == "unconfigured_only",
                    "Checking early_deck_compression did not write default object");

                minTurnsInput.Value = 6;
                scopeBox.SelectedIndex = 1;
                preferCheck.IsChecked = false;
                Pump();
                Check((bool?)store.Battle("集中")["early_deck_compression"]?["enabled"] == true
                    && (int?)store.Battle("集中")["early_deck_compression"]?["min_remaining_turns"] == 6
                    && (string?)store.Battle("集中")["early_deck_compression"]?["scope"] == "include_configured"
                    && (bool?)store.Battle("集中")["prefer_customized"] == false,
                    "Updating early_deck_compression params or prefer_customized did not update battle JSON");

                panel.Profession = "好调";
                Pump();
                var kouchouSettings = (WrapPanel)Field(panel, "_settings");
                var kouchouCompressCheck = kouchouSettings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "EarlyDeckCompressionCheckBox");
                var kouchouCompressParams = kouchouSettings.GetLogicalDescendants().OfType<StackPanel>().Single(p => p.Name == "EarlyDeckCompressionParamsPanel");
                Check(kouchouCompressCheck.IsChecked == false && !kouchouCompressParams.IsVisible && !store.Battle("好调").ContainsKey("early_deck_compression"),
                    "Blank profession 好调 should default to disabled/omitted early_deck_compression");
                panel.Profession = "集中";
                Pump();

                SetField(panel, "_selectedCardId", customizableId);
                Invoke(panel, "RenderCards");
                Pump();
                var detail = (StackPanel)Field(panel, "_detail");
                var addRuleBtn = detail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加条件规则");
                Click(addRuleBtn);

                var customFilterBox = detail.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "CustomFilterComboBox");
                var minCountBox = detail.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "MinCustomCountComboBox");
                var optsPanel = detail.GetLogicalDescendants().OfType<WrapPanel>().Single(p => p.Name == "CustomOptionsPanel");
                var optCheckboxes = optsPanel.Children.OfType<CheckBox>().ToList();
                Check(optCheckboxes.Count == customOpts.Count,
                    $"Expected {customOpts.Count} customization checkboxes, got {optCheckboxes.Count}");

                customFilterBox.SelectedIndex = 1;
                Pump();
                minCountBox.SelectedIndex = 2;
                optCheckboxes[0].IsChecked = true;
                Pump();

                // Select remaining_card_uses (技能卡使用次数) and is_final_attr_turn (是否与末回合同属性) in HifHudConditionEditor.
                var hudEditor = detail.GetLogicalDescendants().OfType<HifHudConditionEditor>().Single();
                var firstMetricBox = hudEditor.GetLogicalDescendants().OfType<ComboBox>().First();
                var metricLabels = ((IList<string>)firstMetricBox.ItemsSource!).ToList();
                var rcuIdx = metricLabels.IndexOf("技能卡使用次数");
                Check(rcuIdx >= 0, "Card rule HifHudConditionEditor missing 技能卡使用次数 option");
                firstMetricBox.SelectedIndex = rcuIdx;
                Pump();

                var customRule = ((JArray)store.Battle("集中")["card_rules"]!).OfType<JObject>()
                    .Single(r => (int)r["card_id"]! == customizableId);
                var ruleConds = (JArray)customRule["conditions"]!;
                Check((string?)ruleConds[0]!["metric"] == "remaining_card_uses"
                    && (string?)ruleConds[0]!["op"] == ">="
                    && (int?)ruleConds[0]!["value"] == 1,
                    "Selecting remaining_card_uses did not default to >= 1: " + ruleConds[0]);

                var rcuNum = hudEditor.GetLogicalDescendants().OfType<NumericUpDown>().First();
                rcuNum.Value = 2;
                Pump();
                Check((int?)ruleConds[0]!["value"] == 2, "Editing remaining_card_uses value to 2 failed");

                var addHudBtn = hudEditor.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加战斗条件");
                Click(addHudBtn);
                var secondMetricBox = hudEditor.GetLogicalDescendants().OfType<ComboBox>()
                    .Last(c => c.ItemsSource is IList<string> list && list.Contains("是否与末回合同属性"));
                secondMetricBox.SelectedIndex = ((IList<string>)secondMetricBox.ItemsSource!).IndexOf("是否与末回合同属性");
                Pump();
                Check((string?)ruleConds[1]!["metric"] == "is_final_attr_turn"
                    && (string?)ruleConds[1]!["op"] == "=="
                    && (bool?)ruleConds[1]!["value"] == true,
                    "Selecting is_final_attr_turn did not default to == true: " + ruleConds[1]);

                Check((string?)customRule["custom_filter"] == "customized"
                    && (int?)customRule["min_custom_count"] == 2
                    && ((JArray)customRule["custom_option_ids"]!).Select(t => (int)t!).SequenceEqual([customOpts[0].Id]),
                    "Custom card rule UI edits did not update rule JSON: " + customRule);

                var detailTexts = detail.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                Check(detailTexts.Any(t => t.Contains("仅定制版") && t.Contains("定制≥2项") && t.Contains(customOpts[0].Name)
                    && t.Contains("技能卡使用次数 ≥ 2次") && t.Contains("是否与末回合同属性 = 是")),
                    "DescribeCardRule summary missing custom or extended battle condition description");
                var customRowTexts = ((StackPanel)Field(panel, "_rows")).Children.OfType<Border>()
                    .Single(b => b.Tag is int tid && tid == customizableId)
                    .GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                Check(customRowTexts.Any(t => t.Contains("定制规则")), "Card row Badges missing 定制规则");
                Check(customRowTexts.Any(t => t.Contains($"定制项={customOpts[0].Name}")),
                    "Card row compact summary missing custom_option_ids: " + string.Join(" | ", customRowTexts));

                // Verify drink HUD condition editor also supports remaining_card_uses == 1 cleanly.
                var drinkConds = new JArray(new JObject { ["metric"] = "remaining_card_uses", ["op"] = "==", ["value"] = 1 });
                var drinkHudEditor = new HifHudConditionEditor(drinkConds, () => "集中", () => { });
                QaHost.Show(drinkHudEditor);
                try
                {
                    Pump();
                    Check((string?)drinkConds[0]!["metric"] == "remaining_card_uses"
                        && (string?)drinkConds[0]!["op"] == "=="
                        && (int?)drinkConds[0]!["value"] == 1
                        && HifHudConditionEditor.Summarize(drinkConds) == "技能卡使用次数 = 1次",
                        "Drink HifHudConditionEditor failed to preserve or summarize remaining_card_uses == 1");
                }
                finally
                {
                    QaHost.Close(drinkHudEditor);
                }

                SetField(panel, "_selectedCardId", nonCustomizableId);
                Invoke(panel, "RenderCards");
                Pump();
                var addPlainRuleBtn = detail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加条件规则");
                Click(addPlainRuleBtn);
                Check(!detail.GetLogicalDescendants().OfType<ComboBox>().Any(c => c.Name == "CustomFilterComboBox"),
                    "Non-customizable card unexpectedly rendered CustomFilterComboBox");
                Check(!detail.GetLogicalDescendants().OfType<WrapPanel>().Any(p => p.Name == "CustomOptionsPanel"),
                    "Non-customizable card unexpectedly rendered CustomOptionsPanel");

                Invoke(panel, "SaveCore");
                Pump();
                var diskDoc = JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8));
                var diskBattle = (JObject)diskDoc["professions"]!["集中"]!["battle"]!;
                Check(!diskBattle.ContainsKey("decision_mode"),
                    "Saving strategy_v2.json did not strip legacy decision_mode");
                Check((bool?)diskBattle["early_deck_compression"]?["enabled"] == true
                    && (int?)diskBattle["early_deck_compression"]?["min_remaining_turns"] == 6
                    && (string?)diskBattle["early_deck_compression"]?["scope"] == "include_configured"
                    && (bool?)diskBattle["prefer_customized"] == false,
                    "Saved strategy_v2.json lost early_deck_compression or prefer_customized");

                var panelCheck = new HifPriorityPanel("集中");
                QaHost.Show(panelCheck);
                try
                {
                    Pump();
                    var pSettings = (WrapPanel)Field(panelCheck, "_settings");
                    var pPrefer = pSettings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "PreferCustomizedCheckBox");
                    var pCompress = pSettings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "EarlyDeckCompressionCheckBox");
                    var pParams = pSettings.GetLogicalDescendants().OfType<StackPanel>().Single(p => p.Name == "EarlyDeckCompressionParamsPanel");
                    var pMinTurns = pParams.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "EarlyCompressionMinTurnsInput");
                    var pScope = pParams.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "EarlyCompressionScopeComboBox");
                    Check(pPrefer.IsChecked == false && pCompress.IsChecked == true && pParams.IsVisible
                        && pMinTurns.Value == 6 && pScope.SelectedIndex == 1,
                        "Reopened panel did not restore early_deck_compression and prefer_customized");

                    pCompress.IsChecked = false;
                    pPrefer.IsChecked = true;
                    SetField(panelCheck, "_selectedCardId", customizableId);
                    Invoke(panelCheck, "RenderCards");
                    Pump();
                    var pStore = (HifStrategyV2Store)Field(panelCheck, "_store");
                    var restoredRule = ((JArray)pStore.Battle("集中")["card_rules"]!).OfType<JObject>()
                        .Single(r => (int)r["card_id"]! == customizableId);
                    Check((string?)restoredRule["conditions"]![0]!["metric"] == "remaining_card_uses"
                        && (int?)restoredRule["conditions"]![0]!["value"] == 2
                        && (string?)restoredRule["conditions"]![1]!["metric"] == "is_final_attr_turn"
                        && (bool?)restoredRule["conditions"]![1]!["value"] == true,
                        "Reopened HifHudConditionEditor altered or reset extended HUD conditions: " + restoredRule["conditions"]);

                    var pDetail = (StackPanel)Field(panelCheck, "_detail");
                    var pFilterBox = pDetail.GetLogicalDescendants().OfType<ComboBox>().Single(c => c.Name == "CustomFilterComboBox");
                    pFilterBox.SelectedIndex = 2;
                    Pump();
                    Check((string?)restoredRule["custom_filter"] == "uncustomized"
                        && !restoredRule.ContainsKey("min_custom_count")
                        && !restoredRule.ContainsKey("custom_option_ids"),
                        "Switching custom_filter to uncustomized did not clear min_custom_count/custom_option_ids");
                    pFilterBox.SelectedIndex = 0;
                    Pump();
                    Invoke(panelCheck, "SaveCore");
                    Pump();
                    var cleanDisk = (JObject)JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8))["professions"]!["集中"]!["battle"]!;
                    Check(!cleanDisk.ContainsKey("decision_mode")
                        && !cleanDisk.ContainsKey("early_deck_compression")
                        && !cleanDisk.ContainsKey("prefer_customized"),
                        "Saving default/disabled optional battle fields did not omit keys");
                    var cleanRule = ((JArray)cleanDisk["card_rules"]!).OfType<JObject>()
                        .Single(r => (int)r["card_id"]! == customizableId);
                    Check(!cleanRule.ContainsKey("custom_filter")
                        && !cleanRule.ContainsKey("min_custom_count")
                        && !cleanRule.ContainsKey("custom_option_ids"),
                        "Saving default custom_filter did not omit keys");
                }
                finally
                {
                    QaHost.Close(panelCheck);
                }
                File.WriteAllText(strategyPath, diskDoc.ToString(), new UTF8Encoding(false));
                Invoke(panel, "SaveCore");
                Pump();

                ((JArray)store.Battle("集中")["play_sequences"]!).Add(new JObject
                {
                    ["id"] = "seq_qa_legend_warn",
                    ["source_card_id"] = 163,
                    ["target_card_ids"] = new JArray(legendCardId),
                    ["wait_turns"] = 2
                });
                var seqsArr = (JArray)store.Battle("集中")["play_sequences"]!;
                if (seqsArr.Count > 1) seqsArr.RemoveAt(0);
                ((JArray)store.Drinks("集中")["battle_rules"]!).Add(new JObject
                {
                    ["id"] = "dr_qa_boost_rem1",
                    ["drink_id"] = 12,
                    ["trigger"] = "remaining_turn",
                    ["turn"] = 1,
                    ["conditions"] = new JArray(),
                    ["retrieve_card_ids"] = new JArray()
                });
                Invoke(panel, "RenderCards");
                Pump();
                Check(auditBanner.IsVisible, "Audit banner did not appear for L-card target + ブーストエキス rem=1");
                var warnings = panel.ComputeAuditWarnings("集中");
                Check(warnings.Any(w => w.Contains("技能卡追加发动") && w.Contains("后续卡")) && warnings.Any(w => w.Contains("ブーストエキス")),
                    "Missing expected audit warnings: " + string.Join(" | ", warnings));
                Check(warnings.All(w => !w.Contains("防呆") && !w.Contains("门控")),
                    "Audit warnings still contain removed jargon: " + string.Join(" | ", warnings));

                // 编排页同样展示编排相关审计提醒；ブーストエキス 设为 never/combo_only 或禁用时跳过告警。
                panel.SetMode(false, true);
                Pump();
                Check(auditBanner.IsVisible, "Audit banner should remain visible in sequence mode for L-card sequence warning");
                panel.SetMode(false, false);
                Pump();

                var boostRule = ((JArray)store.Drinks("集中")["battle_rules"]!).OfType<JObject>()
                    .Single(r => (string?)r["id"] == "dr_qa_boost_rem1");
                boostRule["trigger"] = "never";
                Check(!panel.ComputeAuditWarnings("集中").Any(w => w.Contains("ブーストエキス")),
                    "Paused (never) ブーストエキス rule should not emit audit warning");
                boostRule["trigger"] = "combo_only";
                Check(!panel.ComputeAuditWarnings("集中").Any(w => w.Contains("ブーストエキス")),
                    "combo_only ブーストエキス rule should not emit audit warning");
                boostRule["trigger"] = "remaining_turn";
                var disabledDrinks = store.Drinks("集中")["disabled_drink_ids"] as JArray
                    ?? (JArray)(store.Drinks("集中")["disabled_drink_ids"] = new JArray());
                disabledDrinks.Add(12);
                Check(!panel.ComputeAuditWarnings("集中").Any(w => w.Contains("ブーストエキス")),
                    "Disabled ブーストエキス should not emit audit warning");
                disabledDrinks.RemoveAt(disabledDrinks.Count - 1);

                Invoke(panel, "SaveCore");
                Pump();

                panel.Profession = "好调";
                Pump();
                var kouchouBattle = store.Battle("好调");
                kouchouBattle["priority_card_ids"] = new JArray(153, 619, 787);
                kouchouBattle["card_rules"] = new JArray(new JObject
                {
                    ["card_id"] = 619,
                    ["gate"] = false,
                    ["priority_boost"] = 5,
                    ["priority_override"] = JValue.CreateNull(),
                    ["max_uses_per_battle"] = JValue.CreateNull(),
                    ["conditions"] = new JArray(new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 1 })
                });
                Invoke(panel, "RenderCards");
                Pump();
                Check(auditBanner.IsVisible, "Audit banner did not appear for unguarded #153/#619/#787");
                var wipeWarnings = panel.ComputeAuditWarnings("好调");
                Check(wipeWarnings.Count == 3
                    && wipeWarnings.Any(w => w.Contains("届いて！+") && w.Contains("元气"))
                    && wipeWarnings.Any(w => w.Contains("世界一の勇気+") && w.Contains("好调"))
                    && wipeWarnings.Any(w => w.Contains("グランドフィナーレ") && w.Contains("体力") && w.Contains("距末次主属性回合 = 0") && !w.Contains("是否末次主属性回合"))
                    && wipeWarnings.All(w => !w.Contains("防呆") && !w.Contains("门控")),
                    "Unexpected full-wipe audit warnings for #153/#619/#787: " + string.Join(" | ", wipeWarnings));

                // 单独 is_final_attr_turn==true 不再被误判为仅末回合豁免；改用 turns_until_last_main_attr==0 才消除告警。
                kouchouBattle["card_rules"] = new JArray(
                    new JObject
                    {
                        ["card_id"] = 153,
                        ["gate"] = true,
                        ["priority_boost"] = 0,
                        ["priority_override"] = JValue.CreateNull(),
                        ["max_uses_per_battle"] = JValue.CreateNull(),
                        ["conditions"] = new JArray(new JObject { ["metric"] = "remaining_turns", ["op"] = "==", ["value"] = 1 })
                    },
                    new JObject
                    {
                        ["card_id"] = 619,
                        ["gate"] = true,
                        ["priority_boost"] = 0,
                        ["priority_override"] = JValue.CreateNull(),
                        ["max_uses_per_battle"] = JValue.CreateNull(),
                        ["conditions"] = new JArray(new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 1 })
                    },
                    new JObject
                    {
                        ["card_id"] = 787,
                        ["gate"] = true,
                        ["priority_boost"] = 0,
                        ["priority_override"] = JValue.CreateNull(),
                        ["max_uses_per_battle"] = JValue.CreateNull(),
                        ["conditions"] = new JArray(new JObject { ["metric"] = "is_final_attr_turn", ["op"] = "==", ["value"] = true })
                    });
                Invoke(panel, "RenderCards");
                Pump();
                var attrOnlyWarnings = panel.ComputeAuditWarnings("好调");
                Check(auditBanner.IsVisible && attrOnlyWarnings.Count == 1 && attrOnlyWarnings[0].Contains("グランドフィナーレ"),
                    "is_final_attr_turn==true alone must NOT exempt #787 from final-turn audit: " + string.Join(" | ", attrOnlyWarnings));

                ((JObject)((JArray)kouchouBattle["card_rules"]!)[2]!)["conditions"] =
                    new JArray(new JObject { ["metric"] = "turns_until_last_main_attr", ["op"] = "==", ["value"] = 0 });
                Invoke(panel, "RenderCards");
                Pump();
                Check(!auditBanner.IsVisible && panel.ComputeAuditWarnings("好调").Count == 0,
                    "Final-turn condition rules did not clear #153/#619/#787 audit warnings: " + string.Join(" | ", panel.ComputeAuditWarnings("好调")));
                kouchouBattle["priority_card_ids"] = new JArray();
                kouchouBattle["card_rules"] = new JArray();
                panel.Profession = "集中";
                Pump();

                var sharePkg = HifPriorityShare.Export(store.Document, "集中", HifPriorityShare.AllModules, catalog);
                var battleSummary = HifPriorityShare.SummarizeModule(sharePkg, "battle", catalog);
                Check(battleSummary.Contains("早中期优先出限1回卡（剩余回合≥6，包含已配置的限1回卡）")
                    && battleSummary.Contains("不优先出定制版")
                    && battleSummary.Contains("含定制过滤 1 条")
                    && !battleSummary.Contains("防呆"),
                    "HifPriorityShare.SummarizeModule mismatch: " + battleSummary);

                // Share import with legacy decision_mode succeeds and strips decision_mode.
                var legacySharePkg = (JObject)sharePkg.DeepClone();
                legacySharePkg["data"]!["battle"]!["decision_mode"] = "hybrid";
                Check(HifPriorityShare.ValidateErrors(legacySharePkg, "集中", catalog).Count == 0,
                    "Legacy share package with decision_mode failed validation");
                var importedLegacy = HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), legacySharePkg, "集中", HifPriorityShare.RequiredModules, catalog);
                Check(!((JObject)importedLegacy["professions"]!["集中"]!["battle"]!).ContainsKey("decision_mode")
                    && (int?)importedLegacy["professions"]!["集中"]!["battle"]!["early_deck_compression"]?["min_remaining_turns"] == 6,
                    "HifPriorityShare.Import did not strip decision_mode or preserve early_deck_compression");

                var diffDefault = HifStrategyV2Store.BlankStrategyV2();
                diffDefault["professions"]!["集中"]!["battle"] = (JObject)store.Battle("集中").DeepClone();
                var diffUser = HifStrategyV2Store.BlankStrategyV2();
                diffUser["professions"]!["集中"]!["battle"]!["priority_card_ids"] = (JArray)store.Battle("集中")["priority_card_ids"]!.DeepClone();
                var report = HifDefaultStrategyDiff.BuildDiff(diffUser, diffDefault, "集中", catalog.CardName, catalog.DrinkName);
                var settingsEntry = report.Entries.Single(e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
                Check(settingsEntry.DefaultSummary.Contains("早中期优先出限1回卡=开（剩余回合≥6，包含已配置的限1回卡）")
                    && settingsEntry.DefaultSummary.Contains("同名卡优先出定制版=关")
                    && !settingsEntry.DefaultSummary.Contains("防呆"),
                    "HifDefaultStrategyDiff missing battle setting summaries: " + settingsEntry.DefaultSummary);
                var ruleEntry = report.Entries.Single(e => e.Key == $"card_rules:{customizableId}");
                Check(ruleEntry.DefaultSummary.Contains("仅定制版")
                    && ruleEntry.DefaultSummary.Contains("定制≥2项")
                    && ruleEntry.DefaultSummary.Contains("技能卡使用次数≥2次"),
                    "HifDefaultStrategyDiff missing custom/HUD card rule summary: " + ruleEntry.DefaultSummary);
                var applied = HifDefaultStrategyDiff.ApplySelected(
                    diffUser, diffDefault, "集中", new HashSet<string> { HifDefaultStrategyDiff.KeyBattleSettings, $"card_rules:{customizableId}" });
                Check((bool?)applied["professions"]!["集中"]!["battle"]!["early_deck_compression"]?["enabled"] == true
                    && (int?)applied["professions"]!["集中"]!["battle"]!["early_deck_compression"]?["min_remaining_turns"] == 6
                    && (string?)applied["professions"]!["集中"]!["battle"]!["early_deck_compression"]?["scope"] == "include_configured"
                    && (bool?)applied["professions"]!["集中"]!["battle"]!["prefer_customized"] == false,
                    "HifDefaultStrategyDiff.ApplySelected did not apply early_deck_compression/prefer_customized");
                var afterApplyReport = HifDefaultStrategyDiff.BuildDiff(applied, diffDefault, "集中", catalog.CardName, catalog.DrinkName);
                Check(!afterApplyReport.Entries.Any(e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings),
                    "HifDefaultStrategyDiff battle_settings apply was not idempotent");
            }
            finally
            {
                QaHost.Close(panel);
            }

            // Card rule hand_contains_card_ids / hand_excludes_card_ids UI interaction, live row summary & omit-when-empty.
            var handSeed = JObject.Parse(Encoding.UTF8.GetString(backup));
            var handBattle = (JObject)handSeed["professions"]!["集中"]!["battle"]!;
            var handPrio = (JArray)handBattle["priority_card_ids"]!;
            if (!handPrio.Any(t => (int)t! == 163)) handPrio.Add(163);
            handBattle["card_rules"] = new JArray();
            File.WriteAllText(strategyPath, handSeed.ToString(), new UTF8Encoding(false));

            var handPanel = new HifPriorityPanel("集中");
            QaHost.Show(handPanel);
            try
            {
                Pump();
                Check((bool)Field(handPanel, "_loaded"), "handPanel failed to load");
                SetField(handPanel, "_selectedCardId", 163);
                Invoke(handPanel, "RenderCards");
                Pump();

                var hStore = (HifStrategyV2Store)Field(handPanel, "_store");
                var hDetail = (StackPanel)Field(handPanel, "_detail");
                var hRows = (StackPanel)Field(handPanel, "_rows");

                Click(hDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加条件规则"));
                var handRule = ((JArray)hStore.Battle("集中")["card_rules"]!).OfType<JObject>()
                    .Single(r => (int)r["card_id"]! == 163);
                Check(!handRule.ContainsKey("hand_contains_card_ids") && !handRule.ContainsKey("hand_excludes_card_ids"),
                    "New card rule must omit empty hand_contains_card_ids / hand_excludes_card_ids");

                // Switch rule to boost +20 and battle condition buff:good_condition > 3.
                var modeBox = hDetail.GetLogicalDescendants().OfType<ComboBox>()
                    .Single(c => c.ItemsSource is IList<string> items && items.Contains("提前/延后出牌"));
                modeBox.SelectedIndex = 2;
                Pump();
                var boostNum = hDetail.GetLogicalDescendants().OfType<NumericUpDown>()
                    .Single(n => n.Minimum == -999m && n.Maximum == 999m);
                boostNum.Value = -5;
                Pump();
                var negDetailTexts = hDetail.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                var negRowSummary = hRows.Children.OfType<Border>()
                    .Single(b => b.Tag is int tid && tid == 163)
                    .GetLogicalDescendants().OfType<TextBlock>()
                    .Single(t => t.Name == "CardRowRuleSummary");
                Check(negDetailTexts.Any(t => t.Contains("延后 5") && !t.Contains("延后 -5"))
                    && (negRowSummary.Text ?? "").Contains("延后 5") && !(negRowSummary.Text ?? "").Contains("延后 -5"),
                    "Negative priority_boost should format as 延后 5 without double negation: " + negRowSummary.Text);
                boostNum.Value = 20;
                Pump();
                var hHud = hDetail.GetLogicalDescendants().OfType<HifHudConditionEditor>().Single();
                var hMetricBox = hHud.GetLogicalDescendants().OfType<ComboBox>().First();
                var goodCondIdx = ((IList<string>)hMetricBox.ItemsSource!).IndexOf("左侧状态 · 好调");
                Check(goodCondIdx >= 0, "Card rule condition editor missing 左侧状态 · 好调");
                hMetricBox.SelectedIndex = goodCondIdx;
                Pump();
                var hOpBox = hHud.GetLogicalDescendants().OfType<ComboBox>().Skip(1).First();
                var gtIdx = ((IList<string>)hOpBox.ItemsSource!).ToList().FindIndex(s => s.StartsWith(">"));
                Check(gtIdx >= 0, "Buff op box missing > option");
                hOpBox.SelectedIndex = gtIdx;
                Pump();
                var hValNum = hHud.GetLogicalDescendants().OfType<NumericUpDown>().First();
                hValNum.Value = 3;
                Pump();

                // Open hand_contains picker, pick 脚光+ (762).
                var addContainsBtn = hDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "AddHandContainsButton");
                Click(addContainsBtn);
                var handPicker = hDetail.GetLogicalDescendants().OfType<HifCardPicker>().Single();
                var kyakkou = handPanel.LibraryCards().Single(c => c.Id == 762);
                var sonzaikan = handPanel.LibraryCards().Single(c => c.Id == 117);
                Check(handPicker.Clicked != null && handPicker.Clicked(kyakkou), "Picking 脚光+ for hand_contains failed");
                Pump();

                Check(((JArray)handRule["hand_contains_card_ids"]!).Select(t => (int)t!).SequenceEqual([762])
                    && !handRule.ContainsKey("hand_excludes_card_ids"),
                    "hand_contains_card_ids did not record [762]: " + handRule);
                var containsChips = hDetail.GetLogicalDescendants().OfType<WrapPanel>().Single(p => p.Name == "HandContainsChipsPanel");
                Check(containsChips.Children.OfType<Button>().Any(b => b.Tag is int id && id == 762),
                    "HandContainsChipsPanel missing chip for 762");
                var hDetailTexts = hDetail.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                Check(hDetailTexts.Any(t => t.Contains("手牌包含 脚光+")),
                    "DescribeCardRule missing 手牌包含 脚光+");
                var row163Summary = hRows.Children.OfType<Border>()
                    .Single(b => b.Tag is int tid && tid == 163)
                    .GetLogicalDescendants().OfType<TextBlock>()
                    .Single(t => t.Name == "CardRowRuleSummary");
                Check(row163Summary.IsVisible && row163Summary.Text == "含 脚光+ · 好调 > 3 → 提前 +20",
                    "Unexpected card row compact summary: " + row163Summary.Text);

                // Open hand_excludes picker, pick 存在感+ (117), then remove via chip click.
                var addExcludesBtn = hDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "AddHandExcludesButton");
                Click(addExcludesBtn);
                var excludePicker = hDetail.GetLogicalDescendants().OfType<HifCardPicker>().Single();
                Check(excludePicker.Clicked != null && excludePicker.Clicked(sonzaikan), "Picking 存在感+ for hand_excludes failed");
                Pump();
                Check(((JArray)handRule["hand_excludes_card_ids"]!).Select(t => (int)t!).SequenceEqual([117]),
                    "hand_excludes_card_ids did not record [117]: " + handRule);
                Check(row163Summary.Text!.Contains("不含 存在感+"),
                    "Row compact summary missing 不含 存在感+: " + row163Summary.Text);
                var excludesChips = hDetail.GetLogicalDescendants().OfType<WrapPanel>().Single(p => p.Name == "HandExcludesChipsPanel");
                var chip117 = excludesChips.Children.OfType<Button>().Single(b => b.Tag is int id && id == 117);
                Click(chip117);
                Check(!handRule.ContainsKey("hand_excludes_card_ids"),
                    "Removing last hand_excludes chip did not omit hand_excludes_card_ids");
                Check(row163Summary.Text == "含 脚光+ · 好调 > 3 → 提前 +20",
                    "Row compact summary did not refresh after removing hand_excludes: " + row163Summary.Text);

                // Close picker cleanly via 完成.
                var donePickerBtn = hDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "完成");
                Click(donePickerBtn);
                Check(!hDetail.GetLogicalDescendants().OfType<HifCardPicker>().Any(),
                    "Clicking 完成 did not close card-rule HifCardPicker");

                // Save and verify reopen preserves hand_contains_card_ids and omits empty hand_excludes_card_ids.
                Invoke(handPanel, "SaveCore");
                Pump();
                var handDisk = JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8));
                var savedHandRule = ((JArray)handDisk["professions"]!["集中"]!["battle"]!["card_rules"]!).OfType<JObject>()
                    .Single(r => (int)r["card_id"]! == 163);
                Check(((JArray)savedHandRule["hand_contains_card_ids"]!).Select(t => (int)t!).SequenceEqual([762])
                    && !savedHandRule.ContainsKey("hand_excludes_card_ids"),
                    "Saved disk card_rule hand conditions mismatch: " + savedHandRule);

                var handReopen = new HifPriorityPanel("集中");
                QaHost.Show(handReopen);
                try
                {
                    Pump();
                    SetField(handReopen, "_selectedCardId", 163);
                    Invoke(handReopen, "RenderCards");
                    Pump();
                    var reopenRows = (StackPanel)Field(handReopen, "_rows");
                    var reopenSummary = reopenRows.Children.OfType<Border>()
                        .Single(b => b.Tag is int tid && tid == 163)
                        .GetLogicalDescendants().OfType<TextBlock>()
                        .Single(t => t.Name == "CardRowRuleSummary");
                    Check(reopenSummary.Text == "含 脚光+ · 好调 > 3 → 提前 +20",
                        "Reopened row summary mismatch: " + reopenSummary.Text);
                    var reopenDetail = (StackPanel)Field(handReopen, "_detail");
                    var chip762 = reopenDetail.GetLogicalDescendants().OfType<WrapPanel>()
                        .Single(p => p.Name == "HandContainsChipsPanel")
                        .Children.OfType<Button>()
                        .Single(b => b.Tag is int id && id == 762);
                    Click(chip762);
                    Invoke(handReopen, "SaveCore");
                    Pump();
                    var clearedDiskRule = ((JArray)JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8))["professions"]!["集中"]!["battle"]!["card_rules"]!)
                        .OfType<JObject>().Single(r => (int)r["card_id"]! == 163);
                    Check(!clearedDiskRule.ContainsKey("hand_contains_card_ids") && !clearedDiskRule.ContainsKey("hand_excludes_card_ids"),
                        "Clearing hand_contains_card_ids did not omit keys on disk: " + clearedDiskRule);
                }
                finally
                {
                    QaHost.Close(handReopen);
                }
            }
            finally
            {
                QaHost.Close(handPanel);
            }

            // B1/B2/B3 牌库压缩分隔线移动/编辑/保存重开、单卡排除 exclude_card_ids、安全再动子勾选与未配置卡说明 Tooltip 端到端验证。
            var compSeed = JObject.Parse(Encoding.UTF8.GetString(backup));
            var compBattle = (JObject)compSeed["professions"]!["集中"]!["battle"]!;
            compBattle.Remove("early_deck_compression");
            var compPrio = (JArray)compBattle["priority_card_ids"]!;
            if (!compPrio.Any(t => (int)t! == 111)) compPrio.Add(111); // 静かな意志+
            if (!compPrio.Any(t => (int)t! == 752)) compPrio.Add(752); // 精神統一+
            File.WriteAllText(strategyPath, compSeed.ToString(), new UTF8Encoding(false));

            var compPanel = new HifPriorityPanel("集中");
            QaHost.Show(compPanel);
            try
            {
                Pump();
                Check((bool)Field(compPanel, "_loaded"), "compPanel failed to load");
                var cStore = (HifStrategyV2Store)Field(compPanel, "_store");
                var cSettings = (WrapPanel)Field(compPanel, "_settings");
                var cRows = (StackPanel)Field(compPanel, "_rows");
                var cDetail = (StackPanel)Field(compPanel, "_detail");

                // B3: 未配置卡策略 ? 悬停说明透明披露三步执行顺序（安全避让 / 阶段分层 / 定制与强化加分）。
                var unconfTip = cSettings.GetLogicalDescendants().OfType<TooltipBlock>()
                    .Single(t => t.Name == "UnconfiguredPolicyTooltip");
                Check(unconfTip.TooltipText.Contains("安全避让")
                    && unconfTip.TooltipText.Contains("烦恼卡")
                    && unconfTip.TooltipText.Contains("确认末回合且末动")
                    && unconfTip.TooltipText.Contains("阶段分层")
                    && unconfTip.TooltipText.Contains("自动分层")
                    && unconfTip.TooltipText.Contains("持续效果")
                    && unconfTip.TooltipText.Contains("即时出分")
                    && unconfTip.TooltipText.Contains("定制/强化加分")
                    && unconfTip.TooltipText.Contains("同名卡优先出定制版"),
                    "UnconfiguredPolicyTooltip text mismatch: " + unconfTip.TooltipText);

                // 关闭压缩态：无分隔行、子勾选隐藏。
                var cCompress = cSettings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "EarlyDeckCompressionCheckBox");
                var cSafeExtraPanel = cSettings.GetLogicalDescendants().OfType<StackPanel>().Single(p => p.Name == "EarlyCompressionSafeExtraPlayPanel");
                var cSafeExtraCheck = cSafeExtraPanel.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "PrioritizeSafeExtraPlayCheckBox");
                var cSafeExtraTip = cSafeExtraPanel.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "PrioritizeSafeExtraPlayTooltip");
                Check(cCompress.IsChecked == false && !cSafeExtraPanel.IsVisible,
                    "Safe extra play panel should be hidden when compression is disabled");
                Check(!cRows.Children.OfType<Border>().Any(b => b.Name == "EarlyCompressionDividerRow"),
                    "EarlyCompressionDividerRow must not render when compression is disabled");

                // 开启压缩：显示分隔行与安全再动子勾选（默认勾选且 JSON 省略 prioritize_safe_extra_play 与 priority）。
                cCompress.IsChecked = true;
                Pump();
                Check(cSafeExtraPanel.IsVisible && cSafeExtraCheck.IsChecked == true
                    && cSafeExtraTip.TooltipText.Contains("安全再动卡") && cSafeExtraTip.TooltipText.Contains("满 5 张"),
                    "Enabling compression did not reveal default-checked PrioritizeSafeExtraPlayCheckBox");
                var edcDraft = (JObject)cStore.Battle("集中")["early_deck_compression"]!;
                Check(!edcDraft.ContainsKey("priority") && !edcDraft.ContainsKey("prioritize_safe_extra_play")
                    && !edcDraft.ContainsKey("exclude_card_ids"),
                    "Fresh enabled early_deck_compression must omit default optional keys: " + edcDraft);

                var divider = cRows.Children.OfType<Border>().Single(b => b.Name == "EarlyCompressionDividerRow");
                Check(divider.Tag is string tagStr && tagStr == "early-compression-divider",
                    "EarlyCompressionDividerRow Tag must be non-int marker string");
                var dividerTitle = divider.GetLogicalDescendants().OfType<TextBlock>().Single(t => t.Name == "EarlyCompressionDividerTitle");
                var dividerTip = divider.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "EarlyCompressionDividerTooltip");
                Check((dividerTitle.Text ?? "").Contains("限1回卡插入位")
                    && !(dividerTitle.Text ?? "").Contains("早中期压缩")
                    && dividerTip.TooltipText.Contains("核心卡")
                    && !dividerTip.TooltipText.Contains("早中期压缩")
                    && (string?)cSafeExtraCheck.Content == "先打安全再动卡",
                    "Divider title/tooltip or PrioritizeSafeExtraPlayCheckBox label mismatch: " + dividerTitle.Text);

                // B1: 点 ↑ 上移将分隔线移至 精神統一+(752) 上方，再点 ↓ 下移并手动设为 11.5。
                var upBtn = divider.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "MoveCompressionDividerUpButton");
                Click(upBtn);
                divider = cRows.Children.OfType<Border>().Single(b => b.Name == "EarlyCompressionDividerRow");
                var movedUpPrio = (double?)cStore.Battle("集中")["early_deck_compression"]?["priority"];
                var dividerIdxAfterUp = cRows.Children.IndexOf(divider);
                var seishinRowAfterUp = cRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 752);
                Check(movedUpPrio.HasValue && dividerIdxAfterUp < cRows.Children.IndexOf(seishinRowAfterUp),
                    $"Clicking ↑ did not move compression divider above 精神統一+(752): priority={movedUpPrio}");

                var downBtn = divider.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "MoveCompressionDividerDownButton");
                Click(downBtn);
                divider = cRows.Children.OfType<Border>().Single(b => b.Name == "EarlyCompressionDividerRow");
                var prioInput = divider.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "EarlyCompressionPriorityInput");
                prioInput.Value = 11.5m;
                Pump();
                Invoke(compPanel, "RenderCards");
                Pump();
                Check(Math.Abs((double)cStore.Battle("集中")["early_deck_compression"]!["priority"]! - 11.5) < 1e-6,
                    "Editing EarlyCompressionPriorityInput to 11.5 did not update priority JSON");

                // B2: 取消勾选「压缩前先打安全再动卡」写入 false。
                cSafeExtraCheck.IsChecked = false;
                Pump();
                Check((bool?)cStore.Battle("集中")["early_deck_compression"]?["prioritize_safe_extra_play"] == false,
                    "Unchecking PrioritizeSafeExtraPlayCheckBox did not write false");

                // B1: 选中 静かな意志+(111) 并勾选「不参与早中期优先出限1回卡」写入 exclude_card_ids=[111] 且刷新左侧行徽标。
                SetField(compPanel, "_selectedCardId", 111);
                Invoke(compPanel, "RenderCards");
                Pump();
                var exclCheck = cDetail.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "ExcludeFromCompressionCheckBox");
                var exclTip = cDetail.GetLogicalDescendants().OfType<TooltipBlock>().Single(t => t.Name == "ExcludeFromCompressionTooltip");
                Check(exclCheck.IsChecked == false
                    && (string?)exclCheck.Content == "不参与早中期优先出限1回卡"
                    && exclTip.TooltipText.Contains("限 1 回")
                    && !exclTip.TooltipText.Contains("早中期压缩")
                    && !exclTip.TooltipText.Contains("自动压缩"),
                    "ExcludeFromCompressionCheckBox initial state, label or tooltip mismatch: " + exclCheck.Content);
                exclCheck.IsChecked = true;
                Pump();
                Check(((JArray)cStore.Battle("集中")["early_deck_compression"]!["exclude_card_ids"]!)
                    .Select(t => (int)t!).SequenceEqual([111]),
                    "Checking ExcludeFromCompressionCheckBox did not write exclude_card_ids=[111]");
                var row111Texts = cRows.Children.OfType<Border>()
                    .Single(b => b.Tag is int id && id == 111)
                    .GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                Check(row111Texts.Any(t => t.Contains("不提前出限1回")),
                    "Row 111 missing 不提前出限1回 badge after excluding from early limit-1 play");
                Check(!compPanel.HelpText.Contains("早中期压缩") && !compPanel.HelpText.Contains("自动压缩"),
                    "HifPriorityPanel.HelpText leaked forbidden compression jargon");

                // 保存到盘并重开验证 B1/B2 完整往返（含分隔线位置、priority=11.5、prioritize_safe_extra_play=false、exclude_card_ids=[111]）。
                Invoke(compPanel, "SaveCore");
                Pump();
                var compDisk = (JObject)JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8))["professions"]!["集中"]!["battle"]!;
                var compDiskEdc = (JObject)compDisk["early_deck_compression"]!;
                Check(Math.Abs((double)compDiskEdc["priority"]! - 11.5) < 1e-6
                    && (bool)compDiskEdc["prioritize_safe_extra_play"]! == false
                    && ((JArray)compDiskEdc["exclude_card_ids"]!).Select(t => (int)t!).SequenceEqual([111]),
                    "Saved strategy_v2.json lost B1/B2 early_deck_compression fields: " + compDiskEdc);

                var compReopen = new HifPriorityPanel("集中");
                QaHost.Show(compReopen);
                try
                {
                    Pump();
                    var rSettings = (WrapPanel)Field(compReopen, "_settings");
                    var rRows = (StackPanel)Field(compReopen, "_rows");
                    var rDetail = (StackPanel)Field(compReopen, "_detail");
                    var rDivider = rRows.Children.OfType<Border>().Single(b => b.Name == "EarlyCompressionDividerRow");
                    var rSeishin = rRows.Children.OfType<Border>().Single(b => b.Tag is int id && id == 752);
                    var rPrioInput = rDivider.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "EarlyCompressionPriorityInput");
                    var rSafeExtra = rSettings.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "PrioritizeSafeExtraPlayCheckBox");
                    Check(rRows.Children.IndexOf(rDivider) < rRows.Children.IndexOf(rSeishin)
                        && rPrioInput.Value == 11.5m
                        && rSafeExtra.IsChecked == false,
                        "Reopened HifPriorityPanel did not restore compression divider position, priority=11.5, or prioritize_safe_extra_play=false");

                    SetField(compReopen, "_selectedCardId", 111);
                    Invoke(compReopen, "RenderCards");
                    Pump();
                    var rExclCheck = rDetail.GetLogicalDescendants().OfType<CheckBox>().Single(c => c.Name == "ExcludeFromCompressionCheckBox");
                    Check(rExclCheck.IsChecked == true, "Reopened HifPriorityPanel did not restore ExcludeFromCompressionCheckBox=true");

                    // 恢复默认值（安全再动勾选=true、清空 exclude_card_ids），保存应省略这两个默认键。
                    rExclCheck.IsChecked = false;
                    rSafeExtra.IsChecked = true;
                    Pump();
                    Invoke(compReopen, "SaveCore");
                    Pump();
                    var cleanCompEdc = (JObject)JObject.Parse(File.ReadAllText(strategyPath, Encoding.UTF8))["professions"]!["集中"]!["battle"]!["early_deck_compression"]!;
                    Check(Math.Abs((double)cleanCompEdc["priority"]! - 11.5) < 1e-6
                        && !cleanCompEdc.ContainsKey("prioritize_safe_extra_play")
                        && !cleanCompEdc.ContainsKey("exclude_card_ids"),
                        "Restoring default prioritize_safe_extra_play/exclude_card_ids did not omit keys on disk: " + cleanCompEdc);
                }
                finally
                {
                    QaHost.Close(compReopen);
                }
            }
            finally
            {
                QaHost.Close(compPanel);
            }

            Console.WriteLine("Custom rules & early compression UI QA passed: no decision_mode/防呆, legacy decision_mode stripped, early_deck_compression divider/priority/prioritize_safe_extra_play/exclude_card_ids UI/validation/omit-when-default, card_rules hand_contains/hand_excludes UI/summary/omit-when-empty, remaining_card_uses & extended HUD editor/validator/diff/share, native semantic badges, non-blocking audit banner, zero Avalonia warnings.");
        }
        finally
        {
            File.WriteAllBytes(strategyPath, backup);
            if (semanticsExisted && semanticsBackup != null)
                File.WriteAllBytes(semanticsPath, semanticsBackup);
            else if (!semanticsExisted && File.Exists(semanticsPath))
                File.Delete(semanticsPath);
        }
    }
}
