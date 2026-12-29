using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using Newtonsoft.Json.Linq;
using Serilog;
using Serilog.Core;
using Serilog.Events;
using System;
using System.Collections.Concurrent;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.OptionDefaults.Tests;

[Collection("Focus content")]
public class HifUpdateServiceTests(OptionControlsTestSession fixture) : IClassFixture<OptionControlsTestSession>
{
    private const string SampleOperationId = "0123456789abcdef0123456789abcdef";

    [Theory]
    [InlineData(null)]
    [InlineData("")]
    [InlineData("   ")]
    public void TryResolveHttpProxyUrl_EmptyAddress_ReturnsFalseWithoutWarning(string? raw)
    {
        var ok = HifUpdateService.TryResolveHttpProxyUrl(
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            raw,
            out var normalized,
            out var safeDisplay,
            out var warning);

        Assert.False(ok);
        Assert.Null(normalized);
        Assert.Null(safeDisplay);
        Assert.Null(warning);
    }

    [Fact]
    public void TryResolveHttpProxyUrl_HttpWithCredentials_RedactsUserInfoInSafeDisplay()
    {
        var ok = HifUpdateService.TryResolveHttpProxyUrl(
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            "http://alice:s3cr3t@127.0.0.1:7890",
            out var normalized,
            out var safeDisplay,
            out var warning);

        Assert.True(ok);
        Assert.Equal("http://alice:s3cr3t@127.0.0.1:7890", normalized);
        Assert.Equal("http://127.0.0.1:7890", safeDisplay);
        Assert.DoesNotContain("alice", safeDisplay, StringComparison.Ordinal);
        Assert.DoesNotContain("s3cr3t", safeDisplay, StringComparison.Ordinal);
        Assert.Null(warning);
    }

    [Theory]
    [InlineData("127.0.0.1:7890", "http://127.0.0.1:7890")]
    [InlineData("https://proxy.example.com:8443", "https://proxy.example.com:8443")]
    public void TryResolveHttpProxyUrl_ValidHttpOrHttps_NormalizesUrl(string raw, string expected)
    {
        var ok = HifUpdateService.TryResolveHttpProxyUrl(
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            raw,
            out var normalized,
            out var safeDisplay,
            out var warning);

        Assert.True(ok);
        Assert.Equal(expected, normalized);
        Assert.Equal(expected, safeDisplay);
        Assert.Null(warning);
    }

    [Theory]
    [InlineData(VersionUpdateSettingsUserControlModel.UpdateProxyType.Socks5, "127.0.0.1:1080")]
    [InlineData(VersionUpdateSettingsUserControlModel.UpdateProxyType.Http, "socks5://127.0.0.1:1080")]
    [InlineData(VersionUpdateSettingsUserControlModel.UpdateProxyType.Http, "socks://127.0.0.1:1080")]
    public void TryResolveHttpProxyUrl_Socks5_IgnoredWithWarning(
        VersionUpdateSettingsUserControlModel.UpdateProxyType proxyType,
        string raw)
    {
        var ok = HifUpdateService.TryResolveHttpProxyUrl(
            proxyType,
            raw,
            out var normalized,
            out var safeDisplay,
            out var warning);

        Assert.False(ok);
        Assert.Null(normalized);
        Assert.Null(safeDisplay);
        Assert.NotNull(warning);
        Assert.Contains("SOCKS5", warning, StringComparison.OrdinalIgnoreCase);
    }

    [Theory]
    [InlineData("ftp://127.0.0.1:21")]
    [InlineData(":7890")]
    [InlineData("not a valid url")]
    public void TryResolveHttpProxyUrl_InvalidFormat_IgnoredWithWarning(string raw)
    {
        var ok = HifUpdateService.TryResolveHttpProxyUrl(
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            raw,
            out var normalized,
            out var safeDisplay,
            out var warning);

        Assert.False(ok);
        Assert.Null(normalized);
        Assert.Null(safeDisplay);
        Assert.NotNull(warning);
        Assert.Contains("无效", warning, StringComparison.Ordinal);
    }

    [Fact]
    public void ShouldPrepareUpdate_ReinstallAndPackageOverrideExistingPending()
    {
        var pending = new JObject { ["operation"] = "op.json" };

        Assert.True(HifUpdateService.ShouldPrepareUpdate(null, null, false));
        Assert.False(HifUpdateService.ShouldPrepareUpdate(pending, null, false));
        Assert.True(HifUpdateService.ShouldPrepareUpdate(pending, "local.zip", false));
        Assert.True(HifUpdateService.ShouldPrepareUpdate(pending, null, true));
    }

    [Fact]
    public void TryResolvePreparedOperation_ValidatesPreparedStateAndRejectsStaleOrMissing()
    {
        using var dir = new TempDirectoryScope();
        var dataRoot = dir.Path;
        var tempDir = Path.Combine(dataRoot, "temp");
        var stage = Path.Combine(tempDir, "hif-updates", SampleOperationId);
        var opPath = Path.Combine(stage, "operation.json");
        Directory.CreateDirectory(stage);

        var op = new JObject
        {
            ["id"] = SampleOperationId,
            ["root"] = dataRoot,
            ["stage"] = stage,
            ["version"] = "v261229.1",
            ["state"] = "prepared"
        };
        File.WriteAllText(opPath, op.ToString());
        var pending = new JObject { ["operation"] = opPath };

        Assert.True(HifUpdateService.TryResolvePreparedOperation(pending, out var resolvedPath, out var resolvedOp, out var reason, dataRoot, tempDir));
        Assert.Equal(opPath, resolvedPath);
        Assert.Equal("prepared", resolvedOp?.Value<string>("state"));
        Assert.Equal(string.Empty, reason);

        op["state"] = "cancelled";
        File.WriteAllText(opPath, op.ToString());
        Assert.False(HifUpdateService.TryResolvePreparedOperation(pending, out _, out _, out reason, dataRoot, tempDir));
        Assert.Contains("已失效", reason, StringComparison.Ordinal);

        File.Delete(opPath);
        Assert.False(HifUpdateService.TryResolvePreparedOperation(pending, out _, out _, out reason, dataRoot, tempDir));
        Assert.Contains("已失效", reason, StringComparison.Ordinal);
    }

    [Fact]
    public Task ClearPendingOnChannelChanged_ClearsPendingAndRefreshesStatus() => RunOnUiThread(() =>
    {
        var pendingField = typeof(HifUpdateService).GetField("_pending", BindingFlags.Static | BindingFlags.NonPublic)!;
        var checkingProp = typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsChecking))!;
        var previousPending = pendingField.GetValue(null);
        var previousStatus = HifUpdateService.Status;
        var previousChecking = HifUpdateService.IsChecking;
        try
        {
            checkingProp.SetValue(null, false);
            pendingField.SetValue(null, new JObject { ["operation"] = Path.Combine(Path.GetTempPath(), "non-existent", "operation.json") });

            HifUpdateService.ClearPendingOnChannelChanged();

            Assert.Null(pendingField.GetValue(null));
            Assert.Contains("请重新检查更新", HifUpdateService.Status, StringComparison.Ordinal);

            // 无 _pending 时切渠道也应刷新状态提示重新检查。
            HifUpdateService.SetStatus("无更新，当前 HIF 版本为 v261228.1。", log: false);
            HifUpdateService.ClearPendingOnChannelChanged();
            Assert.Contains("请重新检查更新", HifUpdateService.Status, StringComparison.Ordinal);

            // 忙碌期间切换保护：不清空正在进行的操作。
            var busyPending = new JObject { ["operation"] = "busy.json" };
            pendingField.SetValue(null, busyPending);
            checkingProp.SetValue(null, true);
            HifUpdateService.ClearPendingOnChannelChanged();
            Assert.Same(busyPending, pendingField.GetValue(null));
        }
        finally
        {
            checkingProp.SetValue(null, previousChecking);
            pendingField.SetValue(null, previousPending);
            HifUpdateService.SetStatus(previousStatus, log: false);
        }
    });

    [Fact]
    public void TryClearPreparedPendingFile_RemovesPreparedOnlyAndPreservesRecoveryStates()
    {
        using var dir = new TempDirectoryScope();
        var pendingPath = Path.Combine(dir.Path, "hif-update-pending.json");
        var opPath = Path.Combine(dir.Path, "operation.json");

        File.WriteAllText(pendingPath, new JObject { ["operation"] = opPath, ["state"] = "installing" }.ToString());
        HifUpdateService.TryClearPreparedPendingFile(opPath, pendingPath);
        Assert.True(File.Exists(pendingPath));

        File.WriteAllText(pendingPath, new JObject { ["operation"] = opPath, ["state"] = "prepared" }.ToString());
        HifUpdateService.TryClearPreparedPendingFile(opPath, pendingPath);
        Assert.False(File.Exists(pendingPath));
    }

    [Fact]
    public Task SetStatus_RespectsLogFlagAndDeduplicatesMilestones() => RunOnUiThread(() =>
    {
        var loggerField = typeof(LoggerHelper).GetField("_logger", BindingFlags.Static | BindingFlags.NonPublic)!;
        var previousLogger = loggerField.GetValue(null);
        var previousStatus = HifUpdateService.Status;
        var sink = new RecordingSink();
        using var logger = new LoggerConfiguration().WriteTo.Sink(sink).CreateLogger();
        loggerField.SetValue(null, logger);
        var changeCount = 0;
        Action onChanged = () => changeCount++;
        HifUpdateService.Changed += onChanged;
        try
        {
            HifUpdateService.SetStatus("初始测试状态", log: false);
            Assert.Empty(sink.Events);
            Assert.Equal(1, changeCount);

            HifUpdateService.SetStatus("正在准备 HIF 更新", log: true);
            Assert.Single(sink.Events);

            // 相同里程碑文案不重复刷日志。
            HifUpdateService.SetStatus("正在准备 HIF 更新", log: true);
            Assert.Single(sink.Events);

            // 高频下载进度与倒计时不写日志文件，但仍更新 Status 并触发 Changed。
            HifUpdateService.SetStatus("正在下载完整包 12 MB / 100 MB", log: false);
            HifUpdateService.SetStatus("9 秒后安装并重启，可取消。", log: false);
            Assert.Equal("9 秒后安装并重启，可取消。", HifUpdateService.Status);
            Assert.Single(sink.Events);
            Assert.Equal(5, changeCount);
        }
        finally
        {
            HifUpdateService.Changed -= onChanged;
            HifUpdateService.SetStatus(previousStatus, log: false);
            loggerField.SetValue(null, previousLogger);
        }
    });

    [Fact]
    public void CancelMarkerAndCleanup_ProtectPreparedStageAndCleanAbortedPreparation()
    {
        using var dir = new TempDirectoryScope();
        var updatesRoot = Path.Combine(dir.Path, "hif-updates");
        var pendingPath = Path.Combine(dir.Path, "hif-update-pending.json");
        var stage = Path.Combine(updatesRoot, SampleOperationId);
        Directory.CreateDirectory(stage);
        File.WriteAllText(Path.Combine(stage, "partial.zip"), "partial");
        File.WriteAllText(pendingPath, new JObject
        {
            ["operation"] = Path.Combine(stage, "operation.json"),
            ["state"] = "preparing"
        }.ToString());

        Assert.True(HifUpdateService.TryWriteCancelMarker(stage, updatesRoot));
        Assert.True(File.Exists(Path.Combine(stage, "cancel")));

        HifUpdateService.CleanupAbortedPreparationStage(stage, removeStageDirectory: true, pendingPath, updatesRoot);
        Assert.False(Directory.Exists(stage));
        Assert.False(File.Exists(pendingPath));

        // 已生成 operation.json 的 prepared stage 绝不写 cancel、绝不删除。
        Directory.CreateDirectory(stage);
        var opPath = Path.Combine(stage, "operation.json");
        File.WriteAllText(opPath, "{}");
        File.WriteAllText(pendingPath, new JObject { ["operation"] = opPath, ["state"] = "prepared" }.ToString());
        Assert.False(HifUpdateService.TryWriteCancelMarker(stage, updatesRoot));
        Assert.False(File.Exists(Path.Combine(stage, "cancel")));
        HifUpdateService.CleanupAbortedPreparationStage(stage, removeStageDirectory: true, pendingPath, updatesRoot);
        Assert.True(Directory.Exists(stage));
        Assert.True(File.Exists(pendingPath));
    }

    [Fact]
    public void ExtractToolErrorMessageAndParseToolOutput_HandleMultilineAndEmptyStreams()
    {
        Assert.Equal("network unavailable", HifUpdateService.ExtractToolErrorMessage("network unavailable\n", 1));
        Assert.Contains("退出码 42", HifUpdateService.ExtractToolErrorMessage("  \r\n ", 42), StringComparison.Ordinal);

        var traceback = "Traceback (most recent call last):\n  File \"hif_update.py\", line 248\nValueError: 新版运行环境检查失败：missing key\nzh-Hant.json mismatch\n";
        var extracted = HifUpdateService.ExtractToolErrorMessage(traceback, 1);
        Assert.Contains("ValueError: 新版运行环境检查失败", extracted, StringComparison.Ordinal);
        Assert.Contains("zh-Hant.json mismatch", extracted, StringComparison.Ordinal);

        var parsed = HifUpdateService.ParseToolOutput("log line\n{\"update_available\":false}\n", "check");
        Assert.False(parsed.Value<bool>("update_available"));
        Assert.Throws<IOException>(() => HifUpdateService.ParseToolOutput("  \n", "check"));
        Assert.Throws<IOException>(() => HifUpdateService.ParseToolOutput("not-json", "check"));
    }

    [Fact]
    public void WriteTextAtomicAndLocalPackageValidation_WorkAsExpected()
    {
        using var dir = new TempDirectoryScope();
        var ackPath = Path.Combine(dir.Path, "startup.ok");
        HifUpdateService.WriteTextAtomic(ackPath, SampleOperationId + ":v261229.1");
        var bytes = File.ReadAllBytes(ackPath);
        Assert.False(bytes.Length >= 3 && bytes[0] == 0xEF && bytes[1] == 0xBB && bytes[2] == 0xBF);
        Assert.Equal(SampleOperationId + ":v261229.1", HifUpdateService.ReadAllTextShared(ackPath));

        Assert.True(HifUpdateService.IsSupportedLocalPackage("MaaGakumasu-HIF-win-x64-v261229.1.zip"));
        Assert.False(HifUpdateService.IsSupportedLocalPackage("package.7z"));
        Assert.False(HifUpdateService.IsSupportedLocalPackage("package.tar.gz"));

        var zipPath = Path.Combine(dir.Path, "MaaGakumasu-HIF-win-x64-v261229.1.zip");
        File.WriteAllText(zipPath, "zip");
        Assert.False(HifUpdateService.TryValidateLocalPackage(zipPath, out var missingShaError));
        Assert.Contains(".sha256", missingShaError, StringComparison.Ordinal);

        File.WriteAllText(zipPath + ".sha256", "deadbeef  MaaGakumasu-HIF-win-x64-v261229.1.zip");
        Assert.True(HifUpdateService.TryValidateLocalPackage(zipPath, out var okError));
        Assert.Equal(string.Empty, okError);
    }

    [Fact]
    public void IsBusyAndCanCancel_CoverCheckingPreparingCommittingAndVerifyingStates()
    {
        var checkingProp = typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsChecking))!;
        var committingProp = typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsCommitting))!;
        var verifyingProp = typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsVerifyingStartup))!;
        var cancellationField = typeof(HifUpdateService).GetField("_cancellation", BindingFlags.Static | BindingFlags.NonPublic)!;
        var closingField = typeof(HifUpdateService).GetField("_closingOperation", BindingFlags.Static | BindingFlags.NonPublic)!;

        var prevChecking = HifUpdateService.IsChecking;
        var prevCommitting = HifUpdateService.IsCommitting;
        var prevVerifying = HifUpdateService.IsVerifyingStartup;
        var prevCancellation = cancellationField.GetValue(null);
        var prevClosing = closingField.GetValue(null);

        using var cts = new CancellationTokenSource();
        try
        {
            checkingProp.SetValue(null, false);
            committingProp.SetValue(null, false);
            verifyingProp.SetValue(null, false);
            cancellationField.SetValue(null, null);
            closingField.SetValue(null, null);
            Assert.False(HifUpdateService.IsBusy);
            Assert.False(HifUpdateService.CanCancel);

            checkingProp.SetValue(null, true);
            Assert.True(HifUpdateService.IsBusy);
            checkingProp.SetValue(null, false);

            cancellationField.SetValue(null, cts);
            Assert.True(HifUpdateService.IsBusy);
            Assert.True(HifUpdateService.CanCancel);

            committingProp.SetValue(null, true);
            Assert.True(HifUpdateService.IsBusy);
            Assert.False(HifUpdateService.CanCancel);

            committingProp.SetValue(null, false);
            closingField.SetValue(null, new JObject());
            Assert.False(HifUpdateService.CanCancel);

            closingField.SetValue(null, null);
            cancellationField.SetValue(null, null);
            verifyingProp.SetValue(null, true);
            Assert.True(HifUpdateService.IsBusy);
        }
        finally
        {
            checkingProp.SetValue(null, prevChecking);
            committingProp.SetValue(null, prevCommitting);
            verifyingProp.SetValue(null, prevVerifying);
            cancellationField.SetValue(null, prevCancellation);
            closingField.SetValue(null, prevClosing);
        }
    }

    [Fact]
    public async Task UpdateAsync_StalePending_ClearsPendingAndResetsBusyState()
    {
        if (!OperatingSystem.IsWindows()) return;

        await fixture.Session.Dispatch(async () =>
        {
            using var context = new OptionControlsTestContext();
            var pendingField = typeof(HifUpdateService).GetField("_pending", BindingFlags.Static | BindingFlags.NonPublic)!;
            var verifyingProp = typeof(HifUpdateService).GetProperty(nameof(HifUpdateService.IsVerifyingStartup))!;
            var previousPending = pendingField.GetValue(null);
            var previousVerifying = HifUpdateService.IsVerifyingStartup;
            var previousStatus = HifUpdateService.Status;
            try
            {
                verifyingProp.SetValue(null, false);
                pendingField.SetValue(null, new JObject
                {
                    ["operation"] = Path.Combine(Path.GetTempPath(), "missing-hif-op-" + Guid.NewGuid().ToString("N"), "operation.json")
                });

                await HifUpdateService.UpdateAsync();
                Dispatcher.UIThread.RunJobs();

                Assert.Null(pendingField.GetValue(null));
                Assert.False(HifUpdateService.IsBusy);
                Assert.Contains("已失效", HifUpdateService.Status, StringComparison.Ordinal);
            }
            finally
            {
                verifyingProp.SetValue(null, previousVerifying);
                pendingField.SetValue(null, previousPending);
                HifUpdateService.SetStatus(previousStatus, log: false);
            }
        }, CancellationToken.None);
    }

    private Task RunOnUiThread(Action action) => fixture.Session.Dispatch(() =>
    {
        action();
        Dispatcher.UIThread.RunJobs();
    }, CancellationToken.None);

    private sealed class RecordingSink : ILogEventSink
    {
        public ConcurrentQueue<LogEvent> Events { get; } = new();
        public void Emit(LogEvent logEvent) => Events.Enqueue(logEvent);
    }

    private sealed class TempDirectoryScope : IDisposable
    {
        public string Path { get; } = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "mfa-hif-update-" + Guid.NewGuid().ToString("N"));
        public TempDirectoryScope() => Directory.CreateDirectory(Path);
        public void Dispose()
        {
            try { if (Directory.Exists(Path)) Directory.Delete(Path, true); } catch { }
        }
    }
}
