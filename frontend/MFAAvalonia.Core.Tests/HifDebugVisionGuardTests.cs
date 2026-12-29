using MFAAvalonia.Helper;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.Core.Tests
{
    public sealed class HifDebugVisionGuardTests : IDisposable
    {
    private readonly DirectoryInfo _sandbox = Directory.CreateTempSubdirectory("hif_vision_guard_");

    [Fact]
    public void DefaultConstants_MatchExpectedGiBQuotas()
    {
        Assert.Equal(2L * 1024 * 1024 * 1024, HifDebugVisionGuard.DefaultMaxBytes);
        Assert.Equal(1536L * 1024 * 1024, HifDebugVisionGuard.DefaultTargetBytes);
    }

    [Fact]
    public void Prune_MissingDirectory_IsNoOpAndEmitsNoLog()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var missingDir = Path.Combine(_sandbox.FullName, "does_not_exist", "vision");

        var result = HifDebugVisionGuard.Prune(missingDir, maxBytes: 1000, targetBytes: 500);

        Assert.Equal(HifDebugVisionPruneResult.Empty, result);
        Assert.False(Directory.Exists(missingDir));
        Assert.Empty(LoggerHelper.Messages.Value);
    }

    [Fact]
    public void Prune_NonPositiveQuotaOrInvalidPath_DoesNotThrow()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("invalid_quota");
        CreateSizedFile(visionDir, "a.png", 500, new DateTime(2026, 1, 1, 0, 0, 0, DateTimeKind.Utc));

        Assert.Equal(HifDebugVisionPruneResult.Empty, HifDebugVisionGuard.Prune(visionDir, maxBytes: 0, targetBytes: 0));
        Assert.Equal(HifDebugVisionPruneResult.Empty, HifDebugVisionGuard.Prune(visionDir, maxBytes: -10, targetBytes: -5));
        Assert.Equal(HifDebugVisionPruneResult.Empty, HifDebugVisionGuard.Prune("bad\0path", maxBytes: 100, targetBytes: 50));
        Assert.True(File.Exists(Path.Combine(visionDir, "a.png")));
        Assert.Empty(LoggerHelper.Messages.Value);
    }

    [Fact]
    public void Prune_BelowAndAtMaxLimit_DeletesNothingAndEmitsNoLog()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("under_limit");
        var f1 = CreateSizedFile(visionDir, "a.jpg", 400, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var f2 = CreateSizedFile(visionDir, "b.png", 600, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

        var belowResult = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1200, targetBytes: 500);
        Assert.Equal(2, belowResult.ScannedFiles);
        Assert.Equal(0, belowResult.DeletedFiles);
        Assert.Equal(0, belowResult.FreedBytes);
        Assert.Equal(1000, belowResult.RemainingBytes);

        var exactResult = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1000, targetBytes: 500);
        Assert.Equal(2, exactResult.ScannedFiles);
        Assert.Equal(0, exactResult.DeletedFiles);
        Assert.Equal(1000, exactResult.RemainingBytes);

        Assert.True(File.Exists(f1));
        Assert.True(File.Exists(f2));
        Assert.Empty(LoggerHelper.Messages.Value);
    }

    [Fact]
    public void Prune_ExceedsLimit_DeletesOldestFirstDownToTargetAndLogsSummary()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("over_limit");
        var nestedDir = Directory.CreateDirectory(Path.Combine(visionDir, "sub")).FullName;

        var oldest = CreateSizedFile(visionDir, "img_old.JPG", 500, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var second = CreateSizedFile(nestedDir, "img_mid.jpeg", 500, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        var third = CreateSizedFile(visionDir, "img_keep1.PNG", 500, new DateTime(2026, 1, 1, 0, 0, 3, DateTimeKind.Utc));
        var newest = CreateSizedFile(visionDir, "img_keep2.jpg", 500, new DateTime(2026, 1, 1, 0, 0, 4, DateTimeKind.Utc));

        // Total = 2000 > max(1500); pruning stops once remaining <= target(1000).
        var result = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1500, targetBytes: 1000);

        Assert.Equal(4, result.ScannedFiles);
        Assert.Equal(2, result.DeletedFiles);
        Assert.Equal(0, result.SkippedFiles);
        Assert.Equal(1000, result.FreedBytes);
        Assert.Equal(1000, result.RemainingBytes);

        Assert.False(File.Exists(oldest));
        Assert.False(File.Exists(second));
        Assert.True(File.Exists(third));
        Assert.True(File.Exists(newest));

        var log = Assert.Single(LoggerHelper.Messages.Value);
        Assert.Contains("2", log);
        Assert.Contains("MB", log);
        Assert.Contains("清理", log);
    }

    [Fact]
    public void Prune_IsIdempotentOnImmediateSecondRun()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("idempotent");
        CreateSizedFile(visionDir, "1.png", 600, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        CreateSizedFile(visionDir, "2.png", 600, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        CreateSizedFile(visionDir, "3.png", 600, new DateTime(2026, 1, 1, 0, 0, 3, DateTimeKind.Utc));

        // Even when targetBytes == maxBytes, a second immediate run must be a no-op.
        var first = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1200, targetBytes: 1200);
        Assert.Equal(1, first.DeletedFiles);
        Assert.Equal(1200, first.RemainingBytes);
        Assert.Single(LoggerHelper.Messages.Value);

        var second = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1200, targetBytes: 1200);
        Assert.Equal(0, second.DeletedFiles);
        Assert.Equal(0, second.FreedBytes);
        Assert.Equal(1200, second.RemainingBytes);
        Assert.Single(LoggerHelper.Messages.Value);
    }

    [Fact]
    public void Prune_PreservesNonImageFilesAndFilesOutsideVisionDirectory()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var debugDir = CreateSubdir("debug");
        var visionDir = Directory.CreateDirectory(Path.Combine(debugDir, "vision")).FullName;
        var siblingDir = Directory.CreateDirectory(Path.Combine(debugDir, "on_error")).FullName;

        // Large non-image files inside vision/ must neither count toward quota nor be deleted.
        var noteTxt = CreateSizedFile(visionDir, "notes.txt", 5000, new DateTime(2025, 1, 1, 0, 0, 0, DateTimeKind.Utc));
        var dataJson = CreateSizedFile(visionDir, "meta.json", 5000, new DateTime(2025, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var rawLog = CreateSizedFile(visionDir, "trace.log", 5000, new DateTime(2025, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        var webpFile = CreateSizedFile(visionDir, "card.webp", 5000, new DateTime(2025, 1, 1, 0, 0, 3, DateTimeKind.Utc));
        var siblingImg = CreateSizedFile(siblingDir, "err.png", 5000, new DateTime(2025, 1, 1, 0, 0, 4, DateTimeKind.Utc));

        var img1 = CreateSizedFile(visionDir, "a.jpg", 600, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var img2 = CreateSizedFile(visionDir, "b.png", 600, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

        var result = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1000, targetBytes: 600);

        Assert.Equal(2, result.ScannedFiles);
        Assert.Equal(1, result.DeletedFiles);
        Assert.Equal(600, result.RemainingBytes);
        Assert.False(File.Exists(img1));
        Assert.True(File.Exists(img2));
        Assert.True(File.Exists(noteTxt));
        Assert.True(File.Exists(dataJson));
        Assert.True(File.Exists(rawLog));
        Assert.True(File.Exists(webpFile));
        Assert.True(File.Exists(siblingImg));
    }

    [Fact]
    public void Prune_LockedOrUnauthorizedFiles_SkipsAndContinuesWithoutThrowing()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("fault_tolerance");
        var lockedOldest = CreateSizedFile(visionDir, "1_locked.jpg", 500, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var deletableMid = CreateSizedFile(visionDir, "2_mid.png", 500, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        var keptNewest = CreateSizedFile(visionDir, "3_new.jpeg", 500, new DateTime(2026, 1, 1, 0, 0, 3, DateTimeKind.Utc));

        if (OperatingSystem.IsWindows())
        {
            // Real Windows exclusive lock triggers IOException on File.Delete.
            using (new FileStream(lockedOldest, FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            {
                var osLockResult = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1200, targetBytes: 1000);
                Assert.Equal(1, osLockResult.SkippedFiles);
                Assert.Equal(1, osLockResult.DeletedFiles);
                Assert.Equal(1000, osLockResult.RemainingBytes);
            }

            Assert.True(File.Exists(lockedOldest));
            Assert.False(File.Exists(deletableMid));
            Assert.True(File.Exists(keptNewest));
            Assert.Single(LoggerHelper.Messages.Value);
        }

        // Verify UnauthorizedAccessException & FileNotFoundException fault tolerance via PruneCore.
        LoggerHelper.Messages.Value = new List<string>();
        var injectedDir = CreateSubdir("injected_faults");
        var f1 = CreateSizedFile(injectedDir, "a.jpg", 500, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var f2 = CreateSizedFile(injectedDir, "b.jpg", 500, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        var f3 = CreateSizedFile(injectedDir, "c.jpg", 500, new DateTime(2026, 1, 1, 0, 0, 3, DateTimeKind.Utc));

        var result = HifDebugVisionGuard.PruneCore(injectedDir, maxBytes: 1000, targetBytes: 500, path =>
        {
            if (string.Equals(path, f1, StringComparison.OrdinalIgnoreCase))
                throw new UnauthorizedAccessException("denied");
            if (string.Equals(path, f2, StringComparison.OrdinalIgnoreCase))
                throw new FileNotFoundException("gone");
            File.Delete(path);
        });

        Assert.Equal(1, result.SkippedFiles);
        Assert.Equal(1, result.DeletedFiles);
        Assert.Equal(500, result.FreedBytes);
        Assert.Equal(500, result.RemainingBytes);
        Assert.True(File.Exists(f1));
        Assert.False(File.Exists(f3));
        Assert.Single(LoggerHelper.Messages.Value);

        // If every candidate fails deletion, DeletedFiles == 0 and no log should be written.
        LoggerHelper.Messages.Value = new List<string>();
        var allLockedResult = HifDebugVisionGuard.PruneCore(injectedDir, maxBytes: 100, targetBytes: 0, _ =>
            throw new IOException("in use"));
        Assert.Equal(0, allLockedResult.DeletedFiles);
        Assert.True(allLockedResult.SkippedFiles >= 1);
        Assert.Empty(LoggerHelper.Messages.Value);
    }

    [Fact]
    public void IsInsideRoot_RejectsTraversalRootAndSiblingPrefix()
    {
        var root = Path.Combine(_sandbox.FullName, "vision");
        Assert.True(HifDebugVisionGuard.IsInsideRoot(root, Path.Combine(root, "a.jpg")));
        Assert.True(HifDebugVisionGuard.IsInsideRoot(root, Path.Combine(root, "sub", "b.png")));
        Assert.False(HifDebugVisionGuard.IsInsideRoot(root, root));
        Assert.False(HifDebugVisionGuard.IsInsideRoot(root, Path.Combine(_sandbox.FullName, "vision2", "a.jpg")));
        Assert.False(HifDebugVisionGuard.IsInsideRoot(root, Path.GetFullPath(Path.Combine(root, "..", "on_error", "a.png"))));
    }

    [Fact]
    public void DefaultVisionDirectory_ResolvesUnderAppPathsDataRoot()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var fakeDataRoot = CreateSubdir("app_root");
        var previousRoot = AppPaths.TestDataRoot.Value;
        AppPaths.TestDataRoot.Value = fakeDataRoot;

        try
        {
            var expectedVision = Path.Combine(fakeDataRoot, "debug", "vision");
            Assert.Equal(expectedVision, HifDebugVisionGuard.DefaultVisionDirectory);

            Directory.CreateDirectory(expectedVision);
            var oldImg = CreateSizedFile(expectedVision, "old.jpg", 700, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
            var newImg = CreateSizedFile(expectedVision, "new.jpg", 700, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

            var result = HifDebugVisionGuard.Prune(maxBytes: 1000, targetBytes: 700);

            Assert.Equal(1, result.DeletedFiles);
            Assert.False(File.Exists(oldImg));
            Assert.True(File.Exists(newImg));
        }
        finally
        {
            AppPaths.TestDataRoot.Value = previousRoot;
        }
    }

    [Fact]
    public async Task TriggerAsync_IsSingleFlightNonBlockingAndResetsAfterCompletionOrFault()
    {
        var token = TestContext.Current.CancellationToken;
        var started = new ManualResetEventSlim(false);
        var release = new ManualResetEventSlim(false);
        var executions = 0;

        var first = HifDebugVisionGuard.TriggerCoreAsync(() =>
        {
            Interlocked.Increment(ref executions);
            started.Set();
            release.Wait(TimeSpan.FromSeconds(5), token);
        });

        Assert.True(started.Wait(TimeSpan.FromSeconds(5), token));

        // Re-entrant trigger while first run is active must return immediately without running work.
        var skipped = HifDebugVisionGuard.TriggerCoreAsync(() => Interlocked.Increment(ref executions));
        Assert.True(skipped.IsCompletedSuccessfully);
        Assert.Equal(1, Volatile.Read(ref executions));

        release.Set();
        await first.WaitAsync(TimeSpan.FromSeconds(5), token);

        // Even if a background run faults internally, the guard resets and swallows the exception.
        var faulted = HifDebugVisionGuard.TriggerCoreAsync(() =>
        {
            Interlocked.Increment(ref executions);
            throw new InvalidOperationException("boom");
        });
        await faulted.WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.Equal(2, Volatile.Read(ref executions));

        // End-to-end public TriggerAsync runs cleanly after previous completion/fault.
        var visionDir = CreateSubdir("trigger_e2e");
        var oldFile = CreateSizedFile(visionDir, "old.png", 800, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var newFile = CreateSizedFile(visionDir, "new.png", 800, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 1000, targetBytes: 800)
            .WaitAsync(TimeSpan.FromSeconds(5), token);

        Assert.False(File.Exists(oldFile));
        Assert.True(File.Exists(newFile));
    }

    [Fact]
    public async Task TriggerAsync_RepeatedConsecutiveTriggers_AreIdempotentAndPruneAfterMultiRoundGrowth()
    {
        var token = TestContext.Current.CancellationToken;
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("multi_round_growth");

        // T=0: empty directory stays a silent no-op.
        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.Empty(LoggerHelper.Messages.Value);

        // Round 1 produces 2700 B (> 2000 B); round-end trigger prunes oldest down to <= 1500 B.
        var r1Old = CreateSizedFile(visionDir, "r1_1.jpg", 900, new DateTime(2026, 1, 1, 0, 1, 0, DateTimeKind.Utc));
        var r1Mid = CreateSizedFile(visionDir, "r1_2.jpg", 900, new DateTime(2026, 1, 1, 0, 2, 0, DateTimeKind.Utc));
        var r1Keep = CreateSizedFile(visionDir, "r1_3.jpg", 900, new DateTime(2026, 1, 1, 0, 3, 0, DateTimeKind.Utc));

        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.False(File.Exists(r1Old));
        Assert.False(File.Exists(r1Mid));
        Assert.True(File.Exists(r1Keep));
        Assert.Single(LoggerHelper.Messages.Value);

        // Immediate consecutive triggers (e.g. round progress followed by StopTask) are idempotent no-ops.
        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.True(File.Exists(r1Keep));
        Assert.Single(LoggerHelper.Messages.Value);

        // Round 2 adds 1800 B (total 2700 B > 2000 B); second-wave trigger prunes oldest to <= 1500 B.
        var r2Old = CreateSizedFile(visionDir, "r2_1.jpg", 600, new DateTime(2026, 1, 1, 0, 4, 0, DateTimeKind.Utc));
        var r2Keep1 = CreateSizedFile(visionDir, "r2_2.jpg", 600, new DateTime(2026, 1, 1, 0, 5, 0, DateTimeKind.Utc));
        var r2Keep2 = CreateSizedFile(visionDir, "r2_3.jpg", 600, new DateTime(2026, 1, 1, 0, 6, 0, DateTimeKind.Utc));

        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.False(File.Exists(r1Keep));
        Assert.False(File.Exists(r2Old));
        Assert.True(File.Exists(r2Keep1));
        Assert.True(File.Exists(r2Keep2));
        Assert.Equal(2, LoggerHelper.Messages.Value.Count);

        // Consecutive StopTask trigger after round 2 remains idempotent.
        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.True(File.Exists(r2Keep1));
        Assert.True(File.Exists(r2Keep2));
        Assert.Equal(2, LoggerHelper.Messages.Value.Count);

        // Mid-round manual stop after partial Round 3 growth (total 2600 B > 2000 B) also prunes cleanly.
        var r3Keep1 = CreateSizedFile(visionDir, "r3_1.png", 700, new DateTime(2026, 1, 1, 0, 7, 0, DateTimeKind.Utc));
        var r3Keep2 = CreateSizedFile(visionDir, "r3_2.png", 700, new DateTime(2026, 1, 1, 0, 8, 0, DateTimeKind.Utc));

        await HifDebugVisionGuard.TriggerAsync(visionDir, maxBytes: 2000, targetBytes: 1500)
            .WaitAsync(TimeSpan.FromSeconds(5), token);
        Assert.False(File.Exists(r2Keep1));
        Assert.False(File.Exists(r2Keep2));
        Assert.True(File.Exists(r3Keep1));
        Assert.True(File.Exists(r3Keep2));
        Assert.Equal(3, LoggerHelper.Messages.Value.Count);
    }

    [Fact]
    public void Prune_RootDirectoryReparsePoint_IsRejectedWithoutScanningOrDeleting()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var externalTarget = CreateSubdir("external_root_target");
        var extOld = CreateSizedFile(externalTarget, "ext_old.jpg", 900, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var extNew = CreateSizedFile(externalTarget, "ext_new.jpg", 900, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));
        var visionLink = Path.Combine(_sandbox.FullName, "vision_root_link");

        CreateDirectoryReparsePoint(visionLink, externalTarget);
        try
        {
            Assert.True((File.GetAttributes(visionLink) & FileAttributes.ReparsePoint) != 0);

            var directResult = HifDebugVisionGuard.Prune(visionLink, maxBytes: 1000, targetBytes: 500);
            Assert.Equal(HifDebugVisionPruneResult.Empty, directResult);

            // Trailing directory separator must not bypass root ReparsePoint detection.
            var trailingResult = HifDebugVisionGuard.Prune(
                visionLink + Path.DirectorySeparatorChar,
                maxBytes: 1000,
                targetBytes: 500);
            Assert.Equal(HifDebugVisionPruneResult.Empty, trailingResult);

            Assert.True(File.Exists(extOld));
            Assert.True(File.Exists(extNew));
            Assert.Empty(LoggerHelper.Messages.Value);
        }
        finally
        {
            if (Directory.Exists(visionLink))
                Directory.Delete(visionLink, recursive: false);
        }
    }

    [Fact]
    public void Prune_NestedDirectoryReparsePoint_IsSkippedWhilePruningLocalImages()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var visionDir = CreateSubdir("vision_with_nested_link");
        var externalTarget = CreateSubdir("external_nested_target");
        var extOldest = CreateSizedFile(externalTarget, "ext_oldest.jpg", 5000, new DateTime(2020, 1, 1, 0, 0, 0, DateTimeKind.Utc));
        var nestedLink = Path.Combine(visionDir, "linked_out");

        CreateDirectoryReparsePoint(nestedLink, externalTarget);
        try
        {
            Assert.True((File.GetAttributes(nestedLink) & FileAttributes.ReparsePoint) != 0);

            var localOld = CreateSizedFile(visionDir, "local_old.jpg", 700, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
            var localNew = CreateSizedFile(visionDir, "local_new.png", 700, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

            var result = HifDebugVisionGuard.Prune(visionDir, maxBytes: 1000, targetBytes: 700);

            Assert.Equal(2, result.ScannedFiles);
            Assert.Equal(1, result.DeletedFiles);
            Assert.Equal(700, result.RemainingBytes);
            Assert.True(File.Exists(extOldest));
            Assert.False(File.Exists(localOld));
            Assert.True(File.Exists(localNew));
            Assert.Single(LoggerHelper.Messages.Value);
        }
        finally
        {
            if (Directory.Exists(nestedLink))
                Directory.Delete(nestedLink, recursive: false);
        }
    }

    [Fact]
    public void Prune_FilePathAsVisionRootAndQuotaBoundaries_HandleSafely()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var holder = CreateSubdir("safety_boundaries");
        var fileAsRoot = CreateSizedFile(holder, "not_a_dir.jpg", 1000, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));

        Assert.Equal(HifDebugVisionPruneResult.Empty, HifDebugVisionGuard.Prune(fileAsRoot, maxBytes: 100, targetBytes: 50));
        Assert.True(File.Exists(fileAsRoot));
        Assert.Empty(LoggerHelper.Messages.Value);

        // Trailing separator on a real directory still prunes normally, and targetBytes > maxBytes clamps to maxBytes.
        var clampHighDir = CreateSubdir("clamp_high_target");
        var oldHigh = CreateSizedFile(clampHighDir, "a.jpg", 600, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));
        var newHigh = CreateSizedFile(clampHighDir, "b.jpg", 600, new DateTime(2026, 1, 1, 0, 0, 2, DateTimeKind.Utc));

        var clampHigh = HifDebugVisionGuard.Prune(
            clampHighDir + Path.DirectorySeparatorChar,
            maxBytes: 1000,
            targetBytes: 5000);
        Assert.Equal(1, clampHigh.DeletedFiles);
        Assert.Equal(600, clampHigh.RemainingBytes);
        Assert.False(File.Exists(oldHigh));
        Assert.True(File.Exists(newHigh));

        // Negative targetBytes clamps to 0 and clears down to 0 bytes safely.
        var clampLowDir = CreateSubdir("clamp_low_target");
        var lowFile = CreateSizedFile(clampLowDir, "only.png", 600, new DateTime(2026, 1, 1, 0, 0, 1, DateTimeKind.Utc));

        var clampLow = HifDebugVisionGuard.Prune(clampLowDir, maxBytes: 500, targetBytes: -100);
        Assert.Equal(1, clampLow.DeletedFiles);
        Assert.Equal(0, clampLow.RemainingBytes);
        Assert.False(File.Exists(lowFile));
    }

    private static void CreateDirectoryReparsePoint(string linkPath, string targetPath)
    {
        try
        {
            Directory.CreateSymbolicLink(linkPath, targetPath);
        }
        catch (Exception ex) when (OperatingSystem.IsWindows()
            && (ex is UnauthorizedAccessException or IOException))
        {
            var startInfo = new ProcessStartInfo
            {
                FileName = "cmd.exe",
                Arguments = $"/c mklink /J \"{linkPath}\" \"{targetPath}\"",
                CreateNoWindow = true,
                UseShellExecute = false,
                RedirectStandardOutput = true,
                RedirectStandardError = true
            };
            using var process = Process.Start(startInfo)
                ?? throw new InvalidOperationException("Failed to start cmd.exe for mklink /J.");
            var stdout = process.StandardOutput.ReadToEnd();
            var stderr = process.StandardError.ReadToEnd();
            if (!process.WaitForExit(10_000) || process.ExitCode != 0)
            {
                throw new InvalidOperationException(
                    $"mklink /J failed (exit={process.ExitCode}): {stderr} {stdout}".Trim());
            }
        }
    }

    private string CreateSubdir(string name) =>
        Directory.CreateDirectory(Path.Combine(_sandbox.FullName, name)).FullName;

    private static string CreateSizedFile(string directory, string name, int bytes, DateTime lastWriteUtc)
    {
        var path = Path.Combine(directory, name);
        using (var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None))
            fs.SetLength(bytes);
        File.SetLastWriteTimeUtc(path, lastWriteUtc);
        return path;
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
            // Ignore temp cleanup errors.
        }
    }
    }
}

namespace MFAAvalonia.Helper
{
    // Provide isolated AppPaths.DataRoot in Core.Tests without pulling Avalonia/Serilog dependencies.
    internal static class AppPaths
    {
        internal static readonly AsyncLocal<string?> TestDataRoot = new();
        public static string DataRoot => TestDataRoot.Value
            ?? AppContext.BaseDirectory.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
    }
}
