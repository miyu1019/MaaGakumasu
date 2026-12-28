using System.Collections;
using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media.Imaging;
using Avalonia.Themes.Fluent;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.Windows;
using MFAAvalonia.Extensions.MaaFW;
using Newtonsoft.Json.Linq;
using Microsoft.Extensions.DependencyInjection;


// 用法：PanelQa <运行目录> --xxx-only 运行一项检查；--modes a,b,c 在同一进程里依次运行多项（省去每项启动 Avalonia 与原生库的开销）。
var root = Path.GetFullPath(args[0]);
var modesIndex = Array.IndexOf(args, "--modes");
var modes = modesIndex >= 0
    ? args[modesIndex + 1].Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries)
    : [args.Skip(1).Select(a => a.StartsWith("--") && a.EndsWith("-only") ? a[2..^5] : null).FirstOrDefault(a => a != null) ?? "panels"];
var app = AppBuilder.Configure<Application>().UsePlatformDetect().SetupWithoutStarting();
Application.Current!.Styles.Add(new FluentTheme());
Application.Current.Styles.Add(new SukiUI.SukiTheme());
var services = new ServiceCollection();
if (modes.Contains("build-version") || modes.Contains("strategy-page"))
    services.AddSingleton<MFAAvalonia.ViewModels.Windows.RootViewModel>();
if (modes.Contains("strategy-page"))
    services.AddSingleton<MFAAvalonia.ViewModels.Other.InstanceTabBarViewModel>();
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
    var hifTask = tasks.Single(t => t.Name == "HIF培育");
    if (hifTask.Entry != "ProduceHIF" || hifTask.Option!.Any(o => o.Name == "HIF.培育难度" || o.Name == "HIF.培育偶像" || o.Name == "HIF.跳过选择偶像"))
        throw new Exception("Native task import failed");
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
    switch (mode)
    {
        case "build-version": BuildVersionQa.Run(root); break;
        case "priority-share": PriorityShareQa.Run(root); break;
        case "swap-out-options": SwapOutOptionsQa.Run(root); break;
        case "custom-counts": CustomCountsQa.Run(root); break;
        case "drink-limits": DrinkLimitsQa.Run(root); break;
        case "panel-help": PanelHelpQa.Run(root); break;
        case "strategy-page": StrategyPageQa.Run(root); break;
        case "dashboard-maximize": DashboardMaximizeQa.Run(); break;
        case "keep-alive-page": KeepAlivePageQa.Run(); break;
        case "task-description": TaskDescriptionQa.Run(root); break;
        case "task-list-layout": TaskListLayoutQa.Run(root); break;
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
    var selected = JArray.FromObject(tasks[0].Option!);
    foreach (var option in (JArray)firstRunExpected["TaskItems"]![0]!["option"]!)
    {
        var actual = selected.Single(item => (string?)item["name"] == (string?)option["name"]);
        foreach (var property in ((JObject)option).Properties())
            if (!JToken.DeepEquals(actual[property.Name], property.Value))
                throw new Exception("Initial HIF option differs: " + property.Name);
    }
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
    Console.WriteLine("First-run native parser passed: one cultivation instance, only HIF, saved options and dashboard layout.");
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
void Save(object instance, string method) => instance.GetType().GetMethod(method, BindingFlags.NonPublic | BindingFlags.Instance)!.Invoke(instance, null);
void Loaded(object window)
{
    if (!(bool)Field(window, "_loaded")) throw new Exception("Panel failed to load: " + window.GetType().Name + " " + ((TextBlock)Field(window, "_status")).Text);
}
void Snapshot(Control panel, string name)
{
    var content = QaHost.Root(panel);
    content.Measure(new Size(1000, 700));
    content.Arrange(new Rect(0, 0, 1000, 700));
    // Constructors and disk round trips are asserted here; visual layout is unchanged.
}

void Panels()
{
    var priority = new HifPriorityPanel("集中");
    Loaded(priority);
    var unknown = (IDictionary)Field(priority, "_unknownPriorities");
    var expected = (decimal)unknown["集中"]! + 1;
    unknown["集中"] = expected;
    ((HashSet<string>)Field(priority, "_changedProfessions")).Add("集中");
    Save(priority, "SaveConfig");
    var reopened = new HifPriorityPanel("集中");
    Loaded(reopened);
    if ((decimal)((IDictionary)Field(reopened, "_unknownPriorities"))["集中"]! != expected)
        throw new Exception("Priority save/reopen failed");
    Snapshot(reopened, "priority");
    foreach (var (target, swap, name) in new[] { (true, false, "target"), (false, true, "swap") })
    {
        var window = new HifPriorityPanel("集中", swap);
        Loaded(window);
        var field = target ? "_targetProfiles" : "_swapOutProfiles";
        var selected = (List<JObject>)((IDictionary)Field(window, field))["集中"]!;
        var catalog = (JArray)Field(window, "_targetCatalog");
        var candidate = catalog.OfType<JObject>().First(card => selected.All(item => (string?)item["name"] != (string?)card["name"]));
        selected.Insert(0, (JObject)candidate.DeepClone());
        var expectedNames = selected.Select(card => (string?)card["name"]).ToArray();
        Save(window, "SaveConfig");
        var again = new HifPriorityPanel("集中", swap);
        Loaded(again);
        var actualNames = ((List<JObject>)((IDictionary)Field(again, field))["集中"]!).Select(card => (string?)card["name"]).ToArray();
        if (!expectedNames.SequenceEqual(actualNames)) throw new Exception(name + " save/reopen or ordering failed");
        Snapshot(again, name);
    }

    var drink = new HifDrinkPanel("集中");
    Loaded(drink);
    ((IDictionary)Field(drink, "_defaultTimings"))["集中"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 7 };
    Save(drink, "Save");
    var drinkAgain = new HifDrinkPanel("集中");
    Loaded(drinkAgain);
    if ((int?)((JObject)((IDictionary)Field(drinkAgain, "_defaultTimings"))["集中"]!)["turn"] != 7)
        throw new Exception("Drink save/reopen failed");
    Snapshot(drinkAgain, "drinks");

    var custom = new HifCustomCardPanel("集中");
    Loaded(custom);
    ((IDictionary)((IDictionary)Field(custom, "_profiles"))["集中"]!)[381] = new Dictionary<int, decimal> { [65] = 2 };
    Save(custom, "Save");
    var customAgain = new HifCustomCardPanel("集中");
    Loaded(customAgain);
    var cards = (IDictionary)((IDictionary)Field(customAgain, "_profiles"))["集中"]!;
    if (((Dictionary<int, decimal>)cards[381]!)[65] != 2) throw new Exception("Customization save/reopen failed");
    Snapshot(customAgain, "customization");
    Console.WriteLine("All five panels loaded and passed save/reopen, including target/swap ordering.");
}
