using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.ViewModels.Other;
using Newtonsoft.Json;
using System.Reflection;

static class FullUpdateQa
{
    public static void Run()
    {
        CheckUpdateConfirmation();
        CheckRequestFeedback();
        CheckLocalizedMessagesAndProgress();
        var check = typeof(HifUpdateService).GetMethod("ShouldCheckAutomatically", BindingFlags.Static | BindingFlags.NonPublic)!;
        var now = DateTime.UtcNow;
        bool Should(bool enabled, bool install, double hours) => (bool)check.Invoke(null, [enabled, install, now, now.AddHours(-hours)])!;
        if (Should(false, false, 100) || Should(true, false, 5.99) || !Should(true, false, 6) || !Should(false, true, 6))
            throw new Exception("Automatic check switches or interval incorrect");
        _ = MaaProcessorManager.Instance;
        var first = new MaaProcessor("update-first");
        var second = new MaaProcessor("update-background");
        MaaProcessor.Processors.Clear();
        MaaProcessor.Processors.Add(first);
        MaaProcessor.Processors.Add(second);
        if (!HifUpdateService.AllInstancesIdle()) throw new Exception("Empty instances must be idle");
        second.TaskQueue.Enqueue(new MFATask { Name = "background queue" });
        if (HifUpdateService.AllInstancesIdle()) throw new Exception("Background queued task was ignored");
        second.TaskQueue.Clear();
        var gate = (TaskRunGate)typeof(MaaProcessor).GetField("_taskRunGate", BindingFlags.Instance | BindingFlags.NonPublic)!.GetValue(second)!;
        if (!gate.TryBegin(out var runId)) throw new Exception("Failed to acquire task run gate");
        if (HifUpdateService.AllInstancesIdle()) throw new Exception("Executing task with empty queue was ignored");
        gate.TryEnd(runId);
        using (var resource = new MaaFramework.Binding.MaaResource())
        using (var tasker = new MaaFramework.Binding.MaaTasker { Resource = resource, Controller = MaaFramework.Binding.MaaController.Null, DisposeOptions = (MaaFramework.Binding.DisposeOptions)0 })
        {
            var hifTasker = typeof(MaaProcessor).GetField("_activeHifTasker", BindingFlags.Instance | BindingFlags.NonPublic)!;
            hifTasker.SetValue(second, tasker);
            if (HifUpdateService.AllInstancesIdle()) throw new Exception("Active HIF task on main tasker was ignored");
            hifTasker.SetValue(second, null);
        }
        var manifest = (string[])typeof(MFAAvalonia.App).GetField("WindowsMaaNativeLibraryManifest", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null)!;
        if (!manifest.Contains("webgpu_dawn_maa.dll")) throw new Exception("WindowsMaaNativeLibraryManifest missing webgpu_dawn_maa.dll");
        var verifyFramework = typeof(HifUpdateService).GetMethod("VerifyPackagedFrameworkVersion", BindingFlags.Static | BindingFlags.NonPublic)!;
        var release = Newtonsoft.Json.Linq.JObject.Parse(File.ReadAllText(Path.Combine(AppContext.BaseDirectory, "hif-release.json")));
        verifyFramework.Invoke(null, [release]);
        foreach (var bad in new[] { new Newtonsoft.Json.Linq.JObject { ["framework_version"] = "0.0.0" }, new Newtonsoft.Json.Linq.JObject() })
        {
            try
            {
                verifyFramework.Invoke(null, [bad]);
                throw new Exception("Mismatched or missing MaaFramework version passed startup verification");
            }
            catch (TargetInvocationException ex) when (ex.InnerException is IOException) { }
        }
        typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsCommitting))!.GetSetMethod(true)!.Invoke(null, [true]);
        var begin = typeof(MaaProcessor).GetMethod("TryBeginTaskRun", BindingFlags.Instance | BindingFlags.NonPublic)!;
        object?[] beginArgs = [0L];
        if ((bool)begin.Invoke(second, beginArgs)!) throw new Exception("A new task crossed the installation barrier");
        var lockedFile = Path.Combine(AppPaths.ConfigDirectory, "save-failure-qa.json");
        File.WriteAllText(lockedFile, "{\"old\":true}");
        using (var locked = File.Open(lockedFile, FileMode.Open, FileAccess.Read, FileShare.Read))
        {
            try { JsonHelper.SaveJson(lockedFile, new { changed = true }); throw new Exception("Save failure did not abort installation"); }
            catch (Exception error) when (error is IOException or UnauthorizedAccessException) { }
        }
        if (File.ReadAllText(lockedFile) != "{\"old\":true}") throw new Exception("Failed save changed the original file");
        typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsCommitting))!.GetSetMethod(true)!.Invoke(null, [false]);
        var definition = JsonConvert.DeserializeObject<MaaInterface>("""
            {"option":{"old":{"cases":[{"name":"off"},{"name":"on"}],"default_case":"off"},
                        "new":{"cases":[{"name":"off"},{"name":"on"}],"default_case":"on"}}}
            """)!;
        var old = new DragItemViewModel(new MaaInterface.MaaInterfaceTask { Name = "task", Entry = "entry",
            Option = [new() { Name = "old", Index = 1 }, new() { Name = "removed", Index = 0 }] });
        var updated = new MaaInterface.MaaInterfaceTask { Name = "task", Entry = "entry",
            Option = [new() { Name = "old" }, new() { Name = "new" }] };
        var merged = TaskQueueReconciler.MergeDefinition(old.InterfaceItem, updated, definition);
        var options = merged.Option!;
        var oldOk = OptionValues.TryGetCaseIndex(definition.Option!["old"], options.Single(o => o.Name == "old"), out var oldIdx, out _);
        var newOk = OptionValues.TryGetCaseIndex(definition.Option!["new"], options.Single(o => o.Name == "new"), out var newIdx, out _);
        if (options.Count != 2 || !oldOk || oldIdx != 1 || !newOk || newIdx != 1)
            throw new Exception("Task update failed to preserve choice and initialize the new default");
        Console.WriteLine("Native full-update policy passed: switches/6-hour interval, background queues, active tasks, start barrier, save failure, new option defaults.");
    }

    private static void CheckRequestFeedback()
    {
        var entry = Path.Combine(AppPaths.DataRoot, "tools", "hif_app.py");
        var original = File.ReadAllBytes(entry);
        SukiUI.Toasts.ISukiToast? lastToast = null;
        Instances.ToastManager.OnToastQueued += (_, e) => lastToast = e.Toast;
        void Complete(Task task)
        {
            var end = DateTime.UtcNow.AddSeconds(10);
            while (!task.IsCompleted && DateTime.UtcNow < end)
            {
                Avalonia.Threading.Dispatcher.UIThread.RunJobs();
                Thread.Sleep(10);
            }
            if (!task.IsCompleted) throw new Exception("Manual check did not complete");
            task.GetAwaiter().GetResult();
            Avalonia.Threading.Dispatcher.UIThread.RunJobs();
        }
        try
        {
            File.WriteAllText(entry, "import time\ntime.sleep(.3)\nprint('{\"installed\":\"v261009.1\",\"latest\":\"v261009.1\",\"update_available\":false}')\n");
            var success = HifUpdateService.CheckAsync();
            if (!HifUpdateService.IsChecking || !HifUpdateService.Status.Contains("正在检查")) throw new Exception("Manual check has no immediate feedback");
            Complete(success);
            if (HifUpdateService.IsChecking || lastToast?.Title != "HIF 版本检查" || !HifUpdateService.Status.Contains("无更新"))
                throw new Exception("Manual check lost the no-update result");
            typeof(HifUpdateService).GetField("_lastCheck", BindingFlags.NonPublic | BindingFlags.Static)!.SetValue(null, DateTime.MinValue);
            var automatic = HifUpdateService.CheckAsync(true);
            var joined = HifUpdateService.CheckAsync();
            Complete(automatic);
            Complete(joined);
            if (HifUpdateService.IsChecking || !HifUpdateService.Status.Contains("无更新")) throw new Exception("Manual check was ignored during an automatic check");
            File.WriteAllText(entry, "import sys\nprint('network unavailable',file=sys.stderr)\nsys.exit(1)\n");
            Complete(HifUpdateService.CheckAsync());
            if (HifUpdateService.IsChecking || lastToast?.Title != "HIF 检查更新失败" || !HifUpdateService.Status.Contains("network unavailable"))
                throw new Exception("Manual failure was silent or left checking locked");
            if (lastToast.DismissTimeout > TimeSpan.FromSeconds(10)) throw new Exception("Check feedback has an excessive toast duration");
            Console.WriteLine("Manual check feedback passed: checking state, no-update toast, failure toast and busy reset.");
        }
        finally { File.WriteAllBytes(entry, original); }
    }

    private static void CheckUpdateConfirmation()
    {
        var handle = typeof(HifUpdateService).GetMethod("HandleCheckResult", BindingFlags.Static | BindingFlags.NonPublic)!;
        SukiUI.Dialogs.ISukiDialog? shown = null;
        int count = 0;
        Instances.DialogManager.OnDialogShown += (_, e) => { shown = e.Dialog; count++; };
        ConfigurationManager.Current.SetValue(ConfigurationKeys.EnableAutoUpdateResource, false);
        var data = Newtonsoft.Json.Linq.JObject.Parse("""
            {"installed":"v261009.1","latest":"v261009.2","update_available":true,"release_notes":"## 更新说明\n- 保留个人策略"}
            """);
        foreach (var automatic in new[] { false, true })
        {
            handle.Invoke(null, [data, automatic]);
            Avalonia.Threading.Dispatcher.UIThread.RunJobs();
            if (shown?.Content is not Avalonia.Controls.StackPanel panel) throw new Exception("Update confirmation was not shown");
            var versions = ((Avalonia.Controls.TextBlock)panel.Children[0]).Text!;
            if (!versions.Contains("v261009.1") || !versions.Contains("v261009.2")) throw new Exception("Confirmation lost version numbers");
            var notes = panel.Children[1].GetType().GetProperty("Markdown")!.GetValue(panel.Children[1]) as string;
            if (notes != (string?)data["release_notes"]) throw new Exception("Release notes were not shown");
            var prompt = ((Avalonia.Controls.TextBlock)panel.Children[2]).Text!;
            if (!prompt.Contains("自动重启")) throw new Exception("Update confirmation did not mention automatic restart: " + prompt);
            if (typeof(HifUpdateService).GetField("_cancellation", BindingFlags.Static | BindingFlags.NonPublic)!.GetValue(null) != null)
                throw new Exception("Download started before confirmation");
            ((Avalonia.Controls.Button)shown.ActionButtons[0]).RaiseEvent(new Avalonia.Interactivity.RoutedEventArgs(Avalonia.Controls.Button.ClickEvent));
            Avalonia.Threading.Dispatcher.UIThread.RunJobs();
            if (!HifUpdateService.Status.Contains("已取消")) throw new Exception("Cancel did not preserve the current version");
        }
        data["update_available"] = false;
        handle.Invoke(null, [data, false]);
        Avalonia.Threading.Dispatcher.UIThread.RunJobs();
        if (count != 2 || !HifUpdateService.Status.Contains("无更新")) throw new Exception("No-update result incorrectly opened a confirmation");
        Console.WriteLine("Update confirmation passed: manual and automatic checks show versions/notes, no download before confirmation, cancel, and no-update feedback.");
    }

    private static void CheckLocalizedMessagesAndProgress()
    {
        var formatState = typeof(HifUpdateService).GetMethod("FormatInstallFailureState", BindingFlags.Static | BindingFlags.NonPublic)!;
        var rollbackFailedMsg = (string)formatState.Invoke(null, ["rollback_failed"])!;
        if (!rollbackFailedMsg.Contains("recover_update_恢复更新.bat") || rollbackFailedMsg.Contains("rollback_failed"))
            throw new Exception("rollback_failed message must guide user to recover_update_恢复更新.bat in Chinese: " + rollbackFailedMsg);

        var formatErr = typeof(HifUpdateService).GetMethod("FormatToolErrorForUser", BindingFlags.Static | BindingFlags.NonPublic)!;
        var friendlyErr = (string)formatErr.Invoke(null, ["ValueError: 运行包 SHA-256 校验失败，未安装更新。"])!;
        if (friendlyErr.Contains("ValueError") || !friendlyErr.Contains("运行日志"))
            throw new Exception("Python exception prefix was not stripped for user display: " + friendlyErr);

        var parseOut = typeof(HifUpdateService).GetMethod("ParseToolOutput", BindingFlags.Static | BindingFlags.NonPublic)!;
        try
        {
            parseOut.Invoke(null, ["", "prepare-update"]);
            throw new Exception("Empty tool output did not throw");
        }
        catch (TargetInvocationException ex) when (ex.InnerException is IOException ioEx)
        {
            if (!ioEx.Message.Contains("准备更新") || ioEx.Message.Contains("prepare-update"))
                throw new Exception("Tool command was not localized in ParseToolOutput error: " + ioEx.Message);
        }

        var formatProgress = typeof(HifUpdateService).GetMethod("FormatPreparationProgress", BindingFlags.Static | BindingFlags.NonPublic)!;
        var fullUnknownTotal = (string)formatProgress.Invoke(null, [Newtonsoft.Json.Linq.JObject.Parse("""{"state":"downloading","downloaded":1572864,"total":0}""")])!;
        if (fullUnknownTotal != "正在下载完整包 1.5 MB…")
            throw new Exception("Unexpected full-download unknown-total progress label: " + fullUnknownTotal);
        var incProgress = (string)formatProgress.Invoke(null, [Newtonsoft.Json.Linq.JObject.Parse("""{"state":"downloading","mode":"incremental","downloaded":1572864,"total":10485760}""")])!;
        if (incProgress != "正在下载变化的文件 1.5 / 10.0 MB…")
            throw new Exception("Unexpected incremental progress label: " + incProgress);
        var verifyProgress = (string)formatProgress.Invoke(null, [Newtonsoft.Json.Linq.JObject.Parse("""{"state":"verifying"}""")])!;
        if (verifyProgress != "正在校验安装包…")
            throw new Exception("Unexpected verifying progress label: " + verifyProgress);
    }
}
