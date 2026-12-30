using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>
/// 可选内置策略差异更新前台入口（<see cref="HifStrategyView"/>）与选择性合入对话框（<see cref="HifDefaultStrategyDiffDialog"/>）专项 QA。
/// 验证菜单项、空白职业零破坏提示、无差异提示、新增默认勾选/差异默认不勾选、快捷勾选按钮、循环编排友好拦截、
/// 未保存草稿与放弃修改流、原子保存及跨职业/自建卡零流失，并在 AvaloniaLogGuard 下保持 0 告警。
/// </summary>
internal static class DefaultStrategyDiffQa
{
    static void Check(bool valid, string message)
    {
        if (!valid) throw new Exception("DefaultStrategyDiffQa: " + message);
    }

    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;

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

    static void ClickMenuItem(MenuItem item)
    {
        item.RaiseEvent(new RoutedEventArgs(MenuItem.ClickEvent));
        Pump();
    }

    static string Sha256Hex(byte[] bytes) => Convert.ToHexString(SHA256.HashData(bytes));

    static HifDefaultStrategyDiffDialog WaitForDialog(Window owner, double timeoutSeconds = 5)
    {
        var deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
        while (DateTime.UtcNow < deadline)
        {
            Dispatcher.UIThread.RunJobs();
            var dialog = owner.OwnedWindows.OfType<HifDefaultStrategyDiffDialog>().FirstOrDefault();
            if (dialog != null)
            {
                Pump();
                return dialog;
            }
            Thread.Sleep(10);
        }
        throw new Exception("DefaultStrategyDiffQa: HifDefaultStrategyDiffDialog did not open within timeout");
    }

    static void WaitForNoOwnedWindows(Window owner, double timeoutSeconds = 5)
    {
        var deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
        while (DateTime.UtcNow < deadline)
        {
            Dispatcher.UIThread.RunJobs();
            if (owner.OwnedWindows.Count == 0)
            {
                Pump();
                return;
            }
            Thread.Sleep(10);
        }
        throw new Exception("DefaultStrategyDiffQa: Owned dialog did not close within timeout");
    }

    static MenuItem FindCompareMenuItem(HifStrategyView view)
    {
        var shareBtn = (Button)Field(view, "_shareMenu");
        Check(shareBtn.Flyout is MenuFlyout, "_shareMenu.Flyout is not a MenuFlyout");
        var flyout = (MenuFlyout)shareBtn.Flyout!;
        var items = flyout.Items.OfType<MenuItem>().ToList();
        Check(items.Count == 3, $"Expected 3 MenuItems in _shareMenu.Flyout, got {items.Count}");
        var compareItem = items.SingleOrDefault(item => ((string?)item.Header ?? "").Contains("对比内置默认策略", StringComparison.Ordinal));
        Check(compareItem != null, "Missing 「对比内置默认策略…」 MenuItem in _shareMenu.Flyout");
        return compareItem!;
    }

    static Button ProfessionButton(HifStrategyView view, string profession) =>
        ((HifSegmented)Field(view, "_professions")).Items.Single(b => (string?)b.Content == profession);

    public static void Run(string root)
    {
        var strategyPath = HifStrategyV2Store.StrategyPath;
        var originalBytes = HifStrategyV2Store.ReadAllBytesShared(strategyPath);
        var originalIdle = Instances.RootViewModel.Idle;
        var originalDataRoot = AppPaths.DataRoot;
        var defaultPath = HifStrategyV2Store.DefaultStrategyPath;
        Check(File.Exists(defaultPath), "Missing built-in default strategy file for QA");
        var defaultBytes = HifStrategyV2Store.ReadAllBytesShared(defaultPath);
        var defaultDoc = JObject.Parse(Encoding.UTF8.GetString(defaultBytes));
        var catalog = HifStrategyCatalog.Load();
        Pump();

        Window? host = null;
        string? emptyTempRoot = null;
        try
        {
            // 1. 准备与内置默认一致的初始配置，验证菜单入口、空白职业（好调）零破坏提示及集中一致提示。
            HifStrategyV2Store.AtomicWriteBytes(strategyPath, defaultBytes);
            var diskHash = Sha256Hex(defaultBytes);

            var view = new HifStrategyView();
            host = QaHost.Window(view);
            host.Width = 1100;
            host.Height = 760;
            host.Background = Brushes.White;
            host.Show();
            Pump();

            var compareItem = FindCompareMenuItem(view);
            var infoBanner = (Border)Field(view, "_infoBanner");
            var infoText = (TextBlock)Field(view, "_infoBannerText");
            var errorBanner = (Border)Field(view, "_errorBanner");
            var errorText = (TextBlock)Field(view, "_errorBannerText");
            var saveBtn = (Button)Field(view, "_save");
            var discardBtn = (Button)Field(view, "_discard");
            var unsavedLabel = (TextBlock)Field(view, "_unsaved");
            var store = (HifStrategyV2Store)Field(view, "_store");

            // 1a. 空白默认职业（好调）：先在好调写入未保存修改，点对比不得弹窗、不得改写好调配置。
            Click(ProfessionButton(view, "好调"));
            store.Battle("好调")["unknown_priority"] = 9.5;
            store.MarkDirty("battle", "好调");
            Pump();

            ClickMenuItem(compareItem);
            Check(host.OwnedWindows.Count == 0, "Blank default profession opened a dialog");
            Check(infoBanner.IsVisible && !errorBanner.IsVisible, "Blank default profession did not show info banner");
            Check(infoText.Text == "当前职业暂未内置默认策略，不会改动你的现有配置",
                "Unexpected blank default profession message: " + infoText.Text);
            Check(Math.Abs((double)store.Battle("好调")["unknown_priority"]! - 9.5) < 1e-6,
                "Blank default profession comparison mutated 好调 config");
            Check(Sha256Hex(HifStrategyV2Store.ReadAllBytesShared(strategyPath)) == diskHash,
                "Blank default profession comparison wrote to disk");

            // 放弃好调未保存编辑并切回集中，验证与内置默认完全一致时仅弹轻提示不弹窗。
            Click(discardBtn);
            Click(ProfessionButton(view, "集中"));
            ClickMenuItem(compareItem);
            Check(host.OwnedWindows.Count == 0, "Identical profession opened a dialog");
            Check(infoBanner.IsVisible && !errorBanner.IsVisible, "Identical profession did not show info banner");
            Check(infoText.Text == "当前职业与内置默认策略一致，无需更新",
                "Unexpected identical profession message: " + infoText.Text);

            host.Close();
            host = null;
            Pump();

            // 2. 构造集中缺 1 项（Added）+ 改 1 项（Modified）+ 自建卡 + 好调自定义配置场景。
            var userDoc = (JObject)defaultDoc.DeepClone();
            var defaultPrioIds = ((JArray)defaultDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"]!)
                .Select(t => (int)t!)
                .ToList();
            Check(defaultPrioIds.Count >= 2, "Default 集中 priority_card_ids should have at least 2 cards");
            var removedDefaultCardId = defaultPrioIds[^1];
            var userCustomCardId = catalog.CardsOrdered.First(c => !defaultPrioIds.Contains(c.Id)).Id;
            var otherProfCardId = catalog.CardsOrdered.First(c => c.Id != userCustomCardId && !defaultPrioIds.Contains(c.Id)).Id;

            var customFocusPrio = new JArray(defaultPrioIds.Take(defaultPrioIds.Count - 1));
            customFocusPrio.Add(userCustomCardId);
            userDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = customFocusPrio;
            userDoc["professions"]!["集中"]!["battle"]!["unknown_priority"] = 15.5;
            userDoc["professions"]!["好调"]!["battle"]!["unknown_priority"] = 9.25;
            userDoc["professions"]!["好调"]!["battle"]!["priority_card_ids"] = new JArray(otherProfCardId);

            HifStrategyV2Store.AtomicWriteJson(strategyPath, userDoc);
            var customDiskHash = Sha256Hex(HifStrategyV2Store.ReadAllBytesShared(strategyPath));

            var view2 = new HifStrategyView();
            host = QaHost.Window(view2);
            host.Width = 1100;
            host.Height = 760;
            host.Background = Brushes.White;
            host.Show();
            Pump();

            var compareItem2 = FindCompareMenuItem(view2);
            var saveBtn2 = (Button)Field(view2, "_save");
            var discardBtn2 = (Button)Field(view2, "_discard");
            var unsaved2 = (TextBlock)Field(view2, "_unsaved");
            var infoBanner2 = (Border)Field(view2, "_infoBanner");
            var infoText2 = (TextBlock)Field(view2, "_infoBannerText");
            var errorBanner2 = (Border)Field(view2, "_errorBanner");

            Click(ProfessionButton(view2, "集中"));
            ClickMenuItem(compareItem2);
            var dialog = WaitForDialog(host);

            var addedKey = $"priority_cards:{removedDefaultCardId}";
            const string modifiedKey = HifDefaultStrategyDiff.KeyBattleSettings;
            Check(dialog.Report.AddedCount == 1 && dialog.Report.ModifiedCount == 1,
                $"Expected 1 Added + 1 Modified diff entry, got Added={dialog.Report.AddedCount}, Modified={dialog.Report.ModifiedCount}");

            var checkboxes = dialog.GetLogicalDescendants().OfType<CheckBox>().Where(cb => cb.Tag is string).ToDictionary(cb => (string)cb.Tag!, StringComparer.Ordinal);
            Check(checkboxes.ContainsKey(addedKey) && checkboxes.ContainsKey(modifiedKey),
                "Expected Added and Modified checkboxes missing from dialog");
            Check(checkboxes[addedKey].IsChecked == true, "Added entry was not checked by default");
            Check(checkboxes[modifiedKey].IsChecked == false, "Modified entry must NOT be checked by default");

            var dialogTexts = dialog.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
            Check(dialogTexts.Contains("新增") && dialogTexts.Contains("差异"), "Missing 「新增」 or 「差异」 badges in dialog");
            Check(dialogTexts.Any(t => t.Contains("15.5", StringComparison.Ordinal) && t.Contains("→", StringComparison.Ordinal)),
                "Missing UserSummary -> DefaultSummary comparison text for Modified entry");

            var selectAddedOnlyBtn = dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "SelectAddedOnlyButton");
            var selectAllBtn = dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "SelectAllButton");
            var selectNoneBtn = dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "SelectNoneButton");
            var applyBtn = dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "ApplySelectedButton");

            // 验证默认尺寸与最小宽度下无控件折叠，并导出弹窗快照。
            foreach (var ctrl in new Control[] { selectAddedOnlyBtn, selectAllBtn, selectNoneBtn, applyBtn, checkboxes[addedKey], checkboxes[modifiedKey] })
                Check(ctrl.Bounds.Width > 0 && ctrl.Bounds.Height > 0, "Dialog control collapsed at default size: " + (ctrl.Name ?? ctrl.GetType().Name));
            using (var shot = new RenderTargetBitmap(new PixelSize((int)dialog.Width, (int)dialog.Height)))
            {
                shot.Render(dialog);
                shot.Save(Path.Combine(root, "debug", "default-strategy-diff-dialog.png"), new PngBitmapEncoderOptions());
            }
            dialog.Width = dialog.MinWidth;
            dialog.Height = dialog.MinHeight;
            Pump();
            foreach (var ctrl in new Control[] { selectAddedOnlyBtn, selectAllBtn, selectNoneBtn, applyBtn, checkboxes[addedKey], checkboxes[modifiedKey] })
                Check(ctrl.Bounds.Width > 0 && ctrl.Bounds.Height > 0, "Dialog control collapsed at MinWidth: " + (ctrl.Name ?? ctrl.GetType().Name));
            dialog.Width = 680;
            dialog.Height = 560;
            Pump();

            // 验证三个快捷按钮联动与空选禁用。
            Click(selectAllBtn);
            Check(dialog.SelectedKeys.Count == 2 && applyBtn.IsEnabled, "SelectAll did not check all entries");
            Click(selectNoneBtn);
            Check(dialog.SelectedKeys.Count == 0 && !applyBtn.IsEnabled, "SelectNone did not clear all entries or disable Apply");
            Click(selectAddedOnlyBtn);
            Check(dialog.SelectedKeys.Count == 1 && dialog.SelectedKeys.Contains(addedKey) && !dialog.SelectedKeys.Contains(modifiedKey) && applyBtn.IsEnabled,
                "SelectAddedOnly did not restore default Added-only selection");

            // 合入所选（仅新增，不覆盖 Modified）：仅写草稿、标记未保存、不直接写盘。
            Click(applyBtn);
            WaitForNoOwnedWindows(host);

            Check(HifStrategyView.HasUnsavedChanges && saveBtn2.IsEnabled && discardBtn2.IsVisible && unsaved2.IsVisible,
                "Applying diff did not mark HifStrategyView as unsaved");
            Check(infoBanner2.IsVisible && !errorBanner2.IsVisible && (infoText2.Text ?? "").Contains("保存", StringComparison.Ordinal),
                "Post-merge info banner missing Save reminder: " + infoText2.Text);
            Check(Sha256Hex(HifStrategyV2Store.ReadAllBytesShared(strategyPath)) == customDiskHash,
                "Applying diff wrote to disk before clicking Save");

            var store2 = (HifStrategyV2Store)Field(view2, "_store");
            var mergedFocusIds = ((JArray)store2.Battle("集中")["priority_card_ids"]!).Select(t => (int)t!).ToList();
            Check(mergedFocusIds.Contains(removedDefaultCardId), "Applied Added card missing in draft");
            Check(mergedFocusIds.Contains(userCustomCardId), "User custom card was lost after applying diff");
            Check(Math.Abs((double)store2.Battle("集中")["unknown_priority"]! - 15.5) < 1e-6,
                "Unchecked Modified battle_settings was overwritten");
            Check(Math.Abs((double)store2.Battle("好调")["unknown_priority"]! - 9.25) < 1e-6
                  && ((JArray)store2.Battle("好调")["priority_card_ids"]!).Select(t => (int)t!).SequenceEqual([otherProfCardId]),
                "Other profession 好调 was modified during 集中 diff merge");

            // 2b. 验证「放弃修改」完整回退未保存合入。
            Click(discardBtn2);
            Check(!HifStrategyView.HasUnsavedChanges && !saveBtn2.IsEnabled, "DiscardAll did not clear unsaved merge state");
            var afterDiscardIds = ((JArray)((HifStrategyV2Store)Field(view2, "_store")).Battle("集中")["priority_card_ids"]!).Select(t => (int)t!).ToList();
            Check(!afterDiscardIds.Contains(removedDefaultCardId) && afterDiscardIds.Contains(userCustomCardId),
                "DiscardAll did not restore pre-merge draft");

            // 2c. 在运行中状态（Idle == false）重新合入并点「保存」原子落盘，验证 HifStrategyV2Store 合法重读且零流失。
            Instances.RootViewModel.Idle = false;
            Pump();
            ClickMenuItem(compareItem2);
            var dialogAgain = WaitForDialog(host);
            var applyAgainBtn = dialogAgain.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "ApplySelectedButton");
            Click(applyAgainBtn);
            WaitForNoOwnedWindows(host);

            Click(saveBtn2);
            Check(!HifStrategyView.HasUnsavedChanges && !saveBtn2.IsEnabled && !errorBanner2.IsVisible,
                "Saving merged diff failed: " + ((TextBlock)Field(view2, "_errorBannerText")).Text);

            var reloadedStore = HifStrategyV2Store.Load();
            var savedErrors = HifStrategyV2Store.ValidateStrategyV2(reloadedStore.Document, reloadedStore.Catalog);
            Check(savedErrors.Count == 0, "Saved merged strategy_v2.json failed validation: " + string.Join("; ", savedErrors));
            var savedFocusIds = ((JArray)reloadedStore.Battle("集中")["priority_card_ids"]!).Select(t => (int)t!).ToList();
            Check(savedFocusIds.Contains(removedDefaultCardId) && savedFocusIds.Contains(userCustomCardId),
                "Saved strategy_v2.json missing merged default card or user custom card");
            Check(Math.Abs((double)reloadedStore.Battle("集中")["unknown_priority"]! - 15.5) < 1e-6,
                "Saved strategy_v2.json lost user's custom unknown_priority");
            Check(Math.Abs((double)reloadedStore.Battle("好调")["unknown_priority"]! - 9.25) < 1e-6
                  && ((JArray)reloadedStore.Battle("好调")["priority_card_ids"]!).Select(t => (int)t!).SequenceEqual([otherProfCardId]),
                "Saved strategy_v2.json lost other profession 好调 data");

            // 3. 循环编排冲突：合入形成环时捕获 InvalidOperationException 并在对话框内友好提示，不崩溃、不污染配置。
            Instances.RootViewModel.Idle = true;
            Pump();
            var liveStore = (HifStrategyV2Store)Field(view2, "_store");
            var reverseSeq = HifPlaySequenceConfig.NewRule(762, catalog);
            reverseSeq["id"] = "seq_user_reverse_cycle";
            reverseSeq["target_card_ids"] = new JArray(163);
            HifPlaySequenceConfig.Normalize(reverseSeq, catalog);
            liveStore.Battle("集中")["play_sequences"] = new JArray(reverseSeq);
            liveStore.MarkDirty("sequences", "集中");
            Pump();

            ClickMenuItem(compareItem2);
            var cycleDialog = WaitForDialog(host);
            var unsavedHint = cycleDialog.GetLogicalDescendants().OfType<TextBlock>().SingleOrDefault(t => t.Name == "UnsavedDraftHintText");
            Check(unsavedHint != null && (unsavedHint.Text ?? "").Contains("一并撤销此前所有未保存修改", StringComparison.Ordinal),
                "Dialog unsaved draft notice missing discard-all warning: " + (unsavedHint?.Text ?? "<null>"));
            var cycleDialogTexts = cycleDialog.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
            Check(cycleDialogTexts.Contains("新增·冲突"), "Cycle-conflicting Added sequence missing 「新增·冲突」 badge");
            var cycleSelectAddedBtn = cycleDialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "SelectAddedOnlyButton");
            Check((cycleSelectAddedBtn.Content as string) == "仅选推荐新增",
                "SelectAddedOnlyButton content mismatch: " + cycleSelectAddedBtn.Content);

            const string seqKey = "play_sequences:seq_kokuminteki_kyakkou";
            var cycleBoxes = cycleDialog.GetLogicalDescendants().OfType<CheckBox>().Where(cb => cb.Tag is string).ToDictionary(cb => (string)cb.Tag!, StringComparer.Ordinal);
            Check(cycleBoxes.ContainsKey(seqKey) && cycleBoxes[seqKey].IsChecked == false,
                "Cycle-conflicting Added sequence should not be checked by default");

            // 手动勾选冲突编排并点合入：对话框应保持打开并展示中文循环错误提示。
            var cycleApplyBtn = cycleDialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "ApplySelectedButton");
            var cycleCancelBtn = cycleDialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "CancelButton");
            var dialogErrBanner = cycleDialog.GetLogicalDescendants().OfType<Border>().Single(b => b.Name == "DialogErrorBanner");
            var dialogErrText = cycleDialog.GetLogicalDescendants().OfType<TextBlock>().Single(t => t.Name == "DialogErrorText");
            Check(!cycleApplyBtn.IsEnabled, "Apply button should be disabled when 0 entries are selected by default");

            cycleBoxes[seqKey].IsChecked = true;
            Pump();
            Check(cycleApplyBtn.IsEnabled, "Apply button should be enabled after checking an entry");

            Click(cycleApplyBtn);
            Check(host.OwnedWindows.Contains(cycleDialog), "Dialog closed despite circular sequence error");
            Check(dialogErrBanner.IsVisible && (dialogErrText.Text ?? "").Contains("循环", StringComparison.Ordinal),
                "Circular sequence error message missing in dialog: " + dialogErrText.Text);
            Check(((JArray)liveStore.Battle("集中")["play_sequences"]!).Count == 1
                  && (string?)((JArray)liveStore.Battle("集中")["play_sequences"]!)[0]!["id"] == "seq_user_reverse_cycle",
                "Failed circular merge mutated live strategy document");

            Click(cycleCancelBtn);
            WaitForNoOwnedWindows(host);

            // 3b. Battle v2 新可选字段（B1 压缩插入位/排除卡、B2 安全再动开关、B4 换出强化策略、B5 饮料单回合最多）
            // 实时对比对话框渲染、全选应用、幂等性以及显式默认 vs 缺省零误报验证。
            var v2UserDoc = (JObject)defaultDoc.DeepClone();
            var v2DefDoc = (JObject)defaultDoc.DeepClone();
            var v2SwapId = catalog.CardIdByName["スポットライト+"];
            var v2SwapKey = v2SwapId.ToString(System.Globalization.CultureInfo.InvariantCulture);
            var v2ExclId = catalog.CardIdByName["衝動+"];
            v2DefDoc["professions"]!["集中"]!["battle"]!["early_deck_compression"] = new JObject
            {
                ["enabled"] = true,
                ["min_remaining_turns"] = 4,
                ["scope"] = "unconfigured_only",
                ["priority"] = 11.5m,
                ["prioritize_safe_extra_play"] = false,
                ["exclude_card_ids"] = new JArray(v2ExclId)
            };
            var v2DefAcq = (JObject)v2DefDoc["professions"]!["集中"]!["acquisition"]!;
            var v2UserAcq = (JObject)v2UserDoc["professions"]!["集中"]!["acquisition"]!;
            v2DefAcq["swap_out_card_ids"] = new JArray(v2SwapId);
            v2UserAcq["swap_out_card_ids"] = new JArray(v2SwapId);
            v2DefAcq["swap_out_upgrade_policy"] = "inherit_for_preferred";
            v2DefAcq["swap_out_options"] = new JObject
            {
                [v2SwapKey] = new JObject
                {
                    ["prefer_uncustomized"] = true,
                    ["allow_customized"] = true,
                    ["upgrade_preference"] = "prefer_upgraded"
                }
            };
            var v2DefRule14 = ((JArray)v2DefDoc["professions"]!["集中"]!["drinks"]!["battle_rules"]!)
                .OfType<JObject>().Single(r => (int?)r["drink_id"] == 14);
            v2DefRule14["max_uses_per_turn"] = 1;

            var v2Report = HifDefaultStrategyDiff.BuildDiff(v2UserDoc, v2DefDoc, "集中", catalog.CardName, catalog.DrinkName);
            Check(v2Report.Entries.Any(e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings)
                  && v2Report.Entries.Any(e => e.Key == HifDefaultStrategyDiff.KeyAcquisitionSettings)
                  && v2Report.Entries.Any(e => e.Key == $"swap_out_cards:{v2SwapId}")
                  && v2Report.Entries.Any(e => e.Key == "drink_rules:14" && e.DefaultSummary.Contains("单回合最多 1 瓶")),
                "Battle v2 diff entries missing expected keys: " + string.Join(", ", v2Report.Entries.Select(e => e.Key)));

            var v2Dialog = new HifDefaultStrategyDiffDialog(
                v2Report,
                keys => HifDefaultStrategyDiff.ApplySelected(v2UserDoc, v2DefDoc, "集中", keys));
            v2Dialog.Show();
            Pump();
            try
            {
                var v2Texts = v2Dialog.GetLogicalDescendants().OfType<TextBlock>().Select(t => t.Text ?? "").ToList();
                Check(v2Texts.Any(t => t.Contains("限1回卡插入位=11.5") && t.Contains("先打安全再动卡=关") && t.Contains("不参与早中期优先出限1回卡 1 张")),
                    "Battle v2 diff dialog missing B1/B2 limit-1 summary");
                Check(v2Texts.Any(t => t.Contains("换出强化卡策略=仅优先获取卡继承 +：换出强化版（其余换未强化版）")),
                    "Battle v2 diff dialog missing B4 swap_out_upgrade_policy summary");
                Check(v2Texts.Any(t => t.Contains("强化偏好=优先换出强化版")),
                    "Battle v2 diff dialog missing B4 per-card upgrade_preference summary");
                Check(v2Texts.Any(t => t.Contains("单回合最多 1 瓶")),
                    "Battle v2 diff dialog missing B5 max_uses_per_turn summary");
                var forbiddenTerms = new[] { "HUD", "覆写", "提权", "降权", "回血", "兜底", "早中期压缩", "自动压缩", "门控", "落盘" };
                Check(v2Texts.All(t => forbiddenTerms.All(term => !t.Contains(term, StringComparison.Ordinal))),
                    "Battle v2 diff dialog leaked forbidden jargon");

                Click(v2Dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "SelectAllButton"));
                Click(v2Dialog.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "ApplySelectedButton"));
                Pump();
                Check(v2Dialog.Confirmed && v2Dialog.MergedDocument != null,
                    "Battle v2 diff dialog failed to confirm ApplySelected");

                var v2After = HifDefaultStrategyDiff.BuildDiff(
                    v2Dialog.MergedDocument!, v2DefDoc, "集中", catalog.CardName, catalog.DrinkName);
                Check(v2After.Entries.Count == 0,
                    "Battle v2 diff apply was not idempotent: " + string.Join(", ", v2After.Entries.Select(e => e.Key)));

                // 显式默认值与缺省值对比不应产生虚假差异。
                var explicitDefUser = (JObject)defaultDoc.DeepClone();
                explicitDefUser["professions"]!["集中"]!["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
                explicitDefUser["professions"]!["集中"]!["acquisition"]!["swap_out_options"] = new JObject
                {
                    [v2SwapKey] = new JObject { ["upgrade_preference"] = "inherit" }
                };
                ((JArray)explicitDefUser["professions"]!["集中"]!["drinks"]!["battle_rules"]!)
                    .OfType<JObject>().Single(r => (int?)r["drink_id"] == 14)["max_uses_per_turn"] = JValue.CreateNull();
                var explicitDefReport = HifDefaultStrategyDiff.BuildDiff(
                    explicitDefUser, defaultDoc, "集中", catalog.CardName, catalog.DrinkName);
                Check(explicitDefReport.Entries.Count == 0,
                    "Explicit Battle v2 defaults produced spurious diff entries: " + string.Join(", ", explicitDefReport.Entries.Select(e => e.Key)));
            }
            finally
            {
                if (v2Dialog.IsVisible) v2Dialog.Close();
                Pump();
            }

            // 4. 缺失内置默认策略文件：友好展示错误横幅，不崩溃。
            emptyTempRoot = Path.Combine(Path.GetTempPath(), $"hif_diff_qa_missing_{Guid.NewGuid():N}");
            Directory.CreateDirectory(emptyTempRoot);
            typeof(AppPaths).GetProperty("DataRoot")!.GetSetMethod(true)!.Invoke(null, [emptyTempRoot]);
            ClickMenuItem(compareItem2);
            Check(host.OwnedWindows.Count == 0, "Missing default strategy file opened a dialog");
            Check(errorBanner2.IsVisible && (((TextBlock)Field(view2, "_errorBannerText")).Text ?? "").Contains("未找到内置默认策略", StringComparison.Ordinal),
                "Missing default strategy file did not show expected error banner: " + ((TextBlock)Field(view2, "_errorBannerText")).Text);
            typeof(AppPaths).GetProperty("DataRoot")!.GetSetMethod(true)!.Invoke(null, [originalDataRoot]);

            Console.WriteLine("Default strategy diff UI QA passed: menu entry, blank/identical notices, Added default-checked & Modified unchecked, quick buttons, draft/discard/save isolation, circular sequence friendly error, missing default guard.");
        }
        finally
        {
            typeof(AppPaths).GetProperty("DataRoot")!.GetSetMethod(true)!.Invoke(null, [originalDataRoot]);
            host?.Close();
            Pump();
            if (emptyTempRoot != null && Directory.Exists(emptyTempRoot))
            {
                try { Directory.Delete(emptyTempRoot, recursive: true); }
                catch (IOException) { }
            }
            HifStrategyV2Store.AtomicWriteBytes(strategyPath, originalBytes);
            Instances.RootViewModel.Idle = originalIdle;
            Pump();
        }
    }
}
