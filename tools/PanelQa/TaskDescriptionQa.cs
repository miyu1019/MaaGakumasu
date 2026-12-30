using System.Reflection;
using System.Runtime.CompilerServices;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Data;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Threading;
using Avalonia.VisualTree;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using MFAAvalonia.Views.UserControls;
using MFAAvalonia.Views.UserControls.Dashboard;
using Newtonsoft.Json.Linq;

static class TaskDescriptionQa
{
    public static void Run(string root)
    {
        var settings = new GuiSettingsUserControlModel();
        Application.Current!.Resources["FullScreenGeometry"] = Geometry.Parse("M0,0 L1,1");
        Application.Current.Resources["FullScreenReturnGeometry"] = Geometry.Parse("M0,0 L1,1");
        if (!settings.ShowTaskDescription) throw new Exception("Task description must default to visible");
        var grid = new DashboardCardGrid { Columns = 3, Rows = 2 };
        var log = new DashboardCard { CardId = "log" };
        var description = new DashboardCard { CardId = "task_desc", GridColumn = 1 };
        description.Bind(DashboardCard.IsVisibleProperty, new Binding(nameof(settings.ShowTaskDescription)) { Source = settings });
        grid.Children.Add(log);
        grid.Children.Add(description);
        void Layout()
        {
            Dispatcher.UIThread.RunJobs();
            grid.Measure(new Size(900, 600));
            grid.Arrange(new Rect(0, 0, 900, 600));
        }
        Layout();
        var position = (description.GridColumn, description.GridRow);
        settings.ShowTaskDescription = false;
        Layout();
        if (description.IsVisible) throw new Exception("Disabling task description did not hide the card");
        var hidden = (System.Collections.IDictionary)typeof(DashboardCardGrid)
            .GetField("_hiddenCards", BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(grid)!;
        if (!hidden.Contains(description)) throw new Exception("Hidden task description still occupies dashboard cells");
        var saved = JObject.Parse(File.ReadAllText(Path.Combine(root, "config/config.json")));
        if (saved[ConfigurationKeys.ShowTaskDescription]?.Value<bool>() != false)
            throw new Exception("Task description preference was not saved");
        ConfigurationManager.Current.SetConfig(saved.ToObject<Dictionary<string, object>>()!);
        if (new GuiSettingsUserControlModel().ShowTaskDescription)
            throw new Exception("Task description preference was lost after reload");
        settings.ShowTaskDescription = true;
        Layout();
        if (!description.IsVisible || hidden.Contains(description)
            || position != (description.GridColumn, description.GridRow))
            throw new Exception("Re-enabling task description did not restore its position");
        foreach (var enabled in new[] { false, true })
        {
            log.IsMaximized = true;
            typeof(DashboardCardGrid).GetMethod("ApplyMaximize", BindingFlags.NonPublic | BindingFlags.Instance)!
                .Invoke(grid, [log]);
            settings.ShowTaskDescription = enabled;
            log.IsMaximized = false;
            typeof(DashboardCardGrid).GetMethod("RestoreMaximize", BindingFlags.NonPublic | BindingFlags.Instance)!
                .Invoke(grid, [log]);
            var deadline = DateTime.UtcNow.AddMilliseconds(400);
            while (DateTime.UtcNow < deadline)
            {
                Dispatcher.UIThread.RunJobs();
                Thread.Sleep(5);
            }
            Layout();
            if (description.IsVisible != enabled)
                throw new Exception("Maximize/restore overwrote the task description preference");
        }

        VerifyOptionDescriptionsUseTooltipOnly();
        VerifyHifTaskDisplayLabelCompatibility();
        VerifyLegacyHifTaskKeyMigration();
        Console.WriteLine("Task description: default, live toggle, freed cells, save/reload, restored position, maximize/restore, tooltip-only option descriptions, HIF本战 label & legacy key migration passed.");
    }

    /// <summary>任务设置选项行不再生成内联描述文本或「展开描述/收起描述」按钮，说明统一收敛至标题旁 TooltipBlock 悬浮查看。</summary>
    private static void VerifyOptionDescriptionsUseTooltipOnly()
    {
        var previousInterface = MaaProcessor.Interface;
        var longSwitchDesc = "仅 HIF 路线。以战斗开始时左上角的 9 回合判定为本战1；开启后该场每回合点击 SKIP，不出牌。这是一段超长多行说明文本。\n第二行补充说明。";
        var inputFieldDesc = "分数低于此则再挑战本战 1";
        var inputPatternMsg = "请输入6位以上数字(如700000)";
        var richSelectDesc = "摘要说明\n**加粗强调**与详细提示";
        var strategyLinkDesc = "打开左侧「HIF 策略」页编辑当前职业策略；保存后下次启动任务生效。";

        var mockInterface = new MaaInterface
        {
            Option = new Dictionary<string, MaaInterface.MaaInterfaceOption>
            {
                ["HIF.SKIP本战1"] = new()
                {
                    Name = "HIF.SKIP本战1",
                    Type = "switch",
                    Label = "SKIP本战1",
                    Description = longSwitchDesc,
                    DefaultCases = ["No"],
                    Cases =
                    [
                        new() { Name = "Yes" },
                        new() { Name = "No" }
                    ]
                },
                ["HIF.重开分数线"] = new()
                {
                    Name = "HIF.重开分数线",
                    Type = "input",
                    Label = "\u200b",
                    Inputs =
                    [
                        new()
                        {
                            Name = "rechallenge_threshold",
                            Label = "本战1再挑战分数线",
                            Description = inputFieldDesc,
                            Default = "700000",
                            PipelineType = "int",
                            Verify = @"^\d{6,}$",
                            PatternMsg = inputPatternMsg
                        }
                    ]
                },
                ["HIF.HIF战斗出牌优先级配置"] = new()
                {
                    Name = "HIF.HIF战斗出牌优先级配置",
                    Type = "select",
                    Label = "HIF 策略配置",
                    Description = strategyLinkDesc,
                    DefaultCases = ["打开原生面板"],
                    Cases = [new() { Name = "打开原生面板" }]
                },
                ["HIF.角色职业"] = new()
                {
                    Name = "HIF.角色职业",
                    Type = "select",
                    Label = "角色职业",
                    Description = richSelectDesc,
                    DefaultCases = ["集中"],
                    Cases =
                    [
                        new() { Name = "集中" },
                        new() { Name = "好调" }
                    ]
                }
            }
        };

        var task = new MaaInterface.MaaInterfaceTask
        {
            Name = "HIF本战",
            Label = "$HIF本战",
            Entry = "ProduceHIF",
            Option =
            [
                new() { Name = "HIF.SKIP本战1" },
                new() { Name = "HIF.重开分数线" },
                new() { Name = "HIF.角色职业" },
                new() { Name = "HIF.HIF战斗出牌优先级配置" }
            ]
        };

        var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
        var generator = new TaskOptionGenerator(vm, () => { });
        var panel = new StackPanel { Width = 420 };
        var host = QaHost.Window(panel);
        host.Width = 480;
        host.Height = 600;

        var interfaceField = typeof(MaaProcessor).GetField("<Interface>k__BackingField", BindingFlags.Static | BindingFlags.NonPublic)!;
        try
        {
            interfaceField.SetValue(null, mockInterface);
            generator.GenerateCommonPanelContent(panel, new DragItemViewModel(task));
            host.Show();
            for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs();

            var textBlocks = panel.GetVisualDescendants().OfType<TextBlock>()
                .Select(t => t.Text ?? string.Empty)
                .ToList();
            foreach (var forbidden in new[] { longSwitchDesc, inputFieldDesc, richSelectDesc, "摘要说明", "展开描述", "收起描述" })
            {
                if (textBlocks.Any(t => t.Contains(forbidden, StringComparison.Ordinal)))
                    throw new Exception($"Task option panel still rendered inline description text: {forbidden}");
            }

            var buttons = panel.GetVisualDescendants().OfType<Button>().ToList();
            if (buttons.Any(b => b.Content is string s && (s.Contains("展开描述") || s.Contains("收起描述"))))
                throw new Exception("Task option panel still rendered an expand/collapse description button");

            var tooltips = panel.GetVisualDescendants().OfType<TooltipBlock>()
                .Where(t => t.IsVisible && !string.IsNullOrWhiteSpace(t.TooltipText))
                .Select(t => t.TooltipText)
                .ToList();
            foreach (var expected in new[] { longSwitchDesc, inputFieldDesc, richSelectDesc, strategyLinkDesc })
            {
                if (!tooltips.Contains(expected))
                    throw new Exception($"Missing TooltipBlock hover description for: {expected}");
            }
            if (!textBlocks.Any(t => t == "HIF 策略配置"))
                throw new Exception("HIF.HIF战斗出牌优先级配置 row lost its 「HIF 策略配置」 title");
            if (!buttons.Any(b => b.Content as string == "HIF 策略"))
                throw new Exception("HIF.HIF战斗出牌优先级配置 row missing 「HIF 策略」 button");

            var inputBox = panel.GetVisualDescendants().OfType<TextBox>().Single(t => t.Text == "700000");
            if (ToolTip.GetTip(inputBox) != null)
                throw new Exception("Valid default input should not have a validation error tooltip");
            inputBox.Text = "50000";
            for (var i = 0; i < 2; i++) Dispatcher.UIThread.RunJobs();
            if (inputBox.BorderBrush != Brushes.Red)
                throw new Exception("Invalid input did not turn BorderBrush red");
            if (ToolTip.GetTip(inputBox) as string != inputPatternMsg)
                throw new Exception($"Invalid input did not expose validation tooltip: {ToolTip.GetTip(inputBox)}");
            inputBox.Text = "700000";
            for (var i = 0; i < 2; i++) Dispatcher.UIThread.RunJobs();
            if (ToolTip.GetTip(inputBox) != null)
                throw new Exception("Restoring valid input did not clear validation tooltip");
        }
        finally
        {
            host.Close();
            interfaceField.SetValue(null, previousInterface);
        }
    }

    /// <summary>内部键统一为「HIF本战」时，任务项、添加弹窗、运行汇总与日志均显示「HIF本战」且不泄漏旧键名。</summary>
    private static void VerifyHifTaskDisplayLabelCompatibility()
    {
        var langs = (Dictionary<string, Dictionary<string, string>>)typeof(LanguageHelper)
            .GetField("Langs", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null)!;
        var langKey = LanguageHelper.CurrentLanguage;
        var hadLangDict = langs.TryGetValue(langKey, out var langDict);
        if (!hadLangDict || langDict == null)
        {
            langDict = new Dictionary<string, string>();
            langs[langKey] = langDict;
        }
        var hadEntry = langDict.TryGetValue("HIF本战", out var previousValue);

        try
        {
            langDict["HIF本战"] = "HIF本战";
            var interfaceTask = new MaaInterface.MaaInterfaceTask
            {
                Name = "HIF本战",
                Label = "$HIF本战",
                Entry = "ProduceHIF"
            };

            var drag = new DragItemViewModel(interfaceTask);
            if (drag.InterfaceItem?.Name != "HIF本战")
                throw new Exception($"Internal task key mismatch: {drag.InterfaceItem?.Name}");
            if (drag.Name != "HIF本战")
                throw new Exception($"DragItemViewModel localized display name mismatch: {drag.Name}");

            var addItem = new AddTaskItemViewModel(drag);
            if (addItem.Name != "HIF本战")
                throw new Exception($"AddTaskItemViewModel display name mismatch: {addItem.Name}");

            var vm = (TaskQueueViewModel)RuntimeHelpers.GetUninitializedObject(typeof(TaskQueueViewModel));
            var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
            typeof(MaaProcessor).GetField("<InstanceId>k__BackingField", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(processor, "qa-hif");
            typeof(TaskQueueViewModel).GetField("_processorField", BindingFlags.NonPublic | BindingFlags.Instance)!.SetValue(vm, processor);
            drag.RunId = 42;
            drag.RunState = TaskRunState.Succeeded;
            vm.TaskItemViewModels = [drag];
            var summary = vm.BuildTaskRunSummary(42, isSuccess: true, elapsed: TimeSpan.FromSeconds(5));
            if (summary.SucceededTasks.Count != 1 || summary.SucceededTasks[0].Name != "HIF本战")
                throw new Exception($"BuildTaskRunSummary leaked raw task name: {string.Join(",", summary.SucceededTasks.Select(t => t.Name))}");

            var describeMethod = typeof(TaskQueueViewModel).GetMethod("DescribeSelectedTasks", BindingFlags.NonPublic | BindingFlags.Instance)!;
            drag.IsChecked = true;
            var described = (string)describeMethod.Invoke(vm, null)!;
            if (!described.Contains("HIF本战", StringComparison.Ordinal) || described.Contains("HIF培育", StringComparison.Ordinal))
                throw new Exception($"DescribeSelectedTasks leaked raw task name: {described}");

            var resolveProcessorName = typeof(MaaProcessor).GetMethod("ResolveTaskDisplayName", BindingFlags.NonPublic | BindingFlags.Static)!;
            var resolved = (string)resolveProcessorName.Invoke(null, [drag])!;
            if (resolved != "HIF本战")
                throw new Exception($"MaaProcessor.ResolveTaskDisplayName mismatch: {resolved}");
        }
        finally
        {
            if (hadEntry) langDict["HIF本战"] = previousValue!;
            else langDict.Remove("HIF本战");
            if (!hadLangDict) langs.Remove(langKey);
        }
    }

    /// <summary>
    /// 验证已有用户实例配置中的旧键「HIF培育」在读取时自动无损迁移为「HIF本战」：
    /// 保留勾选状态与全量自定义选项（如职业、分数线 800000、开关），去重 CurrentTasks，并按需一致迁移 DeletedTaskNames。
    /// </summary>
    private static void VerifyLegacyHifTaskKeyMigration()
    {
        if (!HifLayout.IsIndependent)
            throw new Exception("HifLayout.IsIndependent must be true when verifying HIF task key migration");

        var suffix = Guid.NewGuid().ToString("N")[..8];
        var activeId = $"qa-hif-migrate-active-{suffix}";
        var deletedId = $"qa-hif-migrate-deleted-{suffix}";
        var unrelatedId = $"qa-hif-migrate-unrelated-{suffix}";
        var instanceFiles = new[] { activeId, deletedId, unrelatedId }
            .Select(id => Path.Combine(AppPaths.InstancesDirectory, $"{id}.json"))
            .ToArray();

        try
        {
            Directory.CreateDirectory(AppPaths.InstancesDirectory);

            // 场景 1：旧 HIF 实例（含 CurrentTasks 重复键、自定义 800000 分数线、全力职业、SKIP 本战 1 开启、Check=true）
            var activeJson = new JObject
            {
                ["InstanceName"] = "旧版培育迁移测试",
                ["CurrentTasks"] = new JArray("HIF培育<|||>ProduceHIF", "HIF本战<|||>ProduceHIF"),
                ["DeletedTaskNames"] = new JArray(),
                ["MissingTaskSessions"] = new JObject { ["HIF培育"] = "stale-session" },
                ["TaskItems"] = new JArray(
                    new JObject
                    {
                        ["name"] = "HIF培育",
                        ["label"] = "$HIF培育",
                        ["entry"] = "ProduceHIF",
                        ["default_check"] = true,
                        ["doc"] = new JArray("$HIF培育说明"),
                        ["option"] = new JArray(
                            new JObject { ["name"] = "HIF.角色职业", ["index"] = 4 },
                            new JObject { ["name"] = "HIF.SKIP本战1", ["index"] = 0 },
                            new JObject
                            {
                                ["name"] = "HIF.重开分数线",
                                ["index"] = 0,
                                ["data"] = new JObject { ["rechallenge_threshold"] = "800000" }
                            })
                    })
            };
            File.WriteAllText(instanceFiles[0], activeJson.ToString());

            var activeConfig = new InstanceConfiguration(activeId);
            if (!activeConfig.TryReadTaskState(out var migrated, out var readErr))
                throw new Exception($"TryReadTaskState failed on legacy HIF instance: {readErr}");

            if (!migrated.CurrentTasks.SequenceEqual(["HIF本战<|||>ProduceHIF"]))
                throw new Exception($"CurrentTasks did not migrate/deduplicate: {string.Join(", ", migrated.CurrentTasks)}");
            if (migrated.Tasks.Count != 1)
                throw new Exception($"Expected 1 migrated task, got {migrated.Tasks.Count}");
            var task = migrated.Tasks[0];
            if (task.Name != "HIF本战" || task.Label != "$HIF本战" || task.Entry != "ProduceHIF")
                throw new Exception($"Migrated task identity mismatch: name={task.Name}, label={task.Label}, entry={task.Entry}");
            if (task.Check != true)
                throw new Exception($"Migrated task lost Check=true: {task.Check}");
            if (task.Document == null || !task.Document.SequenceEqual(["$HIF本战说明"]))
                throw new Exception($"Migrated task doc mismatch: {string.Join(",", task.Document ?? [])}");
            if (migrated.MissingTaskSessions.ContainsKey("HIF培育") || !migrated.MissingTaskSessions.ContainsKey("HIF本战"))
                throw new Exception("MissingTaskSessions did not migrate HIF培育 -> HIF本战");

            var thresholdOpt = task.Option?.SingleOrDefault(o => o.Name == "HIF.重开分数线");
            if (thresholdOpt?.Data?.GetValueOrDefault("rechallenge_threshold") != "800000")
                throw new Exception($"Migrated task lost rechallenge_threshold=800000: {thresholdOpt?.Data?.GetValueOrDefault("rechallenge_threshold")}");
            if (task.Option?.SingleOrDefault(o => o.Name == "HIF.角色职业")?.Index != 4)
                throw new Exception("Migrated task lost profession index=4");
            if (task.Option?.SingleOrDefault(o => o.Name == "HIF.SKIP本战1")?.Index != 0)
                throw new Exception("Migrated task lost SKIP本战1 index=0");

            // 与新资源目录（Name="HIF本战"）执行完整 Reconcile + TryCommitTaskState + 重读幂等性验证
            var catalogue = new MaaInterface
            {
                Option = new Dictionary<string, MaaInterface.MaaInterfaceOption>
                {
                    ["HIF.角色职业"] = new()
                    {
                        Name = "HIF.角色职业",
                        Type = "select",
                        DefaultCases = ["集中"],
                        Cases = [new() { Name = "好调" }, new() { Name = "集中" }, new() { Name = "好印象" }, new() { Name = "元気" }, new() { Name = "全力" }, new() { Name = "強気" }]
                    },
                    ["HIF.SKIP本战1"] = new()
                    {
                        Name = "HIF.SKIP本战1",
                        Type = "switch",
                        DefaultCases = ["No"],
                        Cases = [new() { Name = "Yes" }, new() { Name = "No" }]
                    },
                    ["HIF.重开分数线"] = new()
                    {
                        Name = "HIF.重开分数线",
                        Type = "input",
                        Inputs = [new() { Name = "rechallenge_threshold", Default = "700000", PipelineType = "int" }]
                    }
                },
                Task =
                [
                    new MaaInterface.MaaInterfaceTask
                    {
                        Name = "HIF本战",
                        Label = "$HIF本战",
                        Entry = "ProduceHIF",
                        Check = false,
                        Document = ["$HIF本战说明"],
                        Option =
                        [
                            new() { Name = "HIF.角色职业" },
                            new() { Name = "HIF.SKIP本战1" },
                            new() { Name = "HIF.重开分数线" }
                        ]
                    }
                ]
            };

            var reconciled = TaskQueueReconciler.Reconcile(
                migrated, catalogue, "qa-hif-migrate-launch", true,
                AddTaskDialogViewModel.SpecialActionNames);
            if (reconciled.MissingNames.Count != 0 || reconciled.RemovedNames.Count != 0)
                throw new Exception($"Reconcile reported missing/removed tasks after migration: missing=[{string.Join(",", reconciled.MissingNames)}], removed=[{string.Join(",", reconciled.RemovedNames)}]");
            var reconciledTask = reconciled.State.Tasks.Single();
            if (reconciledTask.Name != "HIF本战" || reconciledTask.Check != true)
                throw new Exception($"Reconciled task lost identity or Check: name={reconciledTask.Name}, check={reconciledTask.Check}");
            if (reconciledTask.Option?.Single(o => o.Name == "HIF.重开分数线").Data?.GetValueOrDefault("rechallenge_threshold") != "800000")
                throw new Exception("Reconcile lost rechallenge_threshold=800000");
            if (!OptionValues.TryGetCaseIndex(catalogue.Option["HIF.角色职业"], reconciledTask.Option!.Single(o => o.Name == "HIF.角色职业"), out var profIdx, out _) || profIdx != 4)
                throw new Exception($"Reconcile lost profession selection: index={profIdx}");
            if (!OptionValues.TryGetCaseIndex(catalogue.Option["HIF.SKIP本战1"], reconciledTask.Option!.Single(o => o.Name == "HIF.SKIP本战1"), out var skipIdx, out _) || skipIdx != 0)
                throw new Exception($"Reconcile lost SKIP本战1 selection: index={skipIdx}");
            if (!reconciled.State.CurrentTasks.SequenceEqual(["HIF本战<|||>ProduceHIF"]))
                throw new Exception($"Reconciled CurrentTasks mismatch: {string.Join(", ", reconciled.State.CurrentTasks)}");

            if (!activeConfig.TryCommitTaskState(reconciled.State, out var commitErr))
                throw new Exception($"TryCommitTaskState failed after migration: {commitErr}");
            var persistedText = File.ReadAllText(instanceFiles[0]);
            if (persistedText.Contains("HIF培育", StringComparison.Ordinal))
                throw new Exception("Persisted instance config still contains legacy key HIF培育");

            var reloadedConfig = new InstanceConfiguration(activeId);
            if (!reloadedConfig.TryReadTaskState(out var reloaded, out var reloadErr))
                throw new Exception($"Reload after migration commit failed: {reloadErr}");
            if (reloaded.Tasks.Single().Name != "HIF本战" || reloaded.Tasks.Single().Check != true
                || reloaded.Tasks.Single().Option?.Single(o => o.Name == "HIF.重开分数线").Data?.GetValueOrDefault("rechallenge_threshold") != "800000")
                throw new Exception("Reloaded migrated instance lost Check or 800000 threshold");
            var migrateMethod = typeof(InstanceConfiguration).GetMethod("MigrateLegacyHifTaskState", BindingFlags.Static | BindingFlags.NonPublic)!;
            if ((bool)migrateMethod.Invoke(null, [reloaded])!)
                throw new Exception("MigrateLegacyHifTaskState was not idempotent on already-migrated state");

            // 场景 2：日常实例曾删除 HIF培育（CurrentTasks 指向 ProduceHIF 且 DeletedTaskNames 含 HIF培育）→ 同步迁为 HIF本战
            var deletedJson = new JObject
            {
                ["CurrentTasks"] = new JArray("收取活动费<|||>ActivityFee", "HIF培育<|||>ProduceHIF"),
                ["DeletedTaskNames"] = new JArray("HIF培育"),
                ["TaskItems"] = new JArray(new JObject { ["name"] = "收取活动费", ["entry"] = "ActivityFee", ["default_check"] = true })
            };
            File.WriteAllText(instanceFiles[1], deletedJson.ToString());
            if (!new InstanceConfiguration(deletedId).TryReadTaskState(out var deletedState, out var deletedErr))
                throw new Exception($"TryReadTaskState failed on deleted-HIF instance: {deletedErr}");
            if (!deletedState.CurrentTasks.SequenceEqual(["收取活动费<|||>ActivityFee", "HIF本战<|||>ProduceHIF"]))
                throw new Exception($"Deleted-HIF instance CurrentTasks mismatch: {string.Join(", ", deletedState.CurrentTasks)}");
            if (!deletedState.DeletedTaskNames.Contains("HIF本战") || deletedState.DeletedTaskNames.Contains("HIF培育"))
                throw new Exception($"DeletedTaskNames did not migrate HIF培育 -> HIF本战: {string.Join(", ", deletedState.DeletedTaskNames)}");

            // 场景 3：未引用 ProduceHIF 的文件若含 DeletedTaskNames=["HIF培育"]，不得误迁
            var unrelatedJson = new JObject
            {
                ["CurrentTasks"] = new JArray("收取活动费<|||>ActivityFee"),
                ["DeletedTaskNames"] = new JArray("HIF培育"),
                ["TaskItems"] = new JArray(new JObject { ["name"] = "收取活动费", ["entry"] = "ActivityFee", ["default_check"] = true })
            };
            File.WriteAllText(instanceFiles[2], unrelatedJson.ToString());
            if (!new InstanceConfiguration(unrelatedId).TryReadTaskState(out var unrelatedState, out var unrelatedErr))
                throw new Exception($"TryReadTaskState failed on unrelated instance: {unrelatedErr}");
            if (!unrelatedState.DeletedTaskNames.Contains("HIF培育") || unrelatedState.DeletedTaskNames.Contains("HIF本战"))
                throw new Exception($"Unrelated instance without ProduceHIF should not migrate DeletedTaskNames: {string.Join(", ", unrelatedState.DeletedTaskNames)}");
        }
        finally
        {
            foreach (var path in instanceFiles)
            {
                if (File.Exists(path)) File.Delete(path);
                var bak = path + TaskConfigurationWriter.BackupSuffix;
                if (File.Exists(bak)) File.Delete(bak);
            }
        }
    }
}
