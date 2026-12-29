using System.Reflection;
using System.Security.Cryptography;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using Avalonia.Controls.Primitives;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>「HIF 策略」页（Schema v2）：七个标签（含本战流程）、职业切换、共享 Store 无弹窗切签、HUD 规则与不改动磁盘配置。</summary>
internal static class StrategyPageQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;
    static HifStrategyPanel Panel(HifStrategyView view) => (HifStrategyPanel)Field(view, "_panel");
    static HifStrategyV2Store Store(HifStrategyView view) => (HifStrategyV2Store)Field(view, "_store");
    static void Run() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }
    static Button Tab(HifStrategyView view, string label) =>
        ((HifSegmented)Field(view, "_tabs")).Items.Single(b => ((string?)b.Content ?? "").Split(' ')[0] == label);

    static void Click(Button button) { button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Run(); }

    static void Snapshot(Window window, string path)
    {
        Run();
        using var image = new RenderTargetBitmap(new PixelSize((int)window.Width, (int)window.Height));
        image.Render(window);
        image.Save(path, new PngBitmapEncoderOptions());
    }

    public static void Run(string root)
    {
        var files = Directory.GetFiles(Path.Combine(root, "config", "hif"), "*", SearchOption.AllDirectories);
        var before = files.ToDictionary(path => path, path => Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path))));
        var view = new HifStrategyView();
        var host = QaHost.Window(view);
        host.Width = 1100; host.Height = 760; host.Background = Brushes.White;
        host.Show(); Run();

        try
        {
            Check(HifStrategyView.Current == view, "Page was not registered as current");
            var labels = ((HifSegmented)Field(view, "_tabs")).Items.Select(b => (string?)b.Content).ToArray();
            var expectedTabs = new[] { "本战流程", "出牌优先级", "获取与定制", "授业换出卡", "出牌编排", "卡库", "饮料" };
            Check(labels.SequenceEqual(expectedTabs), "Unexpected v2 tabs: " + string.Join(",", labels));
            Check(Panel(view) is HifPriorityPanel && (bool)Field(Panel(view), "_loaded"), "Priority tab did not load by default");
            Snapshot(host, Path.Combine(root, "strategy-page-priority.png"));

            // 宽/窄窗口下出牌优先级详情区含内联 HUD 条件规则，不溢出。
            var detailPane = (StackPanel)Field(Panel(view), "_detail");
            var detailScroll = (ScrollViewer)Field(Panel(view), "_detailScroll");
            Check(detailPane.GetLogicalDescendants().OfType<Button>().Any(b => b.Content as string == "＋ 添加条件规则"),
                "Priority detail missing inline HUD card rule button");
            Check(!detailPane.Children.OfType<HifSegmented>().Any(), "Detail still switches rule editors with tabs");
            host.Width = 1500; Run();
            bool Wide() => host.Bounds.Width >= 1400;
            var listWidth = ((Grid)Field(Panel(view), "_body")).ColumnDefinitions[0].ActualWidth;
            Check(detailScroll.Bounds.Width > listWidth, "Detail pane did not take the extra width");
            Snapshot(host, Path.Combine(root, "strategy-page-priority-wide.png"));
            host.Width = 960; Run();
            Check(detailPane.GetLogicalDescendants().OfType<Button>().All(b => b.Bounds.Width > 0), "Detail buttons collapsed in narrow window");
            Snapshot(host, Path.Combine(root, "strategy-page-priority-narrow.png"));
            host.Width = 1100; Run();

            // 页面职业选择器驱动全部面板。
            var professions = (HifSegmented)Field(view, "_professions");
            Check(professions.Items.Select(b => (string?)b.Content).SequenceEqual(HifStrategyPanel.Professions), "Unexpected profession pills");
            Click(professions.Items.Single(b => (string?)b.Content == "全力"));
            Check(professions.SelectedIndex == Array.IndexOf(HifStrategyPanel.Professions, "全力"), "Profession pill not highlighted");
            Check(Panel(view).Profession == "全力", "Profession selector did not switch the panel");

            // 全部 6 个面板标签均可加载且保留所选职业。
            foreach (var (label, type) in new[]
                     {
                         ("本战流程", typeof(HifSchedulePanel)),
                         ("授业换出卡", typeof(HifPriorityPanel)),
                         ("出牌编排", typeof(HifPriorityPanel)),
                         ("饮料", typeof(HifDrinkPanel)),
                         ("获取与定制", typeof(HifCustomCardPanel)),
                         ("出牌优先级", typeof(HifPriorityPanel))
                     })
            {
                Click(Tab(view, label));
                Check(Panel(view).GetType() == type && (bool)Field(Panel(view), "_loaded"),
                    label + " tab did not load: " + Panel(view).GetType().Name + " " + ((TextBlock)Field(Panel(view), "_status")).Text);
                Check(Panel(view).Profession == "全力", label + " tab lost the selected profession");
                if (label == "本战流程") Snapshot(host, Path.Combine(root, "strategy-page-schedule.png"));
                if (label == "饮料") Snapshot(host, Path.Combine(root, "strategy-page-drinks.png"));
            }

            // 本战流程页签：聚焦 3 张职业流派卡片（不含重复任务设置与未接线控件）；保留 P 点数具备准确提示且可编辑；关闭「启用中场技能卡定制」不得锁死下方独立商店开关。
            Click(Tab(view, "本战流程"));
            var schedulePanel = (HifSchedulePanel)Panel(view);
            var scheduleCards = ((StackPanel)Field(schedulePanel, "_content")).Children.OfType<Border>().ToList();
            Check(scheduleCards.Count == 3, $"Expected 3 profession cards in HifSchedulePanel, got {scheduleCards.Count}");
            var scheduleTexts = schedulePanel.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
            Check(scheduleTexts.Contains("日程行动、事件与重抽")
                  && scheduleTexts.Contains("设置第 3/6 天行动、再抽选、二次换卡及随机事件撤回。"),
                "Card 2 header/subtitle missing random revert wording");
            foreach (var removedText in new[] { "本战与选拔回忆", "携带培育道具", "本战 1 再挑战分数线", "本战 2 败退处理", "选拔回忆切换", "买饮兜底购买", "当前休息日" })
                Check(!scheduleTexts.Any(t => t.Contains(removedText, StringComparison.Ordinal)),
                    "Removed schedule UI text still rendered: " + removedText);
            Check(!schedulePanel.GetLogicalDescendants().OfType<NumericUpDown>().Any(n => n.Name == "exam1_retry_threshold"),
                "Removed exam1_retry_threshold NumericUpDown still rendered");
            Check(!schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>().Any(t => (string?)t.Tag is "买饮兜底购买" or "支援点数道具 (support_point)" or "笔记道具 (note)"),
                "Removed schedule ToggleSwitch still rendered");

            var card2 = scheduleCards[1];
            var revertUpgradeToggle = card2.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => t.Name == "revert_random_upgrade");
            var revertChangeToggle = card2.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => t.Name == "revert_random_change");
            Check((string?)revertUpgradeToggle.Tag == "随机强化事件自动撤回"
                  && (string?)revertChangeToggle.Tag == "随机换卡事件自动撤回"
                  && revertUpgradeToggle.IsChecked == false
                  && revertChangeToggle.IsChecked == false
                  && !Store(view).Schedule("全力").ContainsKey("revert_random_upgrade")
                  && !Store(view).Schedule("全力").ContainsKey("revert_random_change"),
                "Random revert toggles missing expected Tag/Name or default off state");
            Check((ToolTip.GetTip(revertUpgradeToggle) as string ?? "") == "开启后，随机强化卡事件结果页出现右上角「戻す」时自动点击撤回（取消强化）；默认关闭。",
                "revert_random_upgrade tooltip mismatch: " + ToolTip.GetTip(revertUpgradeToggle));
            Check((ToolTip.GetTip(revertChangeToggle) as string ?? "") == "开启后，随机换卡事件结果页出现右上角「戻す」时自动点击撤回（取消换卡，不影响授业主动换卡）；默认关闭。",
                "revert_random_change tooltip mismatch: " + ToolTip.GetTip(revertChangeToggle));

            // 标准宽 (1100px)、窄宽 (800px)、最小宽 (700px) 及开说明抽屉折行下两开关及其标签容器 TranslatePoint 零越界、零折叠、零重叠。
            var revertUpgradeRow = (StackPanel)revertUpgradeToggle.Parent!;
            var revertChangeRow = (StackPanel)revertChangeToggle.Parent!;
            var scheduleScroll = schedulePanel.GetLogicalDescendants().OfType<ScrollViewer>().First();
            void VerifyRevertSwitchesBounds(int width, string label)
            {
                host.Width = width;
                Run();
                var card2Bounds = card2.Bounds;
                Check(card2Bounds.Width > 0 && card2Bounds.Height > 0, $"Card 2 collapsed at {label} ({width}px)");
                Rect MeasureInCard2(Control ctrl, string desc)
                {
                    Check(ctrl.Bounds.Width > 0 && ctrl.Bounds.Height > 0, $"{desc} collapsed at {label} ({width}px)");
                    var tl = ctrl.TranslatePoint(new Point(0, 0), card2);
                    var br = ctrl.TranslatePoint(new Point(ctrl.Bounds.Width, ctrl.Bounds.Height), card2);
                    Check(tl is { } p0 && br is { } p1
                          && p0.X >= -0.5 && p0.Y >= -0.5
                          && p1.X <= card2Bounds.Width + 0.5 && p1.Y <= card2Bounds.Height + 0.5,
                        $"{desc} overflowed Card 2 at {label} ({width}px): tl={tl}, br={br}, card2={card2Bounds.Size}");
                    return new Rect(tl!.Value, br!.Value);
                }
                var r1 = MeasureInCard2(revertUpgradeRow, "revert_random_upgrade row");
                var r2 = MeasureInCard2(revertChangeRow, "revert_random_change row");
                MeasureInCard2(revertUpgradeToggle, "revert_random_upgrade toggle");
                MeasureInCard2(revertChangeToggle, "revert_random_change toggle");
                foreach (var lbl in revertUpgradeRow.Children.OfType<TextBlock>().Concat(revertChangeRow.Children.OfType<TextBlock>()))
                    MeasureInCard2(lbl, $"label '{lbl.Text}'");
                Check(!r1.Intersects(r2), $"Random revert switch rows overlapped at {label} ({width}px): {r1} vs {r2}");
            }
            VerifyRevertSwitchesBounds(1100, "standard");
            VerifyRevertSwitchesBounds(800, "min-width");
            VerifyRevertSwitchesBounds(700, "root-min-width");
            ((ToggleButton)Field(view, "_helpToggle")).IsChecked = true;
            VerifyRevertSwitchesBounds(800, "wrapped-with-help-drawer");
            card2.BringIntoView();
            Run();
            Snapshot(host, Path.Combine(root, "strategy-page-schedule-min-width.png"));
            ((ToggleButton)Field(view, "_helpToggle")).IsChecked = false;
            scheduleScroll.Offset = default;
            host.Width = 1100;
            Run();

            // 两独立开关切换：打开写 true、关闭删键，互不干扰。
            revertUpgradeToggle.IsChecked = true; Run();
            Check((bool?)Store(view).Schedule("全力")["revert_random_upgrade"] == true
                  && !Store(view).Schedule("全力").ContainsKey("revert_random_change"),
                "Turning on revert_random_upgrade failed or affected revert_random_change");
            revertChangeToggle.IsChecked = true; Run();
            Check((bool?)Store(view).Schedule("全力")["revert_random_change"] == true,
                "Turning on revert_random_change failed");
            revertUpgradeToggle.IsChecked = false;
            revertChangeToggle.IsChecked = false; Run();
            Check(!Store(view).Schedule("全力").ContainsKey("revert_random_upgrade")
                  && !Store(view).Schedule("全力").ContainsKey("revert_random_change"),
                "Turning off random revert switches did not omit keys from schedule");

            var day3Combo = schedulePanel.GetLogicalDescendants().OfType<StackPanel>()
                .Single(p => p.Children.OfType<TextBlock>().Any(t => t.Text == "第 3 天行动"))
                .Children.OfType<ComboBox>().Single();
            var day3Labels = ((IEnumerable<string>)day3Combo.ItemsSource!).ToArray();
            Check(day3Labels.SequenceEqual(new[] { "休息（回体）", "支给（领卡/道具）", "外出（おでかけ）" }),
                "Unexpected day3_action options: " + string.Join(", ", day3Labels));
            day3Combo.SelectedIndex = 2; // go_out
            Run();
            var day3RestAfterGoOut = ((JArray)Store(view).Schedule("全力")["rest_days"]!).Select(t => (int)t!).ToArray();
            Check((string?)Store(view).Schedule("全力")["day3_action"] == "go_out"
                  && !day3RestAfterGoOut.Contains(3) && day3RestAfterGoOut.Contains(6),
                "Selecting go_out did not update day3_action or remove 3 from rest_days");
            day3Combo.SelectedIndex = 0; // rest
            Run();
            var day3RestAfterRestore = ((JArray)Store(view).Schedule("全力")["rest_days"]!).Select(t => (int)t!).ToArray();
            Check((string?)Store(view).Schedule("全力")["day3_action"] == "rest"
                  && day3RestAfterRestore.SequenceEqual(new[] { 3, 6 }),
                "Switching day3_action back to rest did not restore 3 in rest_days");

            var healReserve = schedulePanel.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "heal_reserve");
            var drinkReserve = schedulePanel.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "drink_reserve");
            var healTip = ToolTip.GetTip(healReserve) as string ?? "";
            var drinkTip = ToolTip.GetTip(drinkReserve) as string ?? "";
            Check(healTip.Contains("低于或等于此值") && healTip.Contains("0 表示不限"), "heal_reserve tooltip mismatch: " + healTip);
            Check(drinkTip.Contains("确保购买后剩余 P 点不低于此值") && drinkTip.Contains("0 表示不限"), "drink_reserve tooltip mismatch: " + drinkTip);
            healReserve.Value = 160;
            drinkReserve.Value = 110;
            Run();
            Check((int)Store(view).Schedule("全力")["custom_shop"]!["heal_reserve"]! == 160
                  && (int)Store(view).Schedule("全力")["custom_shop"]!["drink_reserve"]! == 110,
                "Editing heal_reserve / drink_reserve did not update strategy_v2 custom_shop");

            var customShopToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "启用中场技能卡定制");
            var intervalHealToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "中场低体力回血");
            var consultBuyToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "相谈购买饮料");
            customShopToggle.IsChecked = false; Run();
            Check(intervalHealToggle.IsEnabled && consultBuyToggle.IsEnabled,
                "Disabling 启用中场技能卡定制 locked independent shop switches");
            Check(((string?)Tab(view, "本战流程").Content)!.EndsWith(" •"), "Schedule tab not marked as changed");

            // 三个卡牌标签共用同一 HifPriorityPanel；有未保存修改时切换标签不弹窗、不丢修改。
            Click(Tab(view, "出牌优先级"));
            var priority = (HifPriorityPanel)Panel(view);
            Click(Tab(view, "授业换出卡"));
            Check(ReferenceEquals(Panel(view), priority), "Card tabs did not share one panel");
            Click(Tab(view, "出牌优先级"));
            priority.GetType().GetMethod("MarkChanged", BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(priority, ["battle"]);
            Check(priority.HasUnsavedChanges && HifStrategyView.HasUnsavedChanges, "Unsaved state was not reported");
            Check(((TextBlock)Field(view, "_unsaved")).IsVisible && ((Button)Field(view, "_save")).IsEnabled
                && ((Button)Field(view, "_discard")).IsVisible, "Unsaved marker, save or discard button not shown");
            Click(Tab(view, "饮料"));
            Check(!host.OwnedWindows.Any(), "Switching tabs opened a dialog");
            Check(Panel(view) is HifDrinkPanel && priority.HasUnsavedChanges, "Switching tabs lost card edits");
            Check(((string?)Tab(view, "出牌优先级").Content)!.EndsWith(" •"), "Changed tab not marked");

            // 饮料一次列出全部 28 瓶；「单独设置」开关加入或移出 preferred_drink_ids（整数 drink_id）。
            var drinks = (HifDrinkPanel)Panel(view);
            var catalogCount = Store(view).Catalog.DrinksById.Count;
            var preferredDrinkIds = (JArray)Store(view).Drinks("全力")["preferred_drink_ids"]!;
            var rows = (StackPanel)Field(drinks, "_rows");
            var others = rows.Children.OfType<HifTileGrid>().Single(p => p.Name == "others");
            Check(preferredDrinkIds.Count + others.Children.Count == catalogCount,
                $"Drinks not all listed: {preferredDrinkIds.Count}+{others.Children.Count} of {catalogCount}");
            var drinkCount = preferredDrinkIds.Count;
            var firstOther = others.Children.OfType<Border>().First().GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "单独设置");
            firstOther.IsChecked = true; Run();
            Check(preferredDrinkIds.Count == drinkCount + 1 && drinks.HasUnsavedChanges, "Turning on 单独设置 did not add the drink");
            Check(preferredDrinkIds.All(t => t.Type == JTokenType.Integer), "preferred_drink_ids must store integer drink_id");
            others = rows.Children.OfType<HifTileGrid>().Single(p => p.Name == "others");
            Check(preferredDrinkIds.Count + others.Children.Count == catalogCount, "Added drink still listed under other drinks");
            var drinkTiles = others.Children.OfType<Border>().ToList();
            var drinksPerRow = drinkTiles.Count(tile => Math.Abs(tile.Bounds.Top - drinkTiles[0].Bounds.Top) < 1);
            Check(drinksPerRow >= 2 && others.Bounds.Width - drinkTiles[drinksPerRow - 1].Bounds.Right < 16, "Other drinks leave a gap on the right");
            Snapshot(host, Path.Combine(root, "strategy-page-drinks-all.png"));
            var addedCard = rows.Children.OfType<Border>().Last(b => b.Tag is int);
            addedCard.GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "单独设置").IsChecked = false; Run();
            Check(preferredDrinkIds.Count == drinkCount, "Turning off 单独设置 did not remove the drink");

            // 卡库：点卡按整数 card_id 加入或移出所选名单。
            Click(Tab(view, "卡库"));
            var library = (HifCardLibraryView)Field(view, "_library");
            var cards = (HifPriorityPanel)Field(view, "_cards");
            var custom = (HifCustomCardPanel)Field(view, "_custom");
            Check(ReferenceEquals(cards, priority), "Library edits a different card panel");
            Check(library.Target == HifLibraryTarget.Priority, "Library did not default to the priority list");
            var visible = library.Visible;
            Check(visible.Count > 0 && visible.Count < cards.LibraryCards().Count, $"Plan filter did not narrow the library: {visible.Count}");
            Check(visible.All(card => card.Plan is "" or "free" or "anomaly"), "全力 library shows other plans");
            var picker = (HifCardPicker)Field(library, "_picker");
            void Pick(string filter, string label) =>
                ((HifSegmented)Field(picker, filter)).Items.Single(b => (string?)b.Content == label).RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Pick("_rarity", "SSR"); Pick("_rarity", "SR"); Run();
            var rare = library.Visible;
            Check(rare.Count > 0 && rare.All(card => card.Rarity is "SSR" or "SR") && rare.Any(card => card.Rarity == "SSR") && rare.Any(card => card.Rarity == "SR"),
                "Rarity multi-select did not keep SSR and SR");
            Pick("_plan", "不限"); Run();
            Check(library.Visible.Count > 0 && library.Visible.All(card => card.Plan is "" or "free" && card.Rarity is "SSR" or "SR"), "Plan filter did not combine with rarity");
            Pick("_plan", "感性"); Run();
            Check(library.Visible.All(card => card.Plan is "" or "free"), "Plan-only switch no longer limits 全力 to 非凡与不限");
            var planOnly = (ToggleSwitch)Field(picker, "_planOnly");
            planOnly.IsChecked = false; Run();
            Check(library.Visible.Any(card => card.Plan == "sense") && library.Visible.All(card => card.Plan is "sense" or "free" or ""), "Plan multi-select without the switch failed");
            planOnly.IsChecked = true;
            Pick("_rarity", "全部"); Pick("_plan", "全部"); Run();
            Check(((HifSegmented)Field(picker, "_rarity")).SelectedIndex == 0 && library.Visible.Count == visible.Count, "「全部」did not reset the filters");
            var pick = visible.First(card => !cards.InList(HifLibraryTarget.Priority, card.Id));
            library.Toggle(pick); Run();
            Check(cards.InList(HifLibraryTarget.Priority, pick.Id), "Library did not add to the priority list");
            library.Open(HifLibraryTarget.SwapOut); library.Toggle(pick); library.Open(HifLibraryTarget.Priority); Run();
            Check(library.GetLogicalDescendants().OfType<TextBlock>().Any(t => (string?)t.Tag == "legend" && t.Text == HifCardLibraryView.Legend), "Library badge legend missing");
            var marks = library.GetLogicalDescendants().OfType<Border>().First(b => b.Tag is HifLibraryCard shown && shown.Id == pick.Id)
                .GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text).ToArray();
            Check(marks.Contains("出") && marks.Contains("换") && !marks.Contains("出换"), "Library badges are not shown separately: " + string.Join("|", marks));
            Snapshot(host, Path.Combine(root, "strategy-page-library.png"));
            library.Open(HifLibraryTarget.SwapOut); library.Toggle(pick); library.Open(HifLibraryTarget.Priority); Run();
            library.Toggle(pick); Run();
            Check(!cards.InList(HifLibraryTarget.Priority, pick.Id), "Library did not remove from the priority list");

            // 获取与定制：可定制卡加入后优先获取默认关闭、保护定制版默认开启；不可定制卡优先获取锁定开启。
            library.Open(HifLibraryTarget.Acquisition); Run();
            visible = library.Visible;
            var customPick = visible.First(card => custom.Customizable(card.Id) && !custom.InList(card.Id) && !cards.InList(HifLibraryTarget.Acquisition, card.Id));
            var plainPick = visible.First(card => !custom.Customizable(card.Id) && !cards.InList(HifLibraryTarget.Acquisition, card.Id));
            library.Toggle(customPick); Run();
            Check(custom.InList(customPick.Id) && custom.HasUnsavedChanges && !cards.InList(HifLibraryTarget.Acquisition, customPick.Id),
                "Customizable card was not added with acquisition off");
            library.Toggle(plainPick); Run();
            Check(cards.InList(HifLibraryTarget.Acquisition, plainPick.Id), "Card without customization was not added to acquisition");
            Click(Tab(view, "获取与定制"));
            var mergedRows = (StackPanel)Field(custom, "_rows");
            HifTileGrid MergedGrid() => mergedRows.Children.OfType<HifTileGrid>().Single(g => g.Name == "cards");
            Border MergedTile(int id) => MergedGrid().Children.OfType<Border>().Single(b => b.Tag is int tid && tid == id);
            ToggleSwitch Acquire(int id) => MergedTile(id).GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "优先获取");
            ToggleSwitch Protect(int id) => MergedTile(id).GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => (string?)t.Tag == "保护定制版");
            Check(Acquire(customPick.Id) is { IsChecked: false, IsEnabled: true }
                && Protect(customPick.Id) is { IsChecked: true }
                && MergedTile(customPick.Id).GetLogicalDescendants().OfType<NumericUpDown>().Any(),
                "Customizable card tile should show off acquisition, on protect_from_swap_out, and customization counts");
            Check(Acquire(plainPick.Id) is { IsChecked: true, IsEnabled: false } && !MergedTile(plainPick.Id).GetLogicalDescendants().OfType<NumericUpDown>().Any()
                && MergedTile(plainPick.Id).GetLogicalDescendants().OfType<TextBlock>().Any(t => t.Text == "这张卡没有定制项目"),
                "Card without customization should show a note and a locked-on acquisition switch");
            Acquire(customPick.Id).IsChecked = true; Run();
            Check(cards.InList(HifLibraryTarget.Acquisition, customPick.Id) && custom.InList(customPick.Id), "Turning on 优先获取 did not add to acquisition");
            Acquire(customPick.Id).IsChecked = false; Run();
            Check(!cards.InList(HifLibraryTarget.Acquisition, customPick.Id) && custom.InList(customPick.Id) && Acquire(customPick.Id).IsChecked == false,
                "Turning off 优先获取 should keep the card on the tab");
            Check(((string?)Tab(view, "获取与定制").Content)!.EndsWith(" •"), "Acquire-and-customize tab not marked as changed");
            Check(!mergedRows.Children.OfType<Button>().Any(b => b.Content as string == "打开卡库添加"), "打开卡库添加 shown while the list has cards");
            foreach (var cid in new[] { customPick.Id, plainPick.Id })
                Click(MergedTile(cid).GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "×"));
            Check(!custom.InList(customPick.Id) && !cards.InList(HifLibraryTarget.Acquisition, customPick.Id) && !cards.InList(HifLibraryTarget.Acquisition, plainPick.Id),
                "× did not remove the card from both lists");
            while (mergedRows.Children.OfType<HifTileGrid>().FirstOrDefault()?.Children.OfType<Border>().FirstOrDefault() is { } left)
                Click(left.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "×"));
            Check(mergedRows.Children.OfType<Button>().Any(b => b.Content as string == "打开卡库添加"), "Empty acquire-and-customize list does not offer 打开卡库添加");
            Click(mergedRows.Children.OfType<Button>().Single(b => b.Content as string == "打开卡库添加"));
            Check((HifStrategyTab)Field(view, "_tab") == HifStrategyTab.Library && library.Target == HifLibraryTarget.Acquisition,
                "打开卡库添加 did not open the library for acquire-and-customize");

            // 获取与定制、授业换出卡：等宽网格随窗口宽度重排。
            int PerRow(string name)
            {
                var tiles = ((StackPanel)Field(name == "cards" ? custom : cards, "_rows")).Children.OfType<HifTileGrid>().Single(p => p.Name == name).Children.OfType<Border>().ToList();
                var gridWidth = ((Control)tiles[0].Parent!).Bounds.Width;
                var perRow = tiles.Count(tile => Math.Abs(tile.Bounds.Top - tiles[0].Bounds.Top) < 1);
                Check(tiles.Count < perRow || gridWidth - tiles[perRow - 1].Bounds.Right < 16, $"{name} tiles leave a gap on the right: {gridWidth - tiles[perRow - 1].Bounds.Right}");
                return perRow;
            }
            foreach (var (target, label, grid) in new[] { (HifLibraryTarget.Acquisition, "获取与定制", "cards"), (HifLibraryTarget.SwapOut, "授业换出卡", "swap-out") })
            {
                library.Open(target); Run();
                var picks = target == HifLibraryTarget.Acquisition
                    ? library.Visible.Where(card => custom.Customizable(card.Id)).Take(4).Concat(library.Visible.Where(card => !custom.Customizable(card.Id)).Take(2)).ToList()
                    : library.Visible.Where(card => !cards.InList(target, card.Id)).Take(6).ToList();
                foreach (var card in picks) library.Toggle(card);
                Click(Tab(view, label));
                if (grid == "swap-out")
                {
                    Check(((StackPanel)Field(cards, "_rows")).GetLogicalDescendants().OfType<CheckBox>().All(c => c.IsChecked == true), "New swap-out switches are not on");
                    Check(!cards.GetLogicalDescendants().OfType<CheckBox>().Any(c => ((string?)c.Content ?? "").Contains("自动清理干扰卡")),
                        "Removed auto_clear_trouble checkbox still shown in swap-out tab");
                }
                var narrow = PerRow(grid);
                var shot = grid == "cards" ? "acquire-customize" : grid;
                Snapshot(host, Path.Combine(root, $"strategy-page-{shot}.png"));
                host.Width = 1500; Run();
                var wide = PerRow(grid);
                var widened = Wide();
                Snapshot(host, Path.Combine(root, $"strategy-page-{shot}-wide.png"));
                host.Width = 1100; Run();
                Check(narrow >= 2 && (widened ? wide > narrow : wide >= narrow), $"{label} cards do not reflow with the window width: {narrow} per row, then {wide}");
            }

            // 换出卡顺位与右移（整数 swap_out_card_ids）。
            var swapIds = (JArray)Store(view).Acquisition("全力")["swap_out_card_ids"]!;
            var firstSwapId = (int)swapIds[0]!;
            var firstTile = ((StackPanel)Field(cards, "_rows")).Children.OfType<HifTileGrid>().Single(p => p.Name == "swap-out").Children.OfType<Border>().First();
            Check(firstTile.GetLogicalDescendants().OfType<TextBlock>().Any(t => t.Text == "1"), "Swap-out tile does not show its order");
            Click(firstTile.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "→"));
            Check((int)swapIds[1]! == firstSwapId, "Moving a swap-out card right did not change integer swap_out_card_ids order");

            // 出牌编排（全整数 card_id / drink_id）：详情跳转、选后续卡、加饮料并联动饮料页引用标。
            library.Open(HifLibraryTarget.Priority); Run();
            library.Toggle(pick); Run();
            Click(Tab(view, "出牌优先级"));
            var cardDetail = (StackPanel)Field(cards, "_detail");
            Click(cardDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string is "编辑出牌编排" or "为这张卡新建出牌编排"));
            Check((HifStrategyTab)Field(view, "_tab") == HifStrategyTab.Sequences && cards.SelectedSequenceCardId.HasValue, "Detail did not open the card's sequence");
            var startId = cards.SelectedSequenceCardId!.Value;
            Check(((StackPanel)Field(cards, "_rows")).Children.OfType<Button>().Any(b => b.Content as string == "＋ 新建组合"), "Sequence tab missing 新建组合");
            cards.OpenSequencePick("candidate"); Run();
            var sequencePicker = (HifCardPicker)Field(cards, "_cardPicker");
            var followPick = sequencePicker.Visible.First(card => card.Id != startId);
            Check(cards.PickCard(followPick), "Sequence follow-up was not added"); Run();
            var sequences = (JArray)Store(view).Battle("全力")["play_sequences"]!;
            var seqRule = HifPlaySequenceConfig.FindBySource(sequences, startId)!;
            Check(HifPlaySequenceConfig.Targets(seqRule).Contains(followPick.Id), "Sequence follow-up missing from v2 edit data");
            var drinkId = Store(view).Catalog.DrinksOrdered.First(d => d.Name == "初星湯").Id;
            cards.OpenSequencePick("drink", "after", followPick.Id); Run();
            Check(cards.ToggleSequenceDrink(startId, "after", followPick.Id, drinkId), "Sequence drink was not added"); Run();
            Snapshot(host, Path.Combine(root, "strategy-page-sequences.png"));
            Click(Tab(view, "饮料"));
            Check(((StackPanel)Field(drinks, "_rows")).GetLogicalDescendants().OfType<TextBlock>().Any(t => (string?)t.Tag == "sequence-uses"),
                "Drinks tab does not mark drinks used by sequences");

            // 各标签内无旧版导入或说明按钮。
            foreach (var label in new[] { "本战流程", "出牌优先级", "授业换出卡", "出牌编排", "获取与定制", "饮料" })
            {
                Click(Tab(view, label));
                Check(!((ContentControl)Field(view, "_host")).GetLogicalDescendants().OfType<Button>().Any(b => b.Content as string is "导入卡牌" or "导入饮料" or "使用说明"),
                    label + " still shows import or help buttons");
            }

            // 使用说明抽屉随 7 个标签切换。
            var helpToggle = (ToggleButton)Field(view, "_helpToggle");
            helpToggle.IsChecked = true; Run();
            var drawer = (Border)Field(view, "_helpDrawer");
            var sections = (StackPanel)Field(view, "_helpSections");
            Check(drawer.IsVisible && sections.Children.Count >= 4, "Help drawer did not show sections");
            Click(Tab(view, "本战流程"));
            Check(((TextBlock)sections.Children[0]).Text!.StartsWith("本战流程") && sections.Children.Count >= 6, "Schedule help drawer missing");
            var scheduleHelpJoined = string.Join("\n", sections.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? ""));
            Check(scheduleHelpJoined.Contains("任务设置") && !scheduleHelpJoined.Contains("兜底购买")
                  && scheduleHelpJoined.Contains("随机强化") && scheduleHelpJoined.Contains("随机换卡")
                  && scheduleHelpJoined.Contains("不影响授业主动换卡"),
                "Schedule help drawer wording out of sync");
            Click(Tab(view, "出牌编排"));
            Check(((TextBlock)sections.Children[0]).Text!.StartsWith("出牌编排") && sections.Children.Count >= 4, "Help drawer did not follow sequence tab");
            var sequenceBody = (Grid)Field(cards, "_body");
            Check(sequenceBody.ColumnDefinitions.Sum(c => c.ActualWidth) <= sequenceBody.Bounds.Width + 1,
                $"Sequence columns overflow with the help drawer open: {sequenceBody.ColumnDefinitions.Sum(c => c.ActualWidth)} > {sequenceBody.Bounds.Width}");
            Snapshot(host, Path.Combine(root, "strategy-page-sequences-help.png"));
            Click(Tab(view, "卡库"));
            Check(((TextBlock)sections.Children[0]).Text!.StartsWith("卡库") && sections.Children.Count >= 4, "Library help missing");
            helpToggle.IsChecked = false; Run();
            Check(!drawer.IsVisible && !host.OwnedWindows.Any(), "Help drawer did not close or opened a window");
            Check(((Button)Field(view, "_shareMenu")).Flyout is MenuFlyout menu && menu.Items.Count == 3
                && menu.Items.OfType<MenuItem>().Any(item => ((string?)item.Header ?? "").Contains("对比内置默认策略", StringComparison.Ordinal)),
                "Profession share menu missing");

            // 放弃修改：重新读取 strategy_v2.json，所有未保存状态归零。
            Click((Button)Field(view, "_discard"));
            Check(!HifStrategyView.HasUnsavedChanges && !((Button)Field(view, "_save")).IsEnabled, "Discard kept unsaved changes");

            // 进入页面时重新读取。
            Click(Tab(view, "饮料"));
            view.OnPageEntered(); Run();
            Check(Panel(view) is HifDrinkPanel && (bool)Field(Panel(view), "_loaded"), "Re-entering did not reload the current tab");
        }
        finally
        {
            host.Close();
        }

        RunningStrategyEditQa.Run(root);

        foreach (var (path, hash) in before)
            Check(Convert.ToHexString(SHA256.HashData(File.ReadAllBytes(path))) == hash, "Strategy page changed configuration: " + path);
        Console.WriteLine("Strategy page (Schema v2) passed: 7 tabs incl. schedule, profession pills, shared V2 store without prompts, independent custom_shop switches, all 28 drinks, library integer IDs, protect_from_swap_out, sequence drink links, help drawer, share menu, discard, reload, configuration unchanged.");
    }
}
