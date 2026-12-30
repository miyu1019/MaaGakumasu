using System.Diagnostics;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Security.Cryptography;
using System.Text;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Threading;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using MFAAvalonia.Helper.ValueType;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>
/// 运行中策略页解锁 + 并发共享读写 + T=0 任务启动快照（<see cref="HifRunSnapshot"/>）专项 QA。
/// 保证结束后完整恢复 <c>strategy_v2.json</c>、<c>Instances.RootViewModel.Idle</c> 与临时快照目录，不污染调用方环境。
/// </summary>
internal static class RunningStrategyEditQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception("RunningStrategyEditQa: " + message); }
    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;
    static void Pump() { for (var i = 0; i < 4; i++) Dispatcher.UIThread.RunJobs(); }
    static void Click(Button button) { button.RaiseEvent(new RoutedEventArgs(Button.ClickEvent)); Pump(); }
    static string Sha256Lower(byte[] bytes) => Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();

    static int FindUnusedPid()
    {
        for (var candidate = 999_991; candidate >= 900_000; candidate -= 7)
        {
            try
            {
                using var proc = Process.GetProcessById(candidate);
                if (proc.HasExited) return candidate;
            }
            catch (ArgumentException)
            {
                return candidate;
            }
            catch (InvalidOperationException)
            {
                return candidate;
            }
            catch (Exception)
            {
                // 权限受限时换下一个候选 PID。
            }
        }
        return 999_999;
    }

    public static void Run(string root)
    {
        var strategyPath = HifStrategyV2Store.StrategyPath;
        var originalBytes = HifStrategyV2Store.ReadAllBytesShared(strategyPath);
        var originalSha = Sha256Lower(originalBytes);
        var originalIdle = Instances.RootViewModel.Idle;
        var maaOptionPath = Path.Combine(AppPaths.ConfigDirectory, "maa_option.json");
        var maaOptionExisted = File.Exists(maaOptionPath);
        byte[]? originalMaaOptionBytes = maaOptionExisted ? File.ReadAllBytes(maaOptionPath) : null;
        var hadSaveDrawKey = ConfigurationManager.Maa.ContainsKey(ConfigurationKeys.SaveDraw);
        var originalSaveDraw = ConfigurationManager.Maa.GetValue(ConfigurationKeys.SaveDraw, false);
        Pump(); // 让 RootViewModel 初始化投递的 AttachCurrentInstance 先执行完毕，避免后续覆盖测试设置的 Idle 状态。
        var snapshotDir = HifRunSnapshot.SnapshotDirectory;
        var snapshotDirExisted = Directory.Exists(snapshotDir);
        var preExistingSnapshots = snapshotDirExisted
            ? Directory.GetFiles(snapshotDir).ToHashSet(StringComparer.OrdinalIgnoreCase)
            : new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        HifRunSnapshot? snap1 = null;
        HifRunSnapshot? snap2 = null;
        Window? host = null;
        string? staleDeadPidFile = null;

        try
        {
            // 1. HifStrategyLinks：仅保留现存锚点，清理 5 个已删旧选项分支；运行中（Idle == false）按钮仍保持可用。
            Check(HifStrategyLinks.TabOf("HIF战斗出牌优先级配置") == HifStrategyTab.Priority,
                "Active HifStrategyLinks anchor missing");
            foreach (var removed in new[]
                     {
                         "HIF优先获取卡配置",
                         "HIF授业优先换出卡配置",
                         "HIF饮料配置",
                         "HIF自定义卡配置",
                         "HIF本战流程配置"
                     })
            {
                Check(HifStrategyLinks.TabOf(removed) == null, "Removed legacy option still mapped in HifStrategyLinks: " + removed);
            }

            Instances.RootViewModel.Idle = false;
            Pump();

            var linkControl = HifStrategyLinks.Create(() => "集中");
            var linkButton = linkControl.GetLogicalDescendants().OfType<Button>().Single();
            Check(linkButton.IsEnabled, "HifStrategyLinks jump button was disabled while task is running (Idle == false)");

            // 2. 运行中（Idle == false）策略页全面解锁，且顶部非阻塞轻提示可见、无“只读/停止任务后”字样。
            var view = new HifStrategyView();
            host = QaHost.Window(view);
            host.Width = 1100; host.Height = 760; host.Background = Brushes.White;
            host.Show();
            Pump();

            var contentHost = (ContentControl)Field(view, "_host");
            var saveBtn = (Button)Field(view, "_save");
            var discardBtn = (Button)Field(view, "_discard");
            var shareMenuBtn = (Button)Field(view, "_shareMenu");
            var errorBanner = (Border)Field(view, "_errorBanner");
            var runningBanner = view.GetLogicalDescendants().OfType<Border>()
                .Single(b => b.Name == "RunningEditHintBanner");
            var runningText = ((TextBlock)runningBanner.Child!).Text ?? "";

            // 验证空闲态横幅隐藏，切换至运行中（Idle == false）时横幅显示且不锁定任何编辑控件。
            Instances.RootViewModel.Idle = true;
            Pump();
            Check(!runningBanner.IsVisible, "RunningEditHintBanner should be hidden while Idle == true");

            Instances.RootViewModel.Idle = false;
            Pump();

            Check(contentHost.IsEnabled, "_host was disabled while Idle == false");
            Check(saveBtn.IsVisible, "_save was hidden while Idle == false");
            Check(discardBtn.IsEnabled, "_discard was disabled while Idle == false");
            Check(shareMenuBtn.IsEnabled, "_shareMenu was disabled while Idle == false");
            Check(runningBanner.IsVisible, "RunningEditHintBanner was not visible while Idle == false");
            Check(!runningText.Contains("只读", StringComparison.Ordinal) && !runningText.Contains("停止任务后", StringComparison.Ordinal)
                  && !runningText.Contains("当前局", StringComparison.Ordinal),
                "RunningEditHintBanner still contains read-only or single-run wording: " + runningText);
            Check(runningText.Contains("运行中", StringComparison.Ordinal)
                  && runningText.Contains("本次运行中的任务", StringComparison.Ordinal)
                  && runningText.Contains("下次重新开始任务时生效", StringComparison.Ordinal),
                "RunningEditHintBanner missing expected next-run hint: " + runningText);

            // 3. T=0 快照：先放入一个已退出 PID 的陈旧快照，调用 TryCreateForRun 时应清扫陈旧文件并锁定当前 strategy_v2.json。
            Directory.CreateDirectory(snapshotDir);
            var deadPid = FindUnusedPid();
            staleDeadPidFile = Path.Combine(snapshotDir, $"strategy_v2_p{deadPid}_0_deadbeefdeadbeef.json");
            File.WriteAllText(staleDeadPidFile, "{\"stale\":true}\n", new UTF8Encoding(false));
            Check(File.Exists(staleDeadPidFile), "Failed to create stale PID test fixture");

            snap1 = HifRunSnapshot.TryCreateForRun(101);
            Check(snap1 != null, "HifRunSnapshot.TryCreateForRun returned null");
            Check(File.Exists(snap1!.SnapshotPath), "Snapshot file was not written");
            Check(snap1.SnapshotPath.StartsWith(snapshotDir, StringComparison.OrdinalIgnoreCase),
                "Snapshot path is outside temp/hif_run_snapshots: " + snap1.SnapshotPath);
            Check(!snap1.SnapshotPath.Contains(Path.Combine("config", "hif"), StringComparison.OrdinalIgnoreCase)
                  && !snap1.SnapshotPath.Contains(Path.Combine("data", "hif"), StringComparison.OrdinalIgnoreCase),
                "Snapshot path must not reside in config/ or data/");
            Check(!File.Exists(staleDeadPidFile), "CleanupStaleSnapshots did not remove exited-PID stale snapshot");
            Check(snap1.Sha256 == originalSha && snap1.Sha256.Length == 64 && snap1.Sha256 == snap1.Sha256.ToLowerInvariant(),
                $"Snapshot sha256 mismatch: expected={originalSha}, actual={snap1.Sha256}");
            Check(File.ReadAllBytes(snap1.SnapshotPath).SequenceEqual(originalBytes),
                "Snapshot bytes did not match original strategy_v2.json");

            // 验证 ProduceHIF__StrategySnapshotFlag.attach 协议与 MaaProcessor.CreateNodeAndParam 合并逻辑。
            var processor = (MaaProcessor)RuntimeHelpers.GetUninitializedObject(typeof(MaaProcessor));
            typeof(MaaProcessor).GetField("<InstanceId>k__BackingField", BindingFlags.NonPublic | BindingFlags.Instance)!
                .SetValue(processor, "running-strategy-qa");
            typeof(MaaProcessor).GetField("<InstanceConfiguration>k__BackingField", BindingFlags.NonPublic | BindingFlags.Instance)!
                .SetValue(processor, new InstanceConfiguration("hif"));
            var createMethod = typeof(MaaProcessor).GetMethod("CreateNodeAndParam", BindingFlags.NonPublic | BindingFlags.Instance)!;

            var hifItem = new DragItemViewModel(new MaaInterface.MaaInterfaceTask { Name = "HIF本战", Entry = "ProduceHIF" });
            var dailyItem = new DragItemViewModel(new MaaInterface.MaaInterfaceTask { Name = "收取活动费", Entry = "ActivityFee" });

            // 验证 SaveDraw（启用保存截图用于调试）与 ProduceHIF__ProduceHIFDebug 的联动及静态 helper。
            Check(HifRunSnapshot.BuildDebugPipelineOverride(false) == null,
                "BuildDebugPipelineOverride(false) should return null");
            var helperDebugOverride = HifRunSnapshot.BuildDebugPipelineOverride(true);
            Check(helperDebugOverride != null
                  && helperDebugOverride.TryGetValue(HifRunSnapshot.DebugNodeName, out var helperDebugNode)
                  && (bool?)helperDebugNode["enabled"] == true,
                "BuildDebugPipelineOverride(true) did not produce ProduceHIF__ProduceHIFDebug.enabled == true");

            ConfigurationManager.Maa.SetValue(ConfigurationKeys.SaveDraw, false);
            var hifMerged = (MaaProcessor.NodeAndParam)createMethod.Invoke(processor, [hifItem, 1, 101L, snap1])!;
            var hifTokens = JArray.Parse(hifMerged.Param!);
            var attach = hifTokens.OfType<JObject>()
                .Select(obj => obj[HifRunSnapshot.SnapshotNodeName]?["attach"] as JObject)
                .LastOrDefault(a => a != null);
            Check(attach != null, "CreateNodeAndParam did not inject ProduceHIF__StrategySnapshotFlag.attach");
            Check((string?)attach!["run_id"] == snap1.RunId
                  && (string?)attach["snapshot_path"] == snap1.SnapshotPath
                  && (string?)attach["sha256"] == snap1.Sha256,
                "Injected attach fields did not match snap1: " + attach.ToString());
            var debugWhenOff = hifTokens.OfType<JObject>()
                .Select(obj => obj[HifRunSnapshot.DebugNodeName] as JObject)
                .LastOrDefault(d => d != null);
            Check(debugWhenOff == null || (bool?)debugWhenOff["enabled"] != true,
                "CreateNodeAndParam must not enable ProduceHIF__ProduceHIFDebug when SaveDraw is false");

            ConfigurationManager.Maa.SetValue(ConfigurationKeys.SaveDraw, true);
            var hifMergedDebug = (MaaProcessor.NodeAndParam)createMethod.Invoke(processor, [hifItem, 1, 101L, snap1])!;
            var hifTokensDebug = JArray.Parse(hifMergedDebug.Param!);
            var debugWhenOn = hifTokensDebug.OfType<JObject>()
                .Select(obj => obj[HifRunSnapshot.DebugNodeName] as JObject)
                .LastOrDefault(d => d != null);
            Check(debugWhenOn != null && (bool?)debugWhenOn["enabled"] == true,
                "CreateNodeAndParam did not inject ProduceHIF__ProduceHIFDebug.enabled == true when SaveDraw is true");
            var attachWhenDebugOn = hifTokensDebug.OfType<JObject>()
                .Select(obj => obj[HifRunSnapshot.SnapshotNodeName]?["attach"] as JObject)
                .LastOrDefault(a => a != null);
            Check(attachWhenDebugOn != null && (string?)attachWhenDebugOn["run_id"] == snap1.RunId,
                "Injecting ProduceHIF__ProduceHIFDebug interfered with ProduceHIF__StrategySnapshotFlag.attach");

            var hifMergedDebugNoSnap = (MaaProcessor.NodeAndParam)createMethod.Invoke(processor, [hifItem, 1, 101L, null])!;
            var debugWithoutSnap = JArray.Parse(hifMergedDebugNoSnap.Param!).OfType<JObject>()
                .Select(obj => obj[HifRunSnapshot.DebugNodeName] as JObject)
                .LastOrDefault(d => d != null);
            Check(debugWithoutSnap != null && (bool?)debugWithoutSnap["enabled"] == true,
                "CreateNodeAndParam must still inject ProduceHIF__ProduceHIFDebug.enabled == true even when hifRunSnapshot is null");

            var dailyMerged = (MaaProcessor.NodeAndParam)createMethod.Invoke(processor, [dailyItem, 2, 101L, snap1])!;
            Check(!dailyMerged.Param!.Contains(HifRunSnapshot.SnapshotNodeName, StringComparison.Ordinal),
                "Non-ProduceHIF task should not receive ProduceHIF__StrategySnapshotFlag override");
            Check(!dailyMerged.Param!.Contains(HifRunSnapshot.DebugNodeName, StringComparison.Ordinal),
                "Non-ProduceHIF task should not receive ProduceHIF__ProduceHIFDebug override when SaveDraw is true");

            ConfigurationManager.Maa.SetValue(ConfigurationKeys.SaveDraw, false);

            // 4. 在 Idle == false 运行中实际修改策略并验证 OnPageEntered 保留未保存编辑，再点击保存原子落盘。
            var store = (HifStrategyV2Store)Field(view, "_store");
            var oldUnknown = (double)store.Battle("集中")["unknown_priority"]!;
            var editedUnknown = Math.Abs(oldUnknown - 12.5) < 0.01 ? 13.5 : 12.5;
            store.Battle("集中")["unknown_priority"] = editedUnknown;
            store.MarkDirty("battle", "集中");
            Pump();

            Check(HifStrategyView.HasUnsavedChanges && saveBtn.IsEnabled && discardBtn.IsVisible,
                "Dirty state / Save / Discard did not activate while Idle == false");
            view.OnPageEntered();
            Pump();
            Check(HifStrategyView.HasUnsavedChanges
                  && Math.Abs((double)((HifStrategyV2Store)Field(view, "_store")).Battle("集中")["unknown_priority"]! - editedUnknown) < 0.001,
                "OnPageEntered overwrote unsaved edits while Idle == false");

            // 模拟另一侧（如快照复制/后端回退读）在保存瞬间短暂持句柄读 strategy_v2.json（45ms 后释放），
            // 验证 AtomicWriteJson 的 MoveWithRetry 短退避重试可平滑恢复且原子落盘，不报共享冲突。
            using (var readerOpened = new ManualResetEventSlim(false))
            {
                var transientReader = Task.Run(() =>
                {
                    using var stream = new FileStream(strategyPath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
                    readerOpened.Set();
                    Thread.Sleep(45);
                    var probe = new byte[16];
                    _ = stream.Read(probe, 0, probe.Length);
                });
                Check(readerOpened.Wait(TimeSpan.FromSeconds(5)), "Transient reader did not open strategy_v2.json in time");
                Click(saveBtn);
                transientReader.GetAwaiter().GetResult();
            }
            Check(!errorBanner.IsVisible, "Save failed while Idle == false: " + ((TextBlock)Field(view, "_errorBannerText")).Text);
            Check(!HifStrategyView.HasUnsavedChanges && !saveBtn.IsEnabled, "Unsaved flags did not clear after Save while Idle == false");

            var updatedBytes = HifStrategyV2Store.ReadAllBytesShared(strategyPath);
            var updatedSha = Sha256Lower(updatedBytes);
            var updatedDoc = JObject.Parse(Encoding.UTF8.GetString(updatedBytes));
            Check(Math.Abs((double)updatedDoc["professions"]!["集中"]!["battle"]!["unknown_priority"]! - editedUnknown) < 0.001,
                "Saved strategy_v2.json did not persist new unknown_priority while Idle == false");
            Check(updatedSha != originalSha, "Saved strategy_v2.json hash did not change");

            var panelStatus = ((TextBlock)Field((HifStrategyPanel)Field(view, "_panel"), "_status")).Text ?? "";
            Check(panelStatus.Contains("本次运行中的任务", StringComparison.Ordinal)
                  && panelStatus.Contains("下次重新开始任务时生效", StringComparison.Ordinal)
                  && !panelStatus.Contains("当前局", StringComparison.Ordinal),
                "Save confirmation while Idle == false missing unified multi-run wording: " + panelStatus);

            // 5. 核心不变量：磁盘 strategy_v2.json 已更新，但 T=0 快照 snap1 内容与 SHA-256 仍保持启动时旧版，且清扫绝不误删活跃快照！
            var snap1AfterEditBytes = HifStrategyV2Store.ReadAllBytesShared(snap1.SnapshotPath);
            Check(snap1AfterEditBytes.SequenceEqual(originalBytes) && Sha256Lower(snap1AfterEditBytes) == snap1.Sha256,
                "T=0 snapshot mutated after user edited and saved strategy_v2.json");

            // 再次放置已退出 PID 残余并触发清扫，同时创建新一次运行的 snap2（模拟下次重新开始任务）。
            File.WriteAllText(staleDeadPidFile, "{\"stale\":2}\n", new UTF8Encoding(false));
            snap2 = HifRunSnapshot.TryCreateForRun(102);
            Check(snap2 != null && File.Exists(snap2!.SnapshotPath), "Second run snapshot snap2 failed to create");
            Check(!File.Exists(staleDeadPidFile), "CleanupStaleSnapshots did not remove second stale file");
            Check(File.Exists(snap1.SnapshotPath), "CleanupStaleSnapshots deleted active snapshot snap1!");
            Check(snap2!.Sha256 == updatedSha && snap2.Sha256 != snap1.Sha256,
                "Next-run snapshot snap2 did not pick up newly saved strategy_v2.json");

            // 验证 Release(false) 保留文件防停机竞态，Release(true) 立即删除文件。
            var snap1Path = snap1.SnapshotPath;
            var snap2Path = snap2.SnapshotPath;
            snap1.Release(canDeleteFile: false);
            Check(File.Exists(snap1Path), "Release(false) should keep snapshot file while native task may still be stopping");
            snap2.Release(canDeleteFile: true);
            Check(!File.Exists(snap2Path), "Release(true) should delete snapshot file when tasker is idle");
        }
        finally
        {
            host?.Close();
            snap1?.Release(canDeleteFile: true);
            snap2?.Release(canDeleteFile: true);
            if (snap1 != null && File.Exists(snap1.SnapshotPath))
                try { File.Delete(snap1.SnapshotPath); } catch (IOException) { }
            if (staleDeadPidFile != null && File.Exists(staleDeadPidFile))
                try { File.Delete(staleDeadPidFile); } catch (IOException) { }
            if (Directory.Exists(snapshotDir))
            {
                foreach (var file in Directory.GetFiles(snapshotDir))
                {
                    if (!preExistingSnapshots.Contains(file))
                        try { File.Delete(file); } catch (IOException) { }
                }
                if (!snapshotDirExisted && Directory.GetFileSystemEntries(snapshotDir).Length == 0)
                    try { Directory.Delete(snapshotDir); } catch (IOException) { }
            }
            HifStrategyV2Store.AtomicWriteBytes(strategyPath, originalBytes);
            if (hadSaveDrawKey)
                ConfigurationManager.Maa.Config[ConfigurationKeys.SaveDraw] = originalSaveDraw;
            else
                ConfigurationManager.Maa.Config.Remove(ConfigurationKeys.SaveDraw);
            if (maaOptionExisted && originalMaaOptionBytes != null)
                File.WriteAllBytes(maaOptionPath, originalMaaOptionBytes);
            else if (!maaOptionExisted && File.Exists(maaOptionPath))
                try { File.Delete(maaOptionPath); } catch (IOException) { }
            Instances.RootViewModel.Idle = originalIdle;
            Pump();
        }

        Console.WriteLine("Running strategy edit, SaveDraw->ProduceHIFDebug linkage & T=0 snapshot QA passed: Idle=false edit/save unlocked, RunningEditHintBanner verified, HifStrategyLinks cleaned & unlocked, SaveDraw linkage verified, shared read + retry move verified, T=0 snapshot immutable across live edits, stale PID sweep preserves active snapshots.");
    }
}
