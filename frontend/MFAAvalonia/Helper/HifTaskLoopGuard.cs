using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Text;
using System.Text.RegularExpressions;

namespace MFAAvalonia.Helper;

public enum HifLoopGuardTriggerKind
{
    None = 0,
    Loop = 1,
    Silent = 2,
}

public readonly record struct HifLoopGuardVerdict(
    HifLoopGuardTriggerKind Kind,
    TimeSpan Elapsed,
    int Period,
    int Repeats,
    string Summary)
{
    public static readonly HifLoopGuardVerdict None = new(HifLoopGuardTriggerKind.None, TimeSpan.Zero, 0, 0, string.Empty);

    public bool IsTriggered => Kind != HifLoopGuardTriggerKind.None;
}

/// <summary>
/// HIF 长挂机日志看门狗：纯 C#、无 UI 耦合、基于单调时钟检测重复死循环与静默卡死，
/// 并对选拔回忆手动更换等人工暂停场景自动豁免。
/// </summary>
public sealed class HifTaskLoopGuard
{
    public const int MaxPeriod = 16;
    public const int DefaultLoopRepeatThreshold = 30;
    public static readonly TimeSpan DefaultLoopDuration = TimeSpan.FromMinutes(3);
    public static readonly TimeSpan DefaultSilentDuration = TimeSpan.FromMinutes(5);
    public static readonly TimeSpan DefaultLoopGapReset = TimeSpan.FromMinutes(1);

    private const int MaxHistory = 64;
    private const int SummaryMaxLength = 80;

    private static readonly Regex AnsiRegex = new(
        @"\x1B\[[0-9;]*[a-zA-Z]",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex MarkupTagRegex = new(
        @"</?span\b[^>]*>|\[/?color(?::[^\]]*)?\]|\[/?[biu]\]",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex TimestampRegex = new(
        @"\[?(?:\d{4}-\d{2}-\d{2}[ T])?\b\d{2}:\d{2}:\d{2}(?:[.,]\d+)?\]?",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex SeverityPrefixRegex = new(
        @"^(?:(?:info|success|warn|warning|err|error|critical)\s*:\s*)+",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex DiagnosticPrefixRegex = new(
        @"^(?:debug|trace)\s*:",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex VolatileFieldRegex = new(
        @"(?<![A-Za-z0-9_])(?:box|roi|confidence|conf|margin|elapsed|job_id|reco_id|action_id|耗时|置信度|相似度|匹配度)\s*[:=：]\s*(?:\[[^\]]*\]|\([^)]*\)|[-+.\d]+(?:ms|s|秒)?)",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex DecimalScoreRegex = new(
        @"(?<![A-Za-z0-9_])score\s*[:=：]\s*(?:0\.\d+|1\.0+)(?![A-Za-z0-9_.])",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex StandaloneConfidenceRegex = new(
        @"(?<![\d.])0\.\d+(?![\d.])",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex CoordinateBracketRegex = new(
        @"\[\s*-?\d+(?:\.\d+)?(?:\s*,\s*-?\d+(?:\.\d+)?){1,3}\s*\]",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex CoordinateAtPointRegex = new(
        @"@\s*\(\s*-?\d+(?:\.\d+)?\s*,\s*-?\d+(?:\.\d+)?\s*\)",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex RetryCounterRegex = new(
        @"(?:重试|retry)\s*(?:第\s*)?\d+(?:\s*/\s*\d+)?\s*次?",
        RegexOptions.Compiled | RegexOptions.IgnoreCase | RegexOptions.CultureInvariant);

    private static readonly Regex ParenthesizedAttemptRegex = new(
        @"[（(]\s*第\s*\d+(?:\s*/\s*\d+)?\s*次\s*[）)]",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly Regex WhitespaceRegex = new(
        @"\s+",
        RegexOptions.Compiled | RegexOptions.CultureInvariant);

    private static readonly string[] ManualPauseExcludeMarkers =
    [
        "已完成", "已确认", "已確認", "已恢复", "已恢復", "已继续", "已繼續",
        "关闭", "關閉", "失败", "失敗", "停止", "建议", "建議",
    ];

    private static readonly string[] ManualPauseMarkers =
    [
        "選抜試験メモリー",
        "选拔回忆手动更换提示",
        "選拔回憶手動更換提示",
        "点「确定」继续",
        "點「確定」繼續",
        "暂停等待",
        "暫停等待",
        "等待手动",
        "等待手動",
        "暂停手动",
        "暫停手動",
        "手动暂停",
        "手動暫停",
        "手动更换",
        "手動更換",
        "手动切换",
        "手動切換",
        "人工暂停",
        "人工暫停",
    ];

    private readonly object _sync = new();
    private readonly Func<TimeSpan> _clock;
    private readonly TimeSpan _loopDuration;
    private readonly int _loopRepeatThreshold;
    private readonly TimeSpan _silentDuration;
    private readonly TimeSpan _loopGapReset;
    private readonly Queue<(TimeSpan Timestamp, string Key, string Display)> _recent = new();

    private TimeSpan _lastLog;
    private TimeSpan _repeatSince;
    private string? _pattern;
    private int _patternPeriod;
    private int _repeats;
    private string _patternSummary = string.Empty;
    private string _lastLogSummary = string.Empty;
    private bool _pausedByLog;
    private bool _pausedExternally;

    public HifTaskLoopGuard(
        Func<TimeSpan>? clock = null,
        TimeSpan? loopDuration = null,
        int loopRepeatThreshold = DefaultLoopRepeatThreshold,
        TimeSpan? silentDuration = null,
        TimeSpan? loopGapReset = null)
    {
        if (clock == null)
        {
            var startTicks = Stopwatch.GetTimestamp();
            _clock = () => Stopwatch.GetElapsedTime(startTicks);
        }
        else
        {
            _clock = clock;
        }

        _loopDuration = loopDuration ?? DefaultLoopDuration;
        _loopRepeatThreshold = Math.Max(3, loopRepeatThreshold);
        _silentDuration = silentDuration ?? DefaultSilentDuration;
        _loopGapReset = loopGapReset ?? DefaultLoopGapReset;

        Reset(_clock());
    }

    public bool IsPaused
    {
        get
        {
            lock (_sync)
            {
                return _pausedByLog || _pausedExternally;
            }
        }
    }

    public void Reset() => Reset(_clock());

    public void Reset(TimeSpan now)
    {
        lock (_sync)
        {
            ClearPatternLocked();
            _lastLogSummary = string.Empty;
            _pausedByLog = false;
            _pausedExternally = false;
            _lastLog = now;
            _repeatSince = now;
        }
    }

    public void SetExternalPause(bool paused) => SetExternalPause(_clock(), paused);

    public void SetExternalPause(TimeSpan now, bool paused)
    {
        lock (_sync)
        {
            if (now < _lastLog) now = _lastLog;
            ClearPatternLocked();
            _pausedExternally = paused;
            if (!paused)
                _pausedByLog = false;
            _lastLog = now;
            _repeatSince = now;
        }
    }

    public void Record(string? message) => Record(_clock(), message);

    public void Record(TimeSpan now, string? message)
    {
        if (string.IsNullOrWhiteSpace(message) || IsDiagnosticNoise(message))
            return;

        var normalized = Normalize(message);
        if (normalized.Length == 0)
            return;

        var display = SanitizeForDisplay(message);
        if (display.Length == 0)
            display = normalized;

        var isPauseLog = IsManualPauseLog(normalized);

        lock (_sync)
        {
            if (now < _lastLog) now = _lastLog;

            if (isPauseLog)
            {
                _pausedByLog = true;
                ClearPatternLocked();
                _lastLog = now;
                _repeatSince = now;
                _lastLogSummary = Truncate(display, SummaryMaxLength);
                return;
            }

            if (_pausedExternally)
            {
                ClearPatternLocked();
                _lastLog = now;
                _repeatSince = now;
                _lastLogSummary = Truncate(display, SummaryMaxLength);
                return;
            }

            if (_pausedByLog)
            {
                _pausedByLog = false;
                ClearPatternLocked();
                _lastLog = now;
                _repeatSince = now;
            }
            else if (now - _lastLog > _loopGapReset)
            {
                // A delayed line cannot inherit an old repetition streak.
                ClearPatternLocked();
            }

            _lastLog = now;
            _lastLogSummary = Truncate(display, SummaryMaxLength);
            _recent.Enqueue((now, normalized, display));
            while (_recent.Count > MaxHistory)
                _recent.Dequeue();

            var entries = _recent.ToArray();
            string? detectedPattern = null;
            int detectedPeriod = 0;

            for (var period = 1; period <= MaxPeriod && period * 3 <= entries.Length; period++)
            {
                var same = true;
                for (var i = entries.Length - period * 3; i < entries.Length - period; i++)
                {
                    if (!string.Equals(entries[i].Key, entries[i + period].Key, StringComparison.Ordinal))
                    {
                        same = false;
                        break;
                    }
                }

                if (!same) continue;

                detectedPattern = CanonicalCycleKey(entries, entries.Length - period, period);
                detectedPeriod = period;
                break;
            }

            if (detectedPattern == null)
            {
                _pattern = null;
                _patternPeriod = 0;
                _repeats = 0;
                _patternSummary = string.Empty;
                _repeatSince = now;
            }
            else if (!string.Equals(detectedPattern, _pattern, StringComparison.Ordinal))
            {
                _pattern = detectedPattern;
                _patternPeriod = detectedPeriod;
                _repeatSince = entries[entries.Length - detectedPeriod * 3].Timestamp;
                _repeats = 3;
                _patternSummary = BuildPatternSummary(entries, entries.Length - detectedPeriod, detectedPeriod);
            }
            else
            {
                _repeats++;
            }
        }
    }

    public HifLoopGuardVerdict Check(bool externallyPaused = false) => Check(_clock(), externallyPaused);

    public HifLoopGuardVerdict Check(TimeSpan now, bool externallyPaused = false)
    {
        lock (_sync)
        {
            if (now < _lastLog) now = _lastLog;

            if (externallyPaused || _pausedExternally || _pausedByLog)
            {
                ClearPatternLocked();
                _lastLog = now;
                _repeatSince = now;
                return HifLoopGuardVerdict.None;
            }

            var silentElapsed = now - _lastLog;
            if (silentElapsed >= _silentDuration)
            {
                return new HifLoopGuardVerdict(
                    HifLoopGuardTriggerKind.Silent,
                    silentElapsed,
                    Period: 0,
                    Repeats: 0,
                    _lastLogSummary);
            }

            if (_pattern != null
                && _repeats >= _loopRepeatThreshold
                && silentElapsed <= _loopGapReset)
            {
                var loopElapsed = _lastLog - _repeatSince;
                if (loopElapsed >= _loopDuration)
                {
                    return new HifLoopGuardVerdict(
                        HifLoopGuardTriggerKind.Loop,
                        loopElapsed,
                        _patternPeriod,
                        _repeats,
                        _patternSummary);
                }
            }

            return HifLoopGuardVerdict.None;
        }
    }

    public static bool IsDiagnosticNoise(string? rawText)
    {
        if (string.IsNullOrWhiteSpace(rawText))
            return true;

        var stripped = AnsiRegex.Replace(rawText, string.Empty);
        stripped = MarkupTagRegex.Replace(stripped, string.Empty);
        stripped = TimestampRegex.Replace(stripped, string.Empty).TrimStart();
        return DiagnosticPrefixRegex.IsMatch(stripped);
    }

    /// <summary>生成面向玩家的日志可读摘要（仅去除 ANSI、富文本标签、时间戳与级别前缀，保留原句完整性）。</summary>
    public static string SanitizeForDisplay(string? text)
    {
        if (string.IsNullOrWhiteSpace(text))
            return string.Empty;

        var value = AnsiRegex.Replace(text, string.Empty);
        value = MarkupTagRegex.Replace(value, string.Empty);
        value = TimestampRegex.Replace(value, string.Empty).TrimStart();
        value = SeverityPrefixRegex.Replace(value, string.Empty);
        return WhitespaceRegex.Replace(value, " ").Trim();
    }

    public static string Normalize(string? text)
    {
        if (string.IsNullOrWhiteSpace(text))
            return string.Empty;

        var value = AnsiRegex.Replace(text, string.Empty);
        value = MarkupTagRegex.Replace(value, string.Empty);
        value = TimestampRegex.Replace(value, string.Empty).TrimStart();
        value = SeverityPrefixRegex.Replace(value, string.Empty);
        // Strip volatile diagnostic noise while preserving turns, scores, round progress and card names.
        value = VolatileFieldRegex.Replace(value, string.Empty);
        value = DecimalScoreRegex.Replace(value, string.Empty);
        value = StandaloneConfidenceRegex.Replace(value, string.Empty);
        value = CoordinateBracketRegex.Replace(value, string.Empty);
        value = CoordinateAtPointRegex.Replace(value, "@");
        value = RetryCounterRegex.Replace(value, "重试");
        value = ParenthesizedAttemptRegex.Replace(value, "（第次）");
        return WhitespaceRegex.Replace(value, " ").Trim();
    }

    public static bool IsManualPauseLog(string? text)
    {
        if (string.IsNullOrWhiteSpace(text))
            return false;

        var normalized = Normalize(text);
        if (normalized.Length == 0)
            return false;

        foreach (var excluded in ManualPauseExcludeMarkers)
        {
            if (normalized.Contains(excluded, StringComparison.Ordinal))
                return false;
        }

        foreach (var marker in ManualPauseMarkers)
        {
            if (normalized.Contains(marker, StringComparison.Ordinal))
                return true;
        }

        var mentionsRecall = normalized.Contains("选拔回忆", StringComparison.Ordinal)
            || normalized.Contains("選拔回憶", StringComparison.Ordinal);
        if (mentionsRecall
            && (normalized.Contains("暂停", StringComparison.Ordinal)
                || normalized.Contains("暫停", StringComparison.Ordinal)
                || normalized.Contains("手动", StringComparison.Ordinal)
                || normalized.Contains("手動", StringComparison.Ordinal)
                || normalized.Contains("等待", StringComparison.Ordinal)))
        {
            return true;
        }

        return false;
    }

    public static string FormatTriggerMessage(HifLoopGuardVerdict verdict)
    {
        var duration = FormatDuration(verdict.Elapsed);

        if (verdict.Kind == HifLoopGuardTriggerKind.Loop)
        {
            if (verdict.Period <= 1)
            {
                var detail = string.IsNullOrWhiteSpace(verdict.Summary)
                    ? string.Empty
                    : $"（内容：{verdict.Summary}）";
                return $"HIF 防卡死保护：同一条日志在 {duration} 内重复出现 {verdict.Repeats} 次{detail}，已自动停止当前任务，请检查游戏画面或弹窗。";
            }

            // 首次命中 3 轮时 Repeats=3（已累计 period*3 条），后续每新增 1 条 Repeats+1。
            var totalLines = verdict.Period * 3 + Math.Max(0, verdict.Repeats - 3);
            var cycles = Math.Max(1, totalLines / verdict.Period);
            var detailPart = string.IsNullOrWhiteSpace(verdict.Summary)
                ? string.Empty
                : $"，内容：{verdict.Summary}";
            return $"HIF 防卡死保护：{verdict.Period} 条日志在 {duration} 内反复循环（约 {cycles} 轮{detailPart}），已自动停止当前任务，请检查游戏画面或弹窗。";
        }

        if (verdict.Kind == HifLoopGuardTriggerKind.Silent)
        {
            var lastLogPart = string.IsNullOrWhiteSpace(verdict.Summary)
                ? string.Empty
                : $"，最后日志：{verdict.Summary}";
            return $"HIF 防卡死保护：已连续 {duration} 无进展{lastLogPart}，已自动停止当前任务，请检查游戏是否卡住。";
        }

        return string.Empty;
    }

    private void ClearPatternLocked()
    {
        _recent.Clear();
        _pattern = null;
        _patternPeriod = 0;
        _repeats = 0;
        _patternSummary = string.Empty;
    }

    private static string CanonicalCycleKey((TimeSpan Timestamp, string Key, string Display)[] entries, int start, int period)
    {
        if (period == 1)
            return entries[start].Key;

        string? best = null;
        var builder = new StringBuilder();
        for (var offset = 0; offset < period; offset++)
        {
            builder.Clear();
            for (var j = 0; j < period; j++)
            {
                if (j > 0) builder.Append('\u001f');
                builder.Append(entries[start + ((offset + j) % period)].Key);
            }

            var candidate = builder.ToString();
            if (best == null || string.CompareOrdinal(candidate, best) < 0)
                best = candidate;
        }

        return best ?? string.Empty;
    }

    private static string BuildPatternSummary((TimeSpan Timestamp, string Key, string Display)[] entries, int start, int period)
    {
        if (period <= 1)
            return Truncate(entries[start].Display, SummaryMaxLength);

        var shown = Math.Min(period, 2);
        var builder = new StringBuilder();
        for (var i = 0; i < shown; i++)
        {
            if (i > 0) builder.Append(" / ");
            builder.Append(entries[start + i].Display);
        }

        if (period > shown)
            builder.Append(" / ...");

        return Truncate(builder.ToString(), SummaryMaxLength);
    }

    private static string FormatDuration(TimeSpan elapsed)
    {
        var totalSeconds = Math.Max(0, (int)Math.Floor(elapsed.TotalSeconds));
        var minutes = totalSeconds / 60;
        var seconds = totalSeconds % 60;
        if (minutes == 0)
            return $"{seconds} 秒";
        return seconds == 0 ? $"{minutes} 分钟" : $"{minutes} 分 {seconds} 秒";
    }

    private static string Truncate(string text, int maxLength)
    {
        if (text.Length <= maxLength)
            return text;
        return string.Concat(text.AsSpan(0, maxLength - 1), "…");
    }
}
