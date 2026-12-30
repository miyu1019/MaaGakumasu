using System.Collections;
using System.Globalization;
using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.LogicalTree;
using Avalonia.Themes.Fluent;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Extensions.MaaFW;
using Newtonsoft.Json.Linq;
using Microsoft.Extensions.DependencyInjection;


// 用法：PanelQa <运行目录> --xxx-only 运行一项检查；--modes a,b,c 在同一进程里依次运行多项（省去每项启动 Avalonia 与原生库的开销）。
var root = Path.GetFullPath(args[0]);
var modesIndex = Array.IndexOf(args, "--modes");
var modes = modesIndex >= 0
    ? args[modesIndex + 1].Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
    : [args.Skip(1).Select(a => a.StartsWith("--") && a.EndsWith("-only") ? a[2..^5] : null).FirstOrDefault(a => a != null) ?? "panels"];
var logGuard = AvaloniaLogGuard.Install();
var app = AppBuilder.Configure<Application>().UsePlatformDetect().SetupWithoutStarting();
Application.Current!.Styles.Add(new FluentTheme());
Application.Current.Styles.Add(new SukiUI.SukiTheme());
var services = new ServiceCollection();
if (modes.Contains("build-version") || modes.Contains("strategy-page") || modes.Contains("default-strategy-diff") || modes.Contains("running-strategy-edit") || modes.Contains("legacy-v1-archive") || modes.Contains("history-view") || modes.Contains("task-description") || modes.Contains("produce-count"))
{
    services.AddSingleton<MFAAvalonia.ViewModels.Windows.RootViewModel>();
    services.AddSingleton<MFAAvalonia.ViewModels.Other.InstanceTabBarViewModel>();
}
services.AddSingleton<SukiUI.Toasts.ISukiToastManager, SukiUI.Toasts.SukiToastManager>();
services.AddSingleton<SukiUI.Dialogs.ISukiDialogManager, SukiUI.Dialogs.SukiDialogManager>();
services.AddSingleton<MFAAvalonia.ViewModels.UsersControls.Settings.GuiSettingsUserControlModel>();
var servicesProperty = typeof(MFAAvalonia.App).GetProperty("Services")!;
var provider = services.BuildServiceProvider();
servicesProperty.GetSetMethod(true)!.Invoke(null, [provider]);
typeof(AppPaths).GetProperty("DataRoot")!.GetSetMethod(true)!.Invoke(null, [root]);
typeof(AppPaths).GetField("_initialized", BindingFlags.NonPublic | BindingFlags.Static)!.SetValue(null, true);
foreach (var (name, value) in new[] { ("_configDirectory", "config"), ("_logsDirectory", "logs"), ("_tempDirectory", "temp") })
    typeof(AppPaths).GetField(name, BindingFlags.NonPublic | BindingFlags.Static)!.SetValue(null, Path.Combine(root, value));
Directory.CreateDirectory(Path.Combine(root, "debug"));

var interfaceRead = false;
var nativeChecked = false;
void ReadInterface()
{
    if (interfaceRead) return;
    MaaProcessor.ReadInterface();
    interfaceRead = true;
}
void EnsureNative()
{
    ReadInterface();
    if (nativeChecked) return;
    Directory.CreateDirectory(Path.Combine(AppContext.BaseDirectory, "runtimes", "win-x64", "native", "plugins"));
    var engineVersion = MaaFramework.Binding.Interop.Native.MaaUtility.MaaVersion();
    var expectedEngineVersion = JObject.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "hif-release.json")))["framework_version"]!.Value<string>();
    if (engineVersion.TrimStart('v') != expectedEngineVersion) throw new Exception("Unexpected packaged native engine: " + engineVersion);
    Console.WriteLine("Native MaaFramework version: " + engineVersion);
    nativeChecked = true;
}
void CheckHifTask()
{
    var tasks = MaaProcessor.Interface!.Task!;
    var hifTask = tasks.Single(t => t.Name == "HIF本战");
    var expectedOptions = new[]
    {
        "HIF.培育次数", "HIF.使用体力药", "HIF.使用道具", "HIF.跳过准备阶段",
        "HIF.选拔回忆", "HIF.角色职业", "HIF.HIF战斗出牌优先级配置",
        "HIF.SKIP本战1", "HIF.SKIP本战2", "HIF.本战1再挑战", "HIF.重开分数线",
        "HIF.本战2败退处理"
    };
    var actualOptions = hifTask.Option!.Select(o => o.Name).ToArray();
    if (hifTask.Entry != "ProduceHIF" || !actualOptions.SequenceEqual(expectedOptions))
        throw new Exception("Slimmed HIF task options mismatch: " + string.Join(", ", actualOptions));
    var removedOptions = new[]
    {
        "HIF.培育难度", "HIF.培育偶像", "HIF.跳过选择偶像",
        "HIF.老师活动", "HIF.第1次授业属性", "HIF.第2次授业属性",
        "HIF.HIF优先获取卡配置", "HIF.HIF授业优先换出卡配置", "HIF.HIF饮料配置", "HIF.HIF自定义卡配置",
        "HIF.HIF中场休息回血", "HIF.HIF技能卡定制", "HIF.所持上限页按优先级保留",
        "HIF.HIF Debug", "HIF.手动输入培育次数"
    };
    foreach (var removed in removedOptions)
    {
        if (actualOptions.Contains(removed) || MaaProcessor.Interface!.Option!.ContainsKey(removed))
            throw new Exception("Removed HIF option still exposed: " + removed);
    }
    if (tasks.Any(t => t.Name == "开始培育" || t.Entry == "Produce"))
        throw new Exception("Non-HIF cultivation task was not removed");
    if (tasks.Any(t => t.Name == "支援卡识别" || t.Entry == "SupportCards"))
        throw new Exception("SupportCards task was not removed");
    if (!tasks.Any(t => t.Entry != "ProduceHIF"))
        throw new Exception("Daily tasks were not loaded");
}

foreach (var mode in modes)
{
    var watch = System.Diagnostics.Stopwatch.StartNew();
    logGuard.Clear();
    switch (mode)
    {
        case "build-version": BuildVersionQa.Run(root); break;
        case "priority-share": PriorityShareQa.Run(root); break;
        case "swap-out-options": SwapOutOptionsQa.Run(root); break;
        case "custom-counts": CustomCountsQa.Run(root); break;
        case "drink-limits": DrinkLimitsQa.Run(root); break;
        case "panel-help": PanelHelpQa.Run(root); break;
        case "strategy-page": StrategyPageQa.Run(root); break;
        case "default-strategy-diff": DefaultStrategyDiffQa.Run(root); break;
        case "running-strategy-edit": RunningStrategyEditQa.Run(root); break;
        case "legacy-v1-archive": LegacyV1ArchiveQa.Run(root); break;
        case "hud-failsafe": HudFailSafeQa.Run(root); break;
        case "custom-rules-ui": CustomRulesUiQa.Run(root); break;
        case "cross-lang-vectors": CrossLangVectorsQa.Run(root, args); break;
        case "history-view": HistoryViewQa.Run(root); break;
        case "dashboard-maximize": DashboardMaximizeQa.Run(); break;
        case "keep-alive-page": KeepAlivePageQa.Run(); break;
        case "task-description": TaskDescriptionQa.Run(root); break;
        case "task-list-layout": TaskListLayoutQa.Run(root); break;
        case "produce-count": ReadInterface(); ProduceCountQa.Run(root); break;
        case "instance-layout": ReadInterface(); InstanceLayoutQa.Run(root); break;
        case "full-update-policy": EnsureNative(); FullUpdateQa.Run(); break;
        case "repair": EnsureNative(); RepairQa.Run(root); break;
        case "live-view-off": EnsureNative(); LiveViewOffQa.Run(); break;
        case "live-rotation": EnsureNative(); LiveRotationQa.Run(args); break;
        case "sequences": EnsureNative(); SequenceQa.Run(root); break;
        case "first-run": EnsureNative(); FirstRun(); break;
        case "agent-demand": EnsureNative(); AgentDemand(); break;
        case "agent-cleanup": EnsureNative(); await AgentCleanup(); break;
        case "panels": EnsureNative(); CheckHifTask(); Panels(); break;
        default: throw new Exception("Unknown PanelQa mode: " + mode);
    }
    Avalonia.Threading.Dispatcher.UIThread.RunJobs(Avalonia.Threading.DispatcherPriority.Loaded);
    logGuard.ThrowIfAny(mode);
    // 个别检查（如 repair）会换掉应用的服务容器；换回来，后续检查仍用启动时注册的服务。
    servicesProperty.GetSetMethod(true)!.Invoke(null, [provider]);
    if (modes.Length > 1) Console.WriteLine($"[PanelQa] {mode} passed ({watch.Elapsed.TotalSeconds:0.0}s)");
}
return;

void FirstRun()
{
    var scan = typeof(MaaProcessorManager).GetMethod("ScanAllInstanceFiles", BindingFlags.NonPublic | BindingFlags.Static)!;
    var ids = (Dictionary<string, string?>)scan.Invoke(null, null)!;
    if (!ids.Keys.SequenceEqual(new[] { "hif" })) throw new Exception("First run must contain only the public HIF instance");
    var config = new MFAAvalonia.Configuration.InstanceConfiguration("hif");
    if (config.GetValue("InstanceName", "") != "一键培育") throw new Exception("Unexpected initial instance name");
    var tasks = config.GetValue("TaskItems", new List<MaaInterface.MaaInterfaceTask>());
    if (tasks.Count != 1 || tasks[0].Entry != "ProduceHIF") throw new Exception("Unexpected initial task list");
    var firstRunExpected = JObject.Parse(File.ReadAllText(Path.Combine(root, "extensions/hif/first-run/config/instances/hif.json")));
    var expectedOptionArray = (JArray)firstRunExpected["TaskItems"]![0]!["option"]!;
    var selected = JArray.FromObject(tasks[0].Option!);
    if (expectedOptionArray.Count != 12 || selected.Count != 12)
        throw new Exception($"Expected 12 slimmed first-run HIF options, got expected={expectedOptionArray.Count}, actual={selected.Count}");
    foreach (var option in expectedOptionArray)
    {
        var actual = selected.Single(item => (string?)item["name"] == (string?)option["name"]);
        foreach (var property in ((JObject)option).Properties())
            if (!JToken.DeepEquals(actual[property.Name], property.Value))
                throw new Exception("Initial HIF option differs: " + property.Name);
    }
    // Verify Schema v2 default strategy is installed and no legacy v1 defaults exist.
    var strategyPath = HifLayout.PersonalPath("strategy_v2.json");
    if (!File.Exists(strategyPath)) throw new Exception("Missing initial config/hif/strategy_v2.json");
    var strategyDoc = JObject.Parse(File.ReadAllText(strategyPath));
    if ((int?)strategyDoc["schema_version"] != 2) throw new Exception("Initial strategy_v2.json schema_version != 2");
    var prioIds = (JArray)strategyDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"]!;
    if (prioIds.Count == 0 || prioIds.Any(t => t.Type != JTokenType.Integer))
        throw new Exception("Initial strategy_v2.json 集中 priority_card_ids must be non-empty integers");
    foreach (var legacy in new[] { "cards_priority.json", "hif_drink_profiles.json", "hif_custom_card_selection.json" })
        if (File.Exists(HifLayout.PersonalPath(legacy)))
            throw new Exception("Legacy v1 default must not exist on first run: " + legacy);

    var layout = JObject.Parse(File.ReadAllText(Path.Combine(root, "resource/mfa_layout.json")));
    var grid = new MFAAvalonia.Views.UserControls.Dashboard.DashboardCardGrid { GridId = "TaskQueueView" };
    foreach (var name in new[] { "settings", "task_list", "task_desc", "live_view", "log" })
        grid.Children.Add(new MFAAvalonia.Views.UserControls.Dashboard.DashboardCard { CardId = name });
    var load = grid.GetType().GetMethod("EnsureLayoutsLoaded", BindingFlags.NonPublic | BindingFlags.Instance)!;
    load.Invoke(grid, null);
    foreach (var card in grid.Children.OfType<MFAAvalonia.Views.UserControls.Dashboard.DashboardCard>())
    {
        var cell = layout[card.CardId]!;
        if (card.GridRow != (int)cell["row"]! || card.GridColumn != (int)cell["col"]!
            || card.GridRowSpan != (int)cell["row_span"]! || card.GridColumnSpan != (int)cell["col_span"]!)
            throw new Exception("Initial dashboard layout differs: " + card.CardId);
    }
    Console.WriteLine("First-run native parser passed: one cultivation instance, 12 slimmed HIF options, Schema v2 strategy_v2.json and dashboard layout.");
}

void AgentDemand()
{
    var flags = BindingFlags.NonPublic | BindingFlags.Instance;
    if (typeof(MaaProcessor).GetMethod("RunIndependentHifTaskAsync", flags) != null
        || typeof(MaaProcessor).GetMethod("EnsureTaskAgentAsync", flags) != null
        || typeof(MaaProcessor).GetMethod("StopTaskAgent", flags) != null)
        throw new Exception("Legacy dual-Agent split methods were not removed");
    var startAgentsMethod = typeof(AgentHelper).GetMethod("StartAgentsAsync", BindingFlags.NonPublic | BindingFlags.Static)!;
    var stopAgentMethod = typeof(AgentHelper).GetMethod("StopAgent", BindingFlags.NonPublic | BindingFlags.Static)!;
    var processField = typeof(AgentContext).GetField("Process", flags)!;
    var stoppingField = typeof(AgentContext).GetField("Stopping", flags)!;
    var sessionType = typeof(MaaProcessor).GetField("_agents", flags)!.FieldType;
    var sessionContextsField = sessionType.GetField("_contexts", flags)!;
    var sessionIsReadyProp = sessionType.GetProperty("IsReady")!;
    var sessionTryActivate = sessionType.GetMethod("TryActivate")!;
    var sessionStop = sessionType.GetMethod("Stop")!;
    var stopPredicate = Delegate.CreateDelegate(typeof(Predicate<AgentContext>), stopAgentMethod);
    Predicate<AgentContext> healthyPredicate = ctx =>
        !(bool)stoppingField.GetValue(ctx)! && processField.GetValue(ctx) is not System.Diagnostics.Process { HasExited: true };

    var processor = new MaaProcessor("agent-demand-qa");
    MaaFramework.Binding.MaaResource? resource = null;
    MaaFramework.Binding.MaaTasker? tasker = null;
    void AttachFreshTasker()
    {
        resource = new MaaFramework.Binding.MaaResource();
        tasker = new MaaFramework.Binding.MaaTasker
        {
            Resource = resource, Controller = MaaFramework.Binding.MaaController.Null,
            DisposeOptions = (MaaFramework.Binding.DisposeOptions)0
        };
        processor.SetTasker(tasker);
    }
    List<AgentContext> CurrentContexts() => (List<AgentContext>)sessionContextsField.GetValue(Field(processor, "_agents"))!;
    bool IsAgentReady() => (bool)sessionIsReadyProp.GetValue(Field(processor, "_agents"))!;
    bool StartAgent(CancellationToken token, Action? whileStarting = null)
    {
        if (IsAgentReady()) return true;
        var session = Activator.CreateInstance(sessionType, stopPredicate)!;
        typeof(MaaProcessor).GetField("_agents", flags)!.SetValue(processor, session);
        // Bind fresh session to main tasker so SetTasker(null) cleans it up through MainTaskerSession.
        AttachFreshTasker();
        var startup = (Task)startAgentsMethod.Invoke(null, [tasker!, MaaProcessor.Interface!.Agent!, processor.InstanceConfiguration, processor, session, token])!;
        var deadline = DateTime.UtcNow.AddSeconds(20);
        try
        {
            while (!startup.IsCompleted)
            {
                Avalonia.Threading.Dispatcher.UIThread.RunJobs();
                whileStarting?.Invoke();
                if (DateTime.UtcNow > deadline) throw new Exception("Agent startup check timed out");
                Thread.Sleep(10);
            }
            startup.GetAwaiter().GetResult();
            if (!(bool)sessionTryActivate.Invoke(session, [healthyPredicate])!)
                throw new InvalidOperationException("Agent exited during activation");
            return true;
        }
        catch
        {
            sessionStop.Invoke(session, null);
            processor.SetTasker();
            resource?.Dispose();
            resource = null;
            tasker = null;
            throw;
        }
    }
    void StopAgent()
    {
        processor.SetTasker();
        resource?.Dispose();
        resource = null;
        tasker = null;
    }
    try
    {
        if (CurrentContexts().Count != 0 || IsAgentReady())
            throw new Exception("Idle instance started an Agent");
        using var canceled = new CancellationTokenSource();
        canceled.Cancel();
        try { StartAgent(canceled.Token); throw new Exception("Canceled request started an Agent"); }
        catch (OperationCanceledException) { }
        if (CurrentContexts().Count != 0 || IsAgentReady())
            throw new Exception("Canceled request leaked an Agent");
        if (!StartAgent(CancellationToken.None))
            throw new Exception("Single main Agent failed to start");
        var contexts = CurrentContexts();
        if (contexts.Count != 1 || contexts[0].Config!.ChildArgs!.Contains("--hif-only"))
            throw new Exception("Main tasker did not start exactly one unified Agent");
        var processId = ((System.Diagnostics.Process)processField.GetValue(contexts[0])!).Id;
        if (!StartAgent(CancellationToken.None))
            throw new Exception("Adjacent tasks failed to reuse main Agent");
        if (CurrentContexts().Count != 1 || ((System.Diagnostics.Process)processField.GetValue(CurrentContexts()[0])!).Id != processId)
            throw new Exception("Adjacent tasks restarted the shared main Agent");
        StopAgent();
        if (CurrentContexts().Count != 0 || IsAgentReady())
            throw new Exception("SetTasker cleanup retained an Agent");
        try
        {
            using var remaining = System.Diagnostics.Process.GetProcessById(processId);
            if (!remaining.HasExited) throw new Exception("SetTasker cleanup leaked main Agent process");
        }
        catch (ArgumentException) { }
        var originalAgents = MaaProcessor.Interface!.Agent;
        var failureScript = Path.Combine(root, "temp", "agent-failure.py");
        File.WriteAllText(failureScript, "import os\nfrom pathlib import Path\nPath('temp/failed-agent-pids.txt').open('a').write(str(os.getpid())+'\\n')\nraise SystemExit(7)\n");
        try
        {
            MaaProcessor.Interface.Agent = [new MaaInterface.MaaInterfaceAgent
            {
                ChildExec = MaaProcessor.Interface!.Agent![0].ChildExec, ChildArgs = [failureScript], Timeout = 1
            }];
            try { StartAgent(CancellationToken.None); throw new Exception("Failed startup was accepted"); }
            catch (InvalidOperationException) { }
            if (CurrentContexts().Count != 0 || IsAgentReady())
                throw new Exception("Failed startup retained an Agent");
            foreach (var pid in File.ReadAllLines(Path.Combine(root, "temp", "failed-agent-pids.txt")))
            {
                try
                {
                    using var remaining = System.Diagnostics.Process.GetProcessById(int.Parse(pid));
                    if (!remaining.HasExited) throw new Exception("Failed startup leaked a process");
                }
                catch (ArgumentException) { }
            }
        }
        finally { MaaProcessor.Interface.Agent = originalAgents; }
        var canceledPidFile = Path.Combine(root, "temp", "canceled-agent-pid.txt");
        File.Delete(canceledPidFile);
        File.WriteAllText(failureScript, "import os,time\nfrom pathlib import Path\nPath('temp/canceled-agent-pid.txt').write_text(str(os.getpid()))\ntime.sleep(60)\n");
        try
        {
            MaaProcessor.Interface.Agent = [new MaaInterface.MaaInterfaceAgent
            {
                ChildExec = originalAgents![0].ChildExec, ChildArgs = [failureScript], Timeout = 1
            }];
            using var canceledStartup = new CancellationTokenSource();
            try
            {
                StartAgent(canceledStartup.Token, () =>
                {
                    if (File.Exists(canceledPidFile)) canceledStartup.Cancel();
                });
                throw new Exception("Canceled startup was accepted");
            }
            catch (OperationCanceledException) { }
            if (!File.Exists(canceledPidFile) || CurrentContexts().Count != 0 || IsAgentReady())
                throw new Exception("Startup cancellation was not exercised or retained an Agent");
            try
            {
                using var remaining = System.Diagnostics.Process.GetProcessById(int.Parse(File.ReadAllText(canceledPidFile)));
                if (!remaining.HasExited) throw new Exception("Canceled startup leaked a process");
            }
            catch (ArgumentException) { }
        }
        finally { MaaProcessor.Interface.Agent = originalAgents; }
        if (!StartAgent(CancellationToken.None))
            throw new Exception("Main Agent failed to restart after cleanup");
        contexts = CurrentContexts();
        if (contexts.Count != 1 || ((System.Diagnostics.Process)processField.GetValue(contexts[0])!).Id == processId)
            throw new Exception("Main Agent did not restart with a fresh process");
        Console.WriteLine("Single main Agent lifecycle passed: idle/canceled=0, unified=1, reuse, SetTasker cleanup, startup failure and restart.");
    }
    finally
    {
        StopAgent();
    }
}

async Task AgentCleanup()
{
    // A controller-free native lifecycle test; never connects to or clicks the game.
    var processField = typeof(AgentContext).GetField("Process", BindingFlags.NonPublic | BindingFlags.Instance)!;
    foreach (var alreadyExited in new[] { false, true })
    {
        using var resource = new MaaFramework.Binding.MaaResource();
        using var tasker = new MaaFramework.Binding.MaaTasker
        {
            Resource = resource, Controller = MaaFramework.Binding.MaaController.Null,
            DisposeOptions = (MaaFramework.Binding.DisposeOptions)0
        };
        var client = MaaFramework.Binding.MaaAgentClient.Create(resource);
        client.Tasker = tasker;
        var start = new System.Diagnostics.ProcessStartInfo(Path.Combine(root, "python", OperatingSystem.IsWindows() ? "python.exe" : "bin/python3"))
        {
            WorkingDirectory = root, UseShellExecute = false, CreateNoWindow = true,
            RedirectStandardOutput = true, RedirectStandardError = true
        };
        start.ArgumentList.Add(Path.Combine(root, "tools", "agent_entry.py"));
        start.ArgumentList.Add(client.Id ?? throw new Exception("Missing Agent identifier"));
        using var timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20));
        if (!client.LinkStart(start, timeout.Token)) throw new Exception("Fixture Agent failed to connect");
        var process = client.AgentServerProcess;
        var processId = process.Id;
        var stdout = process.StandardOutput.ReadToEndAsync();
        var stderr = process.StandardError.ReadToEndAsync();
        if (alreadyExited)
        {
            process.Kill(true);
            process.WaitForExit();
        }
        var ctx = new AgentContext { Client = client };
        processField.SetValue(ctx, process);
        AgentHelper.KillAllAgents([ctx]);
        tasker.Dispose(); // Formerly threw InvalidOperationException and replaced the successful result.
        try
        {
            using var remaining = System.Diagnostics.Process.GetProcessById(processId);
            if (!remaining.HasExited) throw new Exception("Agent process leaked");
        }
        catch (ArgumentException) { }
        await Task.WhenAll(stdout, stderr);
        Console.WriteLine($"Agent cleanup passed (already exited: {alreadyExited}); native disposal completed; process exited.");
    }
}

object Field(object instance, string name) => instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;
void Save(object instance) => instance.GetType().GetMethod("SaveCore", BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(instance, null);
void Loaded(object window)
{
    if (!(bool)Field(window, "_loaded")) throw new Exception("Panel failed to load: " + window.GetType().Name + " " + ((TextBlock)Field(window, "_status")).Text);
}
void Snapshot(Control panel)
{
    var content = QaHost.Root(panel);
    content.Measure(new Size(1000, 700));
    content.Arrange(new Rect(0, 0, 1000, 700));
}

void Panels()
{
    var strategyPath = HifStrategyV2Store.StrategyPath;
    var backup = File.ReadAllBytes(strategyPath);
    try
    {
        // 1. 本战流程面板 (HifSchedulePanel)：向后兼容含历史可选字段的 JSON + 不渲染已移除重复/未接线控件 + heal_reserve/drink_reserve 经 UI 控件编辑落盘。
        var legacySeed = JObject.Parse(File.ReadAllText(strategyPath));
        var legacySched = (JObject)legacySeed["professions"]!["集中"]!["schedule"]!;
        legacySched["exam1_retry_threshold"] = 720000;
        legacySched["exam2_fail_policy"] = "retry_then_continue";
        legacySched["recall_swap_mode"] = "manual_first";
        legacySched["use_items"] = new JObject { ["support_point"] = true, ["note"] = true };
        ((JObject)legacySched["custom_shop"]!)["drink_fallback_buy"] = true;
        ((JObject)legacySeed["professions"]!["集中"]!["acquisition"]!)["auto_clear_trouble"] = false;
        File.WriteAllText(strategyPath, legacySeed.ToString());

        var schedule = new HifSchedulePanel("集中");
        Loaded(schedule);
        var initialScheduleCards = ((StackPanel)Field(schedule, "_content")).Children.OfType<Border>().ToList();
        if (initialScheduleCards.Count != 3)
            throw new Exception($"Expected 3 cards in HifSchedulePanel, got {initialScheduleCards.Count}");
        if (schedule.GetLogicalDescendants().OfType<NumericUpDown>().Any(n => n.Name == "exam1_retry_threshold")
            || schedule.GetLogicalDescendants().OfType<ToggleSwitch>().Any(t => (string?)t.Tag is "买饮兜底购买" or "支援点数道具 (support_point)" or "笔记道具 (note)")
            || schedule.GetLogicalDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains("当前休息日") || (t.Text ?? "").Contains("本战与选拔回忆") || (t.Text ?? "").Contains("携带培育道具")))
            throw new Exception("HifSchedulePanel still renders removed duplicate or unwired controls");

        ToggleSwitch FindRevertSwitch(HifSchedulePanel panel, string name, string tag)
        {
            var toggle = panel.GetLogicalDescendants().OfType<ToggleSwitch>().Single(t => t.Name == name);
            if ((string?)toggle.Tag != tag)
                throw new Exception($"Unexpected Tag for {name}: {toggle.Tag}");
            return toggle;
        }

        var schedStore = (HifStrategyV2Store)Field(schedule, "_store");
        var revertUpgrade = FindRevertSwitch(schedule, "revert_random_upgrade", "随机强化事件自动撤回");
        var revertChange = FindRevertSwitch(schedule, "revert_random_change", "随机换卡事件自动撤回");
        if (revertUpgrade.IsChecked != false || revertChange.IsChecked != false
            || schedStore.Schedule("集中").ContainsKey("revert_random_upgrade")
            || schedStore.Schedule("集中").ContainsKey("revert_random_change"))
            throw new Exception("Random revert switches must default off and omit keys from schedule");

        // 独立开启开关 1，不得影响开关 2；再开启开关 2 并保存。
        revertUpgrade.IsChecked = true;
        if (schedStore.Schedule("集中")["revert_random_upgrade"]?.Type != JTokenType.Boolean
            || (bool)schedStore.Schedule("集中")["revert_random_upgrade"]! != true
            || schedStore.Schedule("集中").ContainsKey("revert_random_change"))
            throw new Exception("Toggling revert_random_upgrade on failed or affected revert_random_change");
        revertChange.IsChecked = true;
        if (schedStore.Schedule("集中")["revert_random_change"]?.Type != JTokenType.Boolean
            || (bool)schedStore.Schedule("集中")["revert_random_change"]! != true)
            throw new Exception("Toggling revert_random_change on failed");

        var healInput = schedule.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "heal_reserve");
        var drinkInput = schedule.GetLogicalDescendants().OfType<NumericUpDown>().Single(n => n.Name == "drink_reserve");
        healInput.Value = 150;
        drinkInput.Value = 120;
        schedStore.Schedule("集中")["day3_action"] = "supply";
        schedStore.Schedule("集中")["rest_days"] = new JArray(6);
        Save(schedule);

        var scheduleAgain = new HifSchedulePanel("集中");
        Loaded(scheduleAgain);
        var schedAgainStore = (HifStrategyV2Store)Field(scheduleAgain, "_store");
        var savedShop = (JObject)schedAgainStore.Schedule("集中")["custom_shop"]!;
        var revertUpgradeAgain = FindRevertSwitch(scheduleAgain, "revert_random_upgrade", "随机强化事件自动撤回");
        var revertChangeAgain = FindRevertSwitch(scheduleAgain, "revert_random_change", "随机换卡事件自动撤回");
        if ((string?)schedAgainStore.Schedule("集中")["day3_action"] != "supply"
            || (int?)savedShop["heal_reserve"] != 150
            || (int?)savedShop["drink_reserve"] != 120
            || (bool?)schedAgainStore.Schedule("集中")["revert_random_upgrade"] != true
            || (bool?)schedAgainStore.Schedule("集中")["revert_random_change"] != true
            || revertUpgradeAgain.IsChecked != true
            || revertChangeAgain.IsChecked != true
            || (int?)schedAgainStore.Schedule("集中")["exam1_retry_threshold"] != 720000
            || (string?)schedAgainStore.Schedule("集中")["exam2_fail_policy"] != "retry_then_continue"
            || (string?)schedAgainStore.Schedule("集中")["recall_swap_mode"] != "manual_first"
            || (bool?)schedAgainStore.Schedule("集中")["use_items"]?["support_point"] != true
            || (bool?)savedShop["drink_fallback_buy"] != true
            || (bool?)schedAgainStore.Acquisition("集中")["auto_clear_trouble"] != false)
            throw new Exception("Schedule save/reopen, random revert persistence, or legacy optional field preservation failed");
        // 关闭开关 1（保持开关 2 开启）并保存，验证开关 1 从 schedule 省略而开关 2 独立保留。
        revertUpgradeAgain.IsChecked = false;
        if (schedAgainStore.Schedule("集中").ContainsKey("revert_random_upgrade")
            || (bool?)schedAgainStore.Schedule("集中")["revert_random_change"] != true)
            throw new Exception("Turning off revert_random_upgrade did not remove key or mutated revert_random_change");
        ComboBox FindDay3Combo(HifSchedulePanel panel) => panel.GetLogicalDescendants().OfType<StackPanel>()
            .Single(p => p.Children.OfType<TextBlock>().Any(t => t.Text == "第 3 天行动"))
            .Children.OfType<ComboBox>().Single();
        var day3Box = FindDay3Combo(scheduleAgain);
        day3Box.SelectedIndex = 2; // go_out
        if ((string?)schedAgainStore.Schedule("集中")["day3_action"] != "go_out"
            || !((JArray)schedAgainStore.Schedule("集中")["rest_days"]!).Select(t => (int)t!).SequenceEqual(new[] { 6 }))
            throw new Exception("Selecting go_out in HifSchedulePanel did not sync day3_action / rest_days");
        Save(scheduleAgain);

        var diskAfterPartialOff = (JObject)JObject.Parse(File.ReadAllText(strategyPath))["professions"]!["集中"]!["schedule"]!;
        if (diskAfterPartialOff.ContainsKey("revert_random_upgrade")
            || (bool?)diskAfterPartialOff["revert_random_change"] != true)
            throw new Exception("Disk schedule after turning off revert_random_upgrade should omit it and preserve revert_random_change");

        var scheduleGoOut = new HifSchedulePanel("集中");
        Loaded(scheduleGoOut);
        var goOutStore = (HifStrategyV2Store)Field(scheduleGoOut, "_store");
        var revertUpgradeGoOut = FindRevertSwitch(scheduleGoOut, "revert_random_upgrade", "随机强化事件自动撤回");
        var revertChangeGoOut = FindRevertSwitch(scheduleGoOut, "revert_random_change", "随机换卡事件自动撤回");
        var goOutBox = FindDay3Combo(scheduleGoOut);
        if ((string?)goOutStore.Schedule("集中")["day3_action"] != "go_out"
            || goOutBox.SelectedIndex != 2
            || revertUpgradeGoOut.IsChecked != false
            || revertChangeGoOut.IsChecked != true
            || !((JArray)goOutStore.Schedule("集中")["rest_days"]!).Select(t => (int)t!).SequenceEqual(new[] { 6 }))
            throw new Exception("go_out or partial revert switch save/reopen failed in HifSchedulePanel");
        revertChangeGoOut.IsChecked = false;
        if (goOutStore.Schedule("集中").ContainsKey("revert_random_change"))
            throw new Exception("Turning off revert_random_change did not remove key from schedule");
        goOutBox.SelectedIndex = 0; // rest
        if ((string?)goOutStore.Schedule("集中")["day3_action"] != "rest"
            || !((JArray)goOutStore.Schedule("集中")["rest_days"]!).Select(t => (int)t!).SequenceEqual(new[] { 3, 6 }))
            throw new Exception("Restoring rest in HifSchedulePanel did not restore 3 in rest_days");
        Save(scheduleGoOut);

        var diskAfterBothOff = (JObject)JObject.Parse(File.ReadAllText(strategyPath))["professions"]!["集中"]!["schedule"]!;
        if (diskAfterBothOff.ContainsKey("revert_random_upgrade") || diskAfterBothOff.ContainsKey("revert_random_change"))
            throw new Exception("Disk schedule must omit both random revert keys after both switches are turned off");

        var scheduleRestored = new HifSchedulePanel("集中");
        Loaded(scheduleRestored);
        var restoredSchedStore = (HifStrategyV2Store)Field(scheduleRestored, "_store");
        if ((string?)restoredSchedStore.Schedule("集中")["day3_action"] != "rest"
            || restoredSchedStore.Schedule("集中").ContainsKey("revert_random_upgrade")
            || restoredSchedStore.Schedule("集中").ContainsKey("revert_random_change")
            || FindRevertSwitch(scheduleRestored, "revert_random_upgrade", "随机强化事件自动撤回").IsChecked != false
            || FindRevertSwitch(scheduleRestored, "revert_random_change", "随机换卡事件自动撤回").IsChecked != false
            || !((JArray)restoredSchedStore.Schedule("集中")["rest_days"]!).Select(t => (int)t!).SequenceEqual(new[] { 3, 6 }))
            throw new Exception("Restoring rest or omitting random revert keys failed in HifSchedulePanel");
        Snapshot(scheduleRestored);

        // 2. 出牌优先级面板 (HifPriorityPanel)
        var priority = new HifPriorityPanel("集中");
        Loaded(priority);
        var prioStore = (HifStrategyV2Store)Field(priority, "_store");
        var expectedUnknown = (double)prioStore.Battle("集中")["unknown_priority"]! + 1.0;
        prioStore.Battle("集中")["unknown_priority"] = expectedUnknown;
        Save(priority);
        var reopened = new HifPriorityPanel("集中");
        Loaded(reopened);
        var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
        if (Math.Abs((double)reopenedStore.Battle("集中")["unknown_priority"]! - expectedUnknown) > 1e-6)
            throw new Exception("Priority save/reopen failed");
        if (((JArray)reopenedStore.Battle("集中")["priority_card_ids"]!).Any(t => t.Type != JTokenType.Integer))
            throw new Exception("priority_card_ids must remain integer card_id primary keys");
        Snapshot(reopened);

        // 3 & 4. 优先获取与授业换出整数 card_id 顺序往返
        foreach (var (target, swap, name) in new[] { (HifLibraryTarget.Acquisition, false, "acquisition"), (HifLibraryTarget.SwapOut, true, "swap") })
        {
            var panel = new HifPriorityPanel("集中", swap);
            Loaded(panel);
            var candidate = panel.LibraryCards().First(card => panel.CanAdd(target, card) && !panel.InList(target, card.Id));
            if (!panel.SetInList(target, candidate.Id, true)) throw new Exception($"Failed to add {name} card {candidate.Id}");
            var store = (HifStrategyV2Store)Field(panel, "_store");
            var fieldName = target == HifLibraryTarget.Acquisition ? "preferred_card_ids" : "swap_out_card_ids";
            var expectedIds = ((JArray)store.Acquisition("集中")[fieldName]!).Select(t => (int)t!).ToArray();
            Save(panel);
            var again = new HifPriorityPanel("集中", swap);
            Loaded(again);
            var againStore = (HifStrategyV2Store)Field(again, "_store");
            var actualIds = ((JArray)againStore.Acquisition("集中")[fieldName]!).Select(t => (int)t!).ToArray();
            if (!expectedIds.SequenceEqual(actualIds)) throw new Exception(name + " save/reopen or ordering failed");
            Snapshot(again);
        }

        // 5. 饮料面板 (HifDrinkPanel)
        var drink = new HifDrinkPanel("集中");
        Loaded(drink);
        var drinkStore = (HifStrategyV2Store)Field(drink, "_store");
        drinkStore.Drinks("集中")["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 7 };
        Save(drink);
        var drinkAgain = new HifDrinkPanel("集中");
        Loaded(drinkAgain);
        var drinkAgainStore = (HifStrategyV2Store)Field(drinkAgain, "_store");
        if ((int?)drinkAgainStore.Drinks("集中")["default_timing"]!["turn"] != 7)
            throw new Exception("Drink save/reopen failed");
        if (((JArray)drinkAgainStore.Drinks("集中")["preferred_drink_ids"]!).Any(t => t.Type != JTokenType.Integer))
            throw new Exception("preferred_drink_ids must remain integer drink_id primary keys");
        Snapshot(drinkAgain);

        // 6. 获取与定制面板 (HifCustomCardPanel)
        var custom = new HifCustomCardPanel("集中");
        Loaded(custom);
        custom.SetInList(381, true);
        var customStore = (HifStrategyV2Store)Field(custom, "_store");
        var entry = ((JArray)customStore.Acquisition("集中")["customizations"]!).OfType<JObject>()
            .Single(e => (int)e["card_id"]! == 381);
        entry["options"] = new JObject { ["65"] = 2 };
        Save(custom);
        var customAgain = new HifCustomCardPanel("集中");
        Loaded(customAgain);
        var customAgainStore = (HifStrategyV2Store)Field(customAgain, "_store");
        var restored = ((JArray)customAgainStore.Acquisition("集中")["customizations"]!).OfType<JObject>()
            .Single(e => (int)e["card_id"]! == 381);
        if ((int?)restored["options"]!["65"] != 2) throw new Exception("Customization save/reopen failed");
        Snapshot(customAgain);
        Console.WriteLine("All six Schema v2 strategy panels loaded and passed integer-key save/reopen, including schedule, priority, acquisition/swap ordering, drinks and customization.");
    }
    finally
    {
        File.WriteAllBytes(strategyPath, backup);
    }
}
