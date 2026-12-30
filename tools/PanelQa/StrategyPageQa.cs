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
using MFAAvalonia.Views.UserControls;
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

    static string CheckPickerLayout(HifCardPicker picker, string label, double minScrollHeight, double maxCountHeight = 120)
    {
        var statusRow = (WrapPanel)Field(picker, "_statusRow");
        var countText = (TextBlock)Field(picker, "_count");
        var scroll = (ScrollViewer)Field(picker, "_scroll");
        var tiles = (HashSet<Border>)Field(picker, "_tiles");

        scroll.BringIntoView();
        Run();

        Check(statusRow.Bounds.Width > 0 && statusRow.Bounds.Height > 0,
            $"{label}: statusRow collapsed ({statusRow.Bounds.Size})");
        Check(statusRow.Children.Count == 3,
            $"{label}: expected 3 statusRow children, got {statusRow.Children.Count}");
        Check(countText.Bounds.Height > 0 && countText.Bounds.Height <= maxCountHeight,
            $"{label}: _count vertical wrap exploded ({countText.Bounds.Size})");

        var rects = new List<(string Name, Rect Rect)>(statusRow.Children.Count);
        foreach (var child in statusRow.Children)
        {
            var childName = string.IsNullOrEmpty(child.Name) ? child.GetType().Name : child.Name;
            Check(child.Bounds.Width > 0 && child.Bounds.Height > 0,
                $"{label}: statusRow child {childName} collapsed ({child.Bounds.Size})");
            var tl = child.TranslatePoint(new Point(0, 0), statusRow);
            var br = child.TranslatePoint(new Point(child.Bounds.Width, child.Bounds.Height), statusRow);
            Check(tl is { } p0 && br is { } p1
                  && p0.X >= -0.5 && p0.Y >= -0.5
                  && p1.X <= statusRow.Bounds.Width + 1.0 && p1.Y <= statusRow.Bounds.Height + 1.0,
                $"{label}: statusRow child {childName} overflowed statusRow ({statusRow.Bounds.Size}): tl={tl}, br={br}");
            rects.Add((childName, new Rect(tl!.Value, br!.Value)));
        }
        for (var i = 0; i < rects.Count; i++)
        {
            for (var j = i + 1; j < rects.Count; j++)
            {
                Check(!rects[i].Rect.Intersects(rects[j].Rect),
                    $"{label}: statusRow children overlapped ({rects[i].Name} {rects[i].Rect} vs {rects[j].Name} {rects[j].Rect})");
            }
        }
        Check(scroll.Bounds.Height >= minScrollHeight,
            $"{label}: _scroll height collapsed ({scroll.Bounds.Height:0.0} < {minScrollHeight:0.0}, picker={picker.Bounds.Size}, statusH={statusRow.Bounds.Height:0.0})");
        Check(tiles.Count > 0,
            $"{label}: no card tiles rendered (_tiles=0, _scroll={scroll.Bounds.Size})");
        return $"{label}[w={picker.Bounds.Width:0},statusH={statusRow.Bounds.Height:0},countH={countText.Bounds.Height:0},scrollH={scroll.Bounds.Height:0},tiles={tiles.Count}]";
    }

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
            Check(scheduleTexts.Contains("授业与 SP 训练")
                  && scheduleTexts.Contains("日程行动、事件与再抽选")
                  && scheduleTexts.Contains("相谈与中场定制商店")
                  && !scheduleTexts.Contains("设置两次授业方向及 SP 训练顺位。")
                  && !scheduleTexts.Contains("设置第 3/6 天行动、再抽选、二次换卡及随机事件撤回。")
                  && !scheduleTexts.Contains("「启用中场技能卡定制」仅控制是否执行中场技能卡定制，不影响下方回体、购饮、留饮与 P 点下限。"),
                "Schedule card headers/folded subtitles mismatch");
            Check(scheduleCards[2].GetLogicalDescendants().OfType<TooltipBlock>()
                .Any(t => t.TooltipText.Contains("仅控制是否执行中场技能卡定制")),
                "Card 3 custom shop note was not folded into TooltipBlock");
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
                .Single(t => (string?)t.Tag == "中场未满体力自动回体");
            var consultBuyToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "相谈购买饮料");
            var customEndBuyToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "定制结束后购买饮料");
            var keepDrinkToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "饮料栏满按优先级留饮");
            var teacherToggle = schedulePanel.GetLogicalDescendants().OfType<ToggleSwitch>()
                .Single(t => (string?)t.Tag == "老师活动（4 选 1 候选卡）");
            Check((ToolTip.GetTip(teacherToggle) as string ?? "").Contains("平时请保持关闭"),
                "teacher_event tooltip missing keep-off warning");
            Check((ToolTip.GetTip(intervalHealToggle) as string ?? "").Contains("回满体力"),
                "interval_heal tooltip missing full-heal description");
            Check((ToolTip.GetTip(consultBuyToggle) as string ?? "").Contains("第 6 天行动")
                  && (ToolTip.GetTip(customEndBuyToggle) as string ?? "").Contains("二战前上限")
                  && (ToolTip.GetTip(keepDrinkToggle) as string ?? "").Contains("领取顺位"),
                "Shop drink switches missing linked tooltips");
            var secondSwapCombo = schedulePanel.GetLogicalDescendants().OfType<StackPanel>()
                .Single(p => p.Children.OfType<TextBlock>().Any(t => t.Text == "二次换卡模式"))
                .Children.OfType<ComboBox>().Single();
            var consultWarn = schedulePanel.GetLogicalDescendants().OfType<TextBlock>()
                .Single(t => t.Name == "second_swap_consult_warning");
            Check(!consultWarn.IsVisible, "second_swap_consult_warning should be hidden by default");
            secondSwapCombo.SelectedIndex = 2; // consult_delete while day6 is rest
            Run();
            Check(consultWarn.IsVisible, "second_swap_consult_warning should show when consult_delete is paired with day6=rest");
            secondSwapCombo.SelectedIndex = 0; // restore none
            Run();
            Check(!consultWarn.IsVisible, "second_swap_consult_warning did not hide after restoring second_swap_mode");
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

            // 仿官方 P図鑑 排序与分区：同偶像成组卡紧挨、produce → support → pIdol、最新优先、独立「同计划已用」分区与虚拟化小标题行。
            var sortSeg = (HifSegmented)Field(picker, "_sort");
            var preferFirst = (ToggleSwitch)Field(picker, "_preferFirst");
            Check(picker.PreferredSectionTitle == "同计划已用" && preferFirst.IsChecked == true && sortSeg.SelectedIndex == 0,
                "Library picker defaults mismatch for PreferredSectionTitle / PreferFirst / SortMode");
            Check((ToolTip.GetTip(sortSeg) as string ?? "").Contains("最新优先"),
                "Sort mode segmented control missing expected tooltip");

            // 切至「集中」（自身有默认卡、同计划「好调」默认空）：验证「同计划已用」同样涵盖当前职业，置顶开关可见且生效；同时默认感性计划内 947 / 949 / 951（M/M/A）紧挨不被 A/M 拆散。
            var preferControl = (Control)Field(picker, "_preferControl");
            Click(professions.Items.Single(b => (string?)b.Content == "集中"));
            Check(preferControl.IsVisible && picker.SectionTitles.Count >= 2 && picker.SectionTitles[0].StartsWith("同计划已用（", StringComparison.Ordinal),
                "集中 library should show 同计划已用 section for current profession cards: " + string.Join(" | ", picker.SectionTitles));
            var senseIds = library.Visible.Select(c => c.Id).ToList();
            var idx947 = senseIds.IndexOf(947);
            var idx949 = senseIds.IndexOf(949);
            var idx951 = senseIds.IndexOf(951);
            Check(idx947 >= 0 && idx949 == idx947 + 1 && idx951 == idx949 + 1,
                $"Sense default sort split 947/949/951: indices=({idx947}, {idx949}, {idx951})");
            var idx937 = senseIds.IndexOf(937);
            var idx939 = senseIds.IndexOf(939);
            Check(idx937 >= 0 && idx939 == idx937 + 1,
                $"Sense default sort split 937/939: indices=({idx937}, {idx939})");

            // 切至空计划「好印象」（同计划「元気」也为空）：两侧均无已用卡时自动隐藏置顶开关，避免无效开关。
            Click(professions.Items.Single(b => (string?)b.Content == "好印象"));
            Check(!preferControl.IsVisible && !picker.SectionTitles.Any(t => t.StartsWith("同计划已用", StringComparison.Ordinal)),
                "Empty plan 好印象/元気 should auto-hide 同计划已用置顶 toggle");
            Click(professions.Items.Single(b => (string?)b.Content == "集中"));

            // 关闭置顶与计划限制检查全量卡库纯官方排序：稀有度顺序、同稀有度 produce → support → pIdol、烦恼卡独立末尾、区块标题与虚拟化渲染。
            preferFirst.IsChecked = false;
            planOnly.IsChecked = false; Run();
            var allDefault = library.Visible.ToList();
            Check(allDefault.Count == cards.LibraryCards().Count && allDefault.Select(c => c.Id).Distinct().Count() == allDefault.Count,
                $"Full library count/distinct mismatch: {allDefault.Count} vs {cards.LibraryCards().Count}");
            var allDefaultIds = allDefault.Select(c => c.Id).ToList();
            var all947 = allDefaultIds.IndexOf(947);
            var all949 = allDefaultIds.IndexOf(949);
            var all951 = allDefaultIds.IndexOf(951);
            Check(all947 >= 0 && all949 == all947 + 1 && all951 == all949 + 1,
                $"Full default sort split 947/949/951: indices=({all947}, {all949}, {all951})");
            var all937 = allDefaultIds.IndexOf(937);
            var all939 = allDefaultIds.IndexOf(939);
            Check(all937 >= 0 && all939 == all937 + 1,
                $"Full default sort split 937/939: indices=({all937}, {all939})");
            var all953 = allDefaultIds.IndexOf(953);
            var all955 = allDefaultIds.IndexOf(955);
            Check(all953 >= 0 && all955 == all953 + 1,
                $"Full default sort split 953/955: indices=({all953}, {all955})");

            // 官方 P図鑑 实机校准：R · 培育卡「競争原理」邻接 10 卡严格逐格连续一致。
            var expectedRProduceSlice = new[] { 746, 49, 51, 53, 55, 57, 289, 890, 892, 59 };
            var pos746 = allDefaultIds.IndexOf(746);
            Check(pos746 >= 0
                  && pos746 + expectedRProduceSlice.Length <= allDefaultIds.Count
                  && allDefaultIds.GetRange(pos746, expectedRProduceSlice.Length).SequenceEqual(expectedRProduceSlice),
                "Official P-Zukan R produce slice mismatch: " +
                (pos746 >= 0 ? string.Join(",", allDefaultIds.Skip(pos746).Take(expectedRProduceSlice.Length)) : "746 not found"));

            static int QaRarityOrder(HifLibraryCard c) =>
                c.Type == "trouble" || c.Source == "trouble" ? 5
                : c.Rarity switch { "L" or "LR" => 0, "SSR" => 1, "SR" => 2, "R" => 3, "N" => 4, _ => 6 };
            static int QaSourceOrder(HifLibraryCard c) =>
                c.Type == "trouble" || c.Source == "trouble" ? 0
                : c.Source switch { "support" => 1, "pIdol" => 2, _ => 0 };
            static int QaTypeOrder(HifLibraryCard c) =>
                QaSourceOrder(c) != 0 ? 0
                : c.Type switch { "active" => 0, "mental" => 1, "trouble" => 2, _ => 3 };
            static int QaPlanOrder(HifLibraryCard c) => c.Plan switch
            {
                "" or "free" => 0, "sense" => 1, "logic" => 2, "anomaly" => 3, _ => 4
            };
            static (int Rarity, int Source, int Type, int Plan, int Id) QaDefaultKey(HifLibraryCard c) =>
                (QaRarityOrder(c), QaSourceOrder(c), QaTypeOrder(c), QaPlanOrder(c), c.Id);

            for (var i = 1; i < allDefault.Count; i++)
            {
                var prev = allDefault[i - 1];
                var cur = allDefault[i];
                var prevKey = QaDefaultKey(prev);
                var curKey = QaDefaultKey(cur);
                Check(prevKey.CompareTo(curKey) < 0,
                    $"Default sort violated P-Zukan order at #{i}: {prev.Id} {prevKey} before {cur.Id} {curKey}");
            }
            foreach (var rarity in new[] { "SSR", "SR" })
            {
                var prodIdx = allDefault.Select((c, i) => (c, i)).Where(x => x.c.Rarity == rarity && x.c.Source == "produce").Select(x => x.i).ToList();
                var suppIdx = allDefault.Select((c, i) => (c, i)).Where(x => x.c.Rarity == rarity && x.c.Source == "support").Select(x => x.i).ToList();
                var idolIdx = allDefault.Select((c, i) => (c, i)).Where(x => x.c.Rarity == rarity && x.c.Source == "pIdol").Select(x => x.i).ToList();
                Check(prodIdx.Count > 0 && suppIdx.Count > 0 && idolIdx.Count > 0
                      && prodIdx.Max() < suppIdx.Min() && suppIdx.Max() < idolIdx.Min(),
                    $"{rarity} source order wrong: produce=[{prodIdx.Min()}..{prodIdx.Max()}], support=[{suppIdx.Min()}..{suppIdx.Max()}], pIdol=[{idolIdx.Min()}..{idolIdx.Max()}]");
            }
            var nDefaultCount = allDefault.Count(c => c.Rarity == "N" && c.Source == "default");
            var troubleCount = allDefault.Count(c => c.Type == "trouble" || c.Source == "trouble");
            var ssrProduceCount = allDefault.Count(c => c.Rarity == "SSR" && c.Source == "produce");
            var ssrSupportCount = allDefault.Count(c => c.Rarity == "SSR" && c.Source == "support");
            var ssrIdolCount = allDefault.Count(c => c.Rarity == "SSR" && c.Source == "pIdol");
            Check(nDefaultCount > 0 && troubleCount > 0, "Expected N default and trouble cards in catalog");
            Check(picker.SectionTitles.Contains($"SSR · 培育卡（{ssrProduceCount}）")
                  && picker.SectionTitles.Contains($"SSR · 支援卡（{ssrSupportCount}）")
                  && picker.SectionTitles.Contains($"SSR · 偶像卡（{ssrIdolCount}）")
                  && picker.SectionTitles.Contains($"N · 基本卡（{nDefaultCount}）")
                  && picker.SectionTitles.Last() == $"烦恼卡（{troubleCount}）",
                "Unexpected section titles: " + string.Join(" | ", picker.SectionTitles));

            // 虚拟化分区标题行渲染正常且列宽变化正确重排。
            var realizedHeaders = picker.GetLogicalDescendants().OfType<TextBlock>()
                .Where(t => t.Name == "CardSectionHeaderText").ToList();
            Check(realizedHeaders.Count > 0 && realizedHeaders.All(h => h.Bounds.Width > 0 && h.Bounds.Height > 0 && !string.IsNullOrEmpty(h.Text)),
                "Virtualized section header rows did not render with valid bounds");
            var sectionCountBeforeResize = picker.SectionTitles.Count;
            host.Width = 1500; Run();
            host.Width = 820; Run();
            host.Width = 1100; Run();
            Check(picker.SectionTitles.Count == sectionCountBeforeResize && library.Visible.Select(c => c.Id).SequenceEqual(allDefaultIds),
                "Resizing window broke section layout or Visible order");

            // 切换「最新优先」：分区顺序不变，各分区内 ID 降序（新卡靠前），且不丢卡、不重复，并自动归顶。
            var pickerScroll = (ScrollViewer)Field(picker, "_scroll");
            pickerScroll.Offset = new Vector(0, 1200); Run();
            Check(pickerScroll.Offset.Y > 0, $"Library picker failed to scroll down before sort toggle: offset={pickerScroll.Offset}");
            Click(sortSeg.Items.Single(b => (string?)b.Content == "最新优先"));
            Check(sortSeg.SelectedIndex == 1 && picker.NewestFirst, "Switching to 最新优先 did not update picker state");
            Check(pickerScroll.Offset.Y == 0, $"Switching to 最新优先 did not reset scroll to top: offset={pickerScroll.Offset}");
            var allNewest = library.Visible.ToList();
            Check(allNewest.Count == allDefault.Count && allNewest.Select(c => c.Id).ToHashSet().SetEquals(allDefaultIds),
                "最新优先 dropped or duplicated cards");
            for (var i = 1; i < allNewest.Count; i++)
            {
                var prev = allNewest[i - 1];
                var cur = allNewest[i];
                var prevGroup = (QaRarityOrder(prev), QaSourceOrder(prev));
                var curGroup = (QaRarityOrder(cur), QaSourceOrder(cur));
                Check(prevGroup.CompareTo(curGroup) <= 0,
                    $"最新优先 broke group order at #{i}: {prev.Id} {prevGroup} before {cur.Id} {curGroup}");
                if (prevGroup == curGroup)
                    Check(prev.Id > cur.Id, $"最新优先 not descending by Id inside {curGroup}: {prev.Id} before {cur.Id}");
            }
            var newestSsrIdolIds = allNewest.Where(c => c.Rarity == "SSR" && c.Source == "pIdol").Select(c => c.Id).ToList();
            var maxSsrIdolId = allDefault.Where(c => c.Rarity == "SSR" && c.Source == "pIdol").Max(c => c.Id);
            Check(newestSsrIdolIds[0] == maxSsrIdolId
                  && newestSsrIdolIds.IndexOf(951) < newestSsrIdolIds.IndexOf(949)
                  && newestSsrIdolIds.IndexOf(949) < newestSsrIdolIds.IndexOf(947),
                "最新优先 did not place newest SSR pIdol cards first: " + string.Join(",", newestSsrIdolIds.Take(6)));
            pickerScroll.Offset = new Vector(0, 1200); Run();
            Check(pickerScroll.Offset.Y > 0, $"Library picker failed to scroll down before restoring 默认: offset={pickerScroll.Offset}");
            Click(sortSeg.Items.Single(b => (string?)b.Content == "默认"));
            Check(pickerScroll.Offset.Y == 0, $"Switching back to 默认 did not reset scroll to top: offset={pickerScroll.Offset}");
            Check(library.Visible.Select(c => c.Id).SequenceEqual(allDefaultIds), "Switching back to 默认 did not restore ascending order");

            // 筛选 T 卡 / N 卡分别验证「烦恼卡」与「N · 基本卡」虚拟化标题行渲染。
            Pick("_type", "T 卡"); Run();
            Check(picker.GetLogicalDescendants().OfType<TextBlock>()
                .Any(t => t.Name == "CardSectionHeaderText" && t.Text == $"烦恼卡（{troubleCount}）" && t.Bounds.Width > 0 && t.Bounds.Height > 0),
                "Trouble section header did not render");
            Pick("_type", "全部"); Pick("_rarity", "N"); Run();
            Check(picker.GetLogicalDescendants().OfType<TextBlock>()
                .Any(t => t.Name == "CardSectionHeaderText" && t.Text == $"N · 基本卡（{nDefaultCount}）" && t.Bounds.Width > 0 && t.Bounds.Height > 0),
                "N basic card section header did not render");
            Pick("_rarity", "全部"); Run();

            // 切至「好调」（同计划「集中」有默认卡）：恢复置顶开关开启，验证独立「同计划已用」顶部小节、不与主分区重复、开关关闭后严格回落主分区。
            preferFirst.IsChecked = true;
            planOnly.IsChecked = true;
            Click(professions.Items.Single(b => (string?)b.Content == "好调"));
            var kouchouPinned = library.Visible.ToList();
            Check(picker.SectionTitles.Count >= 2 && picker.SectionTitles[0].StartsWith("同计划已用（", StringComparison.Ordinal),
                "好调 library missing leading 同计划已用 section: " + string.Join(" | ", picker.SectionTitles));
            Check(kouchouPinned.Select(c => c.Id).Distinct().Count() == kouchouPinned.Count,
                "Preferred cards were duplicated in main sections");
            var preferredCount = kouchouPinned.Count(card => picker.Preferred(card));
            Check(preferredCount > 0 && kouchouPinned.Take(preferredCount).All(card => picker.Preferred(card)),
                "Preferred cards were not grouped at top of 同计划已用 section");
            for (var i = 1; i < preferredCount; i++)
                Check(QaDefaultKey(kouchouPinned[i - 1]).CompareTo(QaDefaultKey(kouchouPinned[i])) < 0,
                    $"Preferred section violated calibrated P-Zukan order at #{i}");
            Check(picker.GetLogicalDescendants().OfType<TextBlock>()
                .Any(t => t.Name == "CardSectionHeaderText" && (string?)t.Tag == "preferred-section-header"
                          && (t.Text ?? "").StartsWith("同计划已用（", StringComparison.Ordinal) && t.Bounds.Width > 0 && t.Bounds.Height > 0),
                "Preferred section header row did not render properly");
            pickerScroll.Offset = new Vector(0, 600); Run();
            Check(pickerScroll.Offset.Y > 0, $"Library picker failed to scroll down before toggling PreferFirst: offset={pickerScroll.Offset}");
            preferFirst.IsChecked = false; Run();
            Check(pickerScroll.Offset.Y == 0, $"Toggling PreferFirst off did not reset scroll to top: offset={pickerScroll.Offset}");
            var kouchouUnpinned = library.Visible.ToList();
            Check(!picker.SectionTitles.Any(t => t.StartsWith("同计划已用", StringComparison.Ordinal))
                  && kouchouUnpinned.Count == kouchouPinned.Count
                  && kouchouUnpinned.Select(c => c.Id).ToHashSet().SetEquals(kouchouPinned.Select(c => c.Id)),
                "Disabling PreferFirst did not collapse 同计划已用 cleanly without dropping cards");
            for (var i = 1; i < kouchouUnpinned.Count; i++)
            {
                Check(QaDefaultKey(kouchouUnpinned[i - 1]).CompareTo(QaDefaultKey(kouchouUnpinned[i])) < 0,
                    "Unpinned 好调 library did not strictly follow calibrated P-Zukan order");
            }
            pickerScroll.Offset = new Vector(0, 600); Run();
            Check(pickerScroll.Offset.Y > 0, $"Library picker failed to scroll down before re-enabling PreferFirst: offset={pickerScroll.Offset}");
            preferFirst.IsChecked = true; Run();
            Check(pickerScroll.Offset.Y == 0, $"Toggling PreferFirst on did not reset scroll to top: offset={pickerScroll.Offset}");
            Click(professions.Items.Single(b => (string?)b.Content == "全力"));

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
            Check(((StackPanel)Field(cards, "_rows")).Children.OfType<Button>().Any(b => b.Content as string == "＋ 新建编排"), "Sequence tab missing 新建编排");
            cards.OpenSequencePick("candidate"); Run();
            var sequencePicker = (HifCardPicker)Field(cards, "_cardPicker");
            Check(sequencePicker.PreferredSectionTitle == "当前卡表已配", "Sequence picker missing PreferredSectionTitle 当前卡表已配");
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
            var libraryHelpJoined = string.Join("\n", sections.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? ""));
            Check(libraryHelpJoined.Contains("P図鑑") && libraryHelpJoined.Contains("同计划已用") && libraryHelpJoined.Contains("最新优先"),
                "Library help drawer wording out of sync");
            helpToggle.IsChecked = false; Run();
            Check(!drawer.IsVisible && !host.OwnedWindows.Any(), "Help drawer did not close or opened a window");
            Check(((Button)Field(view, "_shareMenu")).Flyout is MenuFlyout menu && menu.Items.Count == 3
                && menu.Items.OfType<MenuItem>().Any(item => ((string?)item.Header ?? "").Contains("对比内置默认策略", StringComparison.Ordinal)),
                "Profession share menu missing");

            // 窄宽嵌入选卡器回归：RuleHandCardPicker / BuildCardPickerBox（ListViewportHeight=260）、Sequences 1100+抽屉、320px/240px 独立窄宽挂载。
            var layoutMetrics = new List<string>();
            Click(professions.Items.Single(b => (string?)b.Content == "集中"));

            // 1) 出牌编排选卡器在 1100px + 说明抽屉下 statusRow 零重叠且视口正常。
            Click(Tab(view, "出牌编排"));
            cards.OpenSequencePick("candidate"); Run();
            var seqEmbeddedPicker = (HifCardPicker)Field(cards, "_cardPicker");
            helpToggle.IsChecked = true;
            host.Width = 1100; Run();
            layoutMetrics.Add(CheckPickerLayout(seqEmbeddedPicker, "Sequences(1100+drawer)", minScrollHeight: 100));
            cards.OpenSequencePick("");
            helpToggle.IsChecked = false; Run();

            // 2) 出牌优先级规则手牌选卡器（RuleHandCardPicker）：PreferredSectionTitle 统一 + ListViewportHeight=260，宽/窄/抽屉下视口始终 >= 220 且零重叠。
            Click(Tab(view, "出牌优先级"));
            var prioDetail = (StackPanel)Field(cards, "_detail");
            var addHandContainsBtn = prioDetail.GetLogicalDescendants().OfType<Button>()
                .FirstOrDefault(b => b.Name == "AddHandContainsButton");
            if (addHandContainsBtn == null)
            {
                Click(prioDetail.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "＋ 添加条件规则"));
                addHandContainsBtn = prioDetail.GetLogicalDescendants().OfType<Button>().First(b => b.Name == "AddHandContainsButton");
            }
            Click(addHandContainsBtn);
            var ruleHandPicker = (HifCardPicker)Field(cards, "_ruleHandCardPicker");
            Check(ruleHandPicker.PreferredSectionTitle == "当前卡表已配" && ruleHandPicker.ListViewportHeight == 260,
                $"RuleHandCardPicker properties mismatch: title={ruleHandPicker.PreferredSectionTitle}, viewport={ruleHandPicker.ListViewportHeight}");
            foreach (var (w, drawerOpen, tag) in new[]
                     {
                         (1100, false, "RuleHand(1100)"),
                         (960, false, "RuleHand(960)"),
                         (1100, true, "RuleHand(1100+drawer)"),
                         (960, true, "RuleHand(960+drawer)"),
                         (800, true, "RuleHand(800+drawer)")
                     })
            {
                helpToggle.IsChecked = drawerOpen;
                host.Width = w; Run();
                layoutMetrics.Add(CheckPickerLayout(ruleHandPicker, tag, minScrollHeight: 220));
            }
            Click(prioDetail.GetLogicalDescendants().OfType<Button>().First(b => b.Content as string == "完成"));
            helpToggle.IsChecked = false;
            host.Width = 1100; Run();

            // 3) 饮料规则选卡器（BuildCardPickerBox）：PreferredSectionTitle 统一 + ListViewportHeight=260，800px+抽屉（pickerW≈240px）下视口始终 >= 220 且零重叠。
            Click(Tab(view, "饮料"));
            var drinkRowsPanel = (StackPanel)Field(drinks, "_rows");
            var addDrinkCondBtn = drinkRowsPanel.GetLogicalDescendants().OfType<Button>()
                .FirstOrDefault(b => b.Name == "add_condition_rule");
            if (addDrinkCondBtn == null)
            {
                var otherGrid = drinkRowsPanel.Children.OfType<HifTileGrid>().Single(p => p.Name == "others");
                otherGrid.Children.OfType<Border>().First().GetLogicalDescendants().OfType<ToggleSwitch>()
                    .Single(t => (string?)t.Tag == "单独设置").IsChecked = true;
                Run();
                addDrinkCondBtn = drinkRowsPanel.GetLogicalDescendants().OfType<Button>()
                    .First(b => b.Name == "add_condition_rule");
            }
            Click(addDrinkCondBtn);
            var drinkContainsRow = drinkRowsPanel.GetLogicalDescendants().OfType<WrapPanel>()
                .First(w => w.Name == "hand_contains_row");
            Click(drinkContainsRow.Children.OfType<Button>().Last());
            var drinkCardPicker = (HifCardPicker)Field(drinks, "_cardPicker");
            Check(drinkCardPicker.PreferredSectionTitle == "当前卡表已配" && drinkCardPicker.ListViewportHeight == 260,
                $"Drink BuildCardPickerBox properties mismatch: title={drinkCardPicker.PreferredSectionTitle}, viewport={drinkCardPicker.ListViewportHeight}");
            foreach (var (w, drawerOpen, tag) in new[]
                     {
                         (1100, false, "DrinkPicker(1100)"),
                         (960, true, "DrinkPicker(960+drawer)"),
                         (800, true, "DrinkPicker(800+drawer)")
                     })
            {
                helpToggle.IsChecked = drawerOpen;
                host.Width = w; Run();
                layoutMetrics.Add(CheckPickerLayout(drinkCardPicker, tag, minScrollHeight: 220));
            }
            Click(drinkRowsPanel.GetLogicalDescendants().OfType<Button>().First(b => b.Content as string == "完成"));
            helpToggle.IsChecked = false;
            host.Width = 1100; Run();

            // 4) 独立窄宽 320px / 240px 挂载布局回归（ListViewportHeight=260 与重置为 null 恢复 * 拉伸）。
            var focusPrioSet = ((JArray)Store(view).Battle("集中")["priority_card_ids"]!).Select(t => (int)t!).ToHashSet();
            var narrowPicker = new HifCardPicker(cards.LibraryCards(), () => "集中")
            {
                ListViewportHeight = 260,
                PreferredSectionTitle = "当前卡表已配",
                Preferred = card => focusPrioSet.Contains(card.Id),
                CountText = (vis, allow) => $"手牌包含（已选 2 张） · 显示 {vis}/{allow} 张"
            };
            var narrowBorder = new Border { Padding = new Thickness(8), Child = narrowPicker };
            var narrowHost = new Window
            {
                Width = 320,
                Height = 720,
                Background = Brushes.White,
                Content = new ScrollViewer { Content = narrowBorder }
            };
            narrowHost.Show();
            try
            {
                narrowPicker.Refresh(); Run();
                foreach (var w in new[] { 320, 240 })
                {
                    narrowHost.Width = w; Run();
                    layoutMetrics.Add(CheckPickerLayout(narrowPicker, $"StandaloneNarrow({w}px)", minScrollHeight: 220));
                    var narrowScroll = (ScrollViewer)Field(narrowPicker, "_scroll");
                    Check(Math.Abs(narrowScroll.Bounds.Height - 260) <= 1.0,
                        $"StandaloneNarrow({w}px): expected _scroll height 260, got {narrowScroll.Bounds.Height:0.0}");
                }

                // 置空 ListViewportHeight 后恢复 * 填满可用高度行为。
                narrowBorder.Child = null;
                narrowPicker.ListViewportHeight = null;
                narrowHost.Content = new Border { Padding = new Thickness(8), Child = narrowPicker };
                narrowHost.Width = 320;
                narrowHost.Height = 620; Run();
                layoutMetrics.Add(CheckPickerLayout(narrowPicker, "StandaloneNarrowStar(320x620)", minScrollHeight: 220));
            }
            finally
            {
                narrowHost.Close();
            }
            Console.WriteLine("CardPicker narrow/embedded layout QA: " + string.Join("; ", layoutMetrics));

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
