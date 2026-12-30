#nullable enable
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace MFAAvalonia.Helper;

public sealed record HifLocalControlOptions(bool Enabled, int Port)
{
    public const int MinExplicitPort = 1024;
    public const int MaxExplicitPort = 65535;

    public static readonly HifLocalControlOptions Disabled = new(false, 0);

    public static bool TryParseArgs(IReadOnlyList<string>? args, out HifLocalControlOptions options, out string? error)
    {
        options = Disabled;
        error = null;
        if (args == null || args.Count == 0)
            return true;

        var enabled = false;
        var port = 0;
        string? portError = null;

        for (var i = 0; i < args.Count; i++)
        {
            var raw = args[i];
            if (string.IsNullOrEmpty(raw))
                continue;

            if (string.Equals(raw, "--local-control", StringComparison.OrdinalIgnoreCase))
            {
                enabled = true;
                continue;
            }

            if (raw.StartsWith("--local-control=", StringComparison.OrdinalIgnoreCase))
            {
                var value = raw["--local-control=".Length..].Trim();
                if (string.Equals(value, "true", StringComparison.OrdinalIgnoreCase) || value == "1")
                {
                    enabled = true;
                    continue;
                }
                if (string.Equals(value, "false", StringComparison.OrdinalIgnoreCase) || value == "0")
                {
                    enabled = false;
                    continue;
                }

                error = $"无效的 --local-control 参数值：{value}";
                return false;
            }

            if (string.Equals(raw, "--local-control-port", StringComparison.OrdinalIgnoreCase))
            {
                if (i + 1 >= args.Count || args[i + 1].StartsWith("-", StringComparison.Ordinal))
                {
                    portError = "--local-control-port 缺少端口号参数。";
                    continue;
                }

                var portRaw = args[++i].Trim();
                if (!TryParsePort(portRaw, out port))
                    portError = $"--local-control-port 必须为 0 或 {MinExplicitPort}..{MaxExplicitPort} 之间的整数，实际为：{portRaw}";
                else
                    portError = null;
                continue;
            }

            if (raw.StartsWith("--local-control-port=", StringComparison.OrdinalIgnoreCase))
            {
                var portRaw = raw["--local-control-port=".Length..].Trim();
                if (!TryParsePort(portRaw, out port))
                    portError = $"--local-control-port 必须为 0 或 {MinExplicitPort}..{MaxExplicitPort} 之间的整数，实际为：{portRaw}";
                else
                    portError = null;
            }
        }

        // 未显式携带 --local-control 时始终保持完全关闭，即使单独传入了 --local-control-port。
        if (!enabled)
            return true;

        if (!string.IsNullOrEmpty(portError))
        {
            error = portError;
            return false;
        }

        options = new HifLocalControlOptions(true, port);
        return true;
    }

    internal static bool TryParsePort(string? raw, out int port)
    {
        port = 0;
        if (string.IsNullOrWhiteSpace(raw))
            return false;
        if (!int.TryParse(raw, NumberStyles.None, CultureInfo.InvariantCulture, out var parsed))
            return false;
        if (parsed != 0 && (parsed < MinExplicitPort || parsed > MaxExplicitPort))
            return false;

        port = parsed;
        return true;
    }
}

public sealed record HifLocalControlProduceCount(
    string Configured,
    bool Infinite,
    int Target,
    bool Tracking,
    int Completed,
    int Total,
    int Remaining,
    string Label);

public sealed record HifLocalControlStatus(
    string InstanceId,
    string InstanceName,
    bool Running,
    bool IsStarting,
    HifLocalControlProduceCount? ProduceCount,
    string StrategyPath);

public sealed record HifLocalControlStartResult(
    bool AlreadyRunning,
    string InstanceId);

public sealed record HifLocalControlStopResult(
    bool WasRunning,
    string InstanceId);

public sealed record HifLocalControlLogEntry(
    string Time,
    string Content);

public sealed record HifLocalControlLogsResult(
    string InstanceId,
    IReadOnlyList<HifLocalControlLogEntry> Items);

public sealed class HifLocalControlBackendException : Exception
{
    public int StatusCode { get; }
    public string ErrorCode { get; }

    public HifLocalControlBackendException(int statusCode, string errorCode, string message)
        : base(message)
    {
        StatusCode = statusCode;
        ErrorCode = string.IsNullOrWhiteSpace(errorCode) ? "backend_error" : errorCode;
    }
}

public interface IHifLocalControlBackend
{
    Task<HifLocalControlStatus> GetStatusAsync(CancellationToken cancellationToken);
    Task<HifLocalControlStartResult> StartTaskAsync(bool resume, string? instanceId, CancellationToken cancellationToken);
    Task<HifLocalControlStopResult> StopTaskAsync(string? instanceId, CancellationToken cancellationToken);
    Task<bool> ReloadStrategyAsync(CancellationToken cancellationToken);
    Task<HifLocalControlLogsResult> GetLogsAsync(int limit, string? instanceId, CancellationToken cancellationToken);
}

/// <summary>
/// 默认关闭、仅在显式传入 <c>--local-control</c> 时启动的本机环回 HTTP 控制服务。
/// 严格绑定 <c>127.0.0.1</c>、强制 256-bit 随机 Bearer 鉴权（常量时间校验）与 Origin/Host 防护，
/// 且严禁在任何日志中输出 token。
/// </summary>
public sealed class HifLocalControlServer : IDisposable
{
    public const int StateFileVersion = 1;
    public const string StateFileName = ".local_control.json";
    public const int DefaultLogLimit = 50;
    public const int MinLogLimit = 1;
    public const int MaxLogLimit = 200;

    private const int MaxHeaderBytes = 16 * 1024;
    private const int MaxBodyBytes = 64 * 1024;
    private const int MaxConcurrentConnections = 16;
    private const int ListenBacklog = 16;

    private static readonly UTF8Encoding Utf8NoBom = new(encoderShouldEmitUTF8Identifier: false);
    private static readonly TimeSpan ConnectionReadTimeout = TimeSpan.FromSeconds(5);
    private static readonly TimeSpan RequestTimeout = TimeSpan.FromSeconds(15);

    private readonly IHifLocalControlBackend _backend;
    private readonly TcpListener _listener;
    private readonly byte[] _tokenBytes;
    private readonly CancellationTokenSource _cts = new();
    private readonly SemaphoreSlim _connectionSlots = new(MaxConcurrentConnections, MaxConcurrentConnections);
    private readonly object _lifecycleLock = new();
    private int _disposed;

    public static string DefaultStateFilePath => Path.Combine(AppPaths.DataRoot, "config", "hif", StateFileName);

    public int Port { get; }
    public int ProcessId { get; }
    public string StateFilePath { get; }
    public string StartedAt { get; }
    public Uri BaseUri => new($"http://127.0.0.1:{Port}/");

    private HifLocalControlServer(
        IHifLocalControlBackend backend,
        TcpListener listener,
        int port,
        int processId,
        string stateFilePath,
        string startedAt,
        byte[] tokenBytes)
    {
        _backend = backend;
        _listener = listener;
        Port = port;
        ProcessId = processId;
        StateFilePath = stateFilePath;
        StartedAt = startedAt;
        _tokenBytes = tokenBytes;

        _ = Task.Run(() => AcceptLoopAsync(_cts.Token));
    }

    public static HifLocalControlServer Start(
        IHifLocalControlBackend backend,
        int requestedPort = 0,
        string? stateFilePath = null,
        int? processId = null)
    {
        ArgumentNullException.ThrowIfNull(backend);
        if (requestedPort != 0
            && (requestedPort < HifLocalControlOptions.MinExplicitPort || requestedPort > HifLocalControlOptions.MaxExplicitPort))
        {
            throw new ArgumentOutOfRangeException(
                nameof(requestedPort),
                requestedPort,
                $"Port must be 0 or in {HifLocalControlOptions.MinExplicitPort}..{HifLocalControlOptions.MaxExplicitPort}.");
        }

        var token = RandomNumberGenerator.GetHexString(64, lowercase: true);
        var tokenBytes = Utf8NoBom.GetBytes(token);
        var pid = processId ?? Environment.ProcessId;
        var startedAt = DateTime.UtcNow.ToString("O", CultureInfo.InvariantCulture);
        var resolvedStatePath = Path.GetFullPath(
            string.IsNullOrWhiteSpace(stateFilePath) ? DefaultStateFilePath : stateFilePath);

        // 严格只绑定 IPv4 环回地址 127.0.0.1，禁止 0.0.0.0 / * / +。
        var listener = new TcpListener(IPAddress.Loopback, requestedPort);
        try
        {
            listener.Server.ExclusiveAddressUse = true;
        }
        catch (Exception ex) when (ex is PlatformNotSupportedException or SocketException)
        {
            // 非 Windows 平台忽略 ExclusiveAddressUse 差异。
        }

        listener.Start(ListenBacklog);
        int boundPort;
        try
        {
            boundPort = ((IPEndPoint)listener.LocalEndpoint).Port;
            WriteStateFileAtomic(resolvedStatePath, pid, boundPort, token, startedAt);
        }
        catch
        {
            try { listener.Stop(); } catch { }
            CryptographicOperations.ZeroMemory(tokenBytes);
            throw;
        }

        var server = new HifLocalControlServer(backend, listener, boundPort, pid, resolvedStatePath, startedAt, tokenBytes);
        try
        {
            // 严禁在日志中输出 token。
            LoggerHelper.Info($"HIF 本地控制服务已启动：监听 127.0.0.1:{boundPort}，状态文件={resolvedStatePath}");
        }
        catch
        {
            // 日志异常不阻断服务启动。
        }

        return server;
    }

    public void Dispose()
    {
        if (Interlocked.Exchange(ref _disposed, 1) != 0)
            return;

        // Dispose 可能在 UI 线程的 OnShutdownRequested 中触发：绝不在此同步等待正在调度 UI 的请求线程，避免死锁。
        lock (_lifecycleLock)
        {
            try { _cts.Cancel(); } catch { }
            CryptographicOperations.ZeroMemory(_tokenBytes);
        }
        try { _listener.Stop(); } catch { }

        TryDeleteStateFileIfOwnedByPid(StateFilePath, ProcessId);

        try
        {
            LoggerHelper.Info($"HIF 本地控制服务已停止：端口 127.0.0.1:{Port}");
        }
        catch
        {
            // 退出阶段忽略日志写入异常。
        }
    }

    internal static async Task<T> RunDispatchedWithTimeoutAsync<T>(
        Func<Func<T>, Task<T>> dispatchAsync,
        Func<T> action,
        TimeSpan timeout,
        CancellationToken cancellationToken)
    {
        using var timeoutCts = CancellationTokenSource.CreateLinkedTokenSource(cancellationToken);
        timeoutCts.CancelAfter(timeout);
        var token = timeoutCts.Token;
        var abandoned = 0;

        var dispatchedTask = dispatchAsync(() =>
        {
            if (token.IsCancellationRequested || Volatile.Read(ref abandoned) != 0)
                return default!;
            return action();
        });

        try
        {
            return await dispatchedTask.WaitAsync(token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            Volatile.Write(ref abandoned, 1);
            // 吸收超时/取消后晚到 UI 回调可能产生的异常，防止触发 TaskScheduler.UnobservedTaskException 弹出崩溃窗。
            _ = dispatchedTask.ContinueWith(
                static t => _ = t.Exception,
                CancellationToken.None,
                TaskContinuationOptions.OnlyOnFaulted | TaskContinuationOptions.ExecuteSynchronously,
                TaskScheduler.Default);

            if (!cancellationToken.IsCancellationRequested)
                throw new HifLocalControlBackendException(503, "ui_timeout", "UI 线程繁忙或尚未响应，请稍后重试。");
            throw;
        }
    }

    internal static bool IsAllowedHostHeader(string? hostHeader)
    {
        if (string.IsNullOrWhiteSpace(hostHeader))
            return false;

        var trimmed = hostHeader.Trim();
        if (trimmed.Length == 0)
            return false;

        foreach (var ch in trimmed)
        {
            if (char.IsWhiteSpace(ch) || ch is '@' or '/' or '\\' or '?' or '#')
                return false;
        }

        string hostPart;
        var colonIndex = trimmed.IndexOf(':');
        if (colonIndex >= 0)
        {
            if (trimmed.IndexOf(':', colonIndex + 1) >= 0)
                return false;

            hostPart = trimmed[..colonIndex];
            var portPart = trimmed[(colonIndex + 1)..];
            if (portPart.Length == 0
                || !int.TryParse(portPart, NumberStyles.None, CultureInfo.InvariantCulture, out var parsedPort)
                || parsedPort < 1
                || parsedPort > 65535)
            {
                return false;
            }
        }
        else
        {
            hostPart = trimmed;
        }

        return string.Equals(hostPart, "127.0.0.1", StringComparison.Ordinal)
            || string.Equals(hostPart, "localhost", StringComparison.OrdinalIgnoreCase);
    }

    internal static bool HasForbiddenOrigin(IReadOnlyList<string>? originValues)
    {
        if (originValues == null || originValues.Count == 0)
            return false;

        for (var i = 0; i < originValues.Count; i++)
        {
            if (!string.IsNullOrWhiteSpace(originValues[i]))
                return true;
        }

        return false;
    }

    internal static bool IsAuthorized(IReadOnlyList<string>? authValues, ReadOnlySpan<byte> expectedTokenBytes)
    {
        if (expectedTokenBytes.IsEmpty || authValues is not { Count: 1 })
            return false;

        var raw = authValues[0];
        const string prefix = "Bearer ";
        if (raw.Length <= prefix.Length || !raw.StartsWith(prefix, StringComparison.OrdinalIgnoreCase))
            return false;

        var providedToken = raw[prefix.Length..];
        var providedBytes = Utf8NoBom.GetBytes(providedToken);
        return CryptographicOperations.FixedTimeEquals(providedBytes, expectedTokenBytes);
    }

    internal static bool TryDeleteStateFileIfOwnedByPid(string stateFilePath, int expectedPid)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(stateFilePath) || !File.Exists(stateFilePath))
                return false;

            if ((File.GetAttributes(stateFilePath) & FileAttributes.ReparsePoint) != 0)
                return false;

            string content;
            using (var stream = new FileStream(
                       stateFilePath,
                       FileMode.Open,
                       FileAccess.Read,
                       FileShare.ReadWrite | FileShare.Delete))
            using (var reader = new StreamReader(stream, Encoding.UTF8))
            {
                content = reader.ReadToEnd();
            }

            var obj = JObject.Parse(content);
            var pidToken = obj["pid"];
            if (pidToken == null || pidToken.Type != JTokenType.Integer)
                return false;

            if (pidToken.Value<int>() != expectedPid)
                return false;

            File.Delete(stateFilePath);
            return true;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or JsonException)
        {
            return false;
        }
    }

    private static void WriteStateFileAtomic(string stateFilePath, int pid, int port, string token, string startedAt)
    {
        var directory = Path.GetDirectoryName(stateFilePath);
        if (string.IsNullOrWhiteSpace(directory))
            throw new InvalidOperationException($"Invalid state file path: {stateFilePath}");

        Directory.CreateDirectory(directory);
        if (File.Exists(stateFilePath) && (File.GetAttributes(stateFilePath) & FileAttributes.ReparsePoint) != 0)
            throw new IOException($"Refusing to overwrite reparse point state file: {stateFilePath}");

        var payload = new JObject
        {
            ["version"] = StateFileVersion,
            ["pid"] = pid,
            ["port"] = port,
            ["token"] = token,
            ["started_at"] = startedAt,
        };

        var json = payload.ToString(Formatting.None) + "\n";
        var tempPath = $"{stateFilePath}.{pid}.{Guid.NewGuid():N}.tmp";
        try
        {
            using (var fs = new FileStream(tempPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                var bytes = Utf8NoBom.GetBytes(json);
                fs.Write(bytes, 0, bytes.Length);
                fs.Flush(flushToDisk: true);
            }

            File.Move(tempPath, stateFilePath, overwrite: true);
        }
        finally
        {
            if (File.Exists(tempPath))
            {
                try { File.Delete(tempPath); } catch { }
            }
        }
    }

    private async Task AcceptLoopAsync(CancellationToken serverToken)
    {
        while (!serverToken.IsCancellationRequested && Volatile.Read(ref _disposed) == 0)
        {
            TcpClient? client = null;
            try
            {
                client = await _listener.AcceptTcpClientAsync(serverToken).ConfigureAwait(false);
            }
            catch (OperationCanceledException)
            {
                break;
            }
            catch (ObjectDisposedException)
            {
                break;
            }
            catch (SocketException) when (serverToken.IsCancellationRequested || Volatile.Read(ref _disposed) != 0)
            {
                break;
            }
            catch (Exception ex)
            {
                try { LoggerHelper.Warning($"HIF 本地控制服务接收连接异常：{ex.Message}"); } catch { }
                continue;
            }

            if (!_connectionSlots.Wait(0))
            {
                await RejectBusyConnectionAsync(client).ConfigureAwait(false);
                continue;
            }

            _ = Task.Run(async () =>
            {
                try
                {
                    await HandleClientAsync(client, serverToken).ConfigureAwait(false);
                }
                finally
                {
                    try { client.Dispose(); } catch { }
                    try { _connectionSlots.Release(); } catch (ObjectDisposedException) { }
                }
            });
        }
    }

    private static async Task RejectBusyConnectionAsync(TcpClient client)
    {
        try
        {
            using (client)
            using (var stream = client.GetStream())
            using (var cts = new CancellationTokenSource(TimeSpan.FromSeconds(2)))
            {
                await WriteJsonResponseAsync(
                    stream,
                    503,
                    CreateErrorJson("server_busy", "Too many concurrent local control requests."),
                    extraHeaders: null,
                    cts.Token).ConfigureAwait(false);
            }
        }
        catch
        {
            // Ignore best-effort rejection error.
        }
    }

    private async Task HandleClientAsync(TcpClient client, CancellationToken serverToken)
    {
        client.NoDelay = true;
        using var stream = client.GetStream();

        CancellationTokenSource? readCts = null;
        try
        {
            readCts = CreateLinkedTimeoutCts(serverToken, ConnectionReadTimeout);
            if (readCts == null)
                return;

            var headerRead = await ReadHttpHeadersAsync(stream, readCts.Token).ConfigureAwait(false);
            if (headerRead.ResultKind == HeaderReadResultKind.EmptyClosed)
                return;
            if (headerRead.ResultKind == HeaderReadResultKind.HeadersTooLarge)
            {
                await WriteJsonResponseAsync(
                    stream,
                    431,
                    CreateErrorJson("headers_too_large", "HTTP headers exceed maximum allowed size."),
                    null,
                    readCts.Token).ConfigureAwait(false);
                return;
            }
            if (headerRead.ResultKind != HeaderReadResultKind.Ok || headerRead.Request == null)
            {
                await WriteJsonResponseAsync(
                    stream,
                    400,
                    CreateErrorJson("bad_request", headerRead.ErrorMessage ?? "Malformed HTTP request."),
                    null,
                    readCts.Token).ConfigureAwait(false);
                return;
            }

            var req = headerRead.Request;

            // 安全检查顺序：1) Origin 跨源防护 -> 2) Host 防 DNS Rebinding -> 3) Bearer 常量时间鉴权（覆盖全部路径）。
            if (req.Headers.TryGetValue("Origin", out var origins) && HasForbiddenOrigin(origins))
            {
                await WriteJsonResponseAsync(
                    stream,
                    403,
                    CreateErrorJson("forbidden_origin", "Cross-origin requests are forbidden."),
                    null,
                    readCts.Token).ConfigureAwait(false);
                return;
            }

            if (!req.Headers.TryGetValue("Host", out var hosts)
                || hosts.Count != 1
                || !IsAllowedHostHeader(hosts[0]))
            {
                await WriteJsonResponseAsync(
                    stream,
                    403,
                    CreateErrorJson("forbidden_host", "Invalid Host header."),
                    null,
                    readCts.Token).ConfigureAwait(false);
                return;
            }

            if (!TryAuthorizeRequest(req.Headers))
            {
                await WriteJsonResponseAsync(
                    stream,
                    401,
                    CreateErrorJson("unauthorized", "Missing or invalid bearer token."),
                    new[] { ("WWW-Authenticate", "Bearer") },
                    readCts.Token).ConfigureAwait(false);
                return;
            }

            using var requestCts = CreateLinkedTimeoutCts(serverToken, RequestTimeout);
            if (requestCts == null)
                return;

            await RouteAndRespondAsync(stream, req, headerRead.BodyPrefix, requestCts.Token).ConfigureAwait(false);
        }
        catch (OperationCanceledException)
        {
            // 超时或服务关闭时静默收尾。
        }
        catch (IOException)
        {
            // 客户端提前断开连接。
        }
        catch (SocketException)
        {
            // 客户端重置连接。
        }
        catch (Exception ex)
        {
            // 严禁在异常日志中输出请求头或 token。
            try { LoggerHelper.Error($"HIF 本地控制请求处理异常：{ex.Message}", ex); } catch { }
            try
            {
                using var errCts = new CancellationTokenSource(TimeSpan.FromSeconds(2));
                await WriteJsonResponseAsync(
                    stream,
                    500,
                    CreateErrorJson("internal_error", "Internal server error."),
                    null,
                    errCts.Token).ConfigureAwait(false);
            }
            catch
            {
                // Ignore response write errors on broken sockets.
            }
        }
        finally
        {
            readCts?.Dispose();
            await GracefulHalfCloseAsync(client, stream, serverToken).ConfigureAwait(false);
        }
    }

    private static async Task GracefulHalfCloseAsync(TcpClient client, NetworkStream stream, CancellationToken serverToken)
    {
        if (serverToken.IsCancellationRequested)
            return;

        try
        {
            // 先发送 TCP FIN 告知客户端响应结束，再有界排空残余未读请求体（如 413/401 早退），
            // 避免 Windows 直接 Close 带未读缓冲的 socket 发出 TCP RST 冲掉客户端刚收到的错误响应。
            client.Client.Shutdown(SocketShutdown.Send);
            using var drainCts = CancellationTokenSource.CreateLinkedTokenSource(serverToken);
            drainCts.CancelAfter(TimeSpan.FromMilliseconds(150));
            var drainBuf = new byte[4096];
            var drained = 0;
            const int maxDrainBytes = 256 * 1024;
            while (drained < maxDrainBytes)
            {
                var n = await stream.ReadAsync(drainBuf, drainCts.Token).ConfigureAwait(false);
                if (n == 0)
                    break;
                drained += n;
            }
        }
        catch
        {
            // 忽略排空期间的超时或对端已关闭异常。
        }
    }

    private bool TryAuthorizeRequest(Dictionary<string, List<string>> headers)
    {
        if (!headers.TryGetValue("Authorization", out var auths))
            return false;

        lock (_lifecycleLock)
        {
            if (Volatile.Read(ref _disposed) != 0)
                return false;
            return IsAuthorized(auths, _tokenBytes);
        }
    }

    private CancellationTokenSource? CreateLinkedTimeoutCts(CancellationToken serverToken, TimeSpan timeout)
    {
        lock (_lifecycleLock)
        {
            if (Volatile.Read(ref _disposed) != 0 || serverToken.IsCancellationRequested)
                return null;

            var linked = CancellationTokenSource.CreateLinkedTokenSource(serverToken);
            linked.CancelAfter(timeout);
            return linked;
        }
    }

    private async Task RouteAndRespondAsync(
        NetworkStream stream,
        ParsedHttpRequest req,
        ReadOnlyMemory<byte> bodyPrefix,
        CancellationToken ct)
    {
        try
        {
            switch (req.Path)
            {
                case "/v1/status":
                    if (!string.Equals(req.Method, "GET", StringComparison.Ordinal))
                    {
                        await WriteMethodNotAllowedAsync(stream, "GET", ct).ConfigureAwait(false);
                        return;
                    }
                    await HandleStatusAsync(stream, ct).ConfigureAwait(false);
                    return;

                case "/v1/task/start":
                    if (!string.Equals(req.Method, "POST", StringComparison.Ordinal))
                    {
                        await WriteMethodNotAllowedAsync(stream, "POST", ct).ConfigureAwait(false);
                        return;
                    }
                    await HandleTaskStartAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
                    return;

                case "/v1/task/stop":
                    if (!string.Equals(req.Method, "POST", StringComparison.Ordinal))
                    {
                        await WriteMethodNotAllowedAsync(stream, "POST", ct).ConfigureAwait(false);
                        return;
                    }
                    await HandleTaskStopAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
                    return;

                case "/v1/strategy/reload":
                    if (!string.Equals(req.Method, "POST", StringComparison.Ordinal))
                    {
                        await WriteMethodNotAllowedAsync(stream, "POST", ct).ConfigureAwait(false);
                        return;
                    }
                    await HandleStrategyReloadAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
                    return;

                case "/v1/logs":
                    if (!string.Equals(req.Method, "GET", StringComparison.Ordinal))
                    {
                        await WriteMethodNotAllowedAsync(stream, "GET", ct).ConfigureAwait(false);
                        return;
                    }
                    await HandleLogsAsync(stream, req, ct).ConfigureAwait(false);
                    return;

                default:
                    await WriteJsonResponseAsync(
                        stream,
                        404,
                        CreateErrorJson("not_found", $"Endpoint not found: {req.Path}"),
                        null,
                        ct).ConfigureAwait(false);
                    return;
            }
        }
        catch (HifLocalControlBackendException backendEx)
        {
            await WriteJsonResponseAsync(
                stream,
                backendEx.StatusCode,
                CreateErrorJson(backendEx.ErrorCode, backendEx.Message),
                null,
                ct).ConfigureAwait(false);
        }
    }

    private async Task HandleStatusAsync(NetworkStream stream, CancellationToken ct)
    {
        var status = await _backend.GetStatusAsync(ct).ConfigureAwait(false);
        JToken produceCountToken = status.ProduceCount is { } pc
            ? new JObject
            {
                ["configured"] = pc.Configured ?? string.Empty,
                ["infinite"] = pc.Infinite,
                ["target"] = pc.Target,
                ["tracking"] = pc.Tracking,
                ["completed"] = pc.Completed,
                ["total"] = pc.Total,
                ["remaining"] = pc.Remaining,
                ["label"] = pc.Label ?? string.Empty,
            }
            : JValue.CreateNull();

        var payload = new JObject
        {
            ["ok"] = true,
            ["pid"] = ProcessId,
            ["instance_id"] = status.InstanceId ?? string.Empty,
            ["instance_name"] = status.InstanceName ?? string.Empty,
            ["running"] = status.Running,
            ["is_starting"] = status.IsStarting,
            ["produce_count"] = produceCountToken,
            ["strategy_path"] = status.StrategyPath ?? string.Empty,
            ["started_at"] = StartedAt,
        };

        await WriteJsonResponseAsync(stream, 200, payload, null, ct).ConfigureAwait(false);
    }

    private async Task HandleTaskStartAsync(
        NetworkStream stream,
        ParsedHttpRequest req,
        ReadOnlyMemory<byte> bodyPrefix,
        CancellationToken ct)
    {
        var bodyResult = await ReadOptionalJsonBodyAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
        if (!bodyResult.Success)
        {
            await WriteJsonResponseAsync(stream, bodyResult.ErrorStatus, bodyResult.ErrorPayload!, null, ct).ConfigureAwait(false);
            return;
        }

        var body = bodyResult.Object!;
        var resume = false;
        if (body.TryGetValue("resume", out var resumeToken) && resumeToken.Type != JTokenType.Null)
        {
            if (resumeToken.Type != JTokenType.Boolean)
            {
                await WriteJsonResponseAsync(
                    stream,
                    400,
                    CreateErrorJson("invalid_parameter", "Field 'resume' must be a boolean."),
                    null,
                    ct).ConfigureAwait(false);
                return;
            }
            resume = resumeToken.Value<bool>();
        }

        if (!TryReadOptionalStringField(body, "instance_id", out var instanceId, out var fieldError))
        {
            await WriteJsonResponseAsync(
                stream,
                400,
                CreateErrorJson("invalid_parameter", fieldError!),
                null,
                ct).ConfigureAwait(false);
            return;
        }

        var result = await _backend.StartTaskAsync(resume, instanceId, ct).ConfigureAwait(false);
        var payload = new JObject
        {
            ["ok"] = true,
            ["action"] = "start",
            ["already_running"] = result.AlreadyRunning,
            ["instance_id"] = result.InstanceId ?? string.Empty,
        };
        await WriteJsonResponseAsync(stream, 200, payload, null, ct).ConfigureAwait(false);
    }

    private async Task HandleTaskStopAsync(
        NetworkStream stream,
        ParsedHttpRequest req,
        ReadOnlyMemory<byte> bodyPrefix,
        CancellationToken ct)
    {
        var bodyResult = await ReadOptionalJsonBodyAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
        if (!bodyResult.Success)
        {
            await WriteJsonResponseAsync(stream, bodyResult.ErrorStatus, bodyResult.ErrorPayload!, null, ct).ConfigureAwait(false);
            return;
        }

        if (!TryReadOptionalStringField(bodyResult.Object!, "instance_id", out var instanceId, out var fieldError))
        {
            await WriteJsonResponseAsync(
                stream,
                400,
                CreateErrorJson("invalid_parameter", fieldError!),
                null,
                ct).ConfigureAwait(false);
            return;
        }

        var result = await _backend.StopTaskAsync(instanceId, ct).ConfigureAwait(false);
        var payload = new JObject
        {
            ["ok"] = true,
            ["action"] = "stop",
            ["was_running"] = result.WasRunning,
            ["instance_id"] = result.InstanceId ?? string.Empty,
        };
        await WriteJsonResponseAsync(stream, 200, payload, null, ct).ConfigureAwait(false);
    }

    private async Task HandleStrategyReloadAsync(
        NetworkStream stream,
        ParsedHttpRequest req,
        ReadOnlyMemory<byte> bodyPrefix,
        CancellationToken ct)
    {
        var bodyResult = await ReadOptionalJsonBodyAsync(stream, req, bodyPrefix, ct).ConfigureAwait(false);
        if (!bodyResult.Success)
        {
            await WriteJsonResponseAsync(stream, bodyResult.ErrorStatus, bodyResult.ErrorPayload!, null, ct).ConfigureAwait(false);
            return;
        }

        var reloaded = await _backend.ReloadStrategyAsync(ct).ConfigureAwait(false);
        var payload = new JObject
        {
            ["ok"] = true,
            ["action"] = "reload_strategy",
            ["reloaded"] = reloaded,
        };
        await WriteJsonResponseAsync(stream, 200, payload, null, ct).ConfigureAwait(false);
    }

    private async Task HandleLogsAsync(NetworkStream stream, ParsedHttpRequest req, CancellationToken ct)
    {
        var query = ParseQueryString(req.Query);
        var limit = DefaultLogLimit;
        if (query.TryGetValue("limit", out var rawLimit) && !string.IsNullOrWhiteSpace(rawLimit))
        {
            if (long.TryParse(rawLimit.Trim(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedLimit))
                limit = (int)Math.Clamp(parsedLimit, MinLogLimit, MaxLogLimit);
        }

        string? instanceId = null;
        if (query.TryGetValue("instance_id", out var rawInstanceId) && !string.IsNullOrWhiteSpace(rawInstanceId))
            instanceId = rawInstanceId.Trim();

        var result = await _backend.GetLogsAsync(limit, instanceId, ct).ConfigureAwait(false);
        var items = new JArray();
        if (result.Items != null)
        {
            var remaining = limit;
            var startIndex = Math.Max(0, result.Items.Count - remaining);
            for (var i = startIndex; i < result.Items.Count; i++)
            {
                var entry = result.Items[i];
                if (entry == null)
                    continue;
                items.Add(new JObject
                {
                    ["time"] = entry.Time ?? string.Empty,
                    ["content"] = entry.Content ?? string.Empty,
                });
            }
        }

        var payload = new JObject
        {
            ["ok"] = true,
            ["instance_id"] = result.InstanceId ?? string.Empty,
            ["count"] = items.Count,
            ["items"] = items,
        };
        await WriteJsonResponseAsync(stream, 200, payload, null, ct).ConfigureAwait(false);
    }

    private static bool TryReadOptionalStringField(JObject body, string fieldName, out string? value, out string? error)
    {
        value = null;
        error = null;
        if (!body.TryGetValue(fieldName, out var token) || token.Type == JTokenType.Null)
            return true;

        if (token.Type != JTokenType.String)
        {
            error = $"Field '{fieldName}' must be a string or null.";
            return false;
        }

        var text = token.Value<string>();
        value = string.IsNullOrWhiteSpace(text) ? null : text.Trim();
        return true;
    }

    private static async Task<JsonBodyReadResult> ReadOptionalJsonBodyAsync(
        NetworkStream stream,
        ParsedHttpRequest req,
        ReadOnlyMemory<byte> bodyPrefix,
        CancellationToken ct)
    {
        var hasTransferEncoding = req.Headers.TryGetValue("Transfer-Encoding", out var transferEncodings) && transferEncodings.Count > 0;
        var hasContentLength = req.Headers.TryGetValue("Content-Length", out var contentLengths) && contentLengths.Count > 0;

        if (hasTransferEncoding && hasContentLength)
        {
            return JsonBodyReadResult.Fail(400, "bad_request", "Conflicting Transfer-Encoding and Content-Length headers.");
        }

        var expectsContinue = req.Headers.TryGetValue("Expect", out var expects)
            && expects.Exists(v => string.Equals(v, "100-continue", StringComparison.OrdinalIgnoreCase));

        byte[] rawBody;
        if (hasTransferEncoding)
        {
            if (transferEncodings!.Count != 1
                || !string.Equals(transferEncodings[0], "chunked", StringComparison.OrdinalIgnoreCase))
            {
                return JsonBodyReadResult.Fail(400, "bad_request", "Only 'chunked' Transfer-Encoding is supported.");
            }

            if (expectsContinue)
                await WriteContinueAsync(stream, ct).ConfigureAwait(false);

            var chunked = await ReadChunkedBodyAsync(stream, bodyPrefix, MaxBodyBytes, ct).ConfigureAwait(false);
            if (!chunked.Success)
                return JsonBodyReadResult.Fail(chunked.ErrorStatus, chunked.ErrorCode!, chunked.ErrorMessage!);
            rawBody = chunked.Bytes!;
        }
        else if (hasContentLength)
        {
            if (contentLengths!.Count != 1
                || !long.TryParse(contentLengths[0], NumberStyles.None, CultureInfo.InvariantCulture, out var contentLength))
            {
                return JsonBodyReadResult.Fail(400, "bad_request", "Invalid Content-Length header.");
            }

            if (contentLength > MaxBodyBytes)
                return JsonBodyReadResult.Fail(413, "payload_too_large", $"Request body exceeds {MaxBodyBytes} bytes limit.");

            if (contentLength == 0)
            {
                rawBody = Array.Empty<byte>();
            }
            else
            {
                if (expectsContinue)
                    await WriteContinueAsync(stream, ct).ConfigureAwait(false);

                rawBody = new byte[(int)contentLength];
                var copied = Math.Min(bodyPrefix.Length, rawBody.Length);
                if (copied > 0)
                    bodyPrefix.Slice(0, copied).CopyTo(rawBody);

                var offset = copied;
                while (offset < rawBody.Length)
                {
                    var read = await stream.ReadAsync(rawBody.AsMemory(offset, rawBody.Length - offset), ct).ConfigureAwait(false);
                    if (read == 0)
                        return JsonBodyReadResult.Fail(400, "bad_request", "Unexpected end of request body.");
                    offset += read;
                }
            }
        }
        else
        {
            rawBody = Array.Empty<byte>();
        }

        if (rawBody.Length == 0)
            return JsonBodyReadResult.Ok(new JObject());

        var text = Encoding.UTF8.GetString(rawBody);
        if (string.IsNullOrWhiteSpace(text))
            return JsonBodyReadResult.Ok(new JObject());

        try
        {
            var token = JToken.Parse(
                text,
                new JsonLoadSettings { DuplicatePropertyNameHandling = DuplicatePropertyNameHandling.Error });
            if (token is not JObject obj)
                return JsonBodyReadResult.Fail(400, "invalid_json", "Request body must be a JSON object.");
            return JsonBodyReadResult.Ok(obj);
        }
        catch (JsonException)
        {
            return JsonBodyReadResult.Fail(400, "invalid_json", "Request body contains invalid JSON.");
        }
    }

    private static async Task<ChunkedReadResult> ReadChunkedBodyAsync(
        NetworkStream stream,
        ReadOnlyMemory<byte> initialBuffer,
        int maxBytes,
        CancellationToken ct)
    {
        var reader = new BufferedByteReader(stream, initialBuffer);
        using var output = new MemoryStream();

        while (true)
        {
            var sizeLine = await reader.ReadLineAsciiAsync(256, ct).ConfigureAwait(false);
            if (sizeLine == null)
                return ChunkedReadResult.Fail(400, "bad_request", "Unexpected EOF in chunked request body.");

            var semiIndex = sizeLine.IndexOf(';');
            var sizeText = (semiIndex >= 0 ? sizeLine[..semiIndex] : sizeLine).Trim();
            if (sizeText.Length == 0
                || !int.TryParse(sizeText, NumberStyles.AllowHexSpecifier, CultureInfo.InvariantCulture, out var chunkSize)
                || chunkSize < 0)
            {
                return ChunkedReadResult.Fail(400, "bad_request", "Invalid chunk size in chunked request body.");
            }

            if (chunkSize == 0)
            {
                // 消耗可选 trailer 直至空行。
                while (true)
                {
                    var trailer = await reader.ReadLineAsciiAsync(1024, ct).ConfigureAwait(false);
                    if (trailer == null || trailer.Length == 0)
                        break;
                }
                return ChunkedReadResult.Ok(output.ToArray());
            }

            if (output.Length + chunkSize > maxBytes)
                return ChunkedReadResult.Fail(413, "payload_too_large", $"Request body exceeds {maxBytes} bytes limit.");

            var chunkData = await reader.ReadExactAsync(chunkSize, ct).ConfigureAwait(false);
            if (chunkData == null)
                return ChunkedReadResult.Fail(400, "bad_request", "Unexpected EOF reading chunk payload.");

            output.Write(chunkData, 0, chunkData.Length);

            var trailingCrlf = await reader.ReadLineAsciiAsync(16, ct).ConfigureAwait(false);
            if (trailingCrlf == null || trailingCrlf.Length != 0)
                return ChunkedReadResult.Fail(400, "bad_request", "Malformed chunk terminator.");
        }
    }

    private static async Task<HeaderReadResult> ReadHttpHeadersAsync(NetworkStream stream, CancellationToken ct)
    {
        var buffer = new byte[MaxHeaderBytes];
        var totalRead = 0;
        var headerEnd = -1;
        var delimiterLength = 0;

        while (totalRead < buffer.Length)
        {
            var read = await stream.ReadAsync(buffer.AsMemory(totalRead, buffer.Length - totalRead), ct).ConfigureAwait(false);
            if (read == 0)
            {
                return totalRead == 0
                    ? HeaderReadResult.EmptyClosed()
                    : HeaderReadResult.BadRequest("Incomplete HTTP request headers.");
            }

            totalRead += read;
            headerEnd = FindHeaderTerminator(buffer.AsSpan(0, totalRead), out delimiterLength);
            if (headerEnd >= 0)
                break;
        }

        if (headerEnd < 0)
            return HeaderReadResult.HeadersTooLarge();

        var headerText = Encoding.ASCII.GetString(buffer, 0, headerEnd);
        var bodyOffset = headerEnd + delimiterLength;
        var bodyPrefix = bodyOffset < totalRead
            ? new ReadOnlyMemory<byte>(buffer, bodyOffset, totalRead - bodyOffset)
            : ReadOnlyMemory<byte>.Empty;

        var lines = headerText.Split('\n');
        if (lines.Length == 0)
            return HeaderReadResult.BadRequest("Empty HTTP request line.");

        var requestLine = lines[0].TrimEnd('\r');
        var parts = requestLine.Split(' ');
        if (parts.Length != 3
            || string.IsNullOrEmpty(parts[0])
            || string.IsNullOrEmpty(parts[1])
            || !parts[2].StartsWith("HTTP/1.", StringComparison.Ordinal))
        {
            return HeaderReadResult.BadRequest("Malformed HTTP request line.");
        }

        var method = parts[0];
        var target = parts[1];
        if (!target.StartsWith("/", StringComparison.Ordinal))
            return HeaderReadResult.BadRequest("Only origin-form request targets are allowed.");

        var queryIndex = target.IndexOf('?');
        var path = queryIndex >= 0 ? target[..queryIndex] : target;
        var query = queryIndex >= 0 ? target[(queryIndex + 1)..] : string.Empty;

        var headers = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        for (var i = 1; i < lines.Length; i++)
        {
            var line = lines[i].TrimEnd('\r');
            if (line.Length == 0)
                continue;
            if (char.IsWhiteSpace(line[0]))
                return HeaderReadResult.BadRequest("Obsolete header line folding is not allowed.");

            var colon = line.IndexOf(':');
            if (colon <= 0)
                return HeaderReadResult.BadRequest("Malformed HTTP header line.");

            var name = line[..colon];
            for (var j = 0; j < name.Length; j++)
            {
                if (char.IsWhiteSpace(name[j]))
                    return HeaderReadResult.BadRequest("Whitespace in HTTP header name is not allowed.");
            }

            var value = line[(colon + 1)..].Trim();
            if (!headers.TryGetValue(name, out var list))
            {
                list = new List<string>(1);
                headers[name] = list;
            }
            list.Add(value);
        }

        return HeaderReadResult.Ok(new ParsedHttpRequest(method, path, query, headers), bodyPrefix);
    }

    private static int FindHeaderTerminator(ReadOnlySpan<byte> data, out int delimiterLength)
    {
        for (var i = 0; i < data.Length; i++)
        {
            if (i + 3 < data.Length
                && data[i] == (byte)'\r'
                && data[i + 1] == (byte)'\n'
                && data[i + 2] == (byte)'\r'
                && data[i + 3] == (byte)'\n')
            {
                delimiterLength = 4;
                return i;
            }
            if (i + 1 < data.Length
                && data[i] == (byte)'\n'
                && data[i + 1] == (byte)'\n')
            {
                delimiterLength = 2;
                return i;
            }
        }

        delimiterLength = 0;
        return -1;
    }

    private static Dictionary<string, string> ParseQueryString(string query)
    {
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (string.IsNullOrEmpty(query))
            return result;

        foreach (var segment in query.Split('&', StringSplitOptions.RemoveEmptyEntries))
        {
            var eq = segment.IndexOf('=');
            var rawKey = eq >= 0 ? segment[..eq] : segment;
            var rawValue = eq >= 0 ? segment[(eq + 1)..] : string.Empty;
            try
            {
                var key = Uri.UnescapeDataString(rawKey.Replace('+', ' '));
                var value = Uri.UnescapeDataString(rawValue.Replace('+', ' '));
                if (!string.IsNullOrEmpty(key))
                    result[key] = value;
            }
            catch (UriFormatException)
            {
                // Ignore malformed percent-encoding in optional query params.
            }
        }

        return result;
    }

    private static JObject CreateErrorJson(string errorCode, string message) => new()
    {
        ["ok"] = false,
        ["error"] = errorCode,
        ["message"] = message,
    };

    private static Task WriteMethodNotAllowedAsync(NetworkStream stream, string allowedMethod, CancellationToken ct) =>
        WriteJsonResponseAsync(
            stream,
            405,
            CreateErrorJson("method_not_allowed", $"Method not allowed. Allowed: {allowedMethod}"),
            new[] { ("Allow", allowedMethod) },
            ct);

    private static async Task WriteContinueAsync(NetworkStream stream, CancellationToken ct)
    {
        var bytes = Encoding.ASCII.GetBytes("HTTP/1.1 100 Continue\r\n\r\n");
        await stream.WriteAsync(bytes, ct).ConfigureAwait(false);
        await stream.FlushAsync(ct).ConfigureAwait(false);
    }

    private static async Task WriteJsonResponseAsync(
        NetworkStream stream,
        int statusCode,
        JObject payload,
        IReadOnlyList<(string Name, string Value)>? extraHeaders,
        CancellationToken ct)
    {
        var bodyBytes = Utf8NoBom.GetBytes(payload.ToString(Formatting.None));
        var sb = new StringBuilder(256);
        sb.Append("HTTP/1.1 ").Append(statusCode).Append(' ').Append(GetReasonPhrase(statusCode)).Append("\r\n");
        sb.Append("Content-Type: application/json; charset=utf-8\r\n");
        sb.Append("Content-Length: ").Append(bodyBytes.Length.ToString(CultureInfo.InvariantCulture)).Append("\r\n");
        sb.Append("Cache-Control: no-store\r\n");
        sb.Append("X-Content-Type-Options: nosniff\r\n");
        sb.Append("Connection: close\r\n");
        if (extraHeaders != null)
        {
            for (var i = 0; i < extraHeaders.Count; i++)
                sb.Append(extraHeaders[i].Name).Append(": ").Append(extraHeaders[i].Value).Append("\r\n");
        }
        sb.Append("\r\n");

        var headerBytes = Encoding.ASCII.GetBytes(sb.ToString());
        await stream.WriteAsync(headerBytes, ct).ConfigureAwait(false);
        await stream.WriteAsync(bodyBytes, ct).ConfigureAwait(false);
        await stream.FlushAsync(ct).ConfigureAwait(false);
    }

    private static string GetReasonPhrase(int statusCode) => statusCode switch
    {
        200 => "OK",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        413 => "Payload Too Large",
        431 => "Request Header Fields Too Large",
        500 => "Internal Server Error",
        503 => "Service Unavailable",
        _ => "Error",
    };

    private sealed record ParsedHttpRequest(
        string Method,
        string Path,
        string Query,
        Dictionary<string, List<string>> Headers);

    private enum HeaderReadResultKind
    {
        Ok,
        EmptyClosed,
        BadRequest,
        HeadersTooLarge,
    }

    private readonly record struct HeaderReadResult(
        HeaderReadResultKind ResultKind,
        ParsedHttpRequest? Request,
        ReadOnlyMemory<byte> BodyPrefix,
        string? ErrorMessage)
    {
        public static HeaderReadResult Ok(ParsedHttpRequest req, ReadOnlyMemory<byte> bodyPrefix) =>
            new(HeaderReadResultKind.Ok, req, bodyPrefix, null);

        public static HeaderReadResult EmptyClosed() =>
            new(HeaderReadResultKind.EmptyClosed, null, ReadOnlyMemory<byte>.Empty, null);

        public static HeaderReadResult HeadersTooLarge() =>
            new(HeaderReadResultKind.HeadersTooLarge, null, ReadOnlyMemory<byte>.Empty, null);

        public static HeaderReadResult BadRequest(string message) =>
            new(HeaderReadResultKind.BadRequest, null, ReadOnlyMemory<byte>.Empty, message);
    }

    private readonly record struct JsonBodyReadResult(bool Success, JObject? Object, int ErrorStatus, JObject? ErrorPayload)
    {
        public static JsonBodyReadResult Ok(JObject obj) => new(true, obj, 200, null);
        public static JsonBodyReadResult Fail(int status, string code, string message) =>
            new(false, null, status, CreateErrorJson(code, message));
    }

    private readonly record struct ChunkedReadResult(bool Success, byte[]? Bytes, int ErrorStatus, string? ErrorCode, string? ErrorMessage)
    {
        public static ChunkedReadResult Ok(byte[] bytes) => new(true, bytes, 200, null, null);
        public static ChunkedReadResult Fail(int status, string code, string message) =>
            new(false, null, status, code, message);
    }

    private sealed class BufferedByteReader
    {
        private readonly NetworkStream _stream;
        private byte[] _buffer;
        private int _offset;
        private int _count;

        public BufferedByteReader(NetworkStream stream, ReadOnlyMemory<byte> initial)
        {
            _stream = stream;
            _buffer = new byte[Math.Max(4096, initial.Length)];
            if (initial.Length > 0)
            {
                initial.CopyTo(_buffer);
                _count = initial.Length;
            }
        }

        private async Task<int> ReadByteAsync(CancellationToken ct)
        {
            if (_offset >= _count)
            {
                _offset = 0;
                _count = await _stream.ReadAsync(_buffer.AsMemory(0, _buffer.Length), ct).ConfigureAwait(false);
                if (_count == 0)
                    return -1;
            }

            return _buffer[_offset++];
        }

        public async Task<string?> ReadLineAsciiAsync(int maxLength, CancellationToken ct)
        {
            var sb = new StringBuilder(32);
            while (true)
            {
                var b = await ReadByteAsync(ct).ConfigureAwait(false);
                if (b < 0)
                    return sb.Length == 0 ? null : sb.ToString();
                if (b == '\n')
                    return sb.Length > 0 && sb[^1] == '\r' ? sb.ToString(0, sb.Length - 1) : sb.ToString();
                if (sb.Length >= maxLength)
                    return null;
                sb.Append((char)b);
            }
        }

        public async Task<byte[]?> ReadExactAsync(int length, CancellationToken ct)
        {
            var result = new byte[length];
            var written = 0;
            while (written < length)
            {
                var available = _count - _offset;
                if (available > 0)
                {
                    var take = Math.Min(available, length - written);
                    Buffer.BlockCopy(_buffer, _offset, result, written, take);
                    _offset += take;
                    written += take;
                    continue;
                }

                var read = await _stream.ReadAsync(result.AsMemory(written, length - written), ct).ConfigureAwait(false);
                if (read == 0)
                    return null;
                written += read;
            }

            return result;
        }
    }
}
