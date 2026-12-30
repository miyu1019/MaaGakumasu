using System.Globalization;
using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

/// <summary>Schema v2 出牌编排（全整数 card_id / drink_id）：选卡、循环拦截、用饮槽、HUD 触发条件、饮料页联动与六职业内联规则。</summary>
static class SequenceQa
{
    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(instance)!;
    static object Invoke(object instance, string name, params object[] args) =>
        instance.GetType().GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(instance, args)!;
    static void Check(bool test, string message) { if (!test) throw new Exception(message); }
    static void Loaded(object window) => Check((bool)Field(window, "_loaded"), ((TextBlock)Field(window, "_status")).Text ?? "Panel not loaded");
    static void Run() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }
    static HifStrategyV2Store Store(object panel) => (HifStrategyV2Store)Field(panel, "_store");
    static JArray Sequences(HifPriorityPanel panel, string profession) => (JArray)Store(panel).Battle(profession)["play_sequences"]!;
    static HifLibraryCard Card(HifPriorityPanel panel, string name) => panel.LibraryCards().First(card => card.Name == name);
    static int DrinkId(HifStrategyCatalog catalog, string name) => catalog.DrinksOrdered.Single(d => d.Name == name).Id;

    static void Snapshot(Control panel, string root, string name, bool close = true)
    {
        var window = QaHost.Window(panel);
        window.Position = new PixelPoint(-10000, -10000);
        window.Show(); Dispatcher.UIThread.RunJobs();
        var original = (Control)window.Content!;
        window.Content = null;
        var content = new Border { Background = Brushes.White, Child = original };
        window.Content = content;
        content.Measure(new Size(window.Width - 36, window.Height - 60));
        content.Arrange(new Rect(0, 0, window.Width - 36, window.Height - 60));
        for (var frame = 0; frame < 3; frame++) { Dispatcher.UIThread.RunJobs(); Thread.Sleep(16); }
        using var bitmap = new RenderTargetBitmap(new PixelSize((int)content.Bounds.Width, (int)content.Bounds.Height), new Vector(96, 96));
        bitmap.Render(content);
        bitmap.Save(Path.Combine(root, "debug", name + ".png"), new PngBitmapEncoderOptions());
        if (close) QaHost.Close(panel);
    }

    public static void Run(string root)
    {
        var strategyPath = HifStrategyV2Store.StrategyPath;
        var before = File.ReadAllBytes(strategyPath);
        try
        {
            var defaults = JObject.Parse(File.ReadAllText(strategyPath));
            var defaultSeqs = (JArray)defaults["professions"]!["集中"]!["battle"]!["play_sequences"]!;
            var defaultSeq = HifPlaySequenceConfig.FindBySource(defaultSeqs, 163);
            Check(defaultSeq != null && HifPlaySequenceConfig.Slot(defaultSeq, "waiting").Select(t => (int)t!).Contains(22),
                "Public default v2 sequence (163 -> 762, waiting drink 22) missing");

            // 清空集中默认编排用于干净测试新建/循环/用饮/空编排裁剪。
            var seeded = (JObject)defaults.DeepClone();
            seeded["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray();
            File.WriteAllText(strategyPath, seeded.ToString());

            var panel = new HifPriorityPanel("集中");
            Loaded(panel);
            var catalog = Store(panel).Catalog;

            panel.SetMode(false, true);
            QaHost.Show(panel); Run();
            var rows = (StackPanel)Field(panel, "_rows");
            Check(rows.Children.OfType<Button>().Any(b => b.Content as string == "＋ 新建编排"), "Sequence tab missing 新建编排");

            var startCard = Card(panel, "アピールの基本+");
            var follow1 = Card(panel, "脚光+");
            var follow2 = Card(panel, "存在感+");
            var emptyCard = Card(panel, "国民的アイドル+");

            panel.OpenSequencePick("new"); Run();
            Check(panel.PickCard(startCard), "Start card was not accepted"); Run();
            Check(panel.SelectedSequenceCardId == startCard.Id && HifPlaySequenceConfig.FindBySource(Sequences(panel, "集中"), startCard.Id) != null,
                "New sequence was not created");
            Check(!panel.PickCard(startCard), "Start card was accepted as its own follow-up");
            Check(panel.PickCard(follow1) && panel.PickCard(follow2), "Follow-ups were not added");
            var rule = HifPlaySequenceConfig.FindBySource(Sequences(panel, "集中"), startCard.Id)!;
            Check(HifPlaySequenceConfig.Targets(rule).SequenceEqual(new[] { follow1.Id, follow2.Id }), "Follow-up integer ID order wrong");
            var picker = (HifCardPicker)Field(panel, "_cardPicker");
            Check(picker.Visible.Count > 0, "Card picker listed no cards");

            // 「脚光+ → アピールの基本+」会形成循环，应拦截。
            panel.OpenSequencePick("new"); Run();
            Check(panel.PickCard(follow1), "Second start card was not accepted"); Run();
            Check(!panel.PickCard(startCard), "Cycle-forming follow-up was accepted");
            panel.OpenSequencePick(""); Run();

            // 回到第一条编排，配置全部 5 处整数 drink_id 槽位并验证移除/防呆。
            panel.SelectSequence(startCard.Id); Run();
            var dExtract = DrinkId(catalog, "特製ハツボシエキス");
            var dSoup = DrinkId(catalog, "初星湯");
            var dBoost = DrinkId(catalog, "ブーストエキス");
            var dWater = DrinkId(catalog, "初星水");
            var dVinegar = DrinkId(catalog, "初星黒酢");
            foreach (var (slot, targetId, drinkId) in new (string, int?, int)[]
                     {
                         ("before", null, dExtract), ("after", null, dSoup), ("before", follow1.Id, dBoost),
                         ("after", follow2.Id, dWater), ("waiting", null, dVinegar), ("waiting", null, dSoup)
                     })
            {
                panel.OpenSequencePick("drink", slot, targetId); Run();
                Check(panel.ToggleSequenceDrink(startCard.Id, slot, targetId, drinkId), $"Drink {drinkId} was not added to {slot}/{targetId}");
            }
            Check(panel.ToggleSequenceDrink(startCard.Id, "waiting", null, dSoup), "Drink toggle did not remove");
            Check(!panel.ToggleSequenceDrink(startCard.Id, "before", 999999, dSoup), "Drink was added to a missing candidate");

            // 组合设置与内联 HUD 条件。
            Run();
            var detail = (StackPanel)Field(panel, "_detail");
            var controls = detail.GetLogicalDescendants().ToArray();
            controls.OfType<NumericUpDown>().Single(c => c.Name == "wait_turns").Value = 5;
            controls.OfType<CheckBox>().Single(c => c.Name == "wait_after_success").IsChecked = true;
            var policy = controls.OfType<HifSegmented>().Single(c => c.Name == "target_policy");
            policy.Items[2].RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
            Check(controls.OfType<Button>().Any(b => b.Content as string == "＋ 添加后续卡"), "Chain missing add-follow-up button");
            ((JArray)rule["conditions"]!).Add(new JObject { ["metric"] = "remaining_turns", ["op"] = ">=", ["value"] = 2 });
            panel.OpenSequencePick("drink", "after", null); Run();
            Snapshot(panel, root, "sequence-panel", close: false);
            panel.OpenSequencePick("candidate"); Run();
            Snapshot(panel, root, "sequence-card-picker", close: false);

            // 单卡用饮编排与空编排（空编排保存时自动裁剪）。
            panel.OpenSequencePick("new"); Run();
            Check(panel.PickCard(follow2), "Single-card sequence start was not accepted"); Run();
            panel.OpenSequencePick("drink", "after", null); Run();
            Check(panel.ToggleSequenceDrink(follow2.Id, "after", null, dBoost), "Single-card drink was not added");
            Check(!panel.ToggleSequenceDrink(follow2.Id, "waiting", null, dVinegar), "Waiting drink was added without follow-ups");
            panel.OpenSequencePick("new"); Run();
            Check(panel.PickCard(emptyCard), "Empty sequence start was not accepted"); Run();

            Invoke(panel, "SaveCore");
            QaHost.Close(panel);

            var saved = JObject.Parse(File.ReadAllText(strategyPath));
            var savedSeqs = (JArray)saved["professions"]!["集中"]!["battle"]!["play_sequences"]!;
            Check(savedSeqs.Count == 2, $"Expected 2 saved sequences (empty pruned), got {savedSeqs.Count}");
            Check(HifPlaySequenceConfig.FindBySource(savedSeqs, emptyCard.Id) == null, "Empty sequence was not pruned on save");
            var savedMain = HifPlaySequenceConfig.FindBySource(savedSeqs, startCard.Id)!;
            Check(HifPlaySequenceConfig.Targets(savedMain).SequenceEqual(new[] { follow1.Id, follow2.Id })
                && (int?)savedMain["wait_turns"] == 5
                && (bool?)savedMain["wait_after_success"] == true
                && (string?)savedMain["target_policy"] == "combo_only"
                && HifPlaySequenceConfig.Slot(savedMain, "before").Select(t => (int)t!).SequenceEqual(new[] { dExtract })
                && HifPlaySequenceConfig.Slot(savedMain, "after").Select(t => (int)t!).SequenceEqual(new[] { dSoup })
                && HifPlaySequenceConfig.Slot(savedMain, "waiting").Select(t => (int)t!).SequenceEqual(new[] { dVinegar })
                && HifPlaySequenceConfig.Slot(savedMain, "before", follow1.Id).Select(t => (int)t!).SequenceEqual(new[] { dBoost })
                && HifPlaySequenceConfig.Slot(savedMain, "after", follow2.Id).Select(t => (int)t!).SequenceEqual(new[] { dWater })
                && ((JArray)savedMain["conditions"]!).Count == 1,
                "Saved v2 sequence differs: " + savedMain);
            var savedSingle = HifPlaySequenceConfig.FindBySource(savedSeqs, follow2.Id)!;
            Check(HifPlaySequenceConfig.Targets(savedSingle).Count == 0
                && HifPlaySequenceConfig.Slot(savedSingle, "after").Select(t => (int)t!).SequenceEqual(new[] { dBoost }),
                "Single-card drink sequence not saved");

            var reopened = new HifPriorityPanel("集中");
            Loaded(reopened);
            Check(JToken.DeepEquals(Sequences(reopened, "集中"), savedSeqs), "Sequence save/reopen changed v2 rules");

            // 饮料面板联动：整数 drink_id 引用计数与一/二战提示、combo_only 时机保存。
            var drinkDoc = JObject.Parse(File.ReadAllText(strategyPath));
            var drinksCfg = (JObject)drinkDoc["professions"]!["集中"]!["drinks"]!;
            drinksCfg["preferred_drink_ids"] = new JArray(dBoost, dSoup);
            drinksCfg["battle_rules"] = new JArray(new JObject
            {
                ["id"] = $"dr_{dSoup}",
                ["drink_id"] = dSoup,
                ["trigger"] = "remaining_turn",
                ["turn"] = 4,
                ["first_battle_enabled"] = false,
                ["second_battle_enabled"] = true,
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });
            File.WriteAllText(strategyPath, drinkDoc.ToString());

            var drinks = new HifDrinkPanel("集中");
            Loaded(drinks);
            Check(drinks.SequenceHint("集中", dSoup) == "一战关闭，只在二战喝" && drinks.SequenceHint("集中", dWater) == null,
                "Drink hints wrong: " + drinks.SequenceHint("集中", dSoup));
            drinks.SequenceDrinkUses = profession => reopened.SequenceDrinkUses(profession);
            drinks.RefreshRows();
            QaHost.Show(drinks); Run();
            var drinkRows = (StackPanel)Field(drinks, "_rows");
            Check(drinkRows.GetLogicalDescendants().OfType<TextBlock>().Any(t => (string?)t.Tag == "sequence-uses" && t.Text == "用于出牌编排 2 处"),
                "Sequence references not shown on drinks");
            var selectors = drinkRows.GetLogicalDescendants().OfType<ComboBox>()
                .Where(c => c.ItemsSource is IList<string> items && items.Contains("跟随默认")).ToArray();
            Check(selectors.Length == 2 && selectors.All(c => ((IList<string>)c.ItemsSource!).Contains("只在出牌编排中使用")),
                "Not every drink offers 只在出牌编排中使用");
            selectors[1].SelectedIndex = 3; // combo_only
            Invoke(drinks, "SaveCore");
            var savedDrinks = JObject.Parse(File.ReadAllText(strategyPath));
            var soupRule = ((JArray)savedDrinks["professions"]!["集中"]!["drinks"]!["battle_rules"]!).OfType<JObject>()
                .Single(r => (int)r["drink_id"]! == dSoup);
            Check((string?)soupRule["trigger"] == "combo_only", "Drink combo_only trigger not saved");
            QaHost.Close(drinks);
            QaHost.Close(reopened);

            // 出牌编排 pull_source（先拿到后续卡时 · 缺起始卡用饮）：选饮料/配条件/勾选腾格/清空移除/删尽后续卡自动清理。
            File.WriteAllText(strategyPath, seeded.ToString());
            var pullPanel = new HifPriorityPanel("集中");
            Loaded(pullPanel);
            pullPanel.SetMode(false, true);
            QaHost.Show(pullPanel); Run();
            try
            {
                Check(pullPanel.HelpText.Contains("先拿到后续卡时 · 缺起始卡用饮"), "SequenceHelp missing pull_source section");
                pullPanel.OpenSequencePick("new"); Run();
                Check(pullPanel.PickCard(emptyCard), "Pull-source test start card (国民的アイドル+) was not accepted"); Run();

                var pullDetail = (StackPanel)Field(pullPanel, "_detail");
                var pullRows = (StackPanel)Field(pullPanel, "_rows");
                Check(!pullDetail.GetLogicalDescendants().OfType<Border>().Any(b => b.Name == "PullSourceSection"),
                    "PullSourceSection must stay hidden when target_card_ids is empty");
                Check(!pullPanel.ToggleSequenceDrink(emptyCard.Id, "pull_source", null, dVinegar),
                    "pull_source drink must be rejected when target_card_ids is empty");

                Check(pullPanel.PickCard(follow1), "Follow-up 脚光+ was not added for pull_source test"); Run();
                pullPanel.OpenSequencePick(""); Run();
                var pullRule = HifPlaySequenceConfig.FindBySource(Sequences(pullPanel, "集中"), emptyCard.Id)!;
                Check(!pullRule.ContainsKey("pull_source"), "pull_source key must stay omitted before picking drinks");
                Check(pullDetail.GetLogicalDescendants().OfType<Border>().Any(b => b.Name == "PullSourceSection"),
                    "PullSourceSection not rendered when targets.Count > 0");
                Check(!pullDetail.GetLogicalDescendants().OfType<HifHudConditionEditor>().Any(e => e.Name == "PullSourceConditionsEditor")
                    && !pullDetail.GetLogicalDescendants().OfType<CheckBox>().Any(c => c.Name == "PullSourceMakeHandRoomCheckBox"),
                    "pull_source conditions/make_hand_room must stay hidden before picking drinks");

                // Click ＋ button on pull_source slot to open drink picker; must not write bogus drinks["pull_source"].
                var pullAddBtn = pullDetail.GetLogicalDescendants().OfType<Button>().Single(b => (string?)b.Tag == "pull_source:");
                pullAddBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
                Check(!((JObject)pullRule["drinks"]!).ContainsKey("pull_source"),
                    "Opening pull_source drink picker must not mutate rule.drinks");

                Check(pullPanel.ToggleSequenceDrink(emptyCard.Id, "pull_source", null, dVinegar),
                    "Adding 初星黒酢 to pull_source failed"); Run();
                var pullObj = pullRule["pull_source"] as JObject;
                Check(pullObj != null
                    && ((JArray)pullObj["drink_ids"]!).Select(t => (int)t!).SequenceEqual([dVinegar])
                    && pullObj["conditions"] is JArray { Count: 0 }
                    && !pullObj.ContainsKey("make_hand_room")
                    && !((JObject)pullRule["drinks"]!).ContainsKey("pull_source"),
                    "pull_source JSON after adding first drink mismatch: " + pullRule);
                var pullSummary = (string)Invoke(pullPanel, "SequenceSummary", "集中", emptyCard.Id);
                Check(pullSummary.Contains("缺起始卡候选饮 1 种") && !pullSummary.Contains("编排用饮"),
                    "SequenceSummary mismatch after adding pull_source drink only: " + pullSummary);
                Check(!pullRows.GetLogicalDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains("缺起始卡")),
                    "Sequence list row should omit redundant blue summary text");

                // Add a battle condition and toggle make_hand_room (checked writes true, unchecked omits key).
                var pullCondEditor = pullDetail.GetLogicalDescendants().OfType<HifHudConditionEditor>()
                    .Single(e => e.Name == "PullSourceConditionsEditor");
                var addPullCondBtn = pullCondEditor.GetLogicalDescendants().OfType<Button>()
                    .Single(b => b.Content as string == "＋ 添加战斗条件");
                addPullCondBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
                Check(((JArray)pullObj!["conditions"]!).Count == 1, "Adding pull_source HUD condition failed");

                var makeRoomCheck = pullDetail.GetLogicalDescendants().OfType<CheckBox>()
                    .Single(c => c.Name == "PullSourceMakeHandRoomCheckBox");
                var makeRoomTip = pullDetail.GetLogicalDescendants().OfType<TooltipBlock>()
                    .Single(t => t.Name == "PullSourceMakeHandRoomTooltip");
                Check(makeRoomCheck.IsChecked == false && makeRoomTip.TooltipText.Contains("技能卡使用次数")
                    && !makeRoomTip.TooltipText.Contains("好调"),
                    "PullSourceMakeHandRoom initial state or tooltip mismatch");
                makeRoomCheck.IsChecked = true; Run();
                Check((bool?)pullObj["make_hand_room"] == true, "Checking make_hand_room did not write true");
                makeRoomCheck.IsChecked = false; Run();
                Check(!pullObj.ContainsKey("make_hand_room"), "Unchecking make_hand_room did not omit key");
                makeRoomCheck.IsChecked = true; Run();

                Invoke(pullPanel, "SaveCore"); Run();
                var savedPullDoc = JObject.Parse(File.ReadAllText(strategyPath));
                var savedPullRule = HifPlaySequenceConfig.FindBySource(
                    (JArray)savedPullDoc["professions"]!["集中"]!["battle"]!["play_sequences"]!, emptyCard.Id)!;
                Check(savedPullRule["pull_source"] is JObject savedPs
                    && ((JArray)savedPs["drink_ids"]!).Select(t => (int)t!).SequenceEqual([dVinegar])
                    && ((JArray)savedPs["conditions"]!).Count == 1
                    && (bool?)savedPs["make_hand_room"] == true,
                    "Saved pull_source JSON mismatch: " + savedPullRule);

                // Reopen and verify restore, remove last drink removes entire pull_source, and removing last target auto-cleans pull_source.
                var pullReopen = new HifPriorityPanel("集中");
                Loaded(pullReopen);
                pullReopen.SetMode(false, true);
                pullReopen.SelectSequence(emptyCard.Id);
                QaHost.Show(pullReopen); Run();
                try
                {
                    var roDetail = (StackPanel)Field(pullReopen, "_detail");
                    var roRows = (StackPanel)Field(pullReopen, "_rows");
                    var roRule = HifPlaySequenceConfig.FindBySource(Sequences(pullReopen, "集中"), emptyCard.Id)!;
                    Check(roDetail.GetLogicalDescendants().OfType<CheckBox>()
                        .Single(c => c.Name == "PullSourceMakeHandRoomCheckBox").IsChecked == true,
                        "Reopened pull_source did not restore make_hand_room=true");
                    var roSummary = (string)Invoke(pullReopen, "SequenceSummary", "集中", emptyCard.Id);
                    Check(roSummary.Contains("缺起始卡候选饮 1 种") && !roSummary.Contains("编排用饮"),
                        "Reopened SequenceSummary mismatch: " + roSummary);
                    Check(!roRows.GetLogicalDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains("缺起始卡")),
                        "Reopened sequence list row should omit redundant blue summary text");

                    // Click drink chip in PullSourceSection to remove the last drink -> removes entire pull_source key.
                    var roPullSection = roDetail.GetLogicalDescendants().OfType<Border>().Single(b => b.Name == "PullSourceSection");
                    var drinkChip = roPullSection.GetLogicalDescendants().OfType<Button>().Single(b => b.Tag is int id && id == dVinegar);
                    drinkChip.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
                    Check(!roRule.ContainsKey("pull_source"), "Removing last pull_source drink did not remove pull_source key");
                    Check(!roDetail.GetLogicalDescendants().OfType<HifHudConditionEditor>().Any(e => e.Name == "PullSourceConditionsEditor")
                        && !roDetail.GetLogicalDescendants().OfType<CheckBox>().Any(c => c.Name == "PullSourceMakeHandRoomCheckBox"),
                        "Removing last pull_source drink did not hide conditions/make_hand_room controls");
                    var clearedSummary = (string)Invoke(pullReopen, "SequenceSummary", "集中", emptyCard.Id);
                    Check(!clearedSummary.Contains("缺起始卡"),
                        "SequenceSummary still mentions 缺起始卡 after clearing pull_source: " + clearedSummary);

                    // Re-add pull_source drink, then remove all follow-up cards -> must automatically remove pull_source.
                    Check(pullReopen.ToggleSequenceDrink(emptyCard.Id, "pull_source", null, dVinegar),
                        "Re-adding pull_source drink failed"); Run();
                    Check(roRule.ContainsKey("pull_source"), "pull_source missing after re-add");
                    var removeTargetBtn = roDetail.GetLogicalDescendants().OfType<Button>()
                        .Single(b => b.Content as string == "×" && (ToolTip.GetTip(b) as string ?? "").Contains("移出这张后续卡"));
                    removeTargetBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
                    Check(HifPlaySequenceConfig.Targets(roRule).Count == 0 && !roRule.ContainsKey("pull_source"),
                        "Removing all follow-up cards did not auto-remove pull_source: " + roRule);
                    Check(!roDetail.GetLogicalDescendants().OfType<Border>().Any(b => b.Name == "PullSourceSection"),
                        "PullSourceSection remained visible after removing all follow-up cards");
                    // 空编排仅配置外层条件时，SequenceSummary 应仍返回「未设置，保存时去掉」。
                    ((JArray)roRule["conditions"]!).Add(new JObject { ["metric"] = "remaining_turns", ["op"] = ">=", ["value"] = 2 });
                    var emptyCondSummary = (string)Invoke(pullReopen, "SequenceSummary", "集中", emptyCard.Id);
                    Check(emptyCondSummary == "未设置，保存时去掉",
                        "Empty sequence with only conditions should summarize as 未设置，保存时去掉: " + emptyCondSummary);
                }
                finally
                {
                    QaHost.Close(pullReopen);
                }
            }
            finally
            {
                QaHost.Close(pullPanel);
            }

            // 瘦身后不应暴露已移除的旧任务选项。
            foreach (var removed in new[] { "HIF.国民脚光等待回合", "HIF.老师活动", "HIF.HIF技能卡定制", "HIF.HIF饮料配置", "HIF.HIF Debug" })
                Check(!MFAAvalonia.Extensions.MaaFW.MaaProcessor.Interface!.Option!.ContainsKey(removed), "Removed task option remains exposed: " + removed);

            // 六职业出牌优先级详情内联 HUD 规则 + 有额外回合禁用 + 保留开关 + 保存/重开。
            File.WriteAllBytes(strategyPath, before);
            foreach (var profession in HifStrategyV2Store.Professions)
            {
                var window = new HifPriorityPanel(profession);
                Loaded(window);
                var wStore = Store(window);
                var prioIds = (JArray)wStore.Battle(profession)["priority_card_ids"]!;
                var cardId = 163; // 国民的アイドル+
                if (!prioIds.Any(t => (int)t! == cardId)) prioIds.Add(cardId);
                var noExtraIds = (JArray)wStore.Battle(profession)["no_extra_turn_card_ids"]!;
                if (!noExtraIds.Any(t => (int)t! == cardId)) noExtraIds.Add(cardId);
                var cardRules = (JArray)wStore.Battle(profession)["card_rules"]!;
                var expectedCount = cardRules.OfType<JObject>()
                    .Count(r => HifStrategyV2Store.IsInt(r["card_id"], out var cid) && cid == cardId) + 1;
                cardRules.Add(new JObject
                {
                    ["card_id"] = cardId,
                    ["priority_override"] = 1,
                    ["priority_boost"] = 0,
                    ["max_uses_per_battle"] = 2,
                    ["conditions"] = new JArray(
                        new JObject { ["metric"] = "remaining_turns", ["op"] = ">=", ["value"] = 3 },
                        new JObject { ["metric"] = "remaining_turns", ["op"] = "<=", ["value"] = 6 })
                });
                window.GetType().GetField("_selectedCardId", BindingFlags.Instance | BindingFlags.NonPublic)!.SetValue(window, cardId);
                Invoke(window, "RenderCards");
                QaHost.Show(window); Run();

                var cardRow = ((StackPanel)Field(window, "_rows")).Children.OfType<Border>()
                    .Single(b => b.Tag is int tid && tid == cardId);
                var tags = cardRow.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToArray();
                Check(tags.Any(t => t.Contains($"条件规则 {expectedCount}") && t.Contains("禁追加回合")), profession + " card row missing v2 rule tags");

                var cardDetail = (StackPanel)Field(window, "_detail");
                var hasHoldCheck = cardDetail.GetLogicalDescendants().OfType<CheckBox>().Any(c => (string?)c.Content == "保留页优先保留");
                Check(hasHoldCheck == (profession is "全力" or "強気"), profession + " hold-priority checkbox visibility mismatch");
                var requested = new List<int>();
                window.SequenceRequested += requested.Add;
                var seqBtn = cardDetail.GetLogicalDescendants().OfType<Button>()
                    .Single(b => b.Content as string is "编辑出牌编排" or "为这张卡新建出牌编排");
                seqBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run();
                Check(requested.SequenceEqual(new[] { cardId }) && window.SelectedSequenceCardId == cardId,
                    profession + " detail did not open sequence by integer card_id");

                Invoke(window, "SaveCore");
                var again = new HifPriorityPanel(profession);
                Loaded(again);
                var restoredRules = ((JArray)Store(again).Battle(profession)["card_rules"]!).OfType<JObject>()
                    .Where(r => (int)r["card_id"]! == cardId).ToList();
                Check(restoredRules.Count == expectedCount
                    && restoredRules.Any(r => (int?)r["priority_override"] == 1 && ((JArray)r["conditions"]!).Count == 2),
                    profession + " card_rules lost on save/reopen");
                Check(((JArray)Store(again).Battle(profession)["no_extra_turn_card_ids"]!).Any(t => (int)t! == cardId),
                    profession + " no_extra_turn_card_ids lost on save/reopen");
                Snapshot(again, root, "range-priority-" + profession);
                QaHost.Close(window);
            }

            Console.WriteLine("Play sequences (Schema v2) passed: integer IDs, cycle guard, drink slots, pull_source UI/cleanup, HUD conditions, empty pruning, drink links, slimmed task options, and 6-profession inline card rules.");
        }
        finally
        {
            File.WriteAllBytes(strategyPath, before);
        }
    }
}
