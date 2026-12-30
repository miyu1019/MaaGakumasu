using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.Primitives;
using Avalonia.LogicalTree;
using Avalonia.Threading;
using Avalonia.VisualTree;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using MFAAvalonia.Views.UserControls;
using Newtonsoft.Json.Linq;

internal static class ProduceCountQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception("ProduceCountQa: " + message); }
    static void Pump() { for (var i = 0; i < 4; i++) Dispatcher.UIThread.RunJobs(); }

    public static void Run(string root)
    {
        VerifyInterfaceSchema();
        VerifyLiveControlAndRunLifecycle();
        VerifyCrossThreadLastRoundSendOrdering();
        VerifyLegacyMigration();
        Console.WriteLine("Produce count QA passed: single-line stepper + ∞ toggle, persistence, finite -1 & write-back, cross-thread Send ordering, infinite run progress, and legacy migration.");
    }

    static void VerifyInterfaceSchema()
    {
        var iface = MaaProcessor.Interface ?? throw new Exception("ProduceCountQa: MaaProcessor.Interface is not loaded");
        var options = iface.Option ?? throw new Exception("ProduceCountQa: Interface.Option is null");
        Check(options.TryGetValue(HifProduceCountLogic.OptionName, out var countDef) && countDef != null,
            "Missing HIF.培育次数 option definition");
        Check(!options.ContainsKey(HifProduceCountLogic.LegacyManualOptionName),
            "Legacy HIF.手动输入培育次数 option must not be exposed");
        Check(countDef!.IsInput && countDef.Inputs?.Any(i => i.Name == HifProduceCountLogic.FieldName && i.Default == "1") == true,
            "HIF.培育次数 must be an input option with default produce_times=1");

        var hifTask = iface.Task!.Single(t => t.Entry == HifProduceCountLogic.TaskEntry);
        var taskOptNames = hifTask.Option!.Select(o => o.Name).ToArray();
        Check(taskOptNames.Contains(HifProduceCountLogic.OptionName) && !taskOptNames.Contains(HifProduceCountLogic.LegacyManualOptionName),
            "HIF本战 task options mismatch for produce count");
    }

    static void VerifyLiveControlAndRunLifecycle()
    {
        var suffix = Guid.NewGuid().ToString("N")[..8];
        var instanceId = $"qa-produce-count-{suffix}";
        var instancePath = Path.Combine(AppPaths.InstancesDirectory, $"{instanceId}.json");
        var originalIdle = Instances.RootViewModel.Idle;
        Pump();

        Window? host = null;
        try
        {
            Directory.CreateDirectory(AppPaths.InstancesDirectory);
            Instances.RootViewModel.Idle = true;
            Pump();

            using var vm = new TaskQueueViewModel(instanceId);
            vm.IsRunning = false;

            // 包含一个残留的旧手动选项以验证 TaskOptionGenerator 不会渲染二级行
            var task = new MaaInterface.MaaInterfaceTask
            {
                Name = "HIF本战",
                Label = "$HIF本战",
                Entry = HifProduceCountLogic.TaskEntry,
                Check = true,
                Option =
                [
                    new MaaInterface.MaaInterfaceSelectOption
                    {
                        Name = HifProduceCountLogic.OptionName,
                        Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "3" }
                    },
                    new MaaInterface.MaaInterfaceSelectOption
                    {
                        Name = HifProduceCountLogic.LegacyManualOptionName,
                        Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "99" }
                    }
                ]
            };
            var dragItem = new DragItemViewModel(task);
            Check(vm.TryApplyTaskEdit([dragItem]), "Failed to initialize QA task state");

            var panel = new StackPanel { Width = 440 };
            var generator = new TaskOptionGenerator(vm, () => vm.TrySaveTaskItems());
            generator.GenerateCommonPanelContent(panel, dragItem);

            host = QaHost.Window(panel);
            host.Width = 500;
            host.Height = 420;
            host.Show();
            Pump();

            // 1. 极简单行控件结构：数字步进器 (1~999) + ∞ 切换按钮 + ? TooltipBlock，无 1/3/6 冗余按钮或二级手动项
            Check(panel.Children.Count == 1, $"Expected exactly 1 rendered row (no legacy manual row), got {panel.Children.Count}");
            if (panel.Children[0] is not Border surface || surface.Tag as string != HifProduceCountControl.Tag)
                throw new Exception("ProduceCountQa: Missing hif-produce-count surface tag");

            var stepper = surface.GetLogicalDescendants().OfType<NumericUpDown>()
                .Single(n => n.Name == HifProduceCountControl.StepperName);
            var infiniteToggle = surface.GetLogicalDescendants().OfType<ToggleButton>()
                .Single(t => t.Name == HifProduceCountControl.InfiniteToggleName);
            var runtimeBadge = surface.GetLogicalDescendants().OfType<Border>()
                .Single(b => b.Name == HifProduceCountControl.RuntimeBadgeName);
            var runtimeBadgeText = surface.GetLogicalDescendants().OfType<TextBlock>()
                .Single(t => t.Name == HifProduceCountControl.RuntimeBadgeTextName);

            Check(stepper.Minimum == 1 && stepper.Maximum == 999 && stepper.Increment == 1 && stepper.Value == 3 && stepper.IsEnabled,
                $"Unexpected initial stepper state: min={stepper.Minimum}, max={stepper.Maximum}, val={stepper.Value}, enabled={stepper.IsEnabled}");
            Check(infiniteToggle.Content as string == HifProduceCountLogic.InfiniteValue
                  && infiniteToggle.IsChecked == false && infiniteToggle.IsEnabled,
                "Unexpected initial ∞ toggle state");
            Check(!runtimeBadge.IsVisible, "Runtime badge must be hidden while idle");

            Check(!surface.GetLogicalDescendants().OfType<ComboBox>().Any(), "Produce count must not render ComboBox");
            var editorPanel = (Grid)stepper.Parent!;
            Check(editorPanel.Children.Count == 3
                  && editorPanel.Children[0] == stepper
                  && editorPanel.Children[1] == infiniteToggle
                  && editorPanel.Children[2] == runtimeBadge,
                "Editor panel must contain only stepper, ∞ toggle, and runtime badge");
            Check(!surface.GetLogicalDescendants().OfType<Button>()
                .Any(b => b.Content is string text && text is "1" or "3" or "6" or "手动输入次数"),
                "Redundant preset/manual buttons must not exist");
            Check(Grid.GetRow(stepper) == Grid.GetRow(infiniteToggle)
                  && Math.Abs(stepper.Bounds.Center.Y - infiniteToggle.Bounds.Center.Y) < 6,
                "Stepper and ∞ toggle must sit on a single row");

            var expectedTooltip = LanguageHelper.GetLocalizedString(
                MaaProcessor.Interface!.Option![HifProduceCountLogic.OptionName].Description);
            var tooltips = surface.GetVisualDescendants().OfType<TooltipBlock>()
                .Where(t => t.IsVisible && !string.IsNullOrWhiteSpace(t.TooltipText))
                .Select(t => t.TooltipText)
                .ToList();
            Check(tooltips.Any(t => t == expectedTooltip && t.Contains("1～999", StringComparison.Ordinal) && t.Contains("∞", StringComparison.Ordinal)),
                "Missing ? TooltipBlock description for HIF.培育次数");
            Check(!surface.GetVisualDescendants().OfType<TextBlock>()
                .Any(t => (t.Text ?? string.Empty).Contains(expectedTooltip, StringComparison.Ordinal)),
                "Description must stay inside TooltipBlock instead of inline text");

            // 2. 步进器改值与 ∞ 切换落盘 data["produce_times"]
            stepper.Value = 1;
            Pump();
            Check(HifProduceCountControl.ParseCountSpec(dragItem) == (false, 1, "1"),
                "Stepper edit to 1 failed");

            stepper.Value = 5;
            Pump();
            Check(ReadPersistedProduceTimes(instancePath) == "5", "Stepper edit did not persist produce_times=5");
            Check(!task.Option!.Any(o => o.Name == HifProduceCountLogic.LegacyManualOptionName),
                "WriteCountValue did not clean legacy manual option");

            infiniteToggle.IsChecked = true;
            Pump();
            Check(infiniteToggle.IsChecked == true && !stepper.IsEnabled && stepper.Minimum == 1 && stepper.Value == 5,
                "Enabling ∞ must disable stepper while keeping last finite value");
            Check(ReadPersistedProduceTimes(instancePath) == HifProduceCountLogic.InfiniteValue,
                "Toggling ∞ on did not persist produce_times=∞");

            var overrides = new Dictionary<string, JToken>
            {
                [HifProduceCountLogic.ProduceLoopNodeName] = new JObject { ["max_hit"] = 5 }
            };
            Check(HifProduceCountControl.TryApplyCountOverride(dragItem, overrides)
                  && !overrides.ContainsKey(HifProduceCountLogic.ProduceLoopNodeName),
                "Infinite override must clear max_hit");

            infiniteToggle.IsChecked = false;
            Pump();
            Check(infiniteToggle.IsChecked == false && stepper.IsEnabled && stepper.Value == 5,
                "Toggling ∞ off must restore previous finite value 5");
            Check(ReadPersistedProduceTimes(instancePath) == "5",
                "Toggling ∞ off did not persist produce_times=5");

            stepper.Value = 3;
            Pump();
            Check(ReadPersistedProduceTimes(instancePath) == "3", "Stepper edit did not persist produce_times=3");
            Check(HifProduceCountControl.TryApplyCountOverride(dragItem, overrides)
                  && overrides[HifProduceCountLogic.ProduceLoopNodeName]?["max_hit"]?.Value<int>() == 3,
                "Finite override must set ProduceLoop.max_hit=3");

            // 3. 有限运行态：Minimum==0 只读，每局完成同步 -1 (3->2->1->0)，全部跑完恢复 Minimum==1 且初值 3（不写 0）
            var runId1 = vm.BeginTaskRun([dragItem]);
            vm.IsRunning = true;
            Instances.RootViewModel.Idle = false;
            vm.MarkTaskRunning(dragItem, runId1);
            Pump();

            Check(stepper.Minimum == 0 && !stepper.IsEnabled && stepper.Value == 3,
                $"Finite running start mismatch: min={stepper.Minimum}, enabled={stepper.IsEnabled}, val={stepper.Value}");
            Check(!infiniteToggle.IsEnabled && infiniteToggle.IsChecked == false, "∞ toggle must be locked during finite run");
            Check(dragItem.ShowRunProgress && dragItem.ShowRunProgressBar && dragItem.IterationLabel == "剩余 3/3 局"
                  && runtimeBadge.IsVisible && runtimeBadgeText.Text == "剩余 3/3 局",
                $"Finite running start progress mismatch: label={dragItem.IterationLabel}, badge={runtimeBadgeText.Text}");

            Check(vm.MarkHifRunCompleted("qa-fin-1", 1, 3, 2, false, "win", runId1), "Round 1 completion was ignored");
            Check(!vm.MarkHifRunCompleted("qa-fin-1", 1, 3, 2, false, "win", runId1), "Duplicate run_id must be deduplicated");
            Check(!vm.MarkHifRunCompleted("qa-fin-stop", 2, 3, 1, false, "stopped", runId1), "Stopped outcome must not decrement");
            Pump();
            Check(stepper.Minimum == 0 && !stepper.IsEnabled && stepper.Value == 2
                  && dragItem.IterationLabel == "剩余 2/3 局" && runtimeBadgeText.Text == "剩余 2/3 局",
                $"After round 1 mismatch: val={stepper.Value}, label={dragItem.IterationLabel}");
            stepper.Value = 9;
            Pump();
            Check(stepper.Value == 2 && ReadPersistedProduceTimes(instancePath) == "3",
                "Running stepper accepted write or modified persisted count");

            Check(vm.MarkHifRunCompleted("qa-fin-2", 2, 3, 1, false, "exam1_fail", runId1), "Round 2 completion was ignored");
            Pump();
            Check(stepper.Value == 1 && dragItem.IterationLabel == "剩余 1/3 局" && runtimeBadgeText.Text == "剩余 1/3 局",
                $"After round 2 mismatch: val={stepper.Value}, label={dragItem.IterationLabel}");

            Check(vm.MarkHifRunCompleted("qa-fin-3", 3, 3, 0, false, "win", runId1), "Round 3 completion was ignored");
            Pump();
            Check(stepper.Minimum == 0 && !stepper.IsEnabled && stepper.Value == 0
                  && dragItem.IterationLabel == "剩余 0/3 局" && runtimeBadgeText.Text == "剩余 0/3 局",
                $"After round 3 mismatch: val={stepper.Value}, label={dragItem.IterationLabel}");

            vm.MarkTaskSucceeded(dragItem, runId1);
            vm.FinalizeTaskRun(runId1);
            vm.IsRunning = false;
            Instances.RootViewModel.Idle = true;
            Pump();

            Check(stepper.Minimum == 1 && stepper.IsEnabled && stepper.Value == 3 && !runtimeBadge.IsVisible,
                $"Full completion restore mismatch: min={stepper.Minimum}, enabled={stepper.IsEnabled}, val={stepper.Value}");
            Check(ReadPersistedProduceTimes(instancePath) == "3",
                "Full completion must keep initial count 3 and never write 0");

            // 中途停止且剩余 R=2 时写回 2
            var runId2 = vm.BeginTaskRun([dragItem]);
            vm.IsRunning = true;
            Instances.RootViewModel.Idle = false;
            vm.MarkTaskRunning(dragItem, runId2);
            Pump();
            Check(vm.MarkHifRunCompleted("qa-mid-1", 1, 3, 2, false, "win", runId2), "Mid-run round 1 completion failed");
            Pump();
            Check(stepper.Value == 2 && dragItem.IterationLabel == "剩余 2/3 局", "Mid-run remaining count mismatch");

            vm.FinalizeTaskRun(runId2);
            vm.IsRunning = false;
            Instances.RootViewModel.Idle = true;
            Pump();

            Check(dragItem.RunState == TaskRunState.Stopped, $"Expected Stopped after mid-run finalize, got {dragItem.RunState}");
            Check(stepper.Minimum == 1 && stepper.IsEnabled && stepper.Value == 2 && !runtimeBadge.IsVisible,
                $"Mid-run stop restore mismatch: min={stepper.Minimum}, enabled={stepper.IsEnabled}, val={stepper.Value}");
            Check(ReadPersistedProduceTimes(instancePath) == "2",
                "Mid-run stop with R=2 must write back produce_times=2");

            // 4. 无限运行态：ShowRunProgress==true、ShowRunProgressBar==false、IterationLabel=="已完成 N 局 · ∞"
            infiniteToggle.IsChecked = true;
            Pump();
            Check(ReadPersistedProduceTimes(instancePath) == HifProduceCountLogic.InfiniteValue,
                "Switching to ∞ before infinite run did not persist");

            var runId3 = vm.BeginTaskRun([dragItem]);
            vm.IsRunning = true;
            Instances.RootViewModel.Idle = false;
            vm.MarkTaskRunning(dragItem, runId3);
            Pump();

            Check(dragItem.ShowRunProgress && !dragItem.ShowRunProgressBar
                  && dragItem.IterationLabel == "已完成 0 局 · ∞"
                  && runtimeBadge.IsVisible && runtimeBadgeText.Text == "已完成 0 局 · ∞"
                  && !stepper.IsEnabled && infiniteToggle.IsChecked == true && !infiniteToggle.IsEnabled,
                $"Infinite run start mismatch: show={dragItem.ShowRunProgress}, bar={dragItem.ShowRunProgressBar}, label={dragItem.IterationLabel}");

            for (var n = 1; n <= 2; n++)
            {
                Check(vm.MarkHifRunCompleted($"qa-inf-{n}", n, 0, -1, true, n == 1 ? "win" : "exam2_fail", runId3),
                    $"Infinite round {n} completion failed");
                Pump();
                var expectedLabel = $"已完成 {n} 局 · ∞";
                Check(dragItem.ShowRunProgress && !dragItem.ShowRunProgressBar
                      && dragItem.IterationLabel == expectedLabel && runtimeBadgeText.Text == expectedLabel,
                    $"Infinite round {n} progress mismatch: label={dragItem.IterationLabel}, badge={runtimeBadgeText.Text}");
            }

            vm.FinalizeTaskRun(runId3);
            vm.IsRunning = false;
            Instances.RootViewModel.Idle = true;
            Pump();

            Check(infiniteToggle.IsChecked == true && infiniteToggle.IsEnabled && !stepper.IsEnabled && !runtimeBadge.IsVisible,
                "Infinite stop restore mismatch");
            Check(ReadPersistedProduceTimes(instancePath) == HifProduceCountLogic.InfiniteValue,
                "Infinite stop must preserve produce_times=∞");
        }
        finally
        {
            host?.Close();
            Instances.RootViewModel.Idle = originalIdle;
            Pump();
            DeleteInstanceFiles(instancePath);
        }
    }

    static void VerifyCrossThreadLastRoundSendOrdering()
    {
        var postMethod = typeof(MaaProcessor).GetMethod(
            "PostHifRoundProgress",
            BindingFlags.Static | BindingFlags.NonPublic)
            ?? throw new Exception("ProduceCountQa: Missing MaaProcessor.PostHifRoundProgress");

        var suffix = Guid.NewGuid().ToString("N")[..8];
        var instanceId = $"qa-produce-race-{suffix}";
        var instancePath = Path.Combine(AppPaths.InstancesDirectory, $"{instanceId}.json");
        var originalIdle = Instances.RootViewModel.Idle;
        Pump();

        Window? host = null;
        try
        {
            Directory.CreateDirectory(AppPaths.InstancesDirectory);
            Instances.RootViewModel.Idle = true;
            Pump();

            using var vm = new TaskQueueViewModel(instanceId);
            vm.IsRunning = false;
            var task = new MaaInterface.MaaInterfaceTask
            {
                Name = "HIF本战",
                Label = "$HIF本战",
                Entry = HifProduceCountLogic.TaskEntry,
                Check = true,
                Option =
                [
                    new MaaInterface.MaaInterfaceSelectOption
                    {
                        Name = HifProduceCountLogic.OptionName,
                        Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "3" }
                    }
                ]
            };
            var dragItem = new DragItemViewModel(task);
            Check(vm.TryApplyTaskEdit([dragItem]), "Cross-thread QA failed to initialize task state");

            var panel = new StackPanel { Width = 440 };
            var generator = new TaskOptionGenerator(vm, () => vm.TrySaveTaskItems());
            generator.GenerateCommonPanelContent(panel, dragItem);
            host = QaHost.Window(panel);
            host.Width = 500;
            host.Height = 420;
            host.Show();
            Pump();

            var stepper = panel.GetLogicalDescendants().OfType<NumericUpDown>()
                .Single(n => n.Name == HifProduceCountControl.StepperName);

            var runId = vm.BeginTaskRun([dragItem]);
            vm.IsRunning = true;
            Instances.RootViewModel.Idle = false;
            vm.MarkTaskRunning(dragItem, runId);
            Pump();

            Check(vm.MarkHifRunCompleted("qa-race-1", 1, 3, 2, false, "win", runId), "Cross-thread QA round 1 failed");
            Check(vm.MarkHifRunCompleted("qa-race-2", 2, 3, 1, false, "win", runId), "Cross-thread QA round 2 failed");
            Pump();
            Check(dragItem.RemainingRunCount == 1 && stepper.Value == 1, "Cross-thread QA expected Remaining=1 before final round");

            using var posted = new ManualResetEventSlim(false);
            var finalProgress = new HifRoundProgressPayload("qa-race-3", 3, 3, 0, false, "win");
            var worker = Task.Run(() =>
            {
                postMethod.Invoke(null, [vm, finalProgress, runId, dragItem]);
                posted.Set();
                vm.MarkTaskSucceeded(dragItem, runId);
                vm.FinalizeTaskRun(runId);
            });

            Check(posted.Wait(TimeSpan.FromSeconds(5)), "Background thread did not post round 3 progress");
            Thread.Sleep(50);

            var deadline = DateTime.UtcNow.AddSeconds(5);
            while (!worker.IsCompleted && DateTime.UtcNow < deadline)
            {
                Dispatcher.UIThread.RunJobs();
                Thread.Sleep(5);
            }
            Check(worker.IsCompleted, "Background finalize worker timed out");
            worker.GetAwaiter().GetResult();

            vm.IsRunning = false;
            Instances.RootViewModel.Idle = true;
            Pump();

            Check(dragItem.CompletedRunCount == 3 && dragItem.RemainingRunCount == 0,
                $"Cross-thread final round lost to finalize: completed={dragItem.CompletedRunCount}, remaining={dragItem.RemainingRunCount}");
            Check(dragItem.RunState == TaskRunState.Succeeded, $"Expected Succeeded, got {dragItem.RunState}");
            Check(stepper.Minimum == 1 && stepper.IsEnabled && stepper.Value == 3,
                $"Cross-thread finalize corrupted stepper: min={stepper.Minimum}, val={stepper.Value}");
            Check(ReadPersistedProduceTimes(instancePath) == "3",
                $"Cross-thread finalize overwrote produce_times to {ReadPersistedProduceTimes(instancePath)}");
        }
        finally
        {
            host?.Close();
            Instances.RootViewModel.Idle = originalIdle;
            Pump();
            DeleteInstanceFiles(instancePath);
        }
    }

    static void VerifyLegacyMigration()
    {
        Check(HifLayout.IsIndependent, "HifLayout.IsIndependent must be true");
        var migrateMethod = typeof(InstanceConfiguration)
            .GetMethod("MigrateLegacyHifTaskState", BindingFlags.Static | BindingFlags.NonPublic)!;

        // 覆盖 index 0..5 -> "1".."6"，index 6 -> "∞"
        for (var idx = 0; idx <= 6; idx++)
        {
            var expected = idx == 6 ? HifProduceCountLogic.InfiniteValue : (idx + 1).ToString();
            var state = BuildLegacyState(
                new MaaInterface.MaaInterfaceSelectOption { Name = HifProduceCountLogic.OptionName, Index = idx },
                new MaaInterface.MaaInterfaceSelectOption { Name = "HIF.角色职业", Index = 2 });

            Check((bool)migrateMethod.Invoke(null, [state])!, $"index={idx} migration returned false");
            var countOpt = state.Tasks.Single().Option!.Single(o => o.Name == HifProduceCountLogic.OptionName);
            Check(countOpt.Index == null && countOpt.SelectedCase == null
                  && countOpt.Data?.GetValueOrDefault(HifProduceCountLogic.FieldName) == expected,
                $"index={idx} migrated to unexpected value: {countOpt.Data?.GetValueOrDefault(HifProduceCountLogic.FieldName)}");
            Check(state.Tasks.Single().Option!.Single(o => o.Name == "HIF.角色职业").Index == 2,
                $"index={idx} migration altered sibling option");
            Check(!(bool)migrateMethod.Invoke(null, [state])!, $"index={idx} migration was not idempotent");
        }

        // index 7 + 同级/嵌套 HIF.手动输入培育次数（含越界与非法值收敛）
        foreach (var (manualVal, expected, nested) in new (string?, string, bool)[]
                 {
                     ("12", "12", false),
                     ("25", "25", true),
                     ("1500", "999", false),
                     ("0", "1", false),
                     ("abc", "1", true)
                 })
        {
            var manualOpt = new MaaInterface.MaaInterfaceSelectOption
            {
                Name = HifProduceCountLogic.LegacyManualOptionName,
                Data = manualVal == null ? null : new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = manualVal }
            };
            var countOpt = new MaaInterface.MaaInterfaceSelectOption
            {
                Name = HifProduceCountLogic.OptionName,
                Index = 7,
                SelectedCase = HifProduceCountLogic.LegacyManualCaseName,
                SubOptions = nested ? [manualOpt] : null
            };
            var state = nested
                ? BuildLegacyState(countOpt)
                : BuildLegacyState(countOpt, manualOpt);

            Check((bool)migrateMethod.Invoke(null, [state])!, $"index=7 manual={manualVal} nested={nested} returned false");
            var taskOpts = state.Tasks.Single().Option!;
            var migratedCount = taskOpts.Single(o => o.Name == HifProduceCountLogic.OptionName);
            Check(migratedCount.Index == null && migratedCount.SelectedCase == null && migratedCount.SubOptions == null
                  && migratedCount.Data?.GetValueOrDefault(HifProduceCountLogic.FieldName) == expected,
                $"index=7 manual={manualVal} expected={expected}, got={migratedCount.Data?.GetValueOrDefault(HifProduceCountLogic.FieldName)}");
            Check(!taskOpts.Any(o => o.Name == HifProduceCountLogic.LegacyManualOptionName),
                $"index=7 manual={manualVal} left legacy manual option");
            Check(!(bool)migrateMethod.Invoke(null, [state])!, $"index=7 manual={manualVal} was not idempotent");
        }

        // 磁盘旧实例全链路：TryReadTaskState -> Reconcile -> TryCommitTaskState -> 重读幂等
        var suffix = Guid.NewGuid().ToString("N")[..8];
        var instanceId = $"qa-legacy-count-{suffix}";
        var instancePath = Path.Combine(AppPaths.InstancesDirectory, $"{instanceId}.json");
        try
        {
            Directory.CreateDirectory(AppPaths.InstancesDirectory);
            var legacyDoc = new JObject
            {
                ["InstanceName"] = "旧版培育次数迁移测试",
                ["CurrentTasks"] = new JArray("HIF培育<|||>ProduceHIF"),
                ["TaskItems"] = new JArray(
                    new JObject
                    {
                        ["name"] = "HIF培育",
                        ["label"] = "$HIF培育",
                        ["entry"] = HifProduceCountLogic.TaskEntry,
                        ["default_check"] = true,
                        ["option"] = new JArray(
                            new JObject
                            {
                                ["name"] = HifProduceCountLogic.OptionName,
                                ["index"] = 7,
                                ["selected_case"] = HifProduceCountLogic.LegacyManualCaseName
                            },
                            new JObject
                            {
                                ["name"] = HifProduceCountLogic.LegacyManualOptionName,
                                ["data"] = new JObject { [HifProduceCountLogic.FieldName] = "12" }
                            },
                            new JObject { ["name"] = "HIF.角色职业", ["index"] = 4 })
                    })
            };
            File.WriteAllText(instancePath, legacyDoc.ToString());

            var config = new InstanceConfiguration(instanceId);
            Check(config.TryReadTaskState(out var migrated, out var readErr), "TryReadTaskState failed: " + readErr);
            var task = migrated.Tasks.Single();
            Check(task.Name == "HIF本战" && task.Check == true, "Legacy task identity/check lost");
            Check(task.Option!.Single(o => o.Name == HifProduceCountLogic.OptionName)
                      .Data?.GetValueOrDefault(HifProduceCountLogic.FieldName) == "12",
                "Disk legacy migration did not preserve produce_times=12");
            Check(!task.Option!.Any(o => o.Name == HifProduceCountLogic.LegacyManualOptionName),
                "Disk legacy migration kept HIF.手动输入培育次数");

            var reconciled = TaskQueueReconciler.Reconcile(
                migrated, MaaProcessor.Interface!, "qa-legacy-count-launch", true,
                AddTaskDialogViewModel.SpecialActionNames);
            Check(reconciled.MissingNames.Count == 0 && reconciled.RemovedNames.Count == 0,
                "Reconcile reported missing/removed tasks after migration");
            Check(config.TryCommitTaskState(reconciled.State, out var commitErr), "TryCommitTaskState failed: " + commitErr);

            var persistedText = File.ReadAllText(instancePath);
            Check(!persistedText.Contains(HifProduceCountLogic.LegacyManualOptionName, StringComparison.Ordinal),
                "Persisted JSON still contains HIF.手动输入培育次数");
            Check(ReadPersistedProduceTimes(instancePath) == "12", "Persisted JSON lost produce_times=12");

            var reloadedConfig = new InstanceConfiguration(instanceId);
            Check(reloadedConfig.TryReadTaskState(out var reloaded, out var reloadErr), "Reload failed: " + reloadErr);
            Check(!(bool)migrateMethod.Invoke(null, [reloaded])!, "Reloaded disk state migration was not idempotent");
        }
        finally
        {
            DeleteInstanceFiles(instancePath);
        }
    }

    static TaskQueueState BuildLegacyState(params MaaInterface.MaaInterfaceSelectOption[] options) =>
        new()
        {
            IsInitialized = true,
            CurrentTasks = ["HIF本战<|||>ProduceHIF"],
            Tasks =
            [
                new MaaInterface.MaaInterfaceTask
                {
                    Name = "HIF本战",
                    Entry = HifProduceCountLogic.TaskEntry,
                    Option = [.. options]
                }
            ]
        };

    static string? ReadPersistedProduceTimes(string instancePath)
    {
        var doc = JObject.Parse(File.ReadAllText(instancePath));
        var hifTask = ((JArray)doc["TaskItems"]!).OfType<JObject>()
            .Single(t => (string?)t["entry"] == HifProduceCountLogic.TaskEntry);
        var countOpt = ((JArray)hifTask["option"]!).OfType<JObject>()
            .Single(o => (string?)o["name"] == HifProduceCountLogic.OptionName);
        return (string?)countOpt["data"]?[HifProduceCountLogic.FieldName];
    }

    static void DeleteInstanceFiles(string instancePath)
    {
        if (File.Exists(instancePath)) File.Delete(instancePath);
        var bak = instancePath + TaskConfigurationWriter.BackupSuffix;
        if (File.Exists(bak)) File.Delete(bak);
    }
}
