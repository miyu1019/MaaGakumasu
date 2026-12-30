using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Security;
using System.Threading;
using System.Threading.Tasks;

namespace MFAAvalonia.Helper;

public readonly record struct HifDebugVisionPruneResult(
    int ScannedFiles,
    int DeletedFiles,
    int SkippedFiles,
    long FreedBytes,
    long RemainingBytes)
{
    public static readonly HifDebugVisionPruneResult Empty = new(0, 0, 0, 0, 0);
}

/// <summary>
/// <c>debug/vision/</c> 调试截图目录自动配额看护：超限时按最旧修改时间清理图片至目标水位，
/// 严格 fail-safe，单飞后台触发，避免长挂机开启 <c>save_draw</c> 撑爆磁盘。
/// </summary>
public static class HifDebugVisionGuard
{
    public const long DefaultMaxBytes = 2L * 1024 * 1024 * 1024;
    public const long DefaultTargetBytes = 1536L * 1024 * 1024;

    private const int MaxScanDepth = 16;

    private static int _running;

    public static string DefaultVisionDirectory => Path.Combine(AppPaths.DataRoot, "debug", "vision");

    public static Task TriggerAsync(
        string? visionDirectory = null,
        long maxBytes = DefaultMaxBytes,
        long targetBytes = DefaultTargetBytes) =>
        TriggerCoreAsync(() => Prune(visionDirectory, maxBytes, targetBytes));

    internal static Task TriggerCoreAsync(Action work)
    {
        if (Interlocked.CompareExchange(ref _running, 1, 0) != 0)
            return Task.CompletedTask;

        try
        {
            return Task.Run(() =>
            {
                try
                {
                    work();
                }
                catch
                {
                    // Fail-safe: 后台配额巡检绝不向外传播未处理异常。
                }
                finally
                {
                    Interlocked.Exchange(ref _running, 0);
                }
            });
        }
        catch
        {
            Interlocked.Exchange(ref _running, 0);
            return Task.CompletedTask;
        }
    }

    public static HifDebugVisionPruneResult Prune(
        string? visionDirectory = null,
        long maxBytes = DefaultMaxBytes,
        long targetBytes = DefaultTargetBytes) =>
        PruneCore(visionDirectory, maxBytes, targetBytes, File.Delete);

    internal static HifDebugVisionPruneResult PruneCore(
        string? visionDirectory,
        long maxBytes,
        long targetBytes,
        Action<string> deleteFile)
    {
        try
        {
            if (maxBytes <= 0)
                return HifDebugVisionPruneResult.Empty;

            var resolvedDir = string.IsNullOrWhiteSpace(visionDirectory)
                ? DefaultVisionDirectory
                : visionDirectory;
            if (string.IsNullOrWhiteSpace(resolvedDir))
                return HifDebugVisionPruneResult.Empty;

            var fullRoot = Path.TrimEndingDirectorySeparator(Path.GetFullPath(resolvedDir));
            if (!Directory.Exists(fullRoot))
                return HifDebugVisionPruneResult.Empty;

            // 拒绝重解析点根目录，避免将 debug/vision 软链/联接指向外部目录引发越界删除。
            if ((File.GetAttributes(fullRoot) & FileAttributes.ReparsePoint) != 0)
                return HifDebugVisionPruneResult.Empty;

            var entries = CollectImageEntries(fullRoot, out var totalBytes);
            if (totalBytes <= maxBytes)
                return new HifDebugVisionPruneResult(entries.Count, 0, 0, 0, totalBytes);

            var effectiveTarget = Math.Clamp(targetBytes, 0, maxBytes);
            entries.Sort(static (left, right) =>
            {
                var cmp = left.LastWriteTimeUtc.CompareTo(right.LastWriteTimeUtc);
                return cmp != 0 ? cmp : StringComparer.OrdinalIgnoreCase.Compare(left.FullPath, right.FullPath);
            });

            var remainingBytes = totalBytes;
            var deletedFiles = 0;
            var skippedFiles = 0;
            var freedBytes = 0L;

            foreach (var entry in entries)
            {
                if (remainingBytes <= effectiveTarget)
                    break;

                if (!File.Exists(entry.FullPath))
                {
                    remainingBytes = Math.Max(0, remainingBytes - entry.Length);
                    continue;
                }

                try
                {
                    deleteFile(entry.FullPath);
                    deletedFiles++;
                    freedBytes += entry.Length;
                    remainingBytes = Math.Max(0, remainingBytes - entry.Length);
                }
                catch (Exception ex) when (ex is FileNotFoundException or DirectoryNotFoundException)
                {
                    remainingBytes = Math.Max(0, remainingBytes - entry.Length);
                }
                catch
                {
                    // 单文件被占用或无权限时跳过继续，避免阻断后续清理。
                    skippedFiles++;
                }
            }

            if (deletedFiles > 0)
            {
                try
                {
                    var freedMb = freedBytes / (1024.0 * 1024.0);
                    var remainingMb = remainingBytes / (1024.0 * 1024.0);
                    var skippedNote = skippedFiles > 0 ? $"（跳过 {skippedFiles} 个占用中文件）" : string.Empty;
                    LoggerHelper.Info(string.Create(
                        CultureInfo.InvariantCulture,
                        $"HIF 调试截图自动清理：已清理 {deletedFiles} 张旧图，释放 {freedMb:F1} MB，当前调试截图目录占用 {remainingMb:F1} MB{skippedNote}。"));
                }
                catch
                {
                    // 日志写入异常不影响清理结果返回。
                }
            }

            return new HifDebugVisionPruneResult(entries.Count, deletedFiles, skippedFiles, freedBytes, remainingBytes);
        }
        catch
        {
            return HifDebugVisionPruneResult.Empty;
        }
    }

    internal static bool IsDebugVisionImage(string path)
    {
        var ext = Path.GetExtension(path.AsSpan());
        return ext.Equals(".jpg".AsSpan(), StringComparison.OrdinalIgnoreCase)
            || ext.Equals(".jpeg".AsSpan(), StringComparison.OrdinalIgnoreCase)
            || ext.Equals(".png".AsSpan(), StringComparison.OrdinalIgnoreCase);
    }

    internal static bool IsInsideRoot(string root, string path)
    {
        var relative = Path.GetRelativePath(root, path);
        return !Path.IsPathRooted(relative)
            && relative != "."
            && relative != ".."
            && !relative.StartsWith($"..{Path.DirectorySeparatorChar}", StringComparison.Ordinal)
            && !relative.StartsWith($"..{Path.AltDirectorySeparatorChar}", StringComparison.Ordinal);
    }

    private static List<VisionFileEntry> CollectImageEntries(string fullRoot, out long totalBytes)
    {
        var entries = new List<VisionFileEntry>();
        totalBytes = 0;

        var pending = new Stack<(string Directory, int Depth)>();
        pending.Push((fullRoot, 0));

        while (pending.Count > 0)
        {
            var (directory, depth) = pending.Pop();
            IEnumerator<string> enumerator;
            try
            {
                enumerator = Directory.EnumerateFileSystemEntries(directory).GetEnumerator();
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or SecurityException)
            {
                continue;
            }

            using (enumerator)
            {
                while (true)
                {
                    bool hasNext;
                    try
                    {
                        hasNext = enumerator.MoveNext();
                    }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or SecurityException)
                    {
                        break;
                    }

                    if (!hasNext)
                        break;

                    var candidate = enumerator.Current;
                    FileAttributes attributes;
                    try
                    {
                        attributes = File.GetAttributes(candidate);
                    }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or SecurityException)
                    {
                        continue;
                    }

                    // 跳过重解析点，避免沿软链/联接越界删到目录外文件。
                    if ((attributes & FileAttributes.ReparsePoint) != 0)
                        continue;

                    string fullPath;
                    try
                    {
                        fullPath = Path.GetFullPath(candidate);
                    }
                    catch
                    {
                        continue;
                    }

                    if (!IsInsideRoot(fullRoot, fullPath))
                        continue;

                    if ((attributes & FileAttributes.Directory) != 0)
                    {
                        if (depth < MaxScanDepth)
                            pending.Push((fullPath, depth + 1));
                        continue;
                    }

                    if (!IsDebugVisionImage(fullPath))
                        continue;

                    try
                    {
                        var info = new FileInfo(fullPath);
                        var length = info.Length;
                        if (length < 0)
                            continue;
                        entries.Add(new VisionFileEntry(fullPath, length, info.LastWriteTimeUtc));
                        totalBytes += length;
                    }
                    catch (Exception ex) when (ex is IOException or UnauthorizedAccessException or SecurityException)
                    {
                        // 文件并发消失或不可读时跳过。
                    }
                }
            }
        }

        return entries;
    }

    private readonly record struct VisionFileEntry(string FullPath, long Length, DateTime LastWriteTimeUtc);
}
