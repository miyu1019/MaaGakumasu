using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Helper;

public readonly record struct HifProduceCountSpec(bool IsInfinite, int TargetCount, string RawValue)
{
    public (bool IsInfinite, int TargetCount, string RawValue) ToTuple() => (IsInfinite, TargetCount, RawValue);
}

public readonly record struct HifRoundProgressPayload(
    string RunId,
    int Completed,
    int Total,
    int Remaining,
    bool Infinite,
    string Outcome);

public readonly record struct HifProduceCountFinalizeDecision(
    bool AlreadyFinalized,
    bool ShouldWriteBack,
    int WriteBackCount);

public readonly record struct HifProduceCountViewState(
    int Minimum,
    int Maximum,
    int StepperValue,
    bool IsStepperEnabled,
    bool IsInfiniteChecked,
    bool IsInfiniteButtonEnabled,
    bool ShowRuntimeBadge,
    string RuntimeBadgeText,
    string RuntimeBadgeToolTip);

public sealed class HifProduceCountRunTracker
{
    private readonly HashSet<string> _reportedRunIds = new(StringComparer.Ordinal);
    private bool _finalized;

    public bool IsInfinite { get; private set; }
    public int InitialTargetCount { get; private set; }
    public int CompletedCount { get; private set; }
    public int RemainingCount => HifProduceCountLogic.ComputeRemainingRunCount(IsInfinite, CompletedCount, InitialTargetCount);

    public HifProduceCountRunTracker(bool isInfinite, int initialTargetCount)
    {
        IsInfinite = isInfinite;
        InitialTargetCount = isInfinite
            ? 0
            : Math.Clamp(initialTargetCount, HifProduceCountLogic.MinCount, HifProduceCountLogic.MaxCount);
    }

    public bool TryRecordCompletion(HifRoundProgressPayload progress)
    {
        if (_finalized)
            return false;

        if (string.Equals(progress.Outcome, "stopped", StringComparison.OrdinalIgnoreCase))
            return false;

        if (!string.IsNullOrWhiteSpace(progress.RunId))
        {
            if (!_reportedRunIds.Add(progress.RunId))
                return false;
        }
        else if (progress.Completed > 0 && progress.Completed <= CompletedCount)
        {
            return false;
        }

        if (progress.Infinite)
        {
            IsInfinite = true;
            InitialTargetCount = 0;
        }
        else if (!IsInfinite && InitialTargetCount <= 0 && progress.Total > 0)
        {
            InitialTargetCount = Math.Clamp(progress.Total, HifProduceCountLogic.MinCount, HifProduceCountLogic.MaxCount);
        }

        var nextCompleted = Math.Max(CompletedCount + 1, progress.Completed);
        CompletedCount = IsInfinite
            ? nextCompleted
            : Math.Min(InitialTargetCount, nextCompleted);
        return true;
    }

    public HifProduceCountFinalizeDecision TryFinalize()
    {
        if (_finalized)
            return new HifProduceCountFinalizeDecision(true, false, 0);

        _finalized = true;
        if (!IsInfinite && CompletedCount >= 1 && RemainingCount >= 1)
            return new HifProduceCountFinalizeDecision(false, true, RemainingCount);

        return new HifProduceCountFinalizeDecision(false, false, InitialTargetCount);
    }
}

public static class HifProduceCountLogic
{
    public const string TaskEntry = "ProduceHIF";
    public const string OptionName = "HIF.培育次数";
    public const string LegacyManualOptionName = "HIF.手动输入培育次数";
    public const string LegacyManualCaseName = "手动输入次数";
    public const string FieldName = "produce_times";
    public const string InfiniteValue = "∞";
    public const string ProduceLoopNodeName = "ProduceHIF__ProduceLoop";
    public const string ProduceLoopMaxHitProperty = "max_hit";
    public const string RoundProgressNodeName = "ProduceHIF__ProduceRoundProgress";
    public const string RoundProgressFocusKey = "hif_round_progress";

    public const int MinCount = 1;
    public const int MaxCount = 999;
    public const int DefaultCount = 1;

    public static bool IsCanonicalCountValue(string? raw)
    {
        if (string.IsNullOrEmpty(raw))
            return false;
        if (string.Equals(raw, InfiniteValue, StringComparison.Ordinal))
            return true;
        return int.TryParse(raw, NumberStyles.None, CultureInfo.InvariantCulture, out var parsed)
            && parsed >= MinCount
            && parsed <= MaxCount
            && string.Equals(raw, parsed.ToString(CultureInfo.InvariantCulture), StringComparison.Ordinal);
    }

    public static string ClampOrDefaultManualCount(string? raw)
    {
        if (string.IsNullOrWhiteSpace(raw))
            return DefaultCount.ToString(CultureInfo.InvariantCulture);

        var trimmed = raw.Trim();
        if (long.TryParse(trimmed, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsed))
        {
            if (parsed <= 0)
                return DefaultCount.ToString(CultureInfo.InvariantCulture);
            var clamped = parsed > MaxCount ? MaxCount : (int)parsed;
            return clamped.ToString(CultureInfo.InvariantCulture);
        }

        // Int64 溢出但为纯正数字串时夹紧至 MaxCount
        var digits = trimmed.StartsWith('+') ? trimmed[1..] : trimmed;
        if (digits.Length > 0 && digits.All(char.IsAsciiDigit) && digits.Any(c => c != '0'))
            return MaxCount.ToString(CultureInfo.InvariantCulture);

        return DefaultCount.ToString(CultureInfo.InvariantCulture);
    }

    public static string ResolveLegacyCountValue(int? index, string? selectedCase, string? manualProduceTimes)
    {
        if (index.HasValue)
        {
            if (index.Value is >= 0 and <= 5)
                return (index.Value + 1).ToString(CultureInfo.InvariantCulture);
            if (index.Value == 6)
                return InfiniteValue;
            if (index.Value == 7)
                return ClampOrDefaultManualCount(manualProduceTimes);
        }

        if (!string.IsNullOrWhiteSpace(selectedCase))
        {
            var trimmed = selectedCase.Trim();
            if (string.Equals(trimmed, InfiniteValue, StringComparison.Ordinal))
                return InfiniteValue;
            if (string.Equals(trimmed, LegacyManualCaseName, StringComparison.Ordinal))
                return ClampOrDefaultManualCount(manualProduceTimes);
            if (int.TryParse(trimmed, NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsedCase) && parsedCase > 0)
                return Math.Clamp(parsedCase, MinCount, MaxCount).ToString(CultureInfo.InvariantCulture);
        }

        return DefaultCount.ToString(CultureInfo.InvariantCulture);
    }

    public static HifProduceCountSpec ParseRawCountSpec(
        string? rawDataValue,
        int? legacyIndex = null,
        string? legacySelectedCase = null,
        string? legacyManualValue = null)
    {
        if (!string.IsNullOrWhiteSpace(rawDataValue))
        {
            var trimmed = rawDataValue.Trim();
            if (string.Equals(trimmed, InfiniteValue, StringComparison.Ordinal))
                return new HifProduceCountSpec(true, 0, InfiniteValue);
            var normalized = ClampOrDefaultManualCount(trimmed);
            var parsed = int.Parse(normalized, NumberStyles.None, CultureInfo.InvariantCulture);
            return new HifProduceCountSpec(false, parsed, normalized);
        }

        if (legacyIndex.HasValue || !string.IsNullOrWhiteSpace(legacySelectedCase))
        {
            var resolved = ResolveLegacyCountValue(legacyIndex, legacySelectedCase, legacyManualValue);
            if (string.Equals(resolved, InfiniteValue, StringComparison.Ordinal))
                return new HifProduceCountSpec(true, 0, InfiniteValue);
            var parsed = int.Parse(resolved, NumberStyles.None, CultureInfo.InvariantCulture);
            return new HifProduceCountSpec(false, parsed, resolved);
        }

        return new HifProduceCountSpec(false, DefaultCount, DefaultCount.ToString(CultureInfo.InvariantCulture));
    }

    public static void ApplyCountOverride(HifProduceCountSpec spec, Dictionary<string, JToken> overrides)
    {
        ArgumentNullException.ThrowIfNull(overrides);

        if (!spec.IsInfinite)
        {
            var clamped = Math.Clamp(spec.TargetCount, MinCount, MaxCount);
            if (overrides.TryGetValue(ProduceLoopNodeName, out var existing) && existing is JObject existingObj)
            {
                var updated = (JObject)existingObj.DeepClone();
                updated[ProduceLoopMaxHitProperty] = clamped;
                overrides[ProduceLoopNodeName] = updated;
            }
            else
            {
                overrides[ProduceLoopNodeName] = new JObject
                {
                    [ProduceLoopMaxHitProperty] = clamped
                };
            }
            return;
        }

        if (overrides.TryGetValue(ProduceLoopNodeName, out var infiniteExisting) && infiniteExisting is JObject infiniteObj)
        {
            var cleaned = (JObject)infiniteObj.DeepClone();
            cleaned.Remove(ProduceLoopMaxHitProperty);
            if (cleaned.Count == 0)
                overrides.Remove(ProduceLoopNodeName);
            else
                overrides[ProduceLoopNodeName] = cleaned;
        }
    }

    public static int ComputeRemainingRunCount(bool isInfiniteRun, int completedRunCount, int totalRunCount) =>
        isInfiniteRun ? -1 : Math.Max(0, totalRunCount - completedRunCount);

    public static string FormatIterationLabel(
        bool isHifCountTracking,
        bool isInfiniteRun,
        int completedRunCount,
        int totalRunCount)
    {
        if (!isHifCountTracking)
            return $"{completedRunCount}/{totalRunCount}";

        if (isInfiniteRun)
            return $"已完成 {completedRunCount} 局 · {InfiniteValue}";

        var remaining = ComputeRemainingRunCount(false, completedRunCount, totalRunCount);
        return $"剩余 {remaining}/{totalRunCount} 局";
    }

    public static HifProduceCountViewState ComputeViewState(
        HifProduceCountSpec configuredSpec,
        int lastFiniteCount,
        bool canEdit,
        bool isRunRunning,
        bool isHifCountTracking,
        bool isInfiniteRun,
        int completedRunCount,
        int totalRunCount)
    {
        var fallbackFinite = Math.Clamp(lastFiniteCount, MinCount, MaxCount);

        if (isRunRunning && isHifCountTracking)
        {
            if (isInfiniteRun)
            {
                var infiniteText = $"已完成 {completedRunCount} 局 · {InfiniteValue}";
                return new HifProduceCountViewState(
                    Minimum: MinCount,
                    Maximum: MaxCount,
                    StepperValue: fallbackFinite,
                    IsStepperEnabled: false,
                    IsInfiniteChecked: true,
                    IsInfiniteButtonEnabled: false,
                    ShowRuntimeBadge: true,
                    RuntimeBadgeText: infiniteText,
                    RuntimeBadgeToolTip: $"无限循环运行中：已完成 {completedRunCount} 局");
            }

            var effectiveTotal = Math.Max(MinCount, totalRunCount);
            var remaining = ComputeRemainingRunCount(false, completedRunCount, effectiveTotal);
            return new HifProduceCountViewState(
                Minimum: 0,
                Maximum: Math.Max(MaxCount, effectiveTotal),
                StepperValue: remaining,
                IsStepperEnabled: false,
                IsInfiniteChecked: false,
                IsInfiniteButtonEnabled: false,
                ShowRuntimeBadge: true,
                RuntimeBadgeText: $"剩余 {remaining}/{effectiveTotal} 局",
                RuntimeBadgeToolTip: $"运行中：已完成 {completedRunCount}/{effectiveTotal} 局，剩余 {remaining} 局");
        }

        if (configuredSpec.IsInfinite)
        {
            return new HifProduceCountViewState(
                Minimum: MinCount,
                Maximum: MaxCount,
                StepperValue: fallbackFinite,
                IsStepperEnabled: false,
                IsInfiniteChecked: true,
                IsInfiniteButtonEnabled: canEdit,
                ShowRuntimeBadge: false,
                RuntimeBadgeText: string.Empty,
                RuntimeBadgeToolTip: string.Empty);
        }

        var configuredCount = Math.Clamp(configuredSpec.TargetCount, MinCount, MaxCount);
        return new HifProduceCountViewState(
            Minimum: MinCount,
            Maximum: MaxCount,
            StepperValue: configuredCount,
            IsStepperEnabled: canEdit,
            IsInfiniteChecked: false,
            IsInfiniteButtonEnabled: canEdit,
            ShowRuntimeBadge: false,
            RuntimeBadgeText: string.Empty,
            RuntimeBadgeToolTip: string.Empty);
    }

    public static bool TryParseRoundProgress(JObject? details, out HifRoundProgressPayload payload)
    {
        payload = default;
        if (details?["focus"] is not JObject focusObj
            || focusObj[RoundProgressFocusKey] is not JObject progressObj)
        {
            return false;
        }

        var runId = progressObj["run_id"]?.Value<string>()?.Trim() ?? string.Empty;
        var completed = ReadInt(progressObj["completed"], 0);
        var total = ReadInt(progressObj["total"], 0);
        var remaining = ReadInt(progressObj["remaining"], -1);
        var infinite = progressObj["infinite"]?.Type == JTokenType.Boolean && progressObj["infinite"]!.Value<bool>();
        var outcome = progressObj["outcome"]?.Value<string>()?.Trim() ?? string.Empty;

        payload = new HifRoundProgressPayload(
            RunId: runId,
            Completed: Math.Max(0, completed),
            Total: Math.Max(0, total),
            Remaining: infinite ? -1 : Math.Max(0, remaining),
            Infinite: infinite,
            Outcome: outcome);
        return true;
    }

    private static int ReadInt(JToken? token, int fallback)
    {
        if (token == null)
            return fallback;
        if (token.Type == JTokenType.Integer)
            return token.Value<int>();
        return int.TryParse(token.ToString(), NumberStyles.Integer, CultureInfo.InvariantCulture, out var parsed)
            ? parsed
            : fallback;
    }

    public static bool MigrateLegacyCountOptions<TOption>(
        IList<TOption>? options,
        Func<TOption, string?> getName,
        Func<TOption, int?> getIndex,
        Func<TOption, bool> getHasInvalidIndex,
        Func<TOption, string?> getSelectedCase,
        Func<TOption, Dictionary<string, string?>?> getData,
        Action<TOption, Dictionary<string, string?>?> setData,
        Action<TOption> clearLegacySelection,
        Func<TOption, IList<TOption>?> getSubOptions,
        Action<TOption, IList<TOption>?> setSubOptions)
        where TOption : class
    {
        if (options == null || options.Count == 0)
            return false;

        TOption? countOption = null;
        string? manualRaw = null;
        var hasSiblingManual = false;
        var hasSubManual = false;

        foreach (var opt in options)
        {
            var name = getName(opt);
            if (string.Equals(name, OptionName, StringComparison.Ordinal))
            {
                countOption ??= opt;
            }
            else if (string.Equals(name, LegacyManualOptionName, StringComparison.Ordinal))
            {
                hasSiblingManual = true;
                if (manualRaw == null && TryReadProduceTimes(getData(opt), out var siblingVal))
                    manualRaw = siblingVal;
            }

            var subs = getSubOptions(opt);
            if (subs != null)
            {
                foreach (var sub in subs)
                {
                    if (!string.Equals(getName(sub), LegacyManualOptionName, StringComparison.Ordinal))
                        continue;
                    hasSubManual = true;
                    if (manualRaw == null && TryReadProduceTimes(getData(sub), out var subVal))
                        manualRaw = subVal;
                }
            }
        }

        var hasRedundantManual = hasSiblingManual || hasSubManual;

        if (countOption == null)
        {
            if (!hasRedundantManual)
                return false;
            RemoveManualOptions(options, getName, getSubOptions, setSubOptions);
            return true;
        }

        var existingData = getData(countOption);
        var hasValidData = existingData != null
            && existingData.TryGetValue(FieldName, out var existingRaw)
            && IsCanonicalCountValue(existingRaw);
        var legacyIndex = getIndex(countOption);
        var hasInvalidIndex = getHasInvalidIndex(countOption);
        var legacySelectedCase = getSelectedCase(countOption);
        var hasLegacySelection = legacyIndex.HasValue || hasInvalidIndex || legacySelectedCase != null;

        // 归一化后跟随默认 "1" 时 Data 为 null；无旧字段与手动残留时直接返回 false 保幂等
        if (!hasLegacySelection && !hasRedundantManual)
            return false;

        if (!hasValidData && hasLegacySelection)
        {
            var migrated = ResolveLegacyCountValue(legacyIndex, legacySelectedCase, manualRaw);
            var targetData = existingData ?? new Dictionary<string, string?>();
            targetData[FieldName] = migrated;
            setData(countOption, targetData);
        }

        if (hasLegacySelection)
            clearLegacySelection(countOption);

        if (hasRedundantManual)
            RemoveManualOptions(options, getName, getSubOptions, setSubOptions);

        return true;
    }

    private static bool TryReadProduceTimes(Dictionary<string, string?>? data, out string? value)
    {
        value = null;
        if (data == null || !data.TryGetValue(FieldName, out var raw) || string.IsNullOrWhiteSpace(raw))
            return false;
        value = raw;
        return true;
    }

    private static void RemoveManualOptions<TOption>(
        IList<TOption> options,
        Func<TOption, string?> getName,
        Func<TOption, IList<TOption>?> getSubOptions,
        Action<TOption, IList<TOption>?> setSubOptions)
        where TOption : class
    {
        for (var i = options.Count - 1; i >= 0; i--)
        {
            var opt = options[i];
            if (string.Equals(getName(opt), LegacyManualOptionName, StringComparison.Ordinal))
            {
                options.RemoveAt(i);
                continue;
            }

            var subs = getSubOptions(opt);
            if (subs == null || subs.Count == 0)
                continue;

            var removedAnySub = false;
            for (var j = subs.Count - 1; j >= 0; j--)
            {
                if (string.Equals(getName(subs[j]), LegacyManualOptionName, StringComparison.Ordinal))
                {
                    subs.RemoveAt(j);
                    removedAnySub = true;
                }
            }

            if (removedAnySub && subs.Count == 0)
                setSubOptions(opt, null);
        }
    }
}
