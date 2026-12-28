using System.Diagnostics;
using System.Collections.ObjectModel;
using System.Reflection;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Threading;
using MaaFramework.Binding;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.LivePreview;
using MFAAvalonia.ViewModels.Other;
using MFAAvalonia.ViewModels.Pages;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using Microsoft.Extensions.DependencyInjection;
using Newtonsoft.Json.Linq;
using SukiUI.Controls;
using SukiUI.MessageBox;

static class RepairQa
{
    delegate bool SubmitFrameDelegate(ReadOnlySpan<byte> pixels, int width, int height, int channels, int generation);

    static FieldInfo F(object obj, string name) => obj.GetType().GetField(name, BindingFlags.Instance | BindingFlags.NonPublic)!;
    static void Set(object obj, string name, object? value) => F(obj, name).SetValue(obj, value);
    static object? Invoke(object obj, string name, params object?[] args) => obj.GetType().GetMethod(name, BindingFlags.Instance | BindingFlags.NonPublic)!.Invoke(obj, args);
    static void Check(bool condition, string message) { if (!condition) throw new Exception(message); }
    static void Pump(Task task, int timeoutSeconds = 10)
    {
        var deadline = DateTime.UtcNow.AddSeconds(timeoutSeconds);
        while (!task.IsCompleted)
        {
            Dispatcher.UIThread.RunJobs();
            if (DateTime.UtcNow > deadline) throw new Exception("UI test timed out");
            Thread.Sleep(1);
        }
        task.GetAwaiter().GetResult();
    }

    public static void Run(string root)
    {
        var services = new ServiceCollection();
        services.AddSingleton<MFAAvalonia.ViewModels.UsersControls.Settings.GuiSettingsUserControlModel>();
        services.AddSingleton<MFAAvalonia.ViewModels.UsersControls.Settings.GameSettingsUserControlModel>();
        services.AddSingleton<SukiUI.Toasts.ISukiToastManager, SukiUI.Toasts.SukiToastManager>();
        typeof(MFAAvalonia.App).GetProperty("Services")!.GetSetMethod(true)!.Invoke(null, [services.BuildServiceProvider()]);
        Application.Current!.Styles.Add(new SukiUI.SukiTheme());

        using var vm = new TaskQueueViewModel("repair-qa");
        var processor = vm.Processor;
        var loader = new TaskLoader(MaaProcessor.Interface, vm);
        var loadTasksMethod = typeof(TaskLoader).GetMethod("LoadTasks", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var hif = new InstanceConfiguration("hif").GetValue("TaskItems", new List<MaaInterface.MaaInterfaceTask>()).Single();
        var originals = MaaProcessor.Interface!.Task!;
        var state = new TaskQueueState
        {
            Tasks = [hif.Clone()],
            CurrentTasks = [TaskQueueReconciler.HistoryKey(hif)],
            IsInitialized = true,
        };
        TaskQueueReconciler.Result Sync()
        {
            var result = TaskQueueReconciler.Reconcile(state, MaaProcessor.Interface!, "repair-qa-launch", true,
                AddTaskDialogViewModel.SpecialActionNames);
            Check(result.RemovedNames.Count == 0, "Existing HIF was removed");
            state = result.State;
            return result;
        }
        var originalOptions = state.Tasks[0].Clone().Option!;
        Sync();
        Check(state.Tasks.Count == 1 && state.Tasks[0].Entry == "ProduceHIF", "Original tasks were auto-added");
        var definitions = MaaProcessor.Interface!.Option!;
        var synchronizedOptions = state.Tasks[0].Option!;
        foreach (var option in originalOptions)
        {
            var actual = synchronizedOptions.Single(o => o.Name == option.Name);
            var def = definitions[option.Name!];
            if (def.IsCheckbox)
            {
                Check(OptionValues.GetSelectedCases(def, option).SequenceEqual(OptionValues.GetSelectedCases(def, actual)),
                    "HIF saved checkbox option changed: " + option.Name);
            }
            else if (def.IsInput || def.IsHotkey)
            {
                var beforeFields = OptionValues.GetFieldValues(def, option);
                var afterFields = OptionValues.GetFieldValues(def, actual);
                Check(beforeFields.Count == afterFields.Count && beforeFields.All(kv => afterFields.TryGetValue(kv.Key, out var v) && v == kv.Value),
                    "HIF saved input option changed: " + option.Name);
            }
            else
            {
                Check(OptionValues.TryGetCaseIndex(def, option, out var beforeIdx, out _)
                      && OptionValues.TryGetCaseIndex(def, actual, out var afterIdx, out _)
                      && beforeIdx == afterIdx,
                    "HIF saved select option changed: " + option.Name);
            }
        }
        Check(processor.InstanceConfiguration.TryCommitTaskState(state, out var commitError), "Commit task state failed: " + commitError);
        Check(new InstanceConfiguration("repair-qa").TryReadTaskState(out state, out var readError), "Read task state failed: " + readError);
        Sync();
        Check(state.Tasks.Count == 1, "Reload added tasks");
        var extra = originals.First(t => t.Entry != "ProduceHIF");
        state.Tasks.Add(extra.Clone());
        Sync();
        Check(processor.InstanceConfiguration.TryCommitTaskState(state, out commitError), "Commit manual task failed: " + commitError);
        Check(new InstanceConfiguration("repair-qa").GetValue("TaskItems", new List<MaaInterface.MaaInterfaceTask>()).Count == 2, "Manual task did not persist");

        var firstResourceLoad = false; // Resource initialization is separate from task restoration.
        bool InvokeLoadTasks()
        {
            object?[] loadArgs = [originals, null, firstResourceLoad, null];
            var ok = (bool)loadTasksMethod.Invoke(loader, loadArgs)!;
            firstResourceLoad = (bool)loadArgs[2]!;
            Dispatcher.UIThread.RunJobs();
            return ok;
        }
        Check(InvokeLoadTasks(), "Full task load failed");
        Check(vm.TaskItemViewModels.Count(t => t.InterfaceItem != null) == 2, "Full task load changed manually saved list");
        state.Tasks = [hif.Clone()];
        state.KeepEmpty = false;
        Check(processor.InstanceConfiguration.TryCommitTaskState(state, out commitError), "Commit single task failed: " + commitError);
        Check(InvokeLoadTasks(), "Single task reload failed");
        Check(vm.TaskItemViewModels.Count(t => t.InterfaceItem != null) == 1, "Full reload added unselected tasks");
        state.Tasks = [];
        state.KeepEmpty = true;
        Check(processor.InstanceConfiguration.TryCommitTaskState(state, out commitError), "Commit empty list failed: " + commitError);
        Check(InvokeLoadTasks(), "Empty task reload failed");
        Check(!vm.TaskItemViewModels.Any(t => t.InterfaceItem != null), "Empty saved list was repopulated");
        Console.WriteLine("Task synchronization: restart, definition reload, HIF options and manual addition passed.");

        var path = Path.Combine(root, "temp", "atomic-save-qa.json");
        JsonHelper.SaveJson(path, new JObject { ["sequence"] = -1 });
        Parallel.For(0, 40, n =>
        {
            JsonHelper.SaveJson(path, new JObject { ["sequence"] = n, ["payload"] = new string('x', 1000) });
            Check(JsonHelper.LoadJson(path, new JObject(), errorHandle: null)!["sequence"] != null, "Concurrent read observed invalid JSON");
            processor.InstanceConfiguration.SetValue("concurrent-" + n, n + 1);
        });
        var saved = new InstanceConfiguration("repair-qa");
        for (int n = 0; n < 40; n++) Check(saved.GetValue("concurrent-" + n, -1) == n + 1, "Concurrent instance option was lost");
        using (var fileLock = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            File.WriteAllText(path + ".probe", "{}");
            try { File.Move(path + ".probe", path, true); }
            catch (Exception ex) { Console.WriteLine("Locked replace exception: " + ex.GetType().Name); }
            finally { if (File.Exists(path + ".probe")) File.Delete(path + ".probe"); }
            using var writeStarted = new ManualResetEventSlim();
            var delayedSave = Task.Run(() => { writeStarted.Set(); JsonHelper.SaveJson(path, new JObject { ["sequence"] = 99 }); });
            writeStarted.Wait(); Thread.Sleep(150); fileLock.Dispose(); delayedSave.GetAwaiter().GetResult();
        }
        Check((int)JsonHelper.LoadJson(path, new JObject(), errorHandle: null)!["sequence"]! == 99, "Short file lock did not recover");
        var before = File.ReadAllBytes(path);
        if (OperatingSystem.IsWindows())
        {
            using var fileLock = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            JsonHelper.SaveJson(path, new JObject { ["sequence"] = 100 });
        }
        else
        {
            // Unix allows replacing an open file; deny directory writes to exercise a real save failure.
            var directory = Path.GetDirectoryName(path)!;
            var permissions = File.GetUnixFileMode(directory);
            try
            {
                File.SetUnixFileMode(directory, permissions & ~(UnixFileMode.UserWrite | UnixFileMode.GroupWrite | UnixFileMode.OtherWrite));
                JsonHelper.SaveJson(path, new JObject { ["sequence"] = 100 });
            }
            finally { File.SetUnixFileMode(directory, permissions); }
        }
        Check(before.SequenceEqual(File.ReadAllBytes(path)), "Final save failure changed original file");
        Check(!Directory.GetFiles(Path.GetDirectoryName(path)!, "atomic-save-qa.json.*.tmp").Any(), "Temporary file leaked");
        Dispatcher.UIThread.RunJobs();
        Console.WriteLine("Atomic save: concurrent read/write, option preservation and platform-specific save failure passed.");

        using var resource = new MaaResource();
        ConfigurationManager.SetLiveViewEnabled(true);
        vm.EnableLiveView = true;
        var tasker = new MaaTasker { Resource = resource, Controller = MaaController.Null, DisposeOptions = (DisposeOptions)0 };
        processor.SetTasker(tasker);
        Set(processor, "_activeHifTasker", tasker);
        Set(processor, "_hifLastScreenshotTicks", Stopwatch.GetTimestamp());
        Check(!(bool)Invoke(processor, "ShouldScreencapForLiveView")!, "HIF live view can capture");
        Check((bool)typeof(MaaProcessor).GetProperty("UseSeparateScreenshotTasker", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(processor)!, "Independent live view cannot use preview controller");
        Check((bool)Invoke(processor, "HasReusableMainTasker")!, "Rotation can rebuild active main controller");
        Set(processor, "_hifLastScreenshotTicks", Stopwatch.GetTimestamp() - 29 * Stopwatch.Frequency);
        Check(!processor.IsHifScreenshotRecoveryExpired, "A normal action delay was treated as a rotation failure");
        Set(processor, "_hifScreenshotFailureTicks", Stopwatch.GetTimestamp() - 29 * Stopwatch.Frequency);
        Check(!processor.IsHifScreenshotRecoveryExpired, "Rotation grace ended early");
        Set(processor, "_hifScreenshotFailureTicks", Stopwatch.GetTimestamp() - 31 * Stopwatch.Frequency);
        Check(!processor.IsHifScreenshotRecoveryExpired, "A short rotation failure stopped HIF");
        Set(processor, "_hifScreenshotFailureTicks", Stopwatch.GetTimestamp() - 119 * Stopwatch.Frequency);
        Check(!processor.IsHifScreenshotRecoveryExpired, "Rotation grace ended before 120 seconds");
        Set(processor, "_hifScreenshotFailureTicks", Stopwatch.GetTimestamp() - 121 * Stopwatch.Frequency);
        Check(processor.IsHifScreenshotRecoveryExpired, "Rotation grace exceeded 120 seconds");
        object Event(string message, string details)
        {
            var type = typeof(MaaProcessor).GetMethod("HandleCallBack")!.GetParameters()[1].ParameterType;
            var lastType = type.GetConstructors().Single().GetParameters()[2].ParameterType;
            return Activator.CreateInstance(type, message, details, Enum.GetValues(lastType).GetValue(0)!)!;
        }
        Invoke(processor, "HandleHifControllerCallback", null, Event("Controller.Action.Succeeded", "{\"action\":\"screencap\"}"));
        Check(!processor.IsHifScreenshotRecoveryExpired, "Recovered frame did not reset grace");
        Invoke(processor, "HandleHifControllerCallback", null, Event("Controller.Action.Failed", "{\"action\":\"screencap\"}"));
        var firstFailureTicks = (long)F(processor, "_hifScreenshotFailureTicks").GetValue(processor)!;
        Check(firstFailureTicks != 0, "A real failure callback did not start recovery");
        Invoke(processor, "HandleHifControllerCallback", null, Event("Controller.Action.Failed", "{\"action\":\"screencap\"}"));
        Check((long)F(processor, "_hifScreenshotFailureTicks").GetValue(processor)! == firstFailureTicks,
            "Repeated failures extended the recovery deadline");
        Invoke(processor, "HandleHifControllerCallback", null, Event("Controller.Action.Succeeded", "{\"action\":\"screencap\"}"));
        Invoke(processor, "HandleHifControllerCallback", null, Event("Controller.Action.Failed", "{\"action\":\"click\"}"));
        Check((long)F(processor, "_hifScreenshotFailureTicks").GetValue(processor)! == 0,
            "A click failure was treated as screenshot recovery");
        var starting = Event("Node.Recognition.Starting", "{\"name\":\"qa\",\"reco_id\":987654321,\"focus\":null}");
        typeof(MaaProcessor).GetMethod("HandleCallBack")!.Invoke(processor, [null, starting]);

        var contentResolverType = typeof(FocusHandler).Assembly.GetType("MFAAvalonia.Helper.ContentResolver")!;
        var resolveAsync = contentResolverType.GetMethod("ResolveAsync", BindingFlags.Static | BindingFlags.NonPublic)!;
        var missingFileLogged = false;
        Func<string, Task<string>> noFetch = _ => Task.FromResult(string.Empty);
        Action<string> onMissing = _ => missingFileLogged = true;
        var resolved = ((Task<string>)resolveAsync.Invoke(null, ["[color=#fff]消息[/color]", root, noFetch, onMissing])!).GetAwaiter().GetResult();
        Check(!missingFileLogged && resolved == "[color=#fff]消息[/color]", "Color markup treated as a path");

        // Verify FocusHandler / SukiMessageBox modal cancellation closes blocking dialogs on Stop.
        CheckModalCancellation(processor, vm);
        Console.WriteLine("Live view: independent preview enabled; main controller retained; 120-second main recovery, callback and modal cancel passed.");

        var submitMethod = typeof(LiveFrameStream).GetMethod("Submit", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var presentMethod = typeof(LiveFrameStream).GetMethod("Present", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var generationProp = typeof(LiveFrameStream).GetProperty("Generation", BindingFlags.Instance | BindingFlags.NonPublic)!;
        var submitFrame = (SubmitFrameDelegate)Delegate.CreateDelegate(typeof(SubmitFrameDelegate), vm.LiveFrames, submitMethod);
        foreach (var size in new[] { (720, 1280), (1280, 720), (720, 1280) })
        {
            var pixels = new byte[size.Item1 * size.Item2 * 3];
            Array.Fill(pixels, (byte)128);
            var gen = (int)generationProp.GetValue(vm.LiveFrames)!;
            Check(submitFrame(pixels, size.Item1, size.Item2, 3, gen), "Cannot submit rotation frame");
            presentMethod.Invoke(vm.LiveFrames, null);
            Dispatcher.UIThread.RunJobs();
            Check(vm.LiveViewImage?.PixelSize == new PixelSize(size.Item1, size.Item2), "Rotation frame has stale dimensions");
        }
        Invoke(vm, "ClearLiveViewFrame");
        Dispatcher.UIThread.RunJobs();
        Check(vm.LiveViewImage == null, "Cleared frame retained old image");

        processor.StopHifForScreenshotTimeout();
        Check((int)F(processor, "_hifScreenshotRecoveryFailed").GetValue(processor)! == 0, "Recovered screenshot was stopped");
        Set(processor, "_hifScreenshotFailureTicks", Stopwatch.GetTimestamp() - 121 * Stopwatch.Frequency);
        processor.StopHifForScreenshotTimeout();
        processor.StopHifForScreenshotTimeout();
        Check((int)F(processor, "_hifScreenshotRecoveryFailed").GetValue(processor)! == 1, "Timeout did not stop HIF");
        Set(processor, "_activeHifTasker", null);
        Set(processor, "_hifScreenshotFailureTicks", 0L);
        Set(processor, "_hifScreenshotRecoveryFailed", 0);

        Check(HifLayout.IsIndependent, "Single-layer HIF layout was not detected");
        Check(HifLayout.ImageRoot.EndsWith(Path.Combine("resource", "base", "image"), StringComparison.OrdinalIgnoreCase)
            && !HifLayout.ImageRoot.Contains(Path.Combine("extensions", "hif", "resource"), StringComparison.OrdinalIgnoreCase),
            "HifLayout.ImageRoot still points to legacy extensions/hif/resource: " + HifLayout.ImageRoot);
        Check(typeof(HifLayout).GetMethod("ResourcePaths", BindingFlags.Public | BindingFlags.NonPublic | BindingFlags.Static) == null,
            "Legacy HifLayout.ResourcePaths was not removed");
        var hifRun = (Task<MaaJobStatus>)Invoke(processor, "TryRunTasksAsync", tasker, "ProduceHIF", "{}", CancellationToken.None, null)!;
        Pump(hifRun);
        Check(!processor.IsHifRunning && (long)F(processor, "_hifScreenshotFailureTicks").GetValue(processor)! == 0
            && (int)F(processor, "_hifScreenshotRecoveryFailed").GetValue(processor)! == 0,
            "Main-tasker HIF watchdog did not clean up after task completion");
        processor.SetTasker();
        ConfigurationManager.SetLiveViewEnabled(false);
        Console.WriteLine("Rotation: portrait/landscape/portrait buffers, expired image clearing, bounded stop and main-tasker watchdog cleanup passed.");
    }

    static void CheckModalCancellation(MaaProcessor processor, TaskQueueViewModel vm)
    {
        var owner = new Window { Width = 240, Height = 160, ShowInTaskbar = false };
        owner.Show();
        try
        {
            Dispatcher.UIThread.RunJobs();
            using var preCanceled = new CancellationTokenSource();
            preCanceled.Cancel();
            var immediate = SukiMessageBox.ShowDialog(owner, new SukiMessageBoxHost
            {
                Content = "pre-canceled modal",
                ActionButtonsPreset = SukiMessageBoxButtons.OK,
            }, new SukiMessageBoxOptions { Title = "QA", UseNativeWindow = true }, preCanceled.Token);
            Check(immediate.IsCompletedSuccessfully && immediate.Result == null, "Pre-canceled modal did not return immediately");

            using var liveCancel = new CancellationTokenSource();
            var dialogTask = SukiMessageBox.ShowDialog(owner, new SukiMessageBoxHost
            {
                Content = "live-canceled modal",
                ActionButtonsPreset = SukiMessageBoxButtons.OK,
            }, new SukiMessageBoxOptions { Title = "QA", UseNativeWindow = true }, liveCancel.Token);
            var cancelTimer = Task.Run(async () =>
            {
                await Task.Delay(80);
                liveCancel.Cancel();
            });
            Pump(dialogTask, timeoutSeconds: 5);
            cancelTimer.GetAwaiter().GetResult();
            Check(dialogTask.Result == null, "Canceled modal did not return null");

            // Also verify FocusHandler modal channel exits immediately when processor CTS is canceled.
            using var canceledRun = new CancellationTokenSource();
            canceledRun.Cancel();
            typeof(MaaProcessor).GetProperty(nameof(MaaProcessor.CancellationTokenSource))!
                .GetSetMethod(true)!.Invoke(processor, [canceledRun]);
            var handler = new FocusHandler(new AutoInitDictionary(), vm);
            var display = typeof(FocusHandler).GetMethod("DispatchToChannels", BindingFlags.Instance | BindingFlags.NonPublic)!;
            display.Invoke(handler, ["qa-modal", new List<string> { "modal" }]);
            Check(!(bool)F(processor, "_isWaitingForModal").GetValue(processor)!, "Pre-canceled FocusHandler modal left waiting flag set");
        }
        finally
        {
            owner.Close();
            Dispatcher.UIThread.RunJobs();
        }
    }
}
