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

namespace MFAAvalonia.Helper;

public enum HifHistoryTimeRange
{
    All,
    Last7Days,
    Last30Days
}

public sealed record HifRunEvent(
    string Kind,
    string? Detail,
    IReadOnlyDictionary<string, string> Extra,
    JObject RawObject);

public sealed record HifRunRecord(
    string RunId,
    string StartedAt,
    DateTimeOffset? StartedAtUtc,
    string FinishedAt,
    DateTimeOffset? FinishedAtUtc,
    double DurationSec,
    string Profession,
    string Outcome,
    string? Rank,
    int? FinalScore,
    int? Exam1Score,
    int Exam1Retries,
    int? Exam2Score,
    int Exam2Retries,
    IReadOnlyList<HifRunEvent> Events,
    string? FinishScreenshot,
    int SourceOrder);

public sealed record HifRunHistoryLoadResult(
    IReadOnlyList<HifRunRecord> Records,
    int CorruptLineCount,
    string FilePath,
    bool FileExists);

public sealed record HifRunHistoryDeleteResult(
    int DeletedCount,
    int RemainingCount,
    int DeletedScreenshots,
    bool FileDeleted);

public sealed record HifRunHistorySummary(
    int TotalRuns,
    int WinCount,
    double WinRate,
    int Exam1FailCount,
    int Exam2FailCount,
    int StoppedCount,
    int ErrorCount,
    IReadOnlyDictionary<string, int> OutcomeCounts,
    IReadOnlyList<KeyValuePair<string, int>> RankDistribution,
    double? FinalScoreAvg,
    int? FinalScoreMax,
    double? Exam1ScoreAvg,
    int? Exam1ScoreMax,
    double? Exam2ScoreAvg,
    int? Exam2ScoreMax,
    double RetryRate,
    double Exam1RetryRate,
    double Exam2RetryRate,
    int TotalRetries,
    double? AvgDurationSec);

public static class HifRunHistoryStore
{
    public static readonly string[] Professions = ["好调", "集中", "好印象", "元気", "全力", "強気"];
    public static readonly string[] ValidOutcomes = ["win", "exam1_fail", "exam2_fail", "stopped", "error"];
    public static readonly string[] ValidRanks = ["S5", "S4+", "S4", "SSS+", "SSS", "SS+", "SS", "S+", "S", "A+", "A", "B+", "B", "C+", "C", "D", "F"];

    public static readonly string[] CsvColumns =
    [
        "run_id",
        "started_at",
        "finished_at",
        "duration_sec",
        "profession",
        "outcome",
        "rank",
        "final_score",
        "exam1_score",
        "exam1_retries",
        "exam2_score",
        "exam2_retries",
        "events_count",
        "events",
        "finish_screenshot"
    ];

    private static readonly Dictionary<string, int> RankOrder = ValidRanks
        .Select((rank, index) => (rank, index))
        .ToDictionary(pair => pair.rank, pair => pair.index, StringComparer.Ordinal);

    private static readonly HashSet<string> ValidOutcomeSet = new(ValidOutcomes, StringComparer.Ordinal);

    private static readonly HashSet<string> AllowedScreenshotExtensions = new(StringComparer.OrdinalIgnoreCase)
    {
        ".png", ".jpg", ".jpeg", ".webp", ".bmp"
    };

    private static readonly UTF8Encoding Utf8WithBom = new(encoderShouldEmitUTF8Identifier: true);
    private static readonly UTF8Encoding Utf8NoBom = new(encoderShouldEmitUTF8Identifier: false);
    private static readonly StringComparer PathComparer =
        OperatingSystem.IsWindows() ? StringComparer.OrdinalIgnoreCase : StringComparer.Ordinal;
    private static readonly Action<string> WarnLogger = ResolveWarnLogger();

    private const int IoRetryMaxAttempts = 5;
    private const int IoRetryDelayMs = 40;

    public static string DataHifDirectory(string? dataRoot = null) =>
        Path.Combine(ResolveDataRoot(dataRoot), "data", "hif");

    public static string HistoryFilePath(string? dataRoot = null) =>
        Path.Combine(DataHifDirectory(dataRoot), "run_history.jsonl");

    public static HifRunHistoryLoadResult Load(string? dataRoot = null) =>
        LoadFromFile(HistoryFilePath(dataRoot));

    public static HifRunHistoryLoadResult LoadFromFile(string filePath)
    {
        if (string.IsNullOrWhiteSpace(filePath) || !File.Exists(filePath))
            return new HifRunHistoryLoadResult([], 0, filePath, FileExists: false);

        var records = new List<HifRunRecord>();
        var corruptCount = 0;
        var order = 0;

        try
        {
            // Agent 运行期间可能原子替换 JSONL 文件，只读打开并允许读写/删除共享避免占用冲突。
            using var stream = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
            using var reader = new StreamReader(stream, Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
            while (reader.ReadLine() is { } line)
            {
                var trimmed = line.Trim();
                if (trimmed.Length == 0)
                    continue;

                if (TryParseJsonLine(trimmed, order, out var record))
                {
                    records.Add(record);
                    order++;
                }
                else
                {
                    corruptCount++;
                }
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LogWarning($"读取 HIF 战绩文件失败：{filePath}，原因={ex.Message}");
            return new HifRunHistoryLoadResult(records, corruptCount, filePath, FileExists: File.Exists(filePath));
        }

        if (corruptCount > 0)
            LogWarning($"HIF 战绩加载跳过 {corruptCount} 行损坏或非法记录：{filePath}");

        return new HifRunHistoryLoadResult(records, corruptCount, filePath, FileExists: true);
    }

    public static HifRunHistoryDeleteResult DeleteByRunIds(IEnumerable<string> runIds, string? dataRoot = null) =>
        DeleteByRunIdsFromFile(HistoryFilePath(dataRoot), runIds, dataRoot);

    public static HifRunHistoryDeleteResult DeleteByRunIdsFromFile(
        string filePath,
        IEnumerable<string> runIds,
        string? dataRoot = null)
    {
        if (string.IsNullOrWhiteSpace(filePath) || !File.Exists(filePath))
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);

        var targetIds = new HashSet<string>(StringComparer.Ordinal);
        if (runIds != null)
        {
            foreach (var rawId in runIds)
            {
                var trimmed = rawId?.Trim();
                if (!string.IsNullOrEmpty(trimmed))
                    targetIds.Add(trimmed);
            }
        }

        if (targetIds.Count == 0)
        {
            var existingCount = LoadFromFile(filePath).Records.Count;
            return new HifRunHistoryDeleteResult(0, existingCount, 0, FileDeleted: false);
        }

        List<(string RawLine, HifRunRecord Record)> entries;
        int corruptCount;
        try
        {
            (entries, corruptCount) = ReadHistoryEntriesWithRetry(filePath);
        }
        catch (FileNotFoundException)
        {
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LogWarning($"删除前读取 HIF 战绩文件失败：{filePath}，原因={ex.Message}");
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);
        }

        if (corruptCount > 0)
            LogWarning($"HIF 战绩删除跳过 {corruptCount} 行损坏或非法记录：{filePath}");

        var effectiveDataRoot = ResolveScreenshotDataRoot(filePath, dataRoot);
        var keptRawLines = new List<string>(entries.Count);
        var retainedScreenshots = new HashSet<string>(PathComparer);
        var candidateScreenshots = new HashSet<string>(PathComparer);
        var deletedCount = 0;

        foreach (var (rawLine, record) in entries)
        {
            if (targetIds.Contains(record.RunId))
            {
                deletedCount++;
                var resolved = TryResolveScreenshotPath(record.FinishScreenshot, effectiveDataRoot, requireFileExists: true);
                if (resolved != null)
                    candidateScreenshots.Add(Path.GetFullPath(resolved));
            }
            else
            {
                keptRawLines.Add(rawLine);
                var resolved = TryResolveScreenshotPath(record.FinishScreenshot, effectiveDataRoot, requireFileExists: false);
                if (resolved != null)
                    retainedScreenshots.Add(Path.GetFullPath(resolved));
            }
        }

        if (deletedCount == 0)
            return new HifRunHistoryDeleteResult(0, keptRawLines.Count, 0, FileDeleted: false);

        var payload = keptRawLines.Count == 0
            ? []
            : Utf8NoBom.GetBytes(string.Join("\n", keptRawLines) + "\n");

        try
        {
            WriteAtomicBytes(filePath, payload);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LogWarning($"写入更新后的 HIF 战绩文件失败：{filePath}，原因={ex.Message}");
            return new HifRunHistoryDeleteResult(0, entries.Count, 0, FileDeleted: false);
        }

        var deletedScreenshots = DeleteUnreferencedScreenshots(candidateScreenshots, retainedScreenshots);
        return new HifRunHistoryDeleteResult(deletedCount, keptRawLines.Count, deletedScreenshots, FileDeleted: false);
    }

    public static HifRunHistoryDeleteResult DeleteAll(string? dataRoot = null) =>
        DeleteAllFromFile(HistoryFilePath(dataRoot), dataRoot);

    public static HifRunHistoryDeleteResult DeleteAllFromFile(string filePath, string? dataRoot = null)
    {
        if (string.IsNullOrWhiteSpace(filePath) || !File.Exists(filePath))
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);

        List<(string RawLine, HifRunRecord Record)> entries;
        try
        {
            (entries, _) = ReadHistoryEntriesWithRetry(filePath);
        }
        catch (FileNotFoundException)
        {
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            LogWarning($"清空前读取 HIF 战绩文件失败：{filePath}，原因={ex.Message}");
            return new HifRunHistoryDeleteResult(0, 0, 0, FileDeleted: false);
        }

        var effectiveDataRoot = ResolveScreenshotDataRoot(filePath, dataRoot);
        var candidateScreenshots = new HashSet<string>(PathComparer);
        foreach (var (_, record) in entries)
        {
            var resolved = TryResolveScreenshotPath(record.FinishScreenshot, effectiveDataRoot, requireFileExists: true);
            if (resolved != null)
                candidateScreenshots.Add(Path.GetFullPath(resolved));
        }

        var fileDeleted = TryDeleteFileWithRetry(filePath);
        if (!fileDeleted)
        {
            try
            {
                WriteAtomicBytes(filePath, []);
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                LogWarning($"清空 HIF 战绩文件失败：{filePath}，原因={ex.Message}");
                return new HifRunHistoryDeleteResult(0, entries.Count, 0, FileDeleted: false);
            }
        }

        var deletedScreenshots = DeleteUnreferencedScreenshots(candidateScreenshots, retainedScreenshots: null);
        return new HifRunHistoryDeleteResult(entries.Count, 0, deletedScreenshots, fileDeleted);
    }

    public static IReadOnlyList<HifRunRecord> Filter(
        IEnumerable<HifRunRecord> records,
        string? profession = null,
        string? outcome = null,
        HifHistoryTimeRange timeRange = HifHistoryTimeRange.All,
        DateTimeOffset? nowUtc = null)
    {
        var now = nowUtc ?? DateTimeOffset.UtcNow;
        DateTimeOffset? cutoff = timeRange switch
        {
            HifHistoryTimeRange.Last7Days => now.AddDays(-7),
            HifHistoryTimeRange.Last30Days => now.AddDays(-30),
            _ => null
        };

        var filtered = new List<HifRunRecord>();
        foreach (var record in records)
        {
            if (!string.IsNullOrWhiteSpace(profession) && !string.Equals(record.Profession, profession, StringComparison.Ordinal))
                continue;
            if (!string.IsNullOrWhiteSpace(outcome) && !string.Equals(record.Outcome, outcome, StringComparison.Ordinal))
                continue;
            if (cutoff != null)
            {
                var stamp = record.FinishedAtUtc ?? record.StartedAtUtc;
                if (stamp == null || stamp.Value < cutoff.Value)
                    continue;
            }
            filtered.Add(record);
        }

        // 按结束（回退开始）时间倒序，同秒或无时间戳时按文件靠后（更新）优先。
        return filtered
            .OrderByDescending(r => r.FinishedAtUtc ?? r.StartedAtUtc ?? DateTimeOffset.MinValue)
            .ThenByDescending(r => r.SourceOrder)
            .ToList();
    }

    public static HifRunHistorySummary Summarize(IEnumerable<HifRunRecord> records)
    {
        var items = records as IReadOnlyList<HifRunRecord> ?? records.ToList();
        var total = items.Count;
        var outcomeCounts = ValidOutcomes.ToDictionary(key => key, _ => 0, StringComparer.Ordinal);
        var rankCounts = new Dictionary<string, int>(StringComparer.Ordinal);

        var finalScores = new List<int>();
        var exam1Scores = new List<int>();
        var exam2Scores = new List<int>();
        double durationSum = 0;
        var runsWithRetry = 0;
        var runsWithExam1Retry = 0;
        var runsWithExam2Retry = 0;
        var totalRetries = 0;

        foreach (var rec in items)
        {
            var outcome = ValidOutcomeSet.Contains(rec.Outcome) ? rec.Outcome : "error";
            outcomeCounts[outcome] = outcomeCounts.TryGetValue(outcome, out var current) ? current + 1 : 1;

            if (!string.IsNullOrEmpty(rec.Rank))
                rankCounts[rec.Rank] = rankCounts.TryGetValue(rec.Rank, out var rankCount) ? rankCount + 1 : 1;

            if (rec.FinalScore is { } finalScore) finalScores.Add(finalScore);
            if (rec.Exam1Score is { } exam1Score) exam1Scores.Add(exam1Score);
            if (rec.Exam2Score is { } exam2Score) exam2Scores.Add(exam2Score);
            durationSum += rec.DurationSec;

            var e1r = Math.Max(0, rec.Exam1Retries);
            var e2r = Math.Max(0, rec.Exam2Retries);
            totalRetries += e1r + e2r;
            if (e1r > 0) runsWithExam1Retry++;
            if (e2r > 0) runsWithExam2Retry++;
            if (e1r + e2r > 0) runsWithRetry++;
        }

        var (finalAvg, finalMax) = AvgAndMax(finalScores);
        var (exam1Avg, exam1Max) = AvgAndMax(exam1Scores);
        var (exam2Avg, exam2Max) = AvgAndMax(exam2Scores);
        double? avgDuration = total > 0 ? Math.Round(durationSum / total, 2, MidpointRounding.ToEven) : null;

        var orderedRanks = rankCounts
            .OrderBy(pair => RankOrder.TryGetValue(pair.Key, out var idx) ? idx : ValidRanks.Length)
            .ThenBy(pair => pair.Key, StringComparer.Ordinal)
            .ToList();

        var winCount = outcomeCounts["win"];
        return new HifRunHistorySummary(
            TotalRuns: total,
            WinCount: winCount,
            WinRate: total > 0 ? Math.Round((double)winCount / total, 4, MidpointRounding.ToEven) : 0.0,
            Exam1FailCount: outcomeCounts["exam1_fail"],
            Exam2FailCount: outcomeCounts["exam2_fail"],
            StoppedCount: outcomeCounts["stopped"],
            ErrorCount: outcomeCounts["error"],
            OutcomeCounts: outcomeCounts,
            RankDistribution: orderedRanks,
            FinalScoreAvg: finalAvg,
            FinalScoreMax: finalMax,
            Exam1ScoreAvg: exam1Avg,
            Exam1ScoreMax: exam1Max,
            Exam2ScoreAvg: exam2Avg,
            Exam2ScoreMax: exam2Max,
            RetryRate: total > 0 ? Math.Round((double)runsWithRetry / total, 4, MidpointRounding.ToEven) : 0.0,
            Exam1RetryRate: total > 0 ? Math.Round((double)runsWithExam1Retry / total, 4, MidpointRounding.ToEven) : 0.0,
            Exam2RetryRate: total > 0 ? Math.Round((double)runsWithExam2Retry / total, 4, MidpointRounding.ToEven) : 0.0,
            TotalRetries: totalRetries,
            AvgDurationSec: avgDuration);
    }

    /// <summary>
    /// 安全解析完结截图路径：严格限定位于 <c>&lt;DataRoot&gt;/data/hif/</c> 内、无符号链接/重解析点、无路径穿越，且仅允许图片后缀。
    /// </summary>
    public static string? TryResolveScreenshotPath(string? relativePath, string? dataRoot = null, bool requireFileExists = true)
    {
        var normalized = NormalizeScreenshotRelPath(relativePath);
        if (normalized == null)
            return null;

        var ext = Path.GetExtension(normalized);
        if (string.IsNullOrEmpty(ext) || !AllowedScreenshotExtensions.Contains(ext))
            return null;

        string baseDir;
        string fullPath;
        try
        {
            baseDir = Path.GetFullPath(DataHifDirectory(dataRoot));
            fullPath = Path.GetFullPath(Path.Combine(baseDir, normalized.Replace('/', Path.DirectorySeparatorChar)));
        }
        catch (Exception ex) when (ex is ArgumentException or PathTooLongException or NotSupportedException)
        {
            return null;
        }

        var baseDirWithSep = baseDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar)
            + Path.DirectorySeparatorChar;
        if (!fullPath.StartsWith(baseDirWithSep, StringComparison.OrdinalIgnoreCase))
            return null;

        if (requireFileExists && !File.Exists(fullPath))
            return null;

        // 拒绝任何重解析点或符号链接，防止通过目录联接逃逸出 data/hif/。
        if (HasReparsePointOnPath(baseDir, fullPath))
            return null;

        return fullPath;
    }

    public static string BuildCsv(IEnumerable<HifRunRecord> records)
    {
        var sb = new StringBuilder();
        sb.Append(string.Join(",", CsvColumns)).Append("\r\n");

        foreach (var rec in records)
        {
            var eventsJson = SerializeEventsCompact(rec.Events);
            string[] fields =
            [
                EscapeCsvCell(rec.RunId, sanitizeFormula: true),
                EscapeCsvCell(rec.StartedAt, sanitizeFormula: true),
                EscapeCsvCell(rec.FinishedAt, sanitizeFormula: true),
                EscapeCsvCell(rec.DurationSec.ToString("0.##", CultureInfo.InvariantCulture), sanitizeFormula: false),
                EscapeCsvCell(rec.Profession, sanitizeFormula: true),
                EscapeCsvCell(rec.Outcome, sanitizeFormula: true),
                EscapeCsvCell(rec.Rank ?? string.Empty, sanitizeFormula: true),
                EscapeCsvCell(rec.FinalScore?.ToString(CultureInfo.InvariantCulture) ?? string.Empty, sanitizeFormula: false),
                EscapeCsvCell(rec.Exam1Score?.ToString(CultureInfo.InvariantCulture) ?? string.Empty, sanitizeFormula: false),
                EscapeCsvCell(rec.Exam1Retries.ToString(CultureInfo.InvariantCulture), sanitizeFormula: false),
                EscapeCsvCell(rec.Exam2Score?.ToString(CultureInfo.InvariantCulture) ?? string.Empty, sanitizeFormula: false),
                EscapeCsvCell(rec.Exam2Retries.ToString(CultureInfo.InvariantCulture), sanitizeFormula: false),
                EscapeCsvCell(rec.Events.Count.ToString(CultureInfo.InvariantCulture), sanitizeFormula: false),
                EscapeCsvCell(eventsJson, sanitizeFormula: true),
                EscapeCsvCell(rec.FinishScreenshot ?? string.Empty, sanitizeFormula: true)
            ];
            sb.Append(string.Join(",", fields)).Append("\r\n");
        }

        return sb.ToString();
    }

    public static async Task WriteCsvAsync(Stream stream, IEnumerable<HifRunRecord> records)
    {
        var csv = BuildCsv(records);
        var preamble = Utf8WithBom.GetPreamble();
        var body = Utf8WithBom.GetBytes(csv);
        stream.SetLength(0);
        await stream.WriteAsync(preamble);
        await stream.WriteAsync(body);
        await stream.FlushAsync();
    }

    public static void WriteCsvFile(string destinationPath, IEnumerable<HifRunRecord> records)
    {
        var csv = BuildCsv(records);
        WriteAtomicBytes(destinationPath, CombineBytes(Utf8WithBom.GetPreamble(), Utf8WithBom.GetBytes(csv)));
    }

    public static string BuildJson(IEnumerable<HifRunRecord> records, bool includeSummary = true)
    {
        var list = records as IReadOnlyList<HifRunRecord> ?? records.ToList();
        var payload = new JObject
        {
            ["schema_version"] = 1,
            ["records"] = new JArray(list.Select(ToJsonObject))
        };
        if (includeSummary)
            payload["summary"] = SummaryToJsonObject(Summarize(list));
        return payload.ToString(Formatting.Indented) + "\n";
    }

    public static async Task WriteJsonAsync(Stream stream, IEnumerable<HifRunRecord> records, bool includeSummary = true)
    {
        var json = BuildJson(records, includeSummary);
        var bytes = Utf8NoBom.GetBytes(json);
        stream.SetLength(0);
        await stream.WriteAsync(bytes);
        await stream.FlushAsync();
    }

    public static void WriteJsonFile(string destinationPath, IEnumerable<HifRunRecord> records, bool includeSummary = true)
    {
        var json = BuildJson(records, includeSummary);
        WriteAtomicBytes(destinationPath, Utf8NoBom.GetBytes(json));
    }

    /// <summary>
    /// RFC 4180 CSV 转义并防范 Excel/表格软件公式注入（以 =/+/-/@/Tab/CR 开头时加前置单引号）。
    /// </summary>
    public static string EscapeCsvCell(string? value, bool sanitizeFormula = true)
    {
        var text = value ?? string.Empty;
        if (sanitizeFormula && text.Length > 0 && IsFormulaTrigger(text))
            text = "'" + text;

        var needsQuotes = text.IndexOfAny([',', '"', '\r', '\n']) >= 0
            || (text.Length > 0 && (text[0] == ' ' || text[^1] == ' '));
        if (!needsQuotes)
            return text;

        return "\"" + text.Replace("\"", "\"\"") + "\"";
    }

    public static string OutcomeLabel(string? outcome) => outcome switch
    {
        "win" => "优胜",
        "exam1_fail" => "本战 1 败退",
        "exam2_fail" => "本战 2 败退",
        "stopped" => "手动停止",
        "error" => "异常",
        _ => "未知"
    };

    public static string FormatDuration(double? seconds)
    {
        if (seconds is not { } sec || double.IsNaN(sec) || double.IsInfinity(sec) || sec < 0)
            return "—";
        var totalSeconds = (int)Math.Round(sec, MidpointRounding.AwayFromZero);
        if (totalSeconds < 60)
            return $"{totalSeconds}秒";
        var minutes = totalSeconds / 60;
        var remSeconds = totalSeconds % 60;
        if (minutes < 60)
            return $"{minutes}分{remSeconds:00}秒";
        var hours = minutes / 60;
        var remMinutes = minutes % 60;
        return $"{hours}小时{remMinutes:00}分{remSeconds:00}秒";
    }

    public static string FormatTimestampLocal(string? iso, bool compact = false)
    {
        if (string.IsNullOrWhiteSpace(iso))
            return "—";
        if (TryParseTimestamp(iso, out var dto))
            return dto.ToLocalTime().ToString(compact ? "MM-dd HH:mm" : "yyyy-MM-dd HH:mm:ss", CultureInfo.InvariantCulture);
        return iso;
    }

    public static string FormatScore(int? score) =>
        score is { } value ? value.ToString("N0", CultureInfo.InvariantCulture) : "—";

    public static string FormatScoreAvg(double? score) =>
        score is { } value ? value.ToString("N0", CultureInfo.InvariantCulture) : "—";

    public static string FormatPercent(double ratio) =>
        (ratio * 100.0).ToString("0.0", CultureInfo.InvariantCulture) + "%";

    public static string EventKindLabel(string? kind) => kind switch
    {
        "recall_swap_pause" => "选拔回忆暂停",
        "exam1_result" => "本战 1 得分",
        "exam1_fail" => "本战 1 败退",
        "exam1_retry" => "本战 1 再挑战",
        "exam2_victory" => "本战 2 优胜",
        "exam2_defeat" => "本战 2 败退",
        "exam2_retry" => "本战 2 再挑战",
        "exam2_retry_exhausted" => "本战 2 再挑战耗尽",
        "exam2_retry_skipped_by_battle2_skip" => "跳过本战 2 再挑战",
        "card_swap" or "swap_card" or "exchange" => "换卡",
        "card_acquire" or "supply_card" => "获取技能卡",
        "card_delete" or "delete_card" => "删卡",
        "card_copy" or "copy_card" => "复制技能卡",
        "customize" or "custom_card" or "card_customize" => "技能卡定制",
        "shop_buy" or "buy_drink" or "drink_buy" => "购买饮料",
        "drink_acquire" or "drink_pick" => "领取饮料",
        "drink_keep" => "保留饮料",
        "use_drink" or "drink_use" => "使用饮料",
        "play_sequence" or "sequence" => "出牌编排",
        "network_retry" => "网络重试",
        "date_recover" => "跨日恢复",
        "note" => "记录",
        _ => string.IsNullOrWhiteSpace(kind) ? "事件" : kind
    };

    public static string FormatEventSummary(HifRunEvent ev)
    {
        var parts = new List<string>();
        if (!string.IsNullOrWhiteSpace(ev.Detail))
            parts.Add(ev.Detail);
        foreach (var (key, value) in ev.Extra)
        {
            if (string.IsNullOrWhiteSpace(value)) continue;
            if (key == "attempt")
            {
                parts.Add($"第 {value} 次");
                continue;
            }
            if (key == "mode")
            {
                var modeLabel = value switch
                {
                    "skip" => "不更换",
                    "first" or "manual_first" => "首局暂停手动更换",
                    "always" or "every" or "manual_every" => "每次暂停手动更换",
                    _ => value
                };
                parts.Add($"模式={modeLabel}");
                continue;
            }
            var label = key switch
            {
                "count" => "次数",
                "score" => "得分",
                "remaining" => "剩余",
                "card" or "card_name" => "卡牌",
                "drink" or "drink_name" => "饮料",
                "turn" => "回合",
                "option" => "定制项",
                "cost" or "price" => "花费",
                _ => key
            };
            parts.Add($"{label}={value}");
        }
        return parts.Count == 0 ? "—" : string.Join(" · ", parts);
    }

    private static string ResolveDataRoot(string? dataRoot) =>
        string.IsNullOrWhiteSpace(dataRoot) ? AppPaths.DataRoot : dataRoot;

    private static bool TryParseRecord(JObject raw, int order, out HifRunRecord record)
    {
        record = null!;
        var runId = ReadString(raw["run_id"]);
        var startedAt = ReadString(raw["started_at"]);
        var finishedAt = ReadString(raw["finished_at"]);
        if (string.IsNullOrEmpty(runId) && string.IsNullOrEmpty(startedAt) && string.IsNullOrEmpty(finishedAt)
            && raw["outcome"] == null && raw["profession"] == null)
            return false;

        var fallbackNow = DateTimeOffset.UtcNow.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);
        runId = string.IsNullOrEmpty(runId) ? $"unknown-{order}" : runId;
        startedAt = string.IsNullOrEmpty(startedAt) ? fallbackNow : startedAt;
        finishedAt = string.IsNullOrEmpty(finishedAt) ? startedAt : finishedAt;

        var startedUtc = TryParseTimestamp(startedAt, out var sDto) ? sDto : (DateTimeOffset?)null;
        var finishedUtc = TryParseTimestamp(finishedAt, out var fDto) ? fDto : (DateTimeOffset?)null;

        var profession = ReadString(raw["profession"]);
        if (string.IsNullOrEmpty(profession)) profession = "集中";

        var outcomeRaw = ReadString(raw["outcome"]);
        var outcome = ValidOutcomeSet.Contains(outcomeRaw) ? outcomeRaw : "error";

        var rank = NormalizeRank(ReadString(raw["rank"]));
        var duration = CoerceDuration(raw["duration_sec"]);
        var finalScore = CoerceOptionalNonNegInt(raw["final_score"]);
        var exam1Score = CoerceOptionalNonNegInt(raw["exam1_score"]);
        var exam1Retries = CoerceOptionalNonNegInt(raw["exam1_retries"]) ?? 0;
        var exam2Score = CoerceOptionalNonNegInt(raw["exam2_score"]);
        var exam2Retries = CoerceOptionalNonNegInt(raw["exam2_retries"]) ?? 0;
        var events = ParseEvents(raw["events"]);
        var finishScreenshot = NormalizeScreenshotRelPath(ReadString(raw["finish_screenshot"]));

        record = new HifRunRecord(
            RunId: runId,
            StartedAt: startedAt,
            StartedAtUtc: startedUtc,
            FinishedAt: finishedAt,
            FinishedAtUtc: finishedUtc,
            DurationSec: duration,
            Profession: profession,
            Outcome: outcome,
            Rank: rank,
            FinalScore: finalScore,
            Exam1Score: exam1Score,
            Exam1Retries: exam1Retries,
            Exam2Score: exam2Score,
            Exam2Retries: exam2Retries,
            Events: events,
            FinishScreenshot: finishScreenshot,
            SourceOrder: order);
        return true;
    }

    private static IReadOnlyList<HifRunEvent> ParseEvents(JToken? token)
    {
        if (token is not JArray array || array.Count == 0)
            return [];

        var list = new List<HifRunEvent>(array.Count);
        foreach (var item in array)
        {
            if (item is JObject obj)
            {
                var kind = ReadString(obj["kind"]);
                if (string.IsNullOrEmpty(kind)) kind = "event";
                var compact = new JObject { ["kind"] = kind };
                string? detail = null;
                var extra = new Dictionary<string, string>(StringComparer.Ordinal);
                foreach (var prop in obj.Properties())
                {
                    if (prop.Name == "kind" || prop.Value is not { } propValue)
                        continue;
                    var propType = propValue.Type;
                    if (propType is JTokenType.Null or JTokenType.Undefined)
                        continue;
                    var strVal = propType == JTokenType.String
                        ? propValue.Value<string>() ?? string.Empty
                        : propValue.ToString(Formatting.None);
                    if (string.IsNullOrEmpty(strVal))
                        continue;
                    compact[prop.Name] = propType is JTokenType.String or JTokenType.Integer or JTokenType.Float or JTokenType.Boolean
                        ? propValue.DeepClone()
                        : strVal;
                    if (prop.Name == "detail")
                        detail = strVal;
                    else
                        extra[prop.Name] = strVal;
                }
                list.Add(new HifRunEvent(kind, detail, extra, compact));
            }
            else if (item.Type == JTokenType.String)
            {
                var text = ((string?)item)?.Trim();
                if (!string.IsNullOrEmpty(text))
                {
                    var compact = new JObject { ["kind"] = "note", ["detail"] = text };
                    list.Add(new HifRunEvent("note", text, new Dictionary<string, string>(), compact));
                }
            }
        }
        return list;
    }

    private static string? NormalizeRank(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
            return null;
        var normalized = raw.Normalize(NormalizationForm.FormKC).Trim().ToUpperInvariant().Replace('＋', '+');
        normalized = System.Text.RegularExpressions.Regex.Replace(normalized, @"\s+", string.Empty);
        return RankOrder.ContainsKey(normalized) ? normalized : null;
    }

    private static string? NormalizeScreenshotRelPath(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
            return null;
        var cleaned = raw.Trim().Replace('\\', '/');
        if (cleaned.Length == 0 || cleaned.StartsWith('/') || cleaned.Contains(':'))
            return null;
        var segments = cleaned.Split('/', StringSplitOptions.RemoveEmptyEntries);
        if (segments.Length == 0 || segments.Any(seg => seg is "." or ".."))
            return null;
        return string.Join('/', segments);
    }

    private static bool HasReparsePointOnPath(string baseDir, string fullPath)
    {
        try
        {
            var normalizedBase = baseDir.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar);
            var current = fullPath;
            while (!string.IsNullOrEmpty(current))
            {
                if (File.Exists(current) || Directory.Exists(current))
                {
                    var attrs = File.GetAttributes(current);
                    if ((attrs & FileAttributes.ReparsePoint) != 0)
                        return true;
                }
                if (string.Equals(current.TrimEnd(Path.DirectorySeparatorChar, Path.AltDirectorySeparatorChar),
                    normalizedBase, StringComparison.OrdinalIgnoreCase))
                    break;
                var parent = Path.GetDirectoryName(current);
                if (string.IsNullOrEmpty(parent) || string.Equals(parent, current, StringComparison.OrdinalIgnoreCase))
                    break;
                current = parent;
            }
            return false;
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return true;
        }
    }

    private static bool IsFormulaTrigger(string text)
    {
        var first = text[0];
        if (first is '=' or '+' or '-' or '@' or '\t' or '\r')
            return true;
        var trimmed = text.TrimStart(' ');
        return trimmed.Length > 0 && trimmed[0] is '=' or '+' or '-' or '@' or '\t' or '\r';
    }

    private static string ReadString(JToken? token)
    {
        if (token == null || token.Type is JTokenType.Null or JTokenType.Undefined)
            return string.Empty;
        if (token.Type == JTokenType.Date && token is JValue dateVal)
        {
            if (dateVal.Value is DateTimeOffset dto)
                return dto.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);
            if (dateVal.Value is DateTime dt)
                return dt.ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);
        }
        return (token.Type == JTokenType.String ? (string?)token : token.ToString(Formatting.None))?.Trim() ?? string.Empty;
    }

    private static int? CoerceOptionalNonNegInt(JToken? token)
    {
        if (token == null || token.Type is JTokenType.Null or JTokenType.Undefined or JTokenType.Boolean)
            return null;
        try
        {
            int parsed;
            if (token.Type == JTokenType.Integer)
                parsed = checked((int)(long)token);
            else if (token.Type == JTokenType.Float)
                parsed = checked((int)(double)token);
            else if (token.Type == JTokenType.String && int.TryParse((string?)token, NumberStyles.Integer, CultureInfo.InvariantCulture, out var s))
                parsed = s;
            else
                return null;
            return Math.Max(0, parsed);
        }
        catch (OverflowException)
        {
            return null;
        }
    }

    private static double CoerceDuration(JToken? token)
    {
        if (token == null || token.Type is JTokenType.Null or JTokenType.Undefined or JTokenType.Boolean)
            return 0.0;
        double value;
        if (token.Type is JTokenType.Float or JTokenType.Integer)
            value = (double)token;
        else if (token.Type == JTokenType.String
                 && double.TryParse((string?)token, NumberStyles.Float, CultureInfo.InvariantCulture, out var parsed))
            value = parsed;
        else
            return 0.0;
        if (double.IsNaN(value) || double.IsInfinity(value) || value < 0)
            return 0.0;
        return Math.Round(value, 2, MidpointRounding.ToEven);
    }

    private static bool TryParseTimestamp(string iso, out DateTimeOffset result) =>
        DateTimeOffset.TryParse(iso, CultureInfo.InvariantCulture,
            DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal, out result);

    private static (double? Avg, int? Max) AvgAndMax(List<int> values)
    {
        if (values.Count == 0)
            return (null, null);
        double sum = 0;
        var max = values[0];
        foreach (var v in values)
        {
            sum += v;
            if (v > max) max = v;
        }
        return (Math.Round(sum / values.Count, 2, MidpointRounding.ToEven), max);
    }

    private static string SerializeEventsCompact(IReadOnlyList<HifRunEvent> events)
    {
        var array = new JArray(events.Select(ev => ev.RawObject.DeepClone()));
        return array.ToString(Formatting.None);
    }

    private static JObject ToJsonObject(HifRunRecord rec) => new()
    {
        ["run_id"] = rec.RunId,
        ["started_at"] = rec.StartedAt,
        ["finished_at"] = rec.FinishedAt,
        ["duration_sec"] = rec.DurationSec,
        ["profession"] = rec.Profession,
        ["outcome"] = rec.Outcome,
        ["rank"] = rec.Rank,
        ["final_score"] = rec.FinalScore,
        ["exam1_score"] = rec.Exam1Score,
        ["exam1_retries"] = rec.Exam1Retries,
        ["exam2_score"] = rec.Exam2Score,
        ["exam2_retries"] = rec.Exam2Retries,
        ["events"] = new JArray(rec.Events.Select(ev => ev.RawObject.DeepClone())),
        ["finish_screenshot"] = rec.FinishScreenshot
    };

    private static JObject SummaryToJsonObject(HifRunHistorySummary summary)
    {
        var outcomes = new JObject();
        foreach (var key in ValidOutcomes)
            outcomes[key] = summary.OutcomeCounts.TryGetValue(key, out var count) ? count : 0;

        var ranks = new JObject();
        foreach (var pair in summary.RankDistribution)
            ranks[pair.Key] = pair.Value;

        return new JObject
        {
            ["total_runs"] = summary.TotalRuns,
            ["win_count"] = summary.WinCount,
            ["win_rate"] = summary.WinRate,
            ["exam1_fail_count"] = summary.Exam1FailCount,
            ["exam2_fail_count"] = summary.Exam2FailCount,
            ["stopped_count"] = summary.StoppedCount,
            ["error_count"] = summary.ErrorCount,
            ["outcome_counts"] = outcomes,
            ["rank_distribution"] = ranks,
            ["final_score_avg"] = summary.FinalScoreAvg,
            ["final_score_max"] = summary.FinalScoreMax,
            ["exam1_score_avg"] = summary.Exam1ScoreAvg,
            ["exam1_score_max"] = summary.Exam1ScoreMax,
            ["exam2_score_avg"] = summary.Exam2ScoreAvg,
            ["exam2_score_max"] = summary.Exam2ScoreMax,
            ["retry_rate"] = summary.RetryRate,
            ["exam1_retry_rate"] = summary.Exam1RetryRate,
            ["exam2_retry_rate"] = summary.Exam2RetryRate,
            ["total_retries"] = summary.TotalRetries,
            ["avg_duration_sec"] = summary.AvgDurationSec
        };
    }

    private static byte[] CombineBytes(byte[] a, byte[] b)
    {
        var result = new byte[a.Length + b.Length];
        Buffer.BlockCopy(a, 0, result, 0, a.Length);
        Buffer.BlockCopy(b, 0, result, a.Length, b.Length);
        return result;
    }

    private static void WriteAtomicBytes(string destinationPath, byte[] bytes)
    {
        var dir = Path.GetDirectoryName(Path.GetFullPath(destinationPath));
        if (!string.IsNullOrEmpty(dir))
            Directory.CreateDirectory(dir);
        var temporary = destinationPath + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            File.WriteAllBytes(temporary, bytes);
            for (var attempt = 0; ; attempt++)
            {
                try
                {
                    File.Move(temporary, destinationPath, overwrite: true);
                    return;
                }
                catch (Exception ex) when ((ex is IOException or UnauthorizedAccessException) && attempt + 1 < IoRetryMaxAttempts)
                {
                    Thread.Sleep(IoRetryDelayMs);
                }
            }
        }
        finally
        {
            if (File.Exists(temporary))
            {
                try { File.Delete(temporary); }
                catch (IOException) { }
                catch (UnauthorizedAccessException) { }
            }
        }
    }

    private static bool TryParseJsonLine(string trimmedLine, int order, out HifRunRecord record)
    {
        record = null!;
        JObject? obj;
        try
        {
            using var sr = new StringReader(trimmedLine);
            using var jr = new JsonTextReader(sr) { DateParseHandling = DateParseHandling.None };
            var token = JToken.ReadFrom(jr);
            if (jr.Read())
                return false;
            obj = token as JObject;
        }
        catch (JsonException)
        {
            return false;
        }

        return obj != null && TryParseRecord(obj, order, out record);
    }

    private static (List<(string RawLine, HifRunRecord Record)> Entries, int CorruptCount) ReadHistoryEntriesWithRetry(string filePath)
    {
        for (var attempt = 0; ; attempt++)
        {
            try
            {
                var entries = new List<(string RawLine, HifRunRecord Record)>();
                var corruptCount = 0;
                var order = 0;
                using var stream = new FileStream(filePath, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);
                using var reader = new StreamReader(stream, Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
                while (reader.ReadLine() is { } line)
                {
                    var trimmed = line.Trim();
                    if (trimmed.Length == 0)
                        continue;

                    if (TryParseJsonLine(trimmed, order, out var record))
                    {
                        entries.Add((trimmed, record));
                        order++;
                    }
                    else
                    {
                        corruptCount++;
                    }
                }
                return (entries, corruptCount);
            }
            catch (FileNotFoundException)
            {
                throw;
            }
            catch (Exception ex) when ((ex is IOException or UnauthorizedAccessException) && attempt + 1 < IoRetryMaxAttempts)
            {
                Thread.Sleep(IoRetryDelayMs);
            }
        }
    }

    private static bool TryDeleteFileWithRetry(string filePath)
    {
        for (var attempt = 0; attempt < IoRetryMaxAttempts; attempt++)
        {
            try
            {
                if (!File.Exists(filePath))
                    return true;
                File.Delete(filePath);
                return true;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                if (!File.Exists(filePath))
                    return true;
                if (attempt + 1 < IoRetryMaxAttempts)
                    Thread.Sleep(IoRetryDelayMs);
            }
        }
        return !File.Exists(filePath);
    }

    private static string? ResolveScreenshotDataRoot(string filePath, string? dataRoot)
    {
        if (!string.IsNullOrWhiteSpace(dataRoot))
            return dataRoot;
        try
        {
            var hifDir = Directory.GetParent(Path.GetFullPath(filePath));
            var dataDir = hifDir?.Parent;
            var rootDir = dataDir?.Parent;
            if (hifDir != null && dataDir != null && rootDir != null
                && string.Equals(hifDir.Name, "hif", StringComparison.OrdinalIgnoreCase)
                && string.Equals(dataDir.Name, "data", StringComparison.OrdinalIgnoreCase))
            {
                return rootDir.FullName;
            }
        }
        catch (Exception ex) when (ex is ArgumentException or PathTooLongException or NotSupportedException)
        {
        }
        return null;
    }

    private static int DeleteUnreferencedScreenshots(
        HashSet<string> candidateScreenshots,
        HashSet<string>? retainedScreenshots)
    {
        var deleted = 0;
        foreach (var fullPath in candidateScreenshots)
        {
            if (retainedScreenshots != null && retainedScreenshots.Contains(fullPath))
                continue;
            try
            {
                if (!File.Exists(fullPath))
                    continue;
                File.Delete(fullPath);
                deleted++;
            }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
            {
                LogWarning($"清理 HIF 战绩完结截图失败，已跳过：{fullPath}，原因={ex.Message}");
            }
        }
        return deleted;
    }

    private static Action<string> ResolveWarnLogger()
    {
        var stringMethod = typeof(LoggerHelper).GetMethod("Warning", [typeof(string)]);
        if (stringMethod != null)
            return (Action<string>)Delegate.CreateDelegate(typeof(Action<string>), stringMethod);

        var objectMethod = typeof(LoggerHelper).GetMethod("Warning", [typeof(object)]);
        if (objectMethod != null)
        {
            var action = (Action<object?>)Delegate.CreateDelegate(typeof(Action<object?>), objectMethod);
            return msg => action(msg);
        }

        return static msg => LoggerHelper.Info(msg);
    }

    private static void LogWarning(string message) => WarnLogger(message);
}
