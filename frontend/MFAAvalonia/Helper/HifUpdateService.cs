using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Threading;
using MFAAvalonia.Configuration;
using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper.Converters;
using MFAAvalonia.ViewModels.UsersControls.Settings;
using MFAAvalonia.Views.Pages.Hif;
using MFAAvalonia.Views.Windows;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using SukiUI.Dialogs;
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;

namespace MFAAvalonia.Helper;

/// <summary>Preparation may run alongside tasks; only the installation barrier blocks new work.</summary>
public static class HifUpdateService
{
    private static readonly SemaphoreSlim CheckGate = new(1, 1);
    private static readonly SemaphoreSlim UpdateGate = new(1, 1);
    private static readonly Regex OperationIdRegex = new("^[a-f0-9]{32}$", RegexOptions.Compiled);
    private static readonly Regex PythonExceptionLineRegex = new(@"^[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception):", RegexOptions.Compiled);
    private static readonly JsonLoadSettings JsoncLoadSettings = new() { CommentHandling = CommentHandling.Ignore };
    private static readonly UTF8Encoding Utf8NoBom = new(false);
    private static CancellationTokenSource? _cancellation;
    private static DateTime _lastCheck = DateTime.MinValue;
    private static DispatcherTimer? _timer;
    private static JObject? _pending;
    private static JObject? _closingOperation;
    private static volatile string? _activeStageDirectory;
    private static int _initialized;
    private static long _saveFailures;
    private static volatile bool _isCommitting;
    private static bool _confirmationOpen;
    public static bool IsChecking { get; private set; }
    public static bool IsCommitting { get => _isCommitting; private set => _isCommitting = value; }
    public static bool SuppressStartup { get; } = !string.IsNullOrEmpty(Environment.GetEnvironmentVariable("HIF_UPDATE_OPERATION"));
    public static bool IsVerifyingStartup { get; private set; } = SuppressStartup;
    public static string Status { get; private set; } = "HIF 完整包更新";
    public static bool CanCancel => _cancellation != null && !IsCommitting && _closingOperation == null;
    public static bool IsBusy => IsChecking || _cancellation != null || IsCommitting || IsVerifyingStartup;
    public static event Action? Changed;
    private static string PendingFile => Path.Combine(AppPaths.TempDirectory, "hif-update-pending.json");
    private static string UpdatesDirectory => Path.Combine(AppPaths.TempDirectory, "hif-updates");
    private static string Channel => ConfigurationManager.Current.GetValue(ConfigurationKeys.HifUpdateChannelIndex, 1) == 0 ? "autobuild" : "stable";

    internal static bool ShouldLogStatusChange(string? previousStatus, string nextStatus, bool log)
        => log && !string.Equals(previousStatus, nextStatus, StringComparison.Ordinal);

    internal static void SetStatus(string text, bool log = true)
    {
        DispatcherHelper.RunOnMainThread(() =>
        {
            if (ShouldLogStatusChange(Status, text, log)) LoggerHelper.Info("HIF 更新状态：" + text);
            Status = text;
            Changed?.Invoke();
        });
    }

    private static void NotifyChanged() => DispatcherHelper.PostOnMainThread(() => Changed?.Invoke());

    internal static string ReadAllTextShared(string path)
    {
        using var reader = new StreamReader(new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete), Encoding.UTF8, true);
        return reader.ReadToEnd();
    }

    internal static void WriteTextAtomic(string path, string content)
    {
        var directory = Path.GetDirectoryName(path);
        if (!string.IsNullOrEmpty(directory))
            Directory.CreateDirectory(directory);
        var tempPath = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            using (var stream = new FileStream(tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            using (var writer = new StreamWriter(stream, Utf8NoBom))
            {
                writer.Write(content);
                writer.Flush();
                stream.Flush(true);
            }
            File.Move(tempPath, path, overwrite: true);
        }
        finally
        {
            try { if (File.Exists(tempPath)) File.Delete(tempPath); } catch { }
        }
    }

    internal static bool IsSupportedLocalPackage(string? packagePath) =>
        !string.IsNullOrWhiteSpace(packagePath)
        && Path.GetFileName(packagePath).EndsWith(".zip", StringComparison.OrdinalIgnoreCase);

    internal static bool TryValidateLocalPackage(string? packagePath, out string error)
    {
        error = string.Empty;
        if (!IsSupportedLocalPackage(packagePath))
        {
            error = "HIF 本地更新仅支持 .zip 完整安装包。";
            return false;
        }
        var fullPath = Path.GetFullPath(packagePath!);
        if (!File.Exists(fullPath))
        {
            error = $"本地更新包不存在：{fullPath}";
            return false;
        }
        var checksumPath = fullPath + ".sha256";
        if (!File.Exists(checksumPath))
        {
            error = $"安装包旁缺少同名校验文件：{Path.GetFileName(checksumPath)}";
            return false;
        }
        return true;
    }

    private static JObject ReadOperation(string path) => ReadOperation(path, AppPaths.DataRoot, AppPaths.TempDirectory);

    internal static JObject ReadOperation(string path, string dataRoot, string tempDirectory)
    {
        var full = Path.GetFullPath(path);
        var op = JObject.Parse(ReadAllTextShared(full));
        var id = op.Value<string>("id") ?? "";
        if (!OperationIdRegex.IsMatch(id)
            || !string.Equals(Path.GetFullPath(op.Value<string>("root") ?? ""), Path.GetFullPath(dataRoot), StringComparison.OrdinalIgnoreCase)
            || !string.Equals(full, Path.Combine(Path.GetFullPath(tempDirectory), "hif-updates", id, "operation.json"), StringComparison.OrdinalIgnoreCase))
            throw new IOException("更新任务不属于当前程序目录。");
        return op;
    }

    private static async Task<JObject> ReadOperationWithRetryAsync(string path, int maxAttempts = 10, int delayMs = 100)
    {
        Exception? lastError = null;
        for (var attempt = 0; attempt < maxAttempts; attempt++)
        {
            try
            {
                return ReadOperation(path);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
            {
                lastError = ex;
                if (attempt + 1 < maxAttempts) await Task.Delay(delayMs);
            }
        }
        throw lastError ?? new IOException("无法读取更新操作记录。");
    }

    private static void ValidateStartupConfigFiles()
    {
        if (!Directory.Exists(AppPaths.ConfigDirectory))
            return;
        var coreFiles = new[]
        {
            Path.Combine(AppPaths.ConfigDirectory, "config.json"),
            Path.Combine(AppPaths.ConfigDirectory, "maa_option.json"),
            Path.Combine(AppPaths.ConfigDirectory, "hif", "strategy_v2.json")
        };
        foreach (var file in coreFiles)
        {
            if (File.Exists(file))
                JToken.Parse(ReadAllTextShared(file), JsoncLoadSettings);
        }
        if (Directory.Exists(AppPaths.InstancesDirectory))
        {
            foreach (var file in Directory.EnumerateFiles(AppPaths.InstancesDirectory, "*.json", SearchOption.TopDirectoryOnly))
                JToken.Parse(ReadAllTextShared(file), JsoncLoadSettings);
        }
    }

    public static async Task InitializeAsync()
    {
        if (!HifLayout.IsIndependent || Interlocked.Exchange(ref _initialized, 1) != 0) return;
        if (!OperatingSystem.IsWindows())
        {
            IsVerifyingStartup = false;
            SetStatus("HIF 运行包只提供 Windows x64，完整包更新不可用。");
            return;
        }
        try
        {
            var restartOperation = Environment.GetEnvironmentVariable("HIF_UPDATE_OPERATION");
            if (!string.IsNullOrEmpty(restartOperation))
            {
                var restored = Environment.GetEnvironmentVariable("HIF_UPDATE_RESTORED") == "1";
                Environment.SetEnvironmentVariable("HIF_UPDATE_OPERATION", null);
                Environment.SetEnvironmentVariable("HIF_UPDATE_RESTORED", null);
                if (restored)
                {
                    // 旧版已恢复或根本没改动：不需要启动确认，先解除限制，读取结果失败也不影响运行任务。
                    IsVerifyingStartup = false;
                    NotifyChanged();
                    _lastCheck = DateTime.UtcNow;
                    var result = await ReadOperationWithRetryAsync(restartOperation);
                    if (result.Value<string>("state") == "failed")
                    {
                        var errorReason = result.Value<string>("error")?.Trim();
                        SetStatus(string.IsNullOrEmpty(errorReason)
                            ? "更新未安装，当前版本未改动。"
                            : "更新未安装，当前版本未改动：" + errorReason);
                        ToastHelper.Info("HIF 更新未安装", Status, 15);
                    }
                    else
                    {
                        SetStatus("更新失败，已恢复旧版和个人配置。备份与诊断记录已保留。");
                        ToastHelper.Info("HIF 更新已恢复", Status, 15);
                    }
                    return;
                }
                // 新版启动确认：确认前不运行任务；确认失败时安装器超时回滚并结束本进程。
                var op = await ReadOperationWithRetryAsync(restartOperation);
                var release = JObject.Parse(ReadAllTextShared(Path.Combine(AppPaths.DataRoot, "hif-release.json")));
                if (release.Value<string>("version") != op.Value<string>("version"))
                    throw new IOException("新版版本标识与更新记录不一致。");
                for (var attempt = 0; attempt < 60; attempt++)
                {
                    if (MaaProcessor.Interface?.Task != null && MaaProcessorManager.Instance.Current.ViewModel != null)
                        break;
                    await Task.Delay(250);
                }
                if (MaaProcessor.Interface?.Task == null || MaaProcessorManager.Instance.Current.ViewModel == null)
                    throw new IOException("新版实例或任务定义尚未加载。");
                VerifyPackagedFrameworkVersion(release);
                ValidateStartupConfigFiles();
                var stage = Path.GetDirectoryName(restartOperation)!;
                WriteTextAtomic(Path.Combine(stage, "startup.ok"), op.Value<string>("id") + ":" + op.Value<string>("version"));
                SetStatus("HIF 新版启动验证通过，正在等待安装程序确认完成…");
                var confirmedComplete = false;
                for (var attempt = 0; attempt < 480; attempt++)
                {
                    string? currentState = null;
                    try
                    {
                        currentState = ReadOperation(restartOperation).Value<string>("state");
                    }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
                    {
                        // 容忍安装器原子替换 operation.json 时的瞬态读冲突。
                    }
                    if (currentState == "complete")
                    {
                        confirmedComplete = true;
                        break;
                    }
                    if (currentState is "failed" or "rolled_back" or "rollback_failed")
                        throw new IOException(FormatInstallFailureState(currentState));
                    await Task.Delay(250);
                }
                if (!confirmedComplete) throw new IOException("安装程序尚未确认成功。");
                var installedVersion = op.Value<string>("display_version") ?? op.Value<string>("version");
                SetStatus(string.IsNullOrWhiteSpace(installedVersion)
                    ? "HIF 更新已完成，个人配置已恢复（本次重启不会自动开始任务）。"
                    : $"已更新至 HIF {installedVersion}，个人配置已恢复（本次重启不会自动开始任务）。");
                _lastCheck = DateTime.UtcNow;
                return;
            }
            if (File.Exists(PendingFile))
            {
                try
                {
                    var pointer = JObject.Parse(ReadAllTextShared(PendingFile));
                    var path = pointer.Value<string>("operation");
                    if (path != null && File.Exists(path))
                    {
                        var op = ReadOperation(path);
                        if (op.Value<string>("state") == "prepared")
                        {
                            _pending = pointer;
                            SetStatus("上次退出时有已下载的新版尚未安装，点击「更新」即可继续安装。");
                            ToastHelper.Info("HIF 更新待安装", Status, 15);
                        }
                        else if (op.Value<string>("state") is "installing" or "starting" or "rollback_failed" or "recovering")
                        {
                            SetStatus("上次更新未完成，请退出程序后双击程序根目录下的「recover_update_恢复更新.bat」恢复。");
                            ToastHelper.Info("HIF 更新需要恢复", Status, 15);
                            return;
                        }
                    }
                }
                catch (Exception ex)
                {
                    LoggerHelper.Warning($"读取待处理 HIF 更新记录失败，已忽略：{ex.Message}");
                }
            }
            if (AppRuntime.Args.TryGetValue("hif-update-package", out var localPackage))
            {
                await UpdateAsync(Path.GetFullPath(localPackage));
                return;
            }
            if (_pending == null) await CheckAsync(true);
        }
        catch (Exception error)
        {
            LoggerHelper.Error("HIF 更新初始化失败", error);
            SetStatus("HIF 更新初始化失败：" + error.Message);
        }
        finally
        {
            if (IsVerifyingStartup)
            {
                IsVerifyingStartup = false;
                NotifyChanged();
            }
            StartCheckTimer();
        }
    }

    private static void StartCheckTimer()
    {
        DispatcherHelper.PostOnMainThread(() =>
        {
            if (_timer != null) return;
            _timer = new DispatcherTimer { Interval = TimeSpan.FromHours(6) };
            _timer.Tick += async (_, _) => await CheckAsync(true);
            _timer.Start();
        });
    }

    public static void ClearPendingOnChannelChanged()
    {
        if (IsBusy) return;
        var hadPending = _pending != null;
        var oldOperation = _pending?.Value<string>("operation");
        _pending = null;
        TryClearPreparedPendingFile(oldOperation, PendingFile);
        SetStatus(hadPending ? "已切换更新渠道，原待安装更新已清空，请重新检查更新。" : "已切换更新渠道，请重新检查更新。");
    }

    internal static void TryClearPreparedPendingFile(string? expectedOperationPath, string pendingFilePath)
    {
        try
        {
            if (!File.Exists(pendingFilePath)) return;
            var pointer = JObject.Parse(ReadAllTextShared(pendingFilePath));
            if (!string.Equals(pointer.Value<string>("state"), "prepared", StringComparison.Ordinal)) return;
            var pointerOp = pointer.Value<string>("operation");
            if (expectedOperationPath != null
                && !string.Equals(pointerOp, expectedOperationPath, StringComparison.OrdinalIgnoreCase))
                return;
            File.Delete(pendingFilePath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
        }
    }

    internal static bool ShouldPrepareUpdate(JObject? pending, string? package, bool reinstall)
        => pending == null || package != null || reinstall;

    internal static bool TryResolvePreparedOperation(
        JObject? pending,
        out string operationPath,
        out JObject? operation,
        out string invalidReason,
        string? dataRoot = null,
        string? tempDirectory = null)
    {
        operationPath = string.Empty;
        operation = null;
        invalidReason = "下载包已失效，请重新下载。";

        var path = pending?.Value<string>("operation");
        if (string.IsNullOrWhiteSpace(path))
        {
            invalidReason = "缺少更新安装任务，请重新下载。";
            return false;
        }

        try
        {
            var resolved = dataRoot != null && tempDirectory != null
                ? ReadOperation(path, dataRoot, tempDirectory)
                : ReadOperation(path);
            if (!string.Equals(resolved.Value<string>("state"), "prepared", StringComparison.Ordinal))
                return false;
            operationPath = path;
            operation = resolved;
            invalidReason = string.Empty;
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException or ArgumentException)
        {
            return false;
        }
    }

    private static void ClearInvalidPending()
    {
        var oldOperation = _pending?.Value<string>("operation");
        _pending = null;
        TryClearPreparedPendingFile(oldOperation, PendingFile);
        NotifyChanged();
    }

    public static async Task CheckAsync(bool automatic = false)
    {
        if (IsVerifyingStartup || !HifLayout.IsIndependent) return;
        if (automatic && !OperatingSystem.IsWindows()) return;
        if (_confirmationOpen || _cancellation != null || IsCommitting) return;
        if (!automatic && _pending != null)
        {
            try
            {
                await RequestUpdateAsync();
            }
            catch (Exception error)
            {
                ClearInvalidPending();
                LoggerHelper.Error("读取待安装 HIF 更新失败", error);
                SetStatus("待安装更新已失效，请重新检查：" + error.Message);
                ToastHelper.Error("HIF 检查更新失败", error.Message, 10);
            }
            return;
        }
        if (automatic && _pending != null) return;
        if (automatic && !ShouldCheckAutomatically(ConfigurationManager.Current.GetValue(ConfigurationKeys.EnableCheckVersion, true),
                ConfigurationManager.Current.GetValue(ConfigurationKeys.EnableAutoUpdateResource, false), DateTime.UtcNow, _lastCheck)) return;
        if (!await CheckGate.WaitAsync(0))
        {
            if (automatic) return;
            SetStatus("正在检查 HIF 更新，请稍候…");
            await CheckGate.WaitAsync();
        }
        try
        {
            IsChecking = true;
            SetStatus("正在检查 HIF 更新…");
            _lastCheck = DateTime.UtcNow;
            var data = await RunToolAsync("check", null, CancellationToken.None);
            if (_cancellation != null || _pending != null) return;
            HandleCheckResult(data, automatic);
        }
        catch (Exception error)
        {
            LoggerHelper.Error("HIF 检查更新失败", error);
            SetStatus("检查失败：" + error.Message);
            if (!automatic)
            {
                ToastHelper.Error("HIF 检查更新失败", error.Message, 10);
            }
        }
        finally
        {
            IsChecking = false;
            NotifyChanged();
            CheckGate.Release();
        }
    }

    private static void HandleCheckResult(JObject data, bool automatic)
    {
        if (data.Value<bool>("update_available"))
        {
            SetStatus("发现 HIF 新版 " + data.Value<string>("latest") + "，请查看更新说明。");
            ShowUpdateConfirmation(data, automatic && ConfigurationManager.Current.GetValue(ConfigurationKeys.EnableAutoUpdateResource, false));
        }
        else
        {
            SetStatus("无更新，当前 HIF 版本为 " + data.Value<string>("installed") + "。");
            if (!automatic) ToastHelper.Info("HIF 版本检查", Status, 10);
        }
    }

    public static async Task RequestUpdateAsync()
    {
        if (IsBusy || _confirmationOpen) return;
        if (_pending != null)
        {
            if (TryResolvePreparedOperation(_pending, out _, out var op, out _))
            {
                ShowUpdateConfirmation(new JObject
                {
                    ["installed"] = MaaProcessor.Interface?.Version,
                    ["latest"] = op!.Value<string>("display_version") ?? op.Value<string>("version"),
                    ["release_notes"] = op.Value<string>("release_notes")
                });
                return;
            }
            ClearInvalidPending();
            SetStatus("原待安装更新已失效，正在重新检查更新…");
        }
        await CheckAsync();
    }

    private static void ShowUpdateConfirmation(JObject data, bool automaticInstall = false)
    {
        DispatcherHelper.PostOnMainThread(() =>
        {
            if (_confirmationOpen || _cancellation != null || IsCommitting) return;
            _confirmationOpen = true;
            var latest = data.Value<string>("latest");
            var notes = new Markdown.Avalonia.Full.MarkdownScrollViewer
            {
                Markdown = string.IsNullOrWhiteSpace(data.Value<string>("release_notes"))
                    ? "此版本未提供更新说明。" : data.Value<string>("release_notes"),
                MaxHeight = 340,
                MaxWidth = 620
            };
            var content = new StackPanel { Spacing = 12, MaxWidth = 620 };
            content.Children.Add(new TextBlock
            {
                Text = $"当前版本：{data.Value<string>("installed")}\n最新版本：{latest}\n更新说明：",
                TextWrapping = Avalonia.Media.TextWrapping.Wrap
            });
            content.Children.Add(notes);
            content.Children.Add(new TextBlock
            {
                Text = automaticInstall
                    ? "已开启自动更新：正在后台准备更新，完成后等待所有实例任务结束并自动安装重启（点击「关闭说明」不影响后台进行，点击「取消更新」可中止）。"
                    : _pending == null
                        ? "是否下载并更新？安装会等待所有实例任务结束并自动重启。"
                        : "此版本已下载，是否继续安装？安装会等待所有实例任务结束并自动重启。",
                TextWrapping = Avalonia.Media.TextWrapping.Wrap
            });
            var builder = Instances.DialogManager.CreateDialog().WithTitle(automaticInstall ? "HIF 自动更新说明" : "HIF 更新确认").WithContent(content)
                .OnDismissed(dialog => { notes.Dispose(); _confirmationOpen = false; });
            if (automaticInstall)
                builder.WithActionButton("取消更新", dialog => Cancel(), true)
                    .WithActionButton("关闭说明", dialog => { }, true);
            else
                builder.WithActionButton("取消", dialog => SetStatus("已取消更新，当前版本保留。"), true)
                    .WithActionButton("更新", dialog => { _ = UpdateAsync(expectedVersion: latest); }, true);
            var shown = builder.TryShow();
            if (!shown)
            {
                notes.Dispose();
                _confirmationOpen = false;
                SetStatus("请关闭当前对话框后再次点击更新。");
            }
            else if (automaticInstall) _ = UpdateAsync(expectedVersion: latest);
        });
    }

    internal static bool ShouldCheckAutomatically(bool check, bool install, DateTime now, DateTime last)
        => (check || install) && now - last >= TimeSpan.FromHours(6);

    public static void RequestReinstall()
    {
        if (IsBusy) return;
        DispatcherHelper.PostOnMainThread(() =>
        {
            if (_confirmationOpen || IsBusy) return;
            _confirmationOpen = true;
            var shown = Instances.DialogManager.CreateDialog().WithTitle("重新安装 HIF").WithContent(new TextBlock
                {
                    Text = "从当前更新渠道重新获取不低于当前版本的最新版本，仅修复缺失或变动的程序文件，保留个人配置与战绩数据（data/）。安装会等待所有实例任务结束并自动重启。",
                    TextWrapping = Avalonia.Media.TextWrapping.Wrap, MaxWidth = 620
                })
                .OnDismissed(dialog => _confirmationOpen = false)
                .WithActionButton("取消", dialog => { }, true)
                .WithActionButton("重新安装", dialog => { _ = UpdateAsync(reinstall: true); }, true)
                .TryShow();
            if (!shown)
            {
                _confirmationOpen = false;
                SetStatus("请关闭当前对话框后再次点击重新安装。");
            }
        });
    }

    private static void ApplyConfiguredHttpProxy(ProcessStartInfo info)
    {
        var proxyAddress = ConfigurationManager.Current.GetValue(ConfigurationKeys.ProxyAddress, string.Empty);
        var proxyType = ConfigurationManager.Current.GetValue(
            ConfigurationKeys.ProxyType,
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            VersionUpdateSettingsUserControlModel.UpdateProxyType.Http,
            new UniversalEnumConverter<VersionUpdateSettingsUserControlModel.UpdateProxyType>());

        if (TryResolveHttpProxyUrl(proxyType, proxyAddress, out var proxyUrl, out var safeDisplay, out var warning))
        {
            info.Environment["HTTP_PROXY"] = proxyUrl!;
            info.Environment["HTTPS_PROXY"] = proxyUrl!;
            if (!OperatingSystem.IsWindows())
            {
                info.Environment["http_proxy"] = proxyUrl!;
                info.Environment["https_proxy"] = proxyUrl!;
            }
            LoggerHelper.Info($"HIF 更新器将使用 HTTP 代理：{safeDisplay}");
        }
        else if (!string.IsNullOrWhiteSpace(warning))
        {
            LoggerHelper.Warning(warning);
        }
    }

    internal static bool TryResolveHttpProxyUrl(
        VersionUpdateSettingsUserControlModel.UpdateProxyType proxyType,
        string? rawAddress,
        out string? normalizedUrl,
        out string? safeDisplay,
        out string? warning)
    {
        normalizedUrl = null;
        safeDisplay = null;
        warning = null;

        var trimmed = rawAddress?.Trim() ?? string.Empty;
        if (trimmed.Length == 0)
            return false;

        if (proxyType == VersionUpdateSettingsUserControlModel.UpdateProxyType.Socks5
            || trimmed.StartsWith("socks", StringComparison.OrdinalIgnoreCase))
        {
            warning = "HIF 更新器仅支持 HTTP 代理，SOCKS5 已忽略，将按默认网络环境继续。";
            return false;
        }

        var candidate = trimmed.Contains("://", StringComparison.Ordinal) ? trimmed : $"http://{trimmed}";
        if (!Uri.TryCreate(candidate, UriKind.Absolute, out var uri)
            || (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase)
                && !string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
            || string.IsNullOrWhiteSpace(uri.Host)
            || uri.HostNameType == UriHostNameType.Unknown
            || uri.Port is <= 0 or > 65535)
        {
            warning = "HIF 更新器代理地址格式无效，已忽略并按默认网络环境继续。";
            return false;
        }

        var host = uri.Host;
        var userInfo = string.IsNullOrEmpty(uri.UserInfo) ? string.Empty : $"{uri.UserInfo}@";
        normalizedUrl = $"{uri.Scheme.ToLowerInvariant()}://{userInfo}{host}:{uri.Port}";
        safeDisplay = $"{uri.Scheme.ToLowerInvariant()}://{host}:{uri.Port}";
        return true;
    }

    internal static string ExtractToolErrorMessage(string? stderr, int exitCode)
    {
        var lines = (stderr ?? string.Empty)
            .Replace("\r\n", "\n")
            .Replace('\r', '\n')
            .Split('\n', StringSplitOptions.RemoveEmptyEntries)
            .Select(line => line.Trim())
            .Where(line => line.Length > 0)
            .ToList();

        if (lines.Count == 0)
            return $"更新工具异常退出（退出码 {exitCode}）。";

        if (lines.Count == 1)
            return lines[0];

        // Python 异常若含多行上下文（如 validate.py 校验输出），从异常类型首行起保留关键摘要。
        var startIndex = -1;
        for (var i = lines.Count - 1; i >= 0; i--)
        {
            if (PythonExceptionLineRegex.IsMatch(lines[i]))
            {
                startIndex = i;
                break;
            }
        }

        var selected = startIndex >= 0
            ? lines.Skip(startIndex).Take(4).ToList()
            : lines.Skip(Math.Max(0, lines.Count - 3)).ToList();

        var joined = string.Join("\n", selected);
        return joined.Length > 500 ? joined[..500] + "…" : joined;
    }

    internal static string FormatInstallFailureState(string? state) => state switch
    {
        "failed" => "安装程序未确认完成（安装失败）。",
        "rolled_back" => "安装程序未确认完成（已自动回滚至旧版）。",
        "rollback_failed" => "安装失败且自动回滚未完成，请退出程序后双击程序根目录下的「recover_update_恢复更新.bat」恢复。",
        _ => "安装程序未确认完成，当前状态异常。"
    };

    internal static string FormatToolCommandLabel(string? command) => command switch
    {
        "check" => "检查更新",
        "prepare-update" => "准备更新",
        "init-defaults" => "初始化默认配置",
        _ => string.IsNullOrWhiteSpace(command) ? "更新操作" : command
    };

    internal static string FormatToolErrorForUser(string? rawError)
    {
        if (string.IsNullOrWhiteSpace(rawError))
            return "更新工具发生未知错误，详情请查看运行日志。";

        var text = rawError.Trim();
        var strippedPrefix = false;
        var match = PythonExceptionLineRegex.Match(text);
        if (match.Success)
        {
            strippedPrefix = true;
            var exceptionType = match.Value.TrimEnd(':');
            var remainder = text[match.Length..].Trim();
            var friendlyPrefix = exceptionType switch
            {
                var t when t.EndsWith("URLError", StringComparison.Ordinal)
                        || t.EndsWith("HTTPError", StringComparison.Ordinal)
                        || t.EndsWith("ConnectionError", StringComparison.Ordinal)
                        || t.EndsWith("SSLError", StringComparison.Ordinal) => "网络连接失败",
                var t when t.EndsWith("TimeoutError", StringComparison.Ordinal) => "操作超时",
                var t when t.EndsWith("PermissionError", StringComparison.Ordinal) => "文件访问权限不足",
                var t when t.EndsWith("FileNotFoundError", StringComparison.Ordinal) => "缺少必要文件",
                var t when t.EndsWith("DiskSpaceError", StringComparison.Ordinal) => string.Empty,
                _ => string.Empty
            };
            text = string.IsNullOrEmpty(remainder)
                ? (string.IsNullOrEmpty(friendlyPrefix) ? "更新工具发生异常" : friendlyPrefix)
                : (string.IsNullOrEmpty(friendlyPrefix) ? remainder : $"{friendlyPrefix}：{remainder}");
        }

        if (strippedPrefix && !text.Contains("运行日志", StringComparison.Ordinal))
            text = text.TrimEnd('。') + "（详情请查看运行日志）。";
        return text;
    }

    internal static JObject ParseToolOutput(string? stdout, string command)
    {
        var lastLine = (stdout ?? string.Empty)
            .Replace("\r\n", "\n")
            .Replace('\r', '\n')
            .Split('\n', StringSplitOptions.RemoveEmptyEntries)
            .Select(line => line.Trim())
            .LastOrDefault(line => line.Length > 0);

        var commandLabel = FormatToolCommandLabel(command);
        if (string.IsNullOrEmpty(lastLine))
            throw new IOException($"更新工具（{commandLabel}）未返回任何结果。");

        try
        {
            return JObject.Parse(lastLine);
        }
        catch (JsonException ex)
        {
            throw new IOException($"更新工具（{commandLabel}）返回内容无法解析。", ex);
        }
    }

    private static HashSet<string> SnapshotStageDirectories()
    {
        try
        {
            if (!Directory.Exists(UpdatesDirectory)) return new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            return Directory.GetDirectories(UpdatesDirectory)
                .Select(Path.GetFullPath)
                .ToHashSet(StringComparer.OrdinalIgnoreCase);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        }
    }

    internal static bool IsManagedStageDirectory(string? stageDirectory, string? updatesRoot = null)
    {
        if (string.IsNullOrWhiteSpace(stageDirectory)) return false;
        try
        {
            var fullStage = Path.GetFullPath(stageDirectory).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var parent = Path.GetDirectoryName(fullStage);
            var expectedParent = Path.GetFullPath(updatesRoot ?? UpdatesDirectory).TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var name = Path.GetFileName(fullStage);
            return string.Equals(parent, expectedParent, StringComparison.OrdinalIgnoreCase)
                   && OperationIdRegex.IsMatch(name);
        }
        catch (Exception ex) when (ex is ArgumentException or IOException or NotSupportedException)
        {
            return false;
        }
    }

    private static string? ResolveActivePreparationStage(HashSet<string>? preExistingStages = null)
    {
        try
        {
            if (File.Exists(PendingFile))
            {
                var pointer = JObject.Parse(ReadAllTextShared(PendingFile));
                if (string.Equals(pointer.Value<string>("state"), "preparing", StringComparison.Ordinal))
                {
                    var stage = Path.GetDirectoryName(pointer.Value<string>("operation"));
                    if (IsManagedStageDirectory(stage)) return Path.GetFullPath(stage!);
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
        }

        if (preExistingStages != null)
        {
            try
            {
                if (Directory.Exists(UpdatesDirectory))
                {
                    foreach (var dir in Directory.GetDirectories(UpdatesDirectory))
                    {
                        var full = Path.GetFullPath(dir);
                        if (!preExistingStages.Contains(full) && IsManagedStageDirectory(full)
                            && !File.Exists(Path.Combine(full, "operation.json")))
                            return full;
                    }
                }
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
            }
        }

        return IsManagedStageDirectory(_activeStageDirectory) ? _activeStageDirectory : null;
    }

    internal static bool TryWriteCancelMarker(string? stageDirectory, string? updatesRoot = null)
    {
        if (!IsManagedStageDirectory(stageDirectory, updatesRoot) || !Directory.Exists(stageDirectory))
            return false;
        // 绝不向已 prepared 的 stage 写 cancel，避免恢复安装时被 runner 中止。
        if (File.Exists(Path.Combine(stageDirectory!, "operation.json")))
            return false;
        try
        {
            WriteTextAtomic(Path.Combine(stageDirectory!, "cancel"), "cancelled");
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    internal static void CleanupAbortedPreparationStage(string? stageDirectory, bool removeStageDirectory, string? pendingFilePath = null, string? updatesRoot = null)
    {
        var pendingPath = pendingFilePath ?? PendingFile;
        if (removeStageDirectory
            && IsManagedStageDirectory(stageDirectory, updatesRoot)
            && Directory.Exists(stageDirectory)
            && !File.Exists(Path.Combine(stageDirectory!, "operation.json")))
        {
            try
            {
                Directory.Delete(stageDirectory!, true);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
            }
        }

        try
        {
            if (!File.Exists(pendingPath)) return;
            var pointer = JObject.Parse(ReadAllTextShared(pendingPath));
            if (!string.Equals(pointer.Value<string>("state"), "preparing", StringComparison.Ordinal)) return;
            var pointerOp = pointer.Value<string>("operation");
            var pointerStage = string.IsNullOrWhiteSpace(pointerOp) ? null : Path.GetDirectoryName(pointerOp);
            var matchesStage = !string.IsNullOrWhiteSpace(stageDirectory)
                               && !string.IsNullOrWhiteSpace(pointerStage)
                               && string.Equals(Path.GetFullPath(pointerStage), Path.GetFullPath(stageDirectory), StringComparison.OrdinalIgnoreCase);
            if (matchesStage || string.IsNullOrWhiteSpace(pointerOp) || !File.Exists(pointerOp))
                File.Delete(pendingPath);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
        }
    }

    private static async Task<JObject> RunToolAsync(string command, string? package, CancellationToken token, string? expectedVersion = null, bool reinstall = false)
    {
        var info = new ProcessStartInfo
        {
            FileName = Path.Combine(AppPaths.DataRoot, "python", OperatingSystem.IsWindows() ? "python.exe" : "bin/python3"), WorkingDirectory = AppPaths.DataRoot,
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = true, RedirectStandardError = true,
            StandardOutputEncoding = Encoding.UTF8, StandardErrorEncoding = Encoding.UTF8
        };
        info.Environment["PYTHONUTF8"] = "1";
        var gitHubToken = SimpleEncryptionHelper.Decrypt(ConfigurationManager.Current.GetValue(ConfigurationKeys.GitHubToken, string.Empty)).Trim();
        if (gitHubToken.Length > 0) info.Environment["HIF_GITHUB_TOKEN"] = gitHubToken;
        ApplyConfiguredHttpProxy(info);
        info.ArgumentList.Add(Path.Combine(AppPaths.DataRoot, "tools", "hif_app.py"));
        info.ArgumentList.Add(command);
        if (package != null) { info.ArgumentList.Add("--package"); info.ArgumentList.Add(package); }
        if (expectedVersion != null) { info.ArgumentList.Add("--expected-version"); info.ArgumentList.Add(expectedVersion); }
        if (reinstall) info.ArgumentList.Add("--reinstall");
        info.ArgumentList.Add("--channel");
        info.ArgumentList.Add(Channel);
        var existingStages = command == "prepare-update" ? SnapshotStageDirectories() : null;
        using var process = Process.Start(info) ?? throw new IOException("无法启动更新准备工具。");
        var output = process.StandardOutput.ReadToEndAsync();
        var errors = process.StandardError.ReadToEndAsync();
        try
        {
            while (!process.HasExited)
            {
                token.ThrowIfCancellationRequested();
                if (command == "prepare-update")
                {
                    var stage = ResolveActivePreparationStage(existingStages);
                    if (stage != null) _activeStageDirectory = stage;
                    ShowPreparationProgress(stage);
                }
                await Task.Delay(250, token);
            }
            await process.WaitForExitAsync(token);
            var result = await output;
            var diagnostics = await errors;
            if (process.ExitCode != 0)
            {
                var rawError = ExtractToolErrorMessage(diagnostics, process.ExitCode);
                throw new IOException(FormatToolErrorForUser(rawError));
            }
            return ParseToolOutput(result, command);
        }
        catch (OperationCanceledException) when (command == "prepare-update")
        {
            var stage = ResolveActivePreparationStage(existingStages);
            var cancelWritten = TryWriteCancelMarker(stage);
            var forcedKill = false;
            if (!process.HasExited)
            {
                var deadline = DateTime.UtcNow.AddSeconds(2);
                while (!process.HasExited && DateTime.UtcNow < deadline)
                {
                    if (!cancelWritten)
                    {
                        stage ??= ResolveActivePreparationStage(existingStages);
                        cancelWritten = TryWriteCancelMarker(stage);
                    }
                    var remaining = deadline - DateTime.UtcNow;
                    if (remaining <= TimeSpan.Zero) break;
                    using var slice = new CancellationTokenSource(TimeSpan.FromMilliseconds(Math.Min(100, remaining.TotalMilliseconds)));
                    try { await process.WaitForExitAsync(slice.Token); }
                    catch (OperationCanceledException) { }
                }
                if (!process.HasExited)
                {
                    forcedKill = true;
                    try { process.Kill(true); } catch { }
                    try { await process.WaitForExitAsync(); } catch { }
                }
            }
            stage ??= ResolveActivePreparationStage(existingStages);
            CleanupAbortedPreparationStage(stage, removeStageDirectory: forcedKill);
            throw;
        }
        catch
        {
            if (!process.HasExited)
            {
                try { process.Kill(true); } catch { }
                try { await process.WaitForExitAsync(); } catch { }
            }
            throw;
        }
        finally
        {
            if (command == "prepare-update")
                _activeStageDirectory = null;
        }
    }

    private static void ShowPreparationProgress(string? knownStage = null)
    {
        try
        {
            var directory = knownStage;
            if (directory == null)
            {
                if (!File.Exists(PendingFile)) return;
                var pointer = JObject.Parse(ReadAllTextShared(PendingFile));
                if (!string.Equals(pointer.Value<string>("state"), "preparing", StringComparison.Ordinal)) return;
                directory = Path.GetDirectoryName(pointer.Value<string>("operation"));
            }
            if (directory == null) return;
            var progressPath = Path.Combine(directory, "progress.json");
            if (!File.Exists(progressPath)) return;
            var data = JObject.Parse(ReadAllTextShared(progressPath));
            SetStatus(FormatPreparationProgress(data), log: false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
        }
    }

    internal static string FormatPreparationProgress(JObject data)
    {
        var downloaded = Math.Max(0L, data.Value<long>("downloaded"));
        var total = data.Value<long>("total");
        var sizeText = total > 0
            ? $"{Megabytes(downloaded)} / {Megabytes(total)} MB"
            : $"{Megabytes(downloaded)} MB";

        return data.Value<string>("state") switch
        {
            "downloading" when data.Value<string>("mode") == "incremental" => $"正在下载变化的文件 {sizeText}…",
            "downloading" => $"正在下载完整包 {sizeText}…",
            "inspecting" => "正在读取新版文件清单…",
            "comparing" => total > 0
                ? $"正在比对已安装文件 {Math.Max(0L, data.Value<long>("compared"))} / {total}…"
                : "正在比对已安装文件…",
            "verifying" => "正在校验安装包…",
            "extracting" => "正在解压准备新版…",
            "validating" => "正在检查新版运行环境…",
            _ => "正在准备 HIF 更新…"
        };
    }

    private static string Megabytes(long bytes) => (bytes / 1048576.0).ToString("0.0", System.Globalization.CultureInfo.InvariantCulture);

    private static void LogDownload(JObject? download)
    {
        if (download == null) return;
        if (download.Value<string>("mode") == "incremental")
            LoggerHelper.Info($"HIF 更新：增量下载 {download.Value<long>("downloaded_files")} 个文件，共 {Megabytes(download.Value<long>("downloaded"))} MB"
                + $"（完整包 {Megabytes(download.Value<long>("package_size"))} MB），复用 {download.Value<long>("reused_files")} 个已安装文件。");
        else
            LoggerHelper.Info($"HIF 更新：使用完整包 {Megabytes(download.Value<long>("package_size"))} MB"
                + (download.Value<string>("incremental_error") is { Length: > 0 } reason ? "；未增量下载：" + reason : "。"));
    }

    internal static void VerifyPackagedFrameworkVersion(JObject release)
    {
        var expectedFramework = release.Value<string>("framework_version")?.Trim().TrimStart('v');
        if (string.IsNullOrWhiteSpace(expectedFramework))
            throw new IOException("缺少预期的 MaaFramework 版本声明。");
        string actualFramework;
        try
        {
            actualFramework = (MaaFramework.Binding.Interop.Native.MaaUtility.MaaVersion() ?? string.Empty).Trim().TrimStart('v');
        }
        catch (Exception ex)
        {
            throw new IOException($"无法读取已安装的 MaaFramework 组件版本：{ex.Message}", ex);
        }
        if (!string.Equals(actualFramework, expectedFramework, StringComparison.Ordinal))
            throw new IOException($"MaaFramework 组件版本不匹配：预期 {expectedFramework}，实际 {actualFramework}。");
    }

    public static bool AllInstancesIdle() => MaaProcessor.Processors.All(p =>
        p.TaskQueue.Count == 0 && !p.IsTaskRunActive && !p.IsConnecting && !p.IsHifRunning
        && p.MaaTasker?.IsRunning != true && p.MaaTasker?.IsStopping != true
        && p.ViewModel?.IsRunning != true && p.ViewModel?.Idle != false);

    private static bool HasStrategyEditor() => HifStrategyView.HasUnsavedChanges;

    public static async Task UpdateAsync(string? package = null, string? expectedVersion = null, bool reinstall = false)
    {
        if (!OperatingSystem.IsWindows())
        {
            SetStatus("HIF 运行包只提供 Windows x64，完整包更新不可用。");
            ToastHelper.Info("HIF 更新", Status, 10);
            return;
        }
        if (IsVerifyingStartup) return;
        if (!await UpdateGate.WaitAsync(0)) return;
        _cancellation = new CancellationTokenSource();
        var token = _cancellation.Token;
        NotifyChanged();
        var preparing = false;
        try
        {
            if (ShouldPrepareUpdate(_pending, package, reinstall))
            {
                preparing = true;
                _pending = null;
                SetStatus("正在准备 HIF 更新…");
                _pending = await RunToolAsync("prepare-update", package, token, expectedVersion, reinstall);
                if (_pending.Value<bool>("skipped"))
                {
                    _pending = null;
                    SetStatus(reinstall ? "更新渠道里没有不低于当前版本的完整包，未重新安装。" : "当前已是最新 HIF 版本。");
                    return;
                }
                LogDownload(_pending["download"] as JObject);
                preparing = false;
            }
            if (!TryResolvePreparedOperation(_pending, out var operationPath, out var operation, out var invalidReason))
            {
                ClearInvalidPending();
                throw new IOException(invalidReason);
            }
            while (true)
            {
                token.ThrowIfCancellationRequested();
                if (!DispatcherHelper.RunOnMainThread(AllInstancesIdle))
                { SetStatus("新版已下载，等待所有实例的任务队列结束。无限循环任务需手动停止。"); await Task.Delay(1000, token); continue; }
                if (DispatcherHelper.RunOnMainThread(HasStrategyEditor))
                { SetStatus("等待「HIF 策略」页保存或放弃未保存的修改后安装。"); await Task.Delay(1000, token); continue; }
                var stayedIdle = true;
                for (var seconds = 10; seconds > 0; seconds--)
                {
                    SetStatus($"{seconds} 秒后安装并重启，可取消。", log: false);
                    await Task.Delay(1000, token);
                    if (!DispatcherHelper.RunOnMainThread(() => AllInstancesIdle() && !HasStrategyEditor())) { stayedIdle = false; break; }
                }
                if (!stayedIdle) continue;
                var acquired = DispatcherHelper.RunOnMainThread(() =>
                {
                    IsCommitting = true;
                    if (!AllInstancesIdle() || HasStrategyEditor()) { IsCommitting = false; return false; }
                    Instances.RootViewModel.IsUpdating = true;
                    return true;
                });
                if (acquired) { NotifyChanged(); break; }
            }
            await DispatcherHelper.RunOnMainThreadAsync(() =>
            {
                _saveFailures = JsonHelper.SaveFailureCount;
                MaaProcessorManager.Instance.PersistCurrentSelection();
                foreach (var processor in MaaProcessor.Processors.ToList()) processor.ViewModel?.PersistConfigurationState();
                Instances.RootView.SaveWindowSizeAndPositionImmediately();
                foreach (var config in ConfigurationManager.Configs) ConfigurationManager.SaveConfiguration(config.Name);
                if (JsonHelper.SaveFailureCount != _saveFailures) throw new IOException("配置保存失败，更新已中止。");
            });
            token.ThrowIfCancellationRequested();
            var stage = Path.GetDirectoryName(operationPath)!;
            using var parent = Process.GetCurrentProcess();
            var runnerInfo = new ProcessStartInfo("powershell.exe") { UseShellExecute = false, CreateNoWindow = true, WorkingDirectory = stage };
            foreach (var arg in new[] { "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", Path.Combine(stage, "hif_update_runner.ps1"), "-ShowProgress",
                         "-OperationPath", operationPath, "-ParentId", parent.Id.ToString(), "-ParentStartTicks", parent.StartTime.ToUniversalTime().Ticks.ToString() })
                runnerInfo.ArgumentList.Add(arg);
            using var runner = Process.Start(runnerInfo) ?? throw new IOException("无法启动独立安装程序。");
            for (var attempt = 0; !File.Exists(Path.Combine(stage, "runner.ready")); attempt++)
            {
                if (runner.HasExited || attempt >= 40) throw new IOException("独立安装程序未就绪，当前程序保留。");
                await Task.Delay(250, token);
            }
            _closingOperation = operation;
            NotifyChanged();
            SetStatus("正在退出并安装，请查看更新进度窗口；完成后会自动启动，请勿手动打开程序。");
            await DispatcherHelper.RunOnMainThreadAsync(() => Instances.ShutdownApplication());
        }
        catch (OperationCanceledException) { SetStatus(preparing || _pending == null ? "更新下载已取消。" : "安装已取消，下载包保留，可点击更新继续。"); }
        catch (Exception error) { LoggerHelper.Error("HIF 更新失败", error); SetStatus("更新失败，当前版本保留：" + error.Message); }
        finally
        {
            if (_closingOperation == null)
            {
                IsCommitting = false;
                DispatcherHelper.RunOnMainThread(() => Instances.RootViewModel.IsUpdating = false);
            }
            _cancellation?.Dispose();
            _cancellation = null;
            NotifyChanged();
            UpdateGate.Release();
        }
    }

    public static void Cancel()
    {
        if (!CanCancel) return;
        TryWriteCancelMarker(ResolveActivePreparationStage());
        _cancellation?.Cancel();
    }

    public static void BeforeClosed()
    {
        _timer?.Stop();
        if (_closingOperation == null)
        {
            if (CanCancel) Cancel();
            else _cancellation?.Cancel();
            return;
        }
        if (JsonHelper.SaveFailureCount != _saveFailures) throw new IOException("退出时保存失败，禁止安装。");
        var stage = _closingOperation.Value<string>("stage")!;
        WriteTextAtomic(Path.Combine(stage, "commit.ready"), _closingOperation.Value<string>("id") ?? string.Empty);
    }
}
