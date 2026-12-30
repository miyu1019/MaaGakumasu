using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public sealed class HifRunHistoryDeleteTests : IDisposable
{
    private static readonly byte[] OnePixelPng = Convert.FromBase64String(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=");

    private readonly DirectoryInfo _sandbox = Directory.CreateTempSubdirectory("hif_history_delete_");

    [Fact]
    public void DeleteByRunIds_SingleDelete_RemovesTargetAndScreenshot_AndPreservesRemainingRawLines()
    {
        var root = CreateDataRoot("single");
        var shot1 = WriteScreenshot(root, "run-1.png");
        var shot2 = WriteScreenshot(root, "run-2.png");

        var line1 = BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/run-1.png");
        var line2 = BuildRunLine(
            "run-2",
            "全力",
            "exam2_fail",
            finishScreenshot: "screenshots/run-2.png",
            extraFields: new JObject
            {
                ["future_flag"] = true,
                ["custom_metrics"] = new JObject { ["turns"] = 12, ["tags"] = new JArray("a", "b") }
            });
        var historyPath = WriteHistoryLines(root, [line1, line2]);

        var result = HifRunHistoryStore.DeleteByRunIds(["run-1"], root);

        Assert.Equal(1, result.DeletedCount);
        Assert.Equal(1, result.RemainingCount);
        Assert.Equal(1, result.DeletedScreenshots);
        Assert.False(result.FileDeleted);
        Assert.False(File.Exists(shot1));
        Assert.True(File.Exists(shot2));

        // 未删除行须保持原始 JSONL 文本，不丢失未来/未知字段。
        var rawRemaining = File.ReadAllLines(historyPath, Encoding.UTF8);
        var onlyLine = Assert.Single(rawRemaining);
        Assert.Equal(line2, onlyLine);
        var parsed = JObject.Parse(onlyLine);
        Assert.True((bool)parsed["future_flag"]!);
        Assert.Equal(12, (int)parsed["custom_metrics"]!["turns"]!);
        Assert.Empty(Directory.GetFiles(Path.GetDirectoryName(historyPath)!, "*.tmp"));
    }

    [Fact]
    public void DeleteByRunIds_BatchDelete_DeletesSelectedSubsetAndScreenshotsOnly()
    {
        var root = CreateDataRoot("batch");
        var shot1 = WriteScreenshot(root, "b1.png");
        var shot2 = WriteScreenshot(root, "b2.png");
        var shot3 = WriteScreenshot(root, "b3.png");

        WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/b1.png"),
            BuildRunLine("run-2", "好调", "exam1_fail", finishScreenshot: "screenshots/b2.png"),
            BuildRunLine("run-3", "全力", "win", finishScreenshot: "screenshots/b3.png"),
            BuildRunLine("run-4", "好印象", "stopped")
        ]);

        var result = HifRunHistoryStore.DeleteByRunIds(["run-1", "run-3", "non-existent"], root);

        Assert.Equal(2, result.DeletedCount);
        Assert.Equal(2, result.RemainingCount);
        Assert.Equal(2, result.DeletedScreenshots);
        Assert.False(result.FileDeleted);
        Assert.False(File.Exists(shot1));
        Assert.True(File.Exists(shot2));
        Assert.False(File.Exists(shot3));

        var loaded = HifRunHistoryStore.Load(root);
        Assert.Equal(["run-2", "run-4"], loaded.Records.Select(r => r.RunId).ToArray());
    }

    [Fact]
    public void DeleteByRunIds_SharedScreenshotReferenceCount_OnlyDeletesWhenLastReferenceRemoved()
    {
        var root = CreateDataRoot("shared_shot");
        var sharedShot = WriteScreenshot(root, "shared.png");

        WriteHistoryLines(root,
        [
            BuildRunLine("run-a", "集中", "win", finishScreenshot: "screenshots/shared.png"),
            BuildRunLine("run-b", "集中", "win", finishScreenshot: "screenshots\\shared.png")
        ]);

        // 删除第一条引用：第二条仍引用同一截图，严禁误删。
        var first = HifRunHistoryStore.DeleteByRunIds(["run-a"], root);
        Assert.Equal(1, first.DeletedCount);
        Assert.Equal(1, first.RemainingCount);
        Assert.Equal(0, first.DeletedScreenshots);
        Assert.True(File.Exists(sharedShot));

        // 删除最后一条引用：无剩余记录引用，安全清理截图。
        var second = HifRunHistoryStore.DeleteByRunIds(["run-b"], root);
        Assert.Equal(1, second.DeletedCount);
        Assert.Equal(0, second.RemainingCount);
        Assert.Equal(1, second.DeletedScreenshots);
        Assert.False(File.Exists(sharedShot));
    }

    [Fact]
    public void DeleteByRunIds_AndDeleteAll_NeverDeleteTraversalAbsoluteOrNonImageScreenshots()
    {
        var root = CreateDataRoot("traversal");
        var secretOutside = Path.Combine(root, "secret.png");
        File.WriteAllBytes(secretOutside, OnePixelPng);
        var insideExe = Path.Combine(root, "data", "hif", "screenshots", "tool.exe");
        File.WriteAllBytes(insideExe, [0x4D, 0x5A]);
        var insideLegit = WriteScreenshot(root, "legit.png");
        var insideForAbs = WriteScreenshot(root, "abs-target.png");

        WriteHistoryLines(root,
        [
            BuildRunLine("run-traversal", "集中", "exam2_fail", finishScreenshot: "../../secret.png"),
            BuildRunLine("run-abs", "全力", "win", finishScreenshot: insideForAbs),
            BuildRunLine("run-exe", "好印象", "exam1_fail", finishScreenshot: "screenshots/tool.exe"),
            BuildRunLine("run-legit", "集中", "win", finishScreenshot: "screenshots/legit.png")
        ]);

        var first = HifRunHistoryStore.DeleteByRunIds(["run-traversal", "run-abs", "run-exe"], root);
        Assert.Equal(3, first.DeletedCount);
        Assert.Equal(1, first.RemainingCount);
        Assert.Equal(0, first.DeletedScreenshots);
        Assert.True(File.Exists(secretOutside));
        Assert.True(File.Exists(insideForAbs));
        Assert.True(File.Exists(insideExe));
        Assert.True(File.Exists(insideLegit));

        // 再重写一条越界记录并用 DeleteAll 清空，确认 DeleteAll 同样严格防穿越。
        WriteHistoryLines(root,
        [
            BuildRunLine("run-traversal-2", "集中", "error", finishScreenshot: "../../secret.png"),
            BuildRunLine("run-legit-2", "集中", "win", finishScreenshot: "screenshots/legit.png")
        ]);

        var all = HifRunHistoryStore.DeleteAll(root);
        Assert.Equal(2, all.DeletedCount);
        Assert.Equal(0, all.RemainingCount);
        Assert.Equal(1, all.DeletedScreenshots);
        Assert.True(all.FileDeleted);
        Assert.True(File.Exists(secretOutside));
        Assert.False(File.Exists(insideLegit));
        Assert.False(File.Exists(HifRunHistoryStore.HistoryFilePath(root)));
    }

    [Fact]
    public void DeleteAll_RemovesHistoryFileAndAllReferencedScreenshots_AndIsIdempotent()
    {
        var root = CreateDataRoot("delete_all");
        var shot1 = WriteScreenshot(root, "all-1.png");
        var shot2 = WriteScreenshot(root, "all-2.webp");
        var unrelatedShot = WriteScreenshot(root, "unreferenced.png");
        var historyPath = WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/all-1.png"),
            BuildRunLine("run-2", "全力", "win", finishScreenshot: "screenshots/all-2.webp")
        ]);

        var first = HifRunHistoryStore.DeleteAll(root);
        Assert.Equal(2, first.DeletedCount);
        Assert.Equal(0, first.RemainingCount);
        Assert.Equal(2, first.DeletedScreenshots);
        Assert.True(first.FileDeleted);
        Assert.False(File.Exists(historyPath));
        Assert.False(File.Exists(shot1));
        Assert.False(File.Exists(shot2));
        // 未被记录引用的文件不受影响。
        Assert.True(File.Exists(unrelatedShot));

        // 幂等二次清空。
        var second = HifRunHistoryStore.DeleteAll(root);
        Assert.Equal(0, second.DeletedCount);
        Assert.Equal(0, second.RemainingCount);
        Assert.Equal(0, second.DeletedScreenshots);
        Assert.False(second.FileDeleted);
    }

    [Fact]
    public void DeleteByRunIds_MissingFileEmptyIdsOrNoMatch_AreIdempotentNoOps()
    {
        var missingRoot = CreateDataRoot("missing");
        var missingRes = HifRunHistoryStore.DeleteByRunIds(["run-1"], missingRoot);
        Assert.Equal(new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false), missingRes);

        var root = CreateDataRoot("noop");
        var shot = WriteScreenshot(root, "stay.png");
        var originalLine = BuildRunLine("run-keep", "集中", "win", finishScreenshot: "screenshots/stay.png");
        var historyPath = WriteHistoryLines(root, [originalLine]);

        var emptyRes = HifRunHistoryStore.DeleteByRunIds([], root);
        Assert.Equal(new HifRunHistoryDeleteResult(0, 1, 0, FileDeleted: false), emptyRes);

        var blankIdsRes = HifRunHistoryStore.DeleteByRunIds(["", "   "], root);
        Assert.Equal(new HifRunHistoryDeleteResult(0, 1, 0, FileDeleted: false), blankIdsRes);

        var noMatchRes = HifRunHistoryStore.DeleteByRunIds(["does-not-exist"], root);
        Assert.Equal(new HifRunHistoryDeleteResult(0, 1, 0, FileDeleted: false), noMatchRes);

        Assert.True(File.Exists(shot));
        Assert.Equal([originalLine], File.ReadAllLines(historyPath, Encoding.UTF8));
    }

    [Fact]
    public void DeleteByRunIds_HandlesCorruptLinesSafelyAndPreservesRemainingValidRawLines()
    {
        var root = CreateDataRoot("corrupt");
        var shot1 = WriteScreenshot(root, "c1.png");
        var validKeep = BuildRunLine(
            "run-good",
            "集中",
            "win",
            extraFields: new JObject { ["keep_me"] = "verbatim" });
        var historyPath = WriteHistoryLines(root,
        [
            "{\"run_id\":\"truncated\"",
            BuildRunLine("run-del", "集中", "stopped", finishScreenshot: "screenshots/c1.png"),
            "{\"run_id\":\"trailing\"} garbage",
            "[\"not-an-object\"]",
            validKeep
        ]);

        var result = HifRunHistoryStore.DeleteByRunIds(["run-del"], root);

        Assert.Equal(1, result.DeletedCount);
        Assert.Equal(1, result.RemainingCount);
        Assert.Equal(1, result.DeletedScreenshots);
        Assert.False(File.Exists(shot1));

        var rawLines = File.ReadAllLines(historyPath, Encoding.UTF8);
        Assert.Equal([validKeep], rawLines);

        var loaded = HifRunHistoryStore.Load(root);
        Assert.Single(loaded.Records);
        Assert.Equal(0, loaded.CorruptLineCount);
        Assert.Equal("run-good", loaded.Records[0].RunId);
    }

    [Fact]
    public void DeleteByRunIds_LockedScreenshot_SkipsLockedFileWithoutBlockingRecordDeletion()
    {
        if (!OperatingSystem.IsWindows())
            return;

        var root = CreateDataRoot("locked_shot");
        var lockedShot = WriteScreenshot(root, "locked.png");
        var freeShot = WriteScreenshot(root, "free.png");
        WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/locked.png"),
            BuildRunLine("run-2", "集中", "win", finishScreenshot: "screenshots/free.png")
        ]);

        using (new FileStream(lockedShot, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
        {
            var result = HifRunHistoryStore.DeleteByRunIds(["run-1", "run-2"], root);
            Assert.Equal(2, result.DeletedCount);
            Assert.Equal(0, result.RemainingCount);
            Assert.Equal(1, result.DeletedScreenshots);
        }

        Assert.True(File.Exists(lockedShot));
        Assert.False(File.Exists(freeShot));
        Assert.Empty(HifRunHistoryStore.Load(root).Records);
    }

    [Fact]
    public void DeleteByRunIdsFromFile_AndDeleteAllFromFile_InferDataRootFromStandardDataHifLayout()
    {
        var root = CreateDataRoot("infer_root");
        var shot1 = WriteScreenshot(root, "infer-1.png");
        var shot2 = WriteScreenshot(root, "infer-2.png");
        var historyPath = WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/infer-1.png"),
            BuildRunLine("run-2", "全力", "win", finishScreenshot: "screenshots/infer-2.png")
        ]);

        // 不显式传 dataRoot，仍应根据 .../data/hif/run_history.jsonl 自动限定截图根目录。
        var r1 = HifRunHistoryStore.DeleteByRunIdsFromFile(historyPath, ["run-1"]);
        Assert.Equal(1, r1.DeletedCount);
        Assert.Equal(1, r1.RemainingCount);
        Assert.Equal(1, r1.DeletedScreenshots);
        Assert.False(File.Exists(shot1));
        Assert.True(File.Exists(shot2));

        var r2 = HifRunHistoryStore.DeleteAllFromFile(historyPath);
        Assert.Equal(1, r2.DeletedCount);
        Assert.Equal(0, r2.RemainingCount);
        Assert.Equal(1, r2.DeletedScreenshots);
        Assert.True(r2.FileDeleted);
        Assert.False(File.Exists(shot2));
    }

    [Fact]
    public void DeleteAll_WhenHistoryFileExclusivelyLocked_DoesNotThrowAndPreservesScreenshots()
    {
        if (!OperatingSystem.IsWindows())
            return;

        var root = CreateDataRoot("locked_history");
        var shot = WriteScreenshot(root, "safe.png");
        var historyPath = WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/safe.png")
        ]);

        using (new FileStream(historyPath, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite))
        {
            var result = HifRunHistoryStore.DeleteAll(root);
            Assert.Equal(0, result.DeletedCount);
            Assert.Equal(1, result.RemainingCount);
            Assert.Equal(0, result.DeletedScreenshots);
            Assert.False(result.FileDeleted);
        }

        Assert.True(File.Exists(historyPath));
        Assert.True(File.Exists(shot));
        Assert.Empty(Directory.GetFiles(Path.GetDirectoryName(historyPath)!, "*.tmp"));
    }

    [Fact]
    public async Task DeleteByRunIds_RecoversFromTransientWriteLockAndLeavesNoTmpFiles()
    {
        if (!OperatingSystem.IsWindows())
            return;

        var root = CreateDataRoot("transient_lock");
        var shot = WriteScreenshot(root, "retry.png");
        var historyPath = WriteHistoryLines(root,
        [
            BuildRunLine("run-1", "集中", "win", finishScreenshot: "screenshots/retry.png"),
            BuildRunLine("run-2", "全力", "win")
        ]);

        var token = TestContext.Current.CancellationToken;
        var lockHeld = new ManualResetEventSlim(false);
        var holder = Task.Run(() =>
        {
            using var fs = new FileStream(historyPath, FileMode.Open, FileAccess.ReadWrite, FileShare.ReadWrite);
            lockHeld.Set();
            Thread.Sleep(70);
        }, token);

        Assert.True(lockHeld.Wait(TimeSpan.FromSeconds(5), token));
        var result = HifRunHistoryStore.DeleteByRunIds(["run-1"], root);
        await holder;

        Assert.Equal(1, result.DeletedCount);
        Assert.Equal(1, result.RemainingCount);
        Assert.Equal(1, result.DeletedScreenshots);
        Assert.False(File.Exists(shot));
        Assert.Empty(Directory.GetFiles(Path.GetDirectoryName(historyPath)!, "*.tmp"));
    }

    [Fact]
    public void DeleteAll_OnCorruptOnlyHistoryFile_StillRemovesFileSafely()
    {
        var root = CreateDataRoot("corrupt_only");
        var historyPath = WriteHistoryLines(root, ["{broken", "[\"array\"]"]);

        var result = HifRunHistoryStore.DeleteAll(root);
        Assert.Equal(0, result.DeletedCount);
        Assert.Equal(0, result.RemainingCount);
        Assert.Equal(0, result.DeletedScreenshots);
        Assert.True(result.FileDeleted);
        Assert.False(File.Exists(historyPath));
    }

    [Fact]
    public void OutcomeAndEventLabels_MapAllBattleEventsAndFormatAttemptCleanly()
    {
        Assert.Equal("优胜", HifRunHistoryStore.OutcomeLabel("win"));
        Assert.Equal("本战 1 败退", HifRunHistoryStore.OutcomeLabel("exam1_fail"));
        Assert.Equal("本战 2 败退", HifRunHistoryStore.OutcomeLabel("exam2_fail"));

        Assert.Equal("本战 1 得分", HifRunHistoryStore.EventKindLabel("exam1_result"));
        Assert.Equal("本战 1 败退", HifRunHistoryStore.EventKindLabel("exam1_fail"));
        Assert.Equal("本战 1 再挑战", HifRunHistoryStore.EventKindLabel("exam1_retry"));
        Assert.Equal("本战 2 优胜", HifRunHistoryStore.EventKindLabel("exam2_victory"));
        Assert.Equal("本战 2 败退", HifRunHistoryStore.EventKindLabel("exam2_defeat"));
        Assert.Equal("本战 2 再挑战", HifRunHistoryStore.EventKindLabel("exam2_retry"));
        Assert.Equal("本战 2 再挑战耗尽", HifRunHistoryStore.EventKindLabel("exam2_retry_exhausted"));
        Assert.Equal("跳过本战 2 再挑战", HifRunHistoryStore.EventKindLabel("exam2_retry_skipped_by_battle2_skip"));

        var retryEvent = new HifRunEvent(
            "exam2_retry",
            "自动再挑战",
            new Dictionary<string, string> { ["attempt"] = "1", ["score"] = "980000" },
            new JObject());
        var summary = HifRunHistoryStore.FormatEventSummary(retryEvent);
        Assert.Equal("自动再挑战 · 第 1 次 · 得分=980000", summary);
        Assert.DoesNotContain("第N次", summary);

        var pauseFirst = new HifRunEvent(
            "recall_swap_pause",
            "",
            new Dictionary<string, string> { ["mode"] = "first", ["count"] = "1" },
            new JObject());
        Assert.Equal("模式=首局暂停手动更换 · 次数=1", HifRunHistoryStore.FormatEventSummary(pauseFirst));

        var pauseAlways = new HifRunEvent(
            "recall_swap_pause",
            "",
            new Dictionary<string, string> { ["mode"] = "always", ["count"] = "2" },
            new JObject());
        Assert.Equal("模式=每次暂停手动更换 · 次数=2", HifRunHistoryStore.FormatEventSummary(pauseAlways));

        var pauseManualFirst = new HifRunEvent(
            "recall_swap_pause",
            "",
            new Dictionary<string, string> { ["mode"] = "manual_first" },
            new JObject());
        Assert.Equal("模式=首局暂停手动更换", HifRunHistoryStore.FormatEventSummary(pauseManualFirst));
    }

    private string CreateDataRoot(string name)
    {
        var root = Path.Combine(_sandbox.FullName, name);
        Directory.CreateDirectory(Path.Combine(root, "data", "hif", "screenshots"));
        return root;
    }

    private static string WriteScreenshot(string dataRoot, string fileName)
    {
        var path = Path.Combine(dataRoot, "data", "hif", "screenshots", fileName);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllBytes(path, OnePixelPng);
        return path;
    }

    private static string WriteHistoryLines(string dataRoot, IEnumerable<string> lines)
    {
        var path = HifRunHistoryStore.HistoryFilePath(dataRoot);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllLines(path, lines, new UTF8Encoding(false));
        return path;
    }

    private static string BuildRunLine(
        string runId,
        string profession,
        string outcome,
        string? finishScreenshot = null,
        JObject? extraFields = null)
    {
        var now = DateTimeOffset.UtcNow;
        var obj = new JObject
        {
            ["run_id"] = runId,
            ["started_at"] = now.AddMinutes(-10).ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture),
            ["finished_at"] = now.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture),
            ["duration_sec"] = 600.0,
            ["profession"] = profession,
            ["outcome"] = outcome,
            ["rank"] = "SS+",
            ["final_score"] = 22000,
            ["exam1_score"] = 780000,
            ["exam1_retries"] = 0,
            ["exam2_score"] = 1350000,
            ["exam2_retries"] = 0,
            ["events"] = new JArray(),
            ["finish_screenshot"] = finishScreenshot
        };
        if (extraFields != null)
        {
            foreach (var prop in extraFields.Properties())
                obj[prop.Name] = prop.Value.DeepClone();
        }
        return obj.ToString(Formatting.None);
    }

    public void Dispose()
    {
        try
        {
            if (_sandbox.Exists)
                _sandbox.Delete(recursive: true);
        }
        catch
        {
        }
    }
}
