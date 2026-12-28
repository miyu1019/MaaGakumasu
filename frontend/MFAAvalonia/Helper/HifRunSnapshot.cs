using Newtonsoft.Json.Linq;
using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Security.Cryptography;
using System.Text.RegularExpressions;
using System.Threading;

namespace MFAAvalonia.Helper;

/// <summary>
/// HIF 任务启动瞬间（T=0）的 <c>strategy_v2.json</c> 不可变快照管理器：
/// 在点击「开始任务」时原子复制一份只读快照至 <c>temp/hif_run_snapshots/</c>，
/// 并经 <c>ProduceHIF__StrategySnapshotFlag.attach</c> 传给 Agent；
/// 运行中用户可自由修改并保存 <c>config/hif/strategy_v2.json</c>，当前运行不受影响，下次重新开始任务时生效。
/// </summary>
public sealed class HifRunSnapshot : IDisposable
{
    public const string SnapshotNodeName = "ProduceHIF__StrategySnapshotFlag";
    public const string DebugNodeName = "ProduceHIF__ProduceHIFDebug";

    private static readonly Regex SnapshotFilePattern =
        new(@"^strategy_v2_p(?<pid>\d+)_.*\.json$", RegexOptions.IgnoreCase | RegexOptions.Compiled);

    private static readonly ConcurrentDictionary<string, byte> ActiveSnapshotPaths =
        new(StringComparer.OrdinalIgnoreCase);

    private readonly Func<bool>? _canDeleteOnDispose;
    private int _released;

    public string RunId { get; }
    public string SnapshotPath { get; }
    public string Sha256 { get; }

    public static string SnapshotDirectory => Path.Combine(AppPaths.TempDirectory, "hif_run_snapshots");

    private HifRunSnapshot(string runId, string snapshotPath, string sha256, Func<bool>? canDeleteOnDispose)
    {
        RunId = runId;
        SnapshotPath = snapshotPath;
        Sha256 = sha256;
        _canDeleteOnDispose = canDeleteOnDispose;
    }

    /// <summary>
    /// 在任务队列启动瞬间（T=0）清扫已退出 PID 的陈旧快照，并原子复制当前 <c>config/hif/strategy_v2.json</c>。
    /// 失败时记录警告并返回 null（后端将按 task_id 回退冻结，不阻断任务启动）。
    /// </summary>
    public static HifRunSnapshot? TryCreateForRun(long runId, Func<bool>? canDeleteOnDispose = null)
    {
        try
        {
            CleanupStaleSnapshots();
            var strategyPath = HifStrategyV2Store.StrategyPath;
            if (!File.Exists(strategyPath))
                HifStrategyV2Store.EnsureStrategyV2();
            if (!File.Exists(strategyPath))
                return null;

            var bytes = HifStrategyV2Store.ReadAllBytesShared(strategyPath);
            var sha256 = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant();
            var guid = Guid.NewGuid().ToString("N", CultureInfo.InvariantCulture);
            var pid = Environment.ProcessId;
            var runToken = $"p{pid}_{runId}_{guid}";
            var fileName = $"strategy_v2_{runToken}.json";
            var snapshotPath = Path.Combine(SnapshotDirectory, fileName);

            HifStrategyV2Store.AtomicWriteBytes(snapshotPath, bytes);
            ActiveSnapshotPaths[snapshotPath] = 0;

            LoggerHelper.Info($"HIF 策略快照：已锁定启动配置 run_id={runToken}, sha256={sha256[..12]}...");
            return new HifRunSnapshot(runToken, snapshotPath, sha256, canDeleteOnDispose);
        }
        catch (Exception ex)
        {
            LoggerHelper.Warning($"HIF 策略快照创建失败，将回退由后端按任务 ID 冻结配置：{ex.Message}");
            return null;
        }
    }

    /// <summary>构造注入 <c>ProduceHIF</c> pipeline_override 的节点覆盖项。</summary>
    public Dictionary<string, JToken> BuildPipelineOverride() => new()
    {
        [SnapshotNodeName] = new JObject
        {
            ["attach"] = new JObject
            {
                ["run_id"] = RunId,
                ["snapshot_path"] = SnapshotPath,
                ["sha256"] = Sha256
            }
        }
    };

    /// <summary>
    /// 当启用「保存截图 (用于调试)」（<c>save_draw</c>）时，为 <c>ProduceHIF</c> 构造
    /// <c>ProduceHIF__ProduceHIFDebug.enabled = true</c> 覆盖项；未启用时返回 <c>null</c>（保持管道默认 <c>enabled: false</c>）。
    /// </summary>
    public static Dictionary<string, JToken>? BuildDebugPipelineOverride(bool saveDrawEnabled) =>
        saveDrawEnabled
            ? new Dictionary<string, JToken>
            {
                [DebugNodeName] = new JObject
                {
                    ["enabled"] = true
                }
            }
            : null;

    /// <summary>
    /// 释放当前运行的快照引用；仅当调用方确认原生任务已停稳（<paramref name="canDeleteFile"/> 为 true）时尝试删除文件。
    /// 若删除失败或暂不宜删除，静默跳过，由后续启动清扫。
    /// </summary>
    public void Release(bool canDeleteFile)
    {
        if (Interlocked.Exchange(ref _released, 1) != 0) return;
        ActiveSnapshotPaths.TryRemove(SnapshotPath, out _);
        if (!canDeleteFile) return;
        TryDeleteFile(SnapshotPath);
    }

    public void Dispose() => Release(_canDeleteOnDispose?.Invoke() ?? false);

    /// <summary>清扫快照目录中已退出 PID 遗留的陈旧快照与孤立临时文件；绝不删除任何当前活跃快照。</summary>
    public static void CleanupStaleSnapshots()
    {
        var dir = SnapshotDirectory;
        if (!Directory.Exists(dir)) return;

        var nowUtc = DateTime.UtcNow;
        var currentPid = Environment.ProcessId;
        IEnumerable<string> files;
        try
        {
            files = Directory.EnumerateFiles(dir);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return;
        }

        foreach (var file in files)
        {
            if (ActiveSnapshotPaths.ContainsKey(file))
                continue;

            var name = Path.GetFileName(file);
            if (name.EndsWith(".tmp", StringComparison.OrdinalIgnoreCase))
            {
                if (IsOlderThan(file, nowUtc, TimeSpan.FromMinutes(5)))
                    TryDeleteFile(file);
                continue;
            }

            var match = SnapshotFilePattern.Match(name);
            if (!match.Success)
                continue;

            if (!int.TryParse(match.Groups["pid"].Value, NumberStyles.Integer, CultureInfo.InvariantCulture, out var pid))
                continue;

            if (pid != currentPid)
            {
                if (!IsProcessAlive(pid))
                    TryDeleteFile(file);
            }
            else if (IsOlderThan(file, nowUtc, TimeSpan.FromMinutes(10)))
            {
                // 同进程但已不在活跃集合中且距上次修改超过 10 分钟（如任务取消时延迟未删的旧快照）。
                TryDeleteFile(file);
            }
        }
    }

    private static bool IsProcessAlive(int pid)
    {
        if (pid <= 0) return false;
        if (pid == Environment.ProcessId) return true;
        try
        {
            using var process = Process.GetProcessById(pid);
            return !process.HasExited;
        }
        catch (ArgumentException)
        {
            return false;
        }
        catch (InvalidOperationException)
        {
            return false;
        }
        catch (Exception)
        {
            // 权限受限等不确定场景保守视为存活，避免误删他进程活跃快照。
            return true;
        }
    }

    private static bool IsOlderThan(string path, DateTime nowUtc, TimeSpan threshold)
    {
        try
        {
            return nowUtc - File.GetLastWriteTimeUtc(path) >= threshold;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return false;
        }
    }

    private static void TryDeleteFile(string path)
    {
        try
        {
            if (File.Exists(path))
                File.Delete(path);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            // Agent 收尾或句柄未释放时静默跳过，由下次启动清扫。
        }
    }
}
