using MFAAvalonia.Extensions.MaaFW;
using MFAAvalonia.Helper;
using Newtonsoft.Json.Linq;
using System.Collections.Generic;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public class HifProduceCountTests
{
    private sealed class FakeSelectOption
    {
        public string? Name { get; set; }
        public int? Index { get; set; }
        public bool HasInvalidIndex { get; set; }
        public string? SelectedCase { get; set; }
        public Dictionary<string, string?>? Data { get; set; }
        public List<FakeSelectOption>? SubOptions { get; set; }
    }

    private static bool Migrate(List<FakeSelectOption> options) =>
        HifProduceCountLogic.MigrateLegacyCountOptions(
            options,
            getName: o => o.Name,
            getIndex: o => o.Index,
            getHasInvalidIndex: o => o.HasInvalidIndex,
            getSelectedCase: o => o.SelectedCase,
            getData: o => o.Data,
            setData: (o, data) => o.Data = data,
            clearLegacySelection: o =>
            {
                o.Index = null;
                o.HasInvalidIndex = false;
                o.SelectedCase = null;
            },
            getSubOptions: o => o.SubOptions,
            setSubOptions: (o, subs) => o.SubOptions = subs == null ? null : new List<FakeSelectOption>(subs));

    [Theory]
    [InlineData(0, "1")]
    [InlineData(1, "2")]
    [InlineData(2, "3")]
    [InlineData(3, "4")]
    [InlineData(4, "5")]
    [InlineData(5, "6")]
    [InlineData(6, "∞")]
    public void Migrate_Index0To6_MapsCorrectlyAndIsIdempotent(int legacyIndex, string expected)
    {
        var options = new List<FakeSelectOption>
        {
            new() { Name = HifProduceCountLogic.OptionName, Index = legacyIndex },
            new() { Name = "HIF.角色职业", Index = 1 }
        };

        Assert.True(Migrate(options));
        var countOpt = Assert.Single(options, o => o.Name == HifProduceCountLogic.OptionName);
        Assert.Null(countOpt.Index);
        Assert.Null(countOpt.SelectedCase);
        Assert.Equal(expected, countOpt.Data?[HifProduceCountLogic.FieldName]);
        Assert.Equal(1, Assert.Single(options, o => o.Name == "HIF.角色职业").Index);

        Assert.False(Migrate(options));
        Assert.Equal(expected, countOpt.Data?[HifProduceCountLogic.FieldName]);
    }

    [Theory]
    [InlineData("12", "12")]
    [InlineData("1", "1")]
    [InlineData("999", "999")]
    [InlineData("1500", "999")]
    [InlineData("999999999999999999999", "999")]
    [InlineData("0", "1")]
    [InlineData("-5", "1")]
    [InlineData("abc", "1")]
    [InlineData("", "1")]
    [InlineData(null, "1")]
    public void Migrate_Index7WithSiblingManualOption_ClampsOrFallbacksAndRemovesManualOption(string? manualInput, string expected)
    {
        var options = new List<FakeSelectOption>
        {
            new() { Name = HifProduceCountLogic.OptionName, Index = 7, SelectedCase = HifProduceCountLogic.LegacyManualCaseName },
            new()
            {
                Name = HifProduceCountLogic.LegacyManualOptionName,
                Data = manualInput == null ? null : new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = manualInput }
            }
        };

        Assert.True(Migrate(options));
        var countOpt = Assert.Single(options);
        Assert.Equal(HifProduceCountLogic.OptionName, countOpt.Name);
        Assert.Null(countOpt.Index);
        Assert.Null(countOpt.SelectedCase);
        Assert.Equal(expected, countOpt.Data?[HifProduceCountLogic.FieldName]);
        Assert.DoesNotContain(options, o => o.Name == HifProduceCountLogic.LegacyManualOptionName);
        Assert.False(Migrate(options));
    }

    [Fact]
    public void Migrate_Index7WithNestedSubOptionManual_ExtractsAndClearsSubOptions()
    {
        var options = new List<FakeSelectOption>
        {
            new()
            {
                Name = HifProduceCountLogic.OptionName,
                Index = 7,
                SubOptions =
                [
                    new FakeSelectOption
                    {
                        Name = HifProduceCountLogic.LegacyManualOptionName,
                        Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "25" }
                    }
                ]
            }
        };

        Assert.True(Migrate(options));
        var countOpt = Assert.Single(options);
        Assert.Null(countOpt.Index);
        Assert.Null(countOpt.SubOptions);
        Assert.Equal("25", countOpt.Data?[HifProduceCountLogic.FieldName]);
        Assert.False(Migrate(options));
    }

    [Theory]
    [InlineData("1")]
    [InlineData("8")]
    [InlineData("999")]
    [InlineData("∞")]
    public void Migrate_AlreadyValidNewSchemaWithoutManualResidue_IsNoOp(string validValue)
    {
        var options = new List<FakeSelectOption>
        {
            new()
            {
                Name = HifProduceCountLogic.OptionName,
                Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = validValue }
            }
        };

        Assert.False(Migrate(options));
        Assert.Equal(validValue, options[0].Data?[HifProduceCountLogic.FieldName]);
    }

    [Fact]
    public void Migrate_NormalizedDefaultFollowingOption_IsNoOp()
    {
        var options = new List<FakeSelectOption>
        {
            new() { Name = HifProduceCountLogic.OptionName }
        };

        Assert.False(Migrate(options));
        Assert.Null(options[0].Data);
        Assert.Null(options[0].Index);
    }

    [Fact]
    public void Migrate_ValidNewDataWithRedundantManual_PreservesDataAndRemovesManual()
    {
        var options = new List<FakeSelectOption>
        {
            new()
            {
                Name = HifProduceCountLogic.OptionName,
                Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "7" }
            },
            new()
            {
                Name = HifProduceCountLogic.LegacyManualOptionName,
                Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "99" }
            }
        };

        Assert.True(Migrate(options));
        var countOpt = Assert.Single(options);
        Assert.Equal("7", countOpt.Data?[HifProduceCountLogic.FieldName]);
        Assert.False(Migrate(options));
    }

    [Fact]
    public void Migrate_OrphanManualOptionWithoutCountOption_RemovesOrphan()
    {
        var options = new List<FakeSelectOption>
        {
            new() { Name = "HIF.角色职业", Index = 2 },
            new()
            {
                Name = HifProduceCountLogic.LegacyManualOptionName,
                Data = new Dictionary<string, string?> { [HifProduceCountLogic.FieldName] = "15" }
            }
        };

        Assert.True(Migrate(options));
        var remaining = Assert.Single(options);
        Assert.Equal("HIF.角色职业", remaining.Name);
        Assert.False(Migrate(options));
    }

    [Fact]
    public void Migrate_NonHifDailyOptions_AreUntouched()
    {
        var options = new List<FakeSelectOption>
        {
            new() { Name = "每日收取活动费", Index = 0 }
        };

        Assert.False(Migrate(options));
        Assert.Equal(0, options[0].Index);
    }

    [Theory]
    [InlineData(null, false, 1, "1")]
    [InlineData("", false, 1, "1")]
    [InlineData("1", false, 1, "1")]
    [InlineData("5", false, 5, "5")]
    [InlineData("999", false, 999, "999")]
    [InlineData("1200", false, 999, "999")]
    [InlineData("0", false, 1, "1")]
    [InlineData("-3", false, 1, "1")]
    [InlineData("abc", false, 1, "1")]
    [InlineData("∞", true, 0, "∞")]
    [InlineData(" ∞ ", true, 0, "∞")]
    public void ParseRawCountSpec_ParsesFiniteInfiniteAndFallbacks(string? raw, bool expectedInf, int expectedTarget, string expectedRaw)
    {
        var spec = HifProduceCountLogic.ParseRawCountSpec(raw);
        Assert.Equal(expectedInf, spec.IsInfinite);
        Assert.Equal(expectedTarget, spec.TargetCount);
        Assert.Equal(expectedRaw, spec.RawValue);
    }

    [Fact]
    public void ApplyCountOverride_FiniteInjectsMaxHit_InfiniteRemovesOldMaxHitPreservingSiblings()
    {
        var overrides = new Dictionary<string, JToken>
        {
            [HifProduceCountLogic.ProduceLoopNodeName] = new JObject
            {
                ["max_hit"] = 2,
                ["next"] = new JArray("KeepMe")
            }
        };

        HifProduceCountLogic.ApplyCountOverride(new HifProduceCountSpec(false, 7, "7"), overrides);
        var finiteNode = Assert.IsType<JObject>(overrides[HifProduceCountLogic.ProduceLoopNodeName]);
        Assert.Equal(7, finiteNode["max_hit"]?.Value<int>());
        Assert.Equal("KeepMe", finiteNode["next"]?[0]?.Value<string>());

        HifProduceCountLogic.ApplyCountOverride(new HifProduceCountSpec(true, 0, "∞"), overrides);
        var infiniteNode = Assert.IsType<JObject>(overrides[HifProduceCountLogic.ProduceLoopNodeName]);
        Assert.Null(infiniteNode["max_hit"]);
        Assert.Equal("KeepMe", infiniteNode["next"]?[0]?.Value<string>());

        var onlyMaxHit = new Dictionary<string, JToken>
        {
            [HifProduceCountLogic.ProduceLoopNodeName] = new JObject { ["max_hit"] = 3 }
        };
        HifProduceCountLogic.ApplyCountOverride(new HifProduceCountSpec(true, 0, "∞"), onlyMaxHit);
        Assert.False(onlyMaxHit.ContainsKey(HifProduceCountLogic.ProduceLoopNodeName));
    }

    [Fact]
    public void MaaToken_RemoveNodeProperty_ClearsStalePriorMaxHitForInfiniteMode()
    {
        var token = new MaaToken();
        token.Merge(new Dictionary<string, JToken>
        {
            [HifProduceCountLogic.ProduceLoopNodeName] = new JObject { ["max_hit"] = 1 }
        });
        token.Merge(new Dictionary<string, JToken>
        {
            ["ProduceHIF__StrategySnapshotFlag"] = new JObject { ["attach"] = new JObject { ["run_id"] = "abc" } }
        });

        Assert.True(token.RemoveNodeProperty(HifProduceCountLogic.ProduceLoopNodeName, "max_hit"));
        var serialized = JArray.Parse(token.ToString());
        Assert.Single(serialized);
        Assert.Null(serialized[0][HifProduceCountLogic.ProduceLoopNodeName]);
        Assert.Equal("abc", serialized[0]["ProduceHIF__StrategySnapshotFlag"]?["attach"]?["run_id"]?.Value<string>());
    }

    [Fact]
    public void TryParseRoundProgress_ParsesBackendFocusPayload()
    {
        var details = JObject.Parse("""
        {
          "name": "ProduceHIF__ProduceRoundProgress",
          "focus": {
            "Node.Action.Succeeded": "[color:LimeGreen]HIF本战进度：已完成第 2/5 局，剩余 3 局[/color]",
            "hif_round_progress": {
              "run_id": "run-002",
              "completed": 2,
              "total": 5,
              "remaining": 3,
              "infinite": false,
              "outcome": "win"
            }
          }
        }
        """);

        Assert.True(HifProduceCountLogic.TryParseRoundProgress(details, out var payload));
        Assert.Equal("run-002", payload.RunId);
        Assert.Equal(2, payload.Completed);
        Assert.Equal(5, payload.Total);
        Assert.Equal(3, payload.Remaining);
        Assert.False(payload.Infinite);
        Assert.Equal("win", payload.Outcome);

        Assert.False(HifProduceCountLogic.TryParseRoundProgress(JObject.Parse("""{"name":"Other","focus":null}"""), out _));
    }

    [Fact]
    public void StepperViewState_FullRun3To0_RelaxesMinimumTo0AndRestoresMinimum1AndInitial3OnFinish()
    {
        var configSpec = HifProduceCountLogic.ParseRawCountSpec("3");
        var tracker = new HifProduceCountRunTracker(configSpec.IsInfinite, configSpec.TargetCount);

        var idleBefore = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: true,
            isRunRunning: false, isHifCountTracking: false, isInfiniteRun: false,
            completedRunCount: 0, totalRunCount: 0);
        Assert.Equal(1, idleBefore.Minimum);
        Assert.Equal(999, idleBefore.Maximum);
        Assert.Equal(3, idleBefore.StepperValue);
        Assert.True(idleBefore.IsStepperEnabled);
        Assert.False(idleBefore.IsInfiniteChecked);
        Assert.True(idleBefore.IsInfiniteButtonEnabled);
        Assert.False(idleBefore.ShowRuntimeBadge);

        var run0 = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: tracker.IsInfinite,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(0, run0.Minimum);
        Assert.Equal(3, run0.StepperValue);
        Assert.False(run0.IsStepperEnabled);
        Assert.False(run0.IsInfiniteButtonEnabled);
        Assert.True(run0.ShowRuntimeBadge);
        Assert.Equal("剩余 3/3 局", run0.RuntimeBadgeText);
        Assert.Equal("剩余 3/3 局", HifProduceCountLogic.FormatIterationLabel(true, false, tracker.CompletedCount, tracker.InitialTargetCount));

        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("r1", 1, 3, 2, false, "win")));
        Assert.False(tracker.TryRecordCompletion(new HifRoundProgressPayload("r1", 1, 3, 2, false, "win")));
        Assert.False(tracker.TryRecordCompletion(new HifRoundProgressPayload("r-stop", 2, 3, 1, false, "stopped")));
        var run1 = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: tracker.IsInfinite,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(0, run1.Minimum);
        Assert.Equal(2, run1.StepperValue);
        Assert.Equal("剩余 2/3 局", run1.RuntimeBadgeText);

        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("r2", 2, 3, 1, false, "exam1_fail")));
        var run2 = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: tracker.IsInfinite,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(0, run2.Minimum);
        Assert.Equal(1, run2.StepperValue);
        Assert.Equal("剩余 1/3 局", run2.RuntimeBadgeText);

        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("r3", 3, 3, 0, false, "exam2_fail")));
        var run3 = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: tracker.IsInfinite,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(0, run3.Minimum);
        Assert.Equal(0, run3.StepperValue);
        Assert.Equal("剩余 0/3 局", run3.RuntimeBadgeText);

        var decision = tracker.TryFinalize();
        Assert.False(decision.AlreadyFinalized);
        Assert.False(decision.ShouldWriteBack);
        Assert.Equal(3, decision.WriteBackCount);
        Assert.True(tracker.TryFinalize().AlreadyFinalized);

        var idleAfter = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 3, canEdit: true,
            isRunRunning: false, isHifCountTracking: false, isInfiniteRun: false,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(1, idleAfter.Minimum);
        Assert.Equal(3, idleAfter.StepperValue);
        Assert.True(idleAfter.IsStepperEnabled);
        Assert.True(idleAfter.IsInfiniteButtonEnabled);
        Assert.False(idleAfter.ShowRuntimeBadge);
    }

    [Fact]
    public void MidRunStop_WithCompletedAtLeast1AndRemainingAtLeast1_WritesBackRemainingAndRestoresMinimum1()
    {
        var configSpec = HifProduceCountLogic.ParseRawCountSpec("5");
        var tracker = new HifProduceCountRunTracker(configSpec.IsInfinite, configSpec.TargetCount);

        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("r1", 1, 5, 4, false, "win")));
        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("r2", 2, 5, 3, false, "win")));

        var runningState = HifProduceCountLogic.ComputeViewState(
            configSpec, lastFiniteCount: 5, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: false,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(0, runningState.Minimum);
        Assert.Equal(3, runningState.StepperValue);

        var decision = tracker.TryFinalize();
        Assert.False(decision.AlreadyFinalized);
        Assert.True(decision.ShouldWriteBack);
        Assert.Equal(3, decision.WriteBackCount);

        var updatedSpec = HifProduceCountLogic.ParseRawCountSpec(decision.WriteBackCount.ToString());
        var idleAfterStop = HifProduceCountLogic.ComputeViewState(
            updatedSpec, lastFiniteCount: 5, canEdit: true,
            isRunRunning: false, isHifCountTracking: false, isInfiniteRun: false,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.Equal(1, idleAfterStop.Minimum);
        Assert.Equal(3, idleAfterStop.StepperValue);
        Assert.True(idleAfterStop.IsStepperEnabled);
    }

    [Fact]
    public void StopBeforeAnyCompletion_DoesNotWriteBack()
    {
        var tracker = new HifProduceCountRunTracker(isInfinite: false, initialTargetCount: 5);
        var decision = tracker.TryFinalize();

        Assert.False(decision.AlreadyFinalized);
        Assert.False(decision.ShouldWriteBack);
        Assert.Equal(5, decision.WriteBackCount);
    }

    [Fact]
    public void InfiniteMode_DisablesStepperTracksCompletedCountAndNeverWritesZero()
    {
        var infiniteSpec = HifProduceCountLogic.ParseRawCountSpec("∞");
        var tracker = new HifProduceCountRunTracker(infiniteSpec.IsInfinite, infiniteSpec.TargetCount);

        var idleInf = HifProduceCountLogic.ComputeViewState(
            infiniteSpec, lastFiniteCount: 4, canEdit: true,
            isRunRunning: false, isHifCountTracking: false, isInfiniteRun: false,
            completedRunCount: 0, totalRunCount: 0);
        Assert.Equal(1, idleInf.Minimum);
        Assert.Equal(4, idleInf.StepperValue);
        Assert.False(idleInf.IsStepperEnabled);
        Assert.True(idleInf.IsInfiniteChecked);
        Assert.True(idleInf.IsInfiniteButtonEnabled);
        Assert.False(idleInf.ShowRuntimeBadge);

        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("inf-1", 1, 0, -1, true, "win")));
        Assert.False(tracker.TryRecordCompletion(new HifRoundProgressPayload("inf-1", 1, 0, -1, true, "win")));
        Assert.True(tracker.TryRecordCompletion(new HifRoundProgressPayload("inf-2", 2, 0, -1, true, "exam2_fail")));
        Assert.Equal(-1, tracker.RemainingCount);

        var runInf = HifProduceCountLogic.ComputeViewState(
            infiniteSpec, lastFiniteCount: 4, canEdit: false,
            isRunRunning: true, isHifCountTracking: true, isInfiniteRun: true,
            completedRunCount: tracker.CompletedCount, totalRunCount: tracker.InitialTargetCount);
        Assert.False(runInf.IsStepperEnabled);
        Assert.True(runInf.IsInfiniteChecked);
        Assert.False(runInf.IsInfiniteButtonEnabled);
        Assert.True(runInf.ShowRuntimeBadge);
        Assert.Equal("已完成 2 局 · ∞", runInf.RuntimeBadgeText);
        Assert.Equal("已完成 2 局 · ∞", HifProduceCountLogic.FormatIterationLabel(true, true, 2, 0));

        var decision = tracker.TryFinalize();
        Assert.False(decision.ShouldWriteBack);

        Assert.Equal("2/5", HifProduceCountLogic.FormatIterationLabel(false, false, 2, 5));
    }
}
