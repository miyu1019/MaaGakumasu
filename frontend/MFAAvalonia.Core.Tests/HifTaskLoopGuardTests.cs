using MFAAvalonia.Helper;
using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public class HifTaskLoopGuardTests
{
    private static TimeSpan At(double seconds) => TimeSpan.FromSeconds(seconds);

    [Theory]
    [InlineData(1)]
    [InlineData(2)]
    [InlineData(3)]
    [InlineData(7)]
    [InlineData(16)]
    public void LoopDetection_TriggersAcrossPeriods1To16(int period)
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        var cycle = new string[period];
        for (var i = 0; i < period; i++)
            cycle[i] = $"warn:页面状态_{i}_重试第 1 次";

        // Feed 1 log/sec for 2m59s: must not trigger before 3 minutes.
        for (var sec = 0; sec < 180; sec++)
        {
            now = At(sec);
            guard.Record(cycle[sec % period]);
            var before = guard.Check();
            Assert.False(before.IsTriggered, $"period={period} should not trigger at {sec}s");
        }

        // At 180s (3 minutes) with >= 30 repeated observations, loop must trigger.
        now = At(180);
        guard.Record(cycle[180 % period]);
        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Loop, verdict.Kind);
        Assert.Equal(period, verdict.Period);
        Assert.True(verdict.Repeats >= HifTaskLoopGuard.DefaultLoopRepeatThreshold);
        Assert.True(verdict.Elapsed >= HifTaskLoopGuard.DefaultLoopDuration);

        var formatted = HifTaskLoopGuard.FormatTriggerMessage(verdict);
        Assert.Contains("HIF 防卡死保护", formatted);
        Assert.Contains("3 分钟", formatted);
        if (period == 1)
        {
            Assert.Contains($"重复出现 {verdict.Repeats} 次", formatted);
        }
        else
        {
            var expectedCycles = (period * 3 + verdict.Repeats - 3) / period;
            Assert.Contains($"{period} 条日志", formatted);
            Assert.Contains($"约 {expectedCycles} 轮", formatted);
            Assert.DoesNotContain("周期", formatted);
            Assert.DoesNotContain("连续命中", formatted);
        }
    }

    [Fact]
    public void LoopDetection_PeriodAbove16DoesNotTrigger()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var sec = 0; sec <= 260; sec++)
        {
            now = At(sec);
            guard.Record($"步骤_{sec % 17}");
            Assert.False(guard.Check().IsTriggered);
        }
    }

    [Fact]
    public void LoopDetection_RequiresBoth30RepeatsAnd3Minutes()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        // 29 identical occurrences spanning > 3 minutes (every 8s -> 224s): below 30 repeats.
        for (var i = 0; i < 29; i++)
        {
            now = At(i * 8);
            guard.Record("warn:等待确认");
            Assert.False(guard.Check().IsTriggered);
        }

        // 30th occurrence crosses repeat threshold and duration threshold.
        now = At(29 * 8);
        guard.Record("warn:等待确认");
        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Loop, verdict.Kind);
        Assert.Equal(1, verdict.Period);
        Assert.Equal(30, verdict.Repeats);
    }

    [Fact]
    public void LoopDetection_BurstFollowedBySilenceDoesNotFalseTriggerLoop()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        // 40 identical logs within 40 seconds.
        for (var i = 0; i < 40; i++)
        {
            now = At(i);
            guard.Record("warn:临时重试");
        }

        // Wait 3.5 minutes without any new log: must not trigger Loop (active duration was only 39s).
        now = At(249);
        Assert.False(guard.Check().IsTriggered);

        // At 5 minutes after last log (39 + 300 = 339s), Silent triggers instead.
        now = At(339);
        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Silent, verdict.Kind);
    }

    [Fact]
    public void LoopDetection_NormalBattleTurnScoreAndRoundProgressNeverFalseTriggers()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var round = 1; round <= 5; round++)
        {
            for (var turn = 12; turn >= 1; turn--)
            {
                now += TimeSpan.FromSeconds(5);
                var score = round * 100000 + (13 - turn) * 15000;
                guard.Record($"info:HIF战斗: 第 {round}/5 局 剩余回合={turn} 当前分数 score={score} 出牌「脚光+」");
                Assert.False(guard.Check().IsTriggered);
            }
        }
    }

    [Fact]
    public void Normalize_StripsVolatileNoiseWhilePreservingBusinessNumbers()
    {
        var a = HifTaskLoopGuard.Normalize(
            "\x1B[33m[2026-12-29 12:01:02.123] warn:HIF点击: 第1张 @ (312, 980)（第2次） confidence=0.873 score=0.912 box=[10,20,30,40] elapsed=142ms\x1B[0m");
        var b = HifTaskLoopGuard.Normalize(
            "[2026-12-29 12:04:55.987] warn:HIF点击: 第1张 @ (315, 984)（第19次） confidence=0.941 score=0.805 box=[14,22,31,41] elapsed=98ms");

        Assert.Equal(a, b);
        Assert.Contains("第1张", a);

        var retryA = HifTaskLoopGuard.Normalize("2026-12-29 12:00:01 warn:重试第 1 次 roi=(0,14,240,75) 置信度:0.84");
        var retryB = HifTaskLoopGuard.Normalize("2026-12-29 12:03:05 warn:重试第 25 次 roi=(1,15,241,76) 置信度:0.92");
        Assert.Equal(retryA, retryB);

        // Business progress values MUST be preserved.
        Assert.NotEqual(
            HifTaskLoopGuard.Normalize("当前分数 score=150000"),
            HifTaskLoopGuard.Normalize("当前分数 score=165000"));
        Assert.NotEqual(
            HifTaskLoopGuard.Normalize("HIF战斗: 剩余回合=8"),
            HifTaskLoopGuard.Normalize("HIF战斗: 剩余回合=7"));
        Assert.NotEqual(
            HifTaskLoopGuard.Normalize("第 1/5 局完成"),
            HifTaskLoopGuard.Normalize("第 2/5 局完成"));

        // Styled FocusHandler markup and CJK-adjacent decimal scores should normalize cleanly.
        Assert.Equal(
            "事件: 演出开始",
            HifTaskLoopGuard.Normalize("<span style='color: LimeGreen;'>事件: 演出开始</span>"));
        Assert.Equal(
            HifTaskLoopGuard.Normalize("模板匹配score=0.912"),
            HifTaskLoopGuard.Normalize("模板匹配score=0.845"));
        Assert.NotEqual(
            HifTaskLoopGuard.Normalize("本战分数score=420000"),
            HifTaskLoopGuard.Normalize("本战分数score=510000"));
    }

    [Fact]
    public void LoopDetection_ProgressLogBreaksNearThresholdCycle()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var i = 0; i < 170; i++)
        {
            now = At(i);
            guard.Record(i % 2 == 0 ? "跳过剧情" : "点击取消");
        }
        Assert.False(guard.Check().IsTriggered);

        // Real progress breaks the cycle; another 170s of repetition must start a fresh timer.
        now = At(171);
        guard.Record("info:HIF战斗: 进入下一周 第 3/5 局");
        Assert.False(guard.Check().IsTriggered);

        for (var i = 0; i < 170; i++)
        {
            now = At(172 + i);
            guard.Record(i % 2 == 0 ? "跳过剧情" : "点击取消");
            Assert.False(guard.Check().IsTriggered);
        }
    }

    [Fact]
    public void LoopDetection_VolatileJitterDoesNotHideRealLoop()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var i = 0; i <= 200; i++)
        {
            now = At(i);
            guard.Record(
                $"[2026-12-29 12:{i / 60:00}:{i % 60:00}.100] warn:等待确认 重试第 {i} 次 confidence=0.{i:000} score=0.{(i % 900) + 100:000} box=[{i},2,3,4] elapsed={i}ms");
        }

        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Loop, verdict.Kind);
    }

    [Fact]
    public void SilentDetection_TriggersAtFiveMinutesAndIgnoresDiagnosticNoise()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);
        guard.Record("info:HIF战斗开始");

        now = At(299);
        guard.Record("debug:内部帧采样耗时 12ms");
        guard.Record("trace:ocr raw detail");
        Assert.False(guard.Check().IsTriggered);

        now = At(300);
        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Silent, verdict.Kind);
        Assert.Equal(TimeSpan.FromMinutes(5), verdict.Elapsed);
        Assert.Contains("HIF战斗开始", verdict.Summary);

        var formatted = HifTaskLoopGuard.FormatTriggerMessage(verdict);
        Assert.Contains("HIF 防卡死保护", formatted);
        Assert.Contains("5 分钟", formatted);
        Assert.Contains("无进展", formatted);
    }

    [Fact]
    public void Summary_PreservesReadableTextWithoutNormalizationArtifacts()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var i = 0; i <= 185; i++)
        {
            now = At(i);
            guard.Record(
                $"\x1B[33m[2026-12-29 12:{i / 60:00}:{i % 60:00}.123] warn:HIF点击: 第1张 @ (312, 980)（第{i + 1}次）\x1B[0m");
        }

        var verdict = guard.Check();
        Assert.Equal(HifLoopGuardTriggerKind.Loop, verdict.Kind);
        Assert.Contains("HIF点击: 第1张 @ (312, 980)（第3次）", verdict.Summary);
        Assert.DoesNotContain("（第次）", verdict.Summary);

        var formatted = HifTaskLoopGuard.FormatTriggerMessage(verdict);
        Assert.Contains("HIF点击: 第1张 @ (312, 980)（第3次）", formatted);
        Assert.DoesNotContain("（第次）", formatted);
        Assert.DoesNotContain(" @ ", formatted.Replace("@ (312, 980)", string.Empty));
    }

    [Fact]
    public void FormatTriggerMessage_FormatsShortExactAndMixedDurationsAndTrueCycleCount()
    {
        var shortSilent = new HifLoopGuardVerdict(HifLoopGuardTriggerKind.Silent, TimeSpan.FromSeconds(45), 0, 0, "等待加载");
        var shortText = HifTaskLoopGuard.FormatTriggerMessage(shortSilent);
        Assert.Contains("45 秒", shortText);
        Assert.DoesNotContain("0分", shortText);

        var exactMin = new HifLoopGuardVerdict(HifLoopGuardTriggerKind.Silent, TimeSpan.FromMinutes(5), 0, 0, string.Empty);
        var exactMinText = HifTaskLoopGuard.FormatTriggerMessage(exactMin);
        Assert.Contains("5 分钟", exactMinText);
        Assert.DoesNotContain("5分 ", exactMinText);

        var mixed = new HifLoopGuardVerdict(HifLoopGuardTriggerKind.Loop, TimeSpan.FromSeconds(192), Period: 3, Repeats: 30, Summary: "步骤A / 步骤B / ...");
        var mixedText = HifTaskLoopGuard.FormatTriggerMessage(mixed);
        Assert.Contains("3 分 12 秒", mixedText);
        // period=3, repeats=30 => 3*3 + (30-3) = 36 lines => 12 cycles
        Assert.Contains("3 条日志", mixedText);
        Assert.Contains("约 12 轮", mixedText);
    }

    [Theory]
    [InlineData("请在游戏内更换「選抜試験メモリー」，回到准备页（或道具页）后点「确定」继续。", true)]
    [InlineData("請在遊戲內更換「選抜試験メモリー」，回到準備頁（或道具頁）後點「確定」繼續。", true)]
    [InlineData("$选拔回忆手动更换提示", true)]
    [InlineData("HIF选拔回忆: 暂停等待手动更换", true)]
    [InlineData("HIF选拔回忆: 已完成手动更换确认（模式=first，本任务第1次暂停）", false)]
    [InlineData("选拔回忆来自普通模式，已确认按普通模式开始本战。", false)]
    [InlineData("HIF选拔回忆: 关闭后续局暂停覆盖失败（仍由 max_hit=1 兜底）", false)]
    [InlineData("未确认普通本战提示或开始按钮，请手动检查。", false)]
    public void IsManualPauseLog_MatchesActualHifPauseAndResumeMessages(string message, bool expectedPause)
    {
        Assert.Equal(expectedPause, HifTaskLoopGuard.IsManualPauseLog(message));
    }

    [Fact]
    public void ManualPauseExemption_SuspendsTimersUntilBusinessLogResumes()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        // Actual localized log from HIF.json -> zh-CN.json ($选拔回忆手动更换提示).
        guard.Record("请在游戏内更换「選抜試験メモリー」，回到准备页（或道具页）后点「确定」继续。");
        Assert.True(guard.IsPaused);

        // User takes 20 minutes to swap memories; debug logs during pause must not unpause.
        now = At(600);
        guard.Record("debug:等待用户确认弹窗");
        Assert.True(guard.IsPaused);
        Assert.False(guard.Check().IsTriggered);

        now = At(1200);
        Assert.False(guard.Check().IsTriggered);

        // User confirms and entry_recovery.py logs completion -> monitoring resumes cleanly.
        now = At(1205);
        guard.Record("info:HIF选拔回忆: 已完成手动更换确认（模式=first，本任务第1次暂停）");
        Assert.False(guard.IsPaused);

        // 299s after resume: still healthy.
        now = At(1504);
        Assert.False(guard.Check().IsTriggered);

        // 300s after resume: silent detection active again.
        now = At(1505);
        Assert.Equal(HifLoopGuardTriggerKind.Silent, guard.Check().Kind);
    }

    [Fact]
    public void ManualPauseExemption_SupportsStyledMarkupAndRepeatedRounds()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var round = 1; round <= 2; round++)
        {
            guard.Record("<span style='color: Orange;'>请在游戏内更换「選抜試験メモリー」，回到准备页（或道具页）后点「确定」继续。</span>");
            Assert.True(guard.IsPaused);

            now += TimeSpan.FromMinutes(12);
            Assert.False(guard.Check().IsTriggered);

            now += TimeSpan.FromSeconds(5);
            guard.Record($"info:HIF选拔回忆: 已完成手动更换确认（模式=every，本任务第{round}次暂停）");
            Assert.False(guard.IsPaused);
            Assert.False(guard.Check().IsTriggered);
        }
    }

    [Fact]
    public void ExternalModalPause_SuspendsAndResetsTimerOnClose()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        // Build up partial loop evidence before modal opens.
        for (var i = 0; i < 40; i++)
        {
            now = At(i);
            guard.Record("warn:临时识别");
        }

        // Modal opens for 15 minutes.
        now = At(45);
        guard.SetExternalPause(true);
        Assert.True(guard.IsPaused);

        now = At(945);
        Assert.False(guard.Check().IsTriggered);

        // Modal closes -> resets timers to 945s, does not immediately trigger Silent or Loop.
        guard.SetExternalPause(false);
        Assert.False(guard.IsPaused);

        now = At(1244);
        Assert.False(guard.Check().IsTriggered);

        now = At(1245);
        Assert.Equal(HifLoopGuardTriggerKind.Silent, guard.Check().Kind);
    }

    [Fact]
    public void ManualStopReset_ClearsEvidenceAndPreventsSubsequentTrigger()
    {
        var now = TimeSpan.Zero;
        var guard = new HifTaskLoopGuard(() => now);

        for (var i = 0; i <= 200; i++)
        {
            now = At(i);
            guard.Record("warn:卡死页面");
        }
        Assert.Equal(HifLoopGuardTriggerKind.Loop, guard.Check().Kind);

        // Simulate user clicking stop -> Reset clears all history and timers.
        now = At(201);
        guard.Reset();
        Assert.False(guard.IsPaused);
        Assert.False(guard.Check().IsTriggered);

        // 299s later: still clean; old loop evidence must not leak across runs.
        now = At(500);
        Assert.False(guard.Check().IsTriggered);
    }

    [Fact]
    public async Task Concurrency_ParallelRecordCheckPauseAndResetRemainThreadSafe()
    {
        var ticks = 0L;
        var guard = new HifTaskLoopGuard(() => TimeSpan.FromMilliseconds(Interlocked.Read(ref ticks)));
        var errors = new List<Exception>();
        var errorLock = new object();

        var tasks = new List<Task>();
        for (var worker = 0; worker < 6; worker++)
        {
            var id = worker;
            tasks.Add(Task.Run(() =>
            {
                try
                {
                    for (var i = 0; i < 500; i++)
                    {
                        var ms = Interlocked.Add(ref ticks, 50);
                        switch ((id + i) % 5)
                        {
                            case 0:
                                guard.Record($"info:HIF回合 {i} 分数={ms}");
                                break;
                            case 1:
                                guard.Record("warn:重复测试 confidence=0.91 box=[1,2,3,4]");
                                break;
                            case 2:
                                _ = guard.Check();
                                break;
                            case 3:
                                guard.SetExternalPause(i % 2 == 0);
                                break;
                            default:
                                if (i % 25 == 0) guard.Reset();
                                break;
                        }
                    }
                }
                catch (Exception ex)
                {
                    lock (errorLock) errors.Add(ex);
                }
            }, TestContext.Current.CancellationToken));
        }

        await Task.WhenAll(tasks);
        Assert.Empty(errors);

        guard.Reset();
        Assert.False(guard.Check().IsTriggered);
    }
}
