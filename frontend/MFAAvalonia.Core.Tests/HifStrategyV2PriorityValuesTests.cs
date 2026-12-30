using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using Xunit;

namespace MFAAvalonia.Core.Tests
{
public sealed class HifStrategyV2PriorityValuesTests : IDisposable
{
    private readonly DirectoryInfo _sandbox = Directory.CreateTempSubdirectory("hif_priority_values_");
    private readonly string? _previousRoot;
    private readonly HifStrategyCatalog _catalog;

    public HifStrategyV2PriorityValuesTests()
    {
        var repoRoot = LocateRepoRoot();
        CopyDirectory(
            Path.Combine(repoRoot, "extensions", "hif", "catalog"),
            Path.Combine(_sandbox.FullName, "extensions", "hif", "catalog"));
        var defaultsDir = Path.Combine(_sandbox.FullName, "extensions", "hif", "defaults");
        Directory.CreateDirectory(defaultsDir);
        File.Copy(
            Path.Combine(repoRoot, "extensions", "hif", "defaults", "strategy_v2.json"),
            Path.Combine(defaultsDir, "strategy_v2.json"));

        _previousRoot = AppPaths.TestDataRoot.Value;
        AppPaths.TestDataRoot.Value = _sandbox.FullName;
        _catalog = HifStrategyCatalog.Load();
    }

    public void Dispose()
    {
        AppPaths.TestDataRoot.Value = _previousRoot;
        try
        {
            if (_sandbox.Exists)
                _sandbox.Delete(recursive: true);
        }
        catch
        {
            // Ignore temp cleanup errors.
        }
    }

    private static string LocateRepoRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir != null)
        {
            if (File.Exists(Path.Combine(dir.FullName, "extensions", "hif", "defaults", "strategy_v2.json")))
                return dir.FullName;
            dir = dir.Parent;
        }
        throw new DirectoryNotFoundException("未找到仓库根目录下的 extensions/hif/defaults/strategy_v2.json");
    }

    private static void CopyDirectory(string sourceDir, string destDir)
    {
        Directory.CreateDirectory(destDir);
        foreach (var file in Directory.GetFiles(sourceDir))
            File.Copy(file, Path.Combine(destDir, Path.GetFileName(file)), overwrite: true);
    }

    private static JObject MakeBattle(int[] cardIds, JToken? priorityValues = null)
    {
        var battle = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["battle"]!;
        battle["priority_card_ids"] = new JArray(cardIds);
        if (priorityValues != null)
            battle["priority_values"] = priorityValues;
        return battle;
    }

    [Fact]
    public void ValidateBattle_AcceptsValidPriorityValues_IncludingDecimalsTiesHighValuesAndOrphans()
    {
        var validCases = new[]
        {
            MakeBattle([816, 762, 163]),
            MakeBattle([816, 762], new JObject()),
            MakeBattle([816, 762, 163], new JObject
            {
                ["816"] = 0,
                ["762"] = 2.5,
                ["163"] = 2.5,
                ["111"] = 99.75 // 合法 catalog 孤儿键在校验阶段允许，保存/分享时由归一化裁剪
            }),
            MakeBattle([816], new JObject { ["816"] = 25 }) // 大于 unknown_priority (11/13)
        };

        foreach (var battle in validCases)
            Assert.Empty(HifStrategyV2Store.ValidateBattle(battle, _catalog, "professions.集中.battle"));
    }

    [Fact]
    public void ValidateBattle_RejectsInvalidPriorityValuesWithExactErrorMessages()
    {
        // 非对象（含 null / 数组 / 标量）
        foreach (JToken nonObj in new JToken[] { JValue.CreateNull(), new JArray(), new JValue("bad"), new JValue(1), new JValue(true) })
        {
            var errs = HifStrategyV2Store.ValidateBattle(MakeBattle([816], nonObj), _catalog, "professions.集中.battle");
            Assert.Contains("professions.集中.battle.priority_values: 必须是对象", errs);
        }

        // 非规范正整数键（含 "0" / 负数 / 前导零 / +号 / 空白 / 非数字）
        foreach (var badKey in new[] { "0", "0816", "+816", " 816", "816 ", "-1", "abc", "", "00", "99999999999" })
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattle([816], new JObject { [badKey] = 1 }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains($"professions.集中.battle.priority_values.{badKey}: 键必须是整数 card_id", errs);
        }

        // 不在 catalog 的规范正整数 card_id
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattle([816], new JObject { ["999999"] = 1 }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains("professions.集中.battle.priority_values.999999: 无效 card_id", errs);
        }

        // 非有限非负数字值
        foreach (JToken badVal in new JToken[]
        {
            new JValue(-1),
            new JValue(-0.5),
            new JValue(true),
            new JValue(false),
            new JValue("2"),
            JValue.CreateNull(),
            new JArray(),
            new JObject(),
            new JValue(double.NaN),
            new JValue(double.PositiveInfinity),
            new JValue(double.NegativeInfinity)
        })
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattle([816], new JObject { ["816"] = badVal }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains("professions.集中.battle.priority_values.816: 必须是非负数字", errs);
        }
    }

    [Fact]
    public void ReadPriorityValue_ReturnsExplicitValueOrFallsBackToIndex()
    {
        var battle = MakeBattle([816, 762, 163], new JObject
        {
            ["816"] = 0.0,
            ["762"] = 3.5,
            ["163"] = -1,
            ["111"] = "bad",
            ["752"] = -0.0
        });

        Assert.Equal(0.0, HifStrategyV2Store.ReadPriorityValue(battle, 816, 9));
        Assert.Equal(3.5, HifStrategyV2Store.ReadPriorityValue(battle, 762, 9));
        Assert.Equal(2.0, HifStrategyV2Store.ReadPriorityValue(battle, 163, 2));
        Assert.Equal(4.0, HifStrategyV2Store.ReadPriorityValue(battle, 111, 4));
        Assert.Equal(0.0, HifStrategyV2Store.ReadPriorityValue(battle, 752, 5));
        Assert.Equal(7.0, HifStrategyV2Store.ReadPriorityValue(battle, 295, 7));
        Assert.Equal(3.0, HifStrategyV2Store.ReadPriorityValue(null, 816, 3));
    }

    [Fact]
    public void NormalizePriorityValues_OmitsTrivialAndEmpty_PrunesOrphans_AndMaterializesAllCards()
    {
        // 1. 空表 + 孤儿键 -> 移除 priority_values
        var emptyBattle = MakeBattle([], new JObject { ["816"] = 5 });
        HifStrategyV2Store.NormalizePriorityValues(emptyBattle);
        Assert.Null(emptyBattle["priority_values"]);

        // 2. 全连续 0..N-1（含浮点 1.0 与孤儿键）-> 移除 priority_values
        var trivialBattle = MakeBattle([816, 762, 163], new JObject
        {
            ["816"] = 0,
            ["762"] = 1.0,
            ["163"] = 2.0,
            ["111"] = 99
        });
        HifStrategyV2Store.NormalizePriorityValues(trivialBattle);
        Assert.Null(trivialBattle["priority_values"]);

        // 3. 部分自定义 + 孤儿键 + 整数浮点 5.0 + 小数 2.5 -> 删孤儿、补全所有卡、规范整数与小数类型
        var partialBattle = MakeBattle([816, 762, 163], new JObject
        {
            ["762"] = 2.5,
            ["163"] = 5.0,
            ["111"] = 99
        });
        HifStrategyV2Store.NormalizePriorityValues(partialBattle);
        var pv = Assert.IsType<JObject>(partialBattle["priority_values"]);
        Assert.Equal(["816", "762", "163"], pv.Properties().Select(p => p.Name).ToArray());
        Assert.Equal(JTokenType.Integer, pv["816"]!.Type);
        Assert.Equal(0L, (long)pv["816"]!);
        Assert.Equal(JTokenType.Float, pv["762"]!.Type);
        Assert.Equal(2.5, (double)pv["762"]!, 9);
        Assert.Equal(JTokenType.Integer, pv["163"]!.Type);
        Assert.Equal(5L, (long)pv["163"]!);

        // 4. 非 JObject 保持原样不吞错
        var malformed = MakeBattle([816], new JArray(1, 2));
        HifStrategyV2Store.NormalizePriorityValues(malformed);
        Assert.IsType<JArray>(malformed["priority_values"]);
    }

    [Fact]
    public void SortPriorityCardsByValues_SortsStablyPreservesPartialFallbacksAndOmitsSequential()
    {
        // 1. 并列稳定性 + 删孤儿键 + 整数/小数规范化
        var tieBattle = MakeBattle([816, 762, 163, 111], new JObject
        {
            ["816"] = 5.0,
            ["762"] = 2,
            ["163"] = 2.0,
            ["111"] = 0.5,
            ["752"] = 1 // 孤儿键
        });
        HifStrategyV2Store.SortPriorityCardsByValues(tieBattle);
        Assert.Equal([111, 762, 163, 816], ((JArray)tieBattle["priority_card_ids"]!).Select(t => (int)t!).ToArray());
        var pvTie = Assert.IsType<JObject>(tieBattle["priority_values"]);
        Assert.Equal(["111", "762", "163", "816"], pvTie.Properties().Select(p => p.Name).ToArray());
        Assert.Equal(0.5, (double)pvTie["111"]!, 9);
        Assert.Equal(JTokenType.Integer, pvTie["762"]!.Type);
        Assert.Equal(2L, (long)pvTie["762"]!);
        Assert.Equal(JTokenType.Integer, pvTie["163"]!.Type);
        Assert.Equal(2L, (long)pvTie["163"]!);
        Assert.Equal(5L, (long)pvTie["816"]!);

        // 二次调用严格幂等
        var snapshot = tieBattle.ToString();
        HifStrategyV2Store.SortPriorityCardsByValues(tieBattle);
        Assert.Equal(snapshot, tieBattle.ToString());

        // 2. 部分配置排序不漂移未写卡的排序前有效值（163: 0.5 排到 762: 1 前，762 仍保持 1 而非漂移成 2）
        var partialBattle = MakeBattle([816, 762, 163], new JObject { ["163"] = 0.5 });
        HifStrategyV2Store.SortPriorityCardsByValues(partialBattle);
        Assert.Equal([816, 163, 762], ((JArray)partialBattle["priority_card_ids"]!).Select(t => (int)t!).ToArray());
        var pvPartial = Assert.IsType<JObject>(partialBattle["priority_values"]);
        Assert.Equal(0L, (long)pvPartial["816"]!);
        Assert.Equal(0.5, (double)pvPartial["163"]!, 9);
        Assert.Equal(1L, (long)pvPartial["762"]!);

        // 3. 排序后恰好为 0..N-1 时省略 priority_values
        var becomesSeq = MakeBattle([816, 762, 163], new JObject
        {
            ["816"] = 2,
            ["762"] = 0,
            ["163"] = 1
        });
        HifStrategyV2Store.SortPriorityCardsByValues(becomesSeq);
        Assert.Equal([762, 163, 816], ((JArray)becomesSeq["priority_card_ids"]!).Select(t => (int)t!).ToArray());
        Assert.Null(becomesSeq["priority_values"]);
    }

    [Fact]
    public void StoreSave_SortsAndNormalizesPriorityValues_AndRejectsInvalidWithoutTouchingDisk()
    {
        var store = HifStrategyV2Store.Load();
        var battle = store.Battle("集中");
        battle["priority_card_ids"] = new JArray(816, 762, 163, 111);
        battle["priority_values"] = new JObject
        {
            ["816"] = 15,
            ["762"] = 2,
            ["163"] = 2.0,
            ["111"] = 0,
            ["752"] = 99 // 孤儿键
        };
        store.Save();

        var reloaded = HifStrategyV2Store.Load();
        var reloadedBattle = reloaded.Battle("集中");
        Assert.Equal([111, 762, 163, 816], ((JArray)reloadedBattle["priority_card_ids"]!).Select(t => (int)t!).ToArray());
        var pv = Assert.IsType<JObject>(reloadedBattle["priority_values"]);
        Assert.Null(pv["752"]);
        Assert.Equal(0L, (long)pv["111"]!);
        Assert.Equal(2L, (long)pv["762"]!);
        Assert.Equal(2L, (long)pv["163"]!);
        Assert.Equal(15L, (long)pv["816"]!);

        // 非法 priority_values 在 Save 校验阶段被拦截，磁盘文件逐字节不变
        var savedBytes = File.ReadAllBytes(HifStrategyV2Store.StrategyPath);
        reloadedBattle["priority_values"] = new JObject { ["816"] = -1 };
        var ex = Assert.Throws<InvalidOperationException>(() => reloaded.Save());
        Assert.Contains("priority_values.816: 必须是非负数字", ex.Message);
        Assert.Equal(savedBytes, File.ReadAllBytes(HifStrategyV2Store.StrategyPath));

        // 逗号小数点文化（de-DE）下读写与校验无区域性漂移
        var prevCulture = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
            var deStore = HifStrategyV2Store.Load();
            deStore.Battle("好调")["priority_card_ids"] = new JArray(295, 25);
            deStore.Battle("好调")["priority_values"] = new JObject { ["295"] = 1.5, ["25"] = 0.5 };
            deStore.Save();
            var deReloaded = HifStrategyV2Store.Load();
            Assert.Equal([25, 295], ((JArray)deReloaded.Battle("好调")["priority_card_ids"]!).Select(t => (int)t!).ToArray());
            Assert.Equal(0.5, (double)deReloaded.Battle("好调")["priority_values"]!["25"]!, 9);
            Assert.Equal(1.5, (double)deReloaded.Battle("好调")["priority_values"]!["295"]!, 9);
        }
        finally
        {
            CultureInfo.CurrentCulture = prevCulture;
        }
    }

    [Fact]
    public void PriorityShare_RoundTripsCustomPriorityValues_NormalizesOrphans_AndRejectsInvalid()
    {
        var doc = HifStrategyV2Store.BlankStrategyV2();
        var shuchuBattle = (JObject)doc["professions"]!["集中"]!["battle"]!;
        shuchuBattle["priority_card_ids"] = new JArray(816, 762, 163);
        shuchuBattle["priority_values"] = new JObject
        {
            ["816"] = 0.0,
            ["762"] = 2.5,
            ["163"] = 20,
            ["111"] = 5 // 孤儿键
        };

        var sourceSnapshot = doc.ToString();
        var exported = HifPriorityShare.Export(doc, "集中", HifPriorityShare.RequiredModules, _catalog);
        // 导出不污染源文档，且归一化删除孤儿键与整化 0.0 -> 0
        Assert.Equal(sourceSnapshot, doc.ToString());
        var exportedPv = Assert.IsType<JObject>(exported["data"]!["battle"]!["priority_values"]);
        Assert.Null(exportedPv["111"]);
        Assert.Equal(JTokenType.Integer, exportedPv["816"]!.Type);
        Assert.Equal(0L, (long)exportedPv["816"]!);
        Assert.Equal(2.5, (double)exportedPv["762"]!, 9);
        Assert.Equal(20L, (long)exportedPv["163"]!);

        // 导入往返无损
        var imported = HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), exported, "集中", HifPriorityShare.RequiredModules, _catalog);
        var reExported = HifPriorityShare.Export(imported, "集中", HifPriorityShare.RequiredModules, _catalog);
        Assert.True(JToken.DeepEquals(exported, reExported));
        Assert.True(JToken.DeepEquals(exportedPv, imported["professions"]!["集中"]!["battle"]!["priority_values"]));

        // 手写含 0..N-1 + 孤儿键的分享包，导入时归一化省略 priority_values 且不修改输入包
        var trivialPkg = (JObject)exported.DeepClone();
        trivialPkg["data"]!["battle"]!["priority_values"] = new JObject
        {
            ["816"] = 0,
            ["762"] = 1.0,
            ["163"] = 2,
            ["111"] = 7
        };
        var trivialSnapshot = trivialPkg.ToString();
        var importedTrivial = HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), trivialPkg, "集中", HifPriorityShare.RequiredModules, _catalog);
        Assert.Equal(trivialSnapshot, trivialPkg.ToString());
        Assert.Null(importedTrivial["professions"]!["集中"]!["battle"]!["priority_values"]);

        // 非法分享包被 ValidateErrors 与 Import 拦截
        var badPkg = (JObject)exported.DeepClone();
        badPkg["data"]!["battle"]!["priority_values"] = new JObject { ["0816"] = 1 };
        var shareErrors = HifPriorityShare.ValidateErrors(badPkg, "集中", _catalog);
        Assert.Contains("share.data.battle.priority_values.0816: 键必须是整数 card_id", shareErrors);
        Assert.Throws<InvalidOperationException>(() =>
            HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), badPkg, "集中", HifPriorityShare.RequiredModules, _catalog));
    }

    [Fact]
    public void UnifiedTerminology_HudLabelsPolicyLabelsSemanticBadgesAndShareSummaryAlign()
    {
        Assert.Equal(22, HifStrategyV2Store.HudMetricLabels.Count);
        Assert.Equal("元气", HifStrategyV2Store.HudMetricLabels["genki"]);
        Assert.Equal("当前回合属性 (Vo/Da/Vi)", HifStrategyV2Store.HudMetricLabels["attribute"]);
        Assert.Equal("剩余追加回合 (+N)", HifStrategyV2Store.HudMetricLabels["extra_turn"]);
        Assert.Equal("左侧状态 · 好调", HifStrategyV2Store.HudMetricLabels["buff:good_condition"]);
        Assert.Equal("左侧状态 · 绝好调", HifStrategyV2Store.HudMetricLabels["buff:great_condition"]);
        Assert.Equal("左侧状态 · 集中", HifStrategyV2Store.HudMetricLabels["buff:concentration"]);
        Assert.Equal("左侧状态 · 好印象", HifStrategyV2Store.HudMetricLabels["buff:good_impression"]);
        Assert.Equal("左侧状态 · 干劲（やる気）", HifStrategyV2Store.HudMetricLabels["buff:enthusiasm"]);
        Assert.Equal("左侧状态 · 热意", HifStrategyV2Store.HudMetricLabels["buff:enthusiastic"]);

        Assert.Equal(["可单独出", "首次组合前先不出", "只用于衔接"], HifPlaySequenceConfig.PolicyLabels);

        var semPath = Path.Combine(_sandbox.FullName, "test_semantics.json");
        File.WriteAllText(semPath, new JObject
        {
            ["cards"] = new JObject
            {
                ["100"] = new JObject { ["rarity"] = "SSR", ["traits"] = new JObject { ["stance_change"] = "strong" } },
                ["101"] = new JObject { ["rarity"] = "SR", ["traits"] = new JObject { ["stance_change"] = "leisure" } }
            }
        }.ToString(), Encoding.UTF8);
        var sem = HifCardSemanticsCatalog.LoadOptional(semPath);
        Assert.Contains("悠闲", sem.GetSemanticBadges(101));
        Assert.DoesNotContain("のんびり", sem.GetSemanticBadges(101));

        var doc = HifStrategyV2Store.BlankStrategyV2();
        var shuchu = (JObject)doc["professions"]!["集中"]!;
        shuchu["schedule"]!["second_swap_mode"] = "prefer_first_out";
        shuchu["battle"]!["play_sequences"] = new JArray(new JObject
        {
            ["id"] = "seq_pull",
            ["source_card_id"] = 163,
            ["target_card_ids"] = new JArray(762),
            ["wait_turns"] = 3,
            ["wait_after_success"] = false,
            ["target_policy"] = "reserve_first",
            ["drinks"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray(), ["waiting"] = new JArray(), ["targets"] = new JObject() },
            ["pull_source"] = new JObject { ["drink_ids"] = new JArray(22), ["conditions"] = new JArray(), ["make_hand_room"] = true }
        });
        shuchu["drinks"]!["battle_rules"] = new JArray(new JObject
        {
            ["id"] = "dr_22",
            ["drink_id"] = 22,
            ["trigger"] = "first_turn",
            ["conditions"] = new JArray(),
            ["retrieve_card_ids"] = new JArray(),
            ["make_hand_room"] = true
        });
        var pkg = HifPriorityShare.Export(doc, "集中", HifPriorityShare.AllModules, _catalog);
        var seqSummary = HifPriorityShare.SummarizeModule(pkg, "sequences", _catalog);
        var schedSummary = HifPriorityShare.SummarizeModule(pkg, "schedule", _catalog);
        var drinkSummary = HifPriorityShare.SummarizeModule(pkg, "drinks", _catalog);
        Assert.Contains("含缺起始卡用饮 1 条（满 5 张先腾空位 1 条）", seqSummary);
        Assert.Contains("优先换出首次换入卡", schedSummary);
        Assert.Contains("含满 5 张先腾空位 1 条", drinkSummary);

        var badFormat = (JObject)pkg.DeepClone();
        badFormat["format"] = "legacy-v1";
        var formatErrors = HifPriorityShare.ValidateErrors(badFormat, "集中", _catalog);
        Assert.Contains(formatErrors, e => e.Contains("新版策略格式") && !e.Contains("Schema v2"));

        // 以下 3 项依赖 fix-ux-store-ops 同步更新 HifStrategyV2Store.cs
        Assert.Equal("是否与末回合同属性", HifStrategyV2Store.HudMetricLabels["is_final_attr_turn"]);
        Assert.Equal("当前得分倍率", HifStrategyV2Store.HudMetricLabels["multiplier_pct"]);
        Assert.Contains("強気", sem.GetSemanticBadges(100));
        Assert.DoesNotContain("强气", sem.GetSemanticBadges(100));
    }

    [Fact]
    public void PriorityShare_FixesDanglingColons_ModuleLabelMapping_AndCompleteSummaries()
    {
        // 1. 缺字段 JSON 不再输出悬空冒号
        var missingFieldsErrors = HifPriorityShare.ValidateErrors(new JObject(), "集中", _catalog);
        Assert.Contains(missingFieldsErrors, e => e.Contains("分享包格式不受支持：缺失（"));
        Assert.Contains(missingFieldsErrors, e => e.Contains("分享包职业无效：缺失"));

        // 2. missingInPkg 走 ModuleLabel 映射（不泄漏英文模块 key）
        var blankDoc = HifStrategyV2Store.BlankStrategyV2();
        var minPkg = HifPriorityShare.Export(blankDoc, "集中", HifPriorityShare.RequiredModules, _catalog);
        var ex = Assert.Throws<InvalidOperationException>(() =>
            HifPriorityShare.Import(blankDoc, minPkg, "集中", ["battle", "sequences", "drinks", "schedule"], _catalog));
        Assert.Contains("本战流程", ex.Message);
        Assert.Contains("饮料策略", ex.Message);
        Assert.DoesNotContain("drinks", ex.Message);
        Assert.DoesNotContain("schedule", ex.Message);

        // 3. 摘要覆盖关键覆写项、无重复数字、补「含」字、统一量词「种」
        var rich = HifStrategyV2Store.BlankStrategyV2();
        var p = (JObject)rich["professions"]!["集中"]!;
        p["battle"]!["priority_card_ids"] = new JArray(816, 762, 163, 111, 752);
        p["battle"]!["no_extra_turn_card_ids"] = new JArray(816);
        p["battle"]!["hold_priority_card_ids"] = new JArray(762, 163);
        p["battle"]!["unconfigured_card_policy"] = "mental";
        p["battle"]!["unconfigured_card_preference"]!["mode"] = "mental";
        p["battle"]!["card_rules"] = new JArray(new JObject
        {
            ["card_id"] = 816,
            ["custom_filter"] = "customized",
            ["hand_contains_card_ids"] = new JArray(762),
            ["conditions"] = new JArray()
        });
        p["schedule"]!["teacher_event"] = true;
        p["schedule"]!["lesson_redraw"] = true;
        p["schedule"]!["custom_shop"]!["enabled"] = false;
        p["schedule"]!["custom_shop"]!["interval_heal"] = true;
        p["schedule"]!["custom_shop"]!["heal_reserve"] = 120;
        p["acquisition"]!["auto_clear_trouble"] = false;
        p["drinks"]!["preferred_drink_ids"] = new JArray(22);
        p["drinks"]!["keep_drink_ids"] = new JArray(22, 12);
        p["drinks"]!["disabled_drink_ids"] = new JArray(14);
        p["drinks"]!["first_battle_policy"] = new JObject { ["enabled"] = false, ["max_uses"] = 1, ["unconfigured_max_uses"] = 0 };
        p["drinks"]!["default_timing"] = new JObject { ["mode"] = "first_turn" };
        p["drinks"]!["battle_rules"] = new JArray(new JObject
        {
            ["id"] = "dr_22",
            ["drink_id"] = 22,
            ["trigger"] = "first_turn",
            ["conditions"] = new JArray(),
            ["retrieve_card_ids"] = new JArray(762)
        });

        var pkg = HifPriorityShare.Export(rich, "集中", HifPriorityShare.AllModules, _catalog);
        var bSum = HifPriorityShare.SummarizeModule(pkg, "battle", _catalog);
        Assert.DoesNotContain("等 5 张", bSum);
        Assert.Contains("…），条件规则 1 条", bSum);
        Assert.Contains("含定制过滤 1 条", bSum);
        Assert.Contains("含手牌前提 1 条", bSum);
        Assert.Contains("追加回合禁用 1 张", bSum);
        Assert.Contains("优先保留 2 张", bSum);
        Assert.Contains("未配置卡=优先精神卡 (M)", bSum);

        var sSum = HifPriorityShare.SummarizeModule(pkg, "schedule", _catalog);
        Assert.Contains("好调/好印象/強気", sSum);
        Assert.Contains("二次换卡=不做额外处理", sSum);
        Assert.Contains("老师活动（4 选 1 候选卡）=开", sSum);
        Assert.Contains("再抽选=授业", sSum);
        Assert.Contains("中场定制与买饮（中场技能卡定制=关、未满体力自动回体、回体留 P=120）", sSum);

        // 同时含非默认 custom_shop 与随机撤回时，中场定制与买饮位于随机撤回之前，保持随机撤回后缀契约
        var richWithRevert = (JObject)rich.DeepClone();
        richWithRevert["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = true;
        richWithRevert["professions"]!["集中"]!["schedule"]!["revert_random_change"] = true;
        var pkgWithRevert = HifPriorityShare.Export(richWithRevert, "集中", HifPriorityShare.AllModules, _catalog);
        var sSumWithRevert = HifPriorityShare.SummarizeModule(pkgWithRevert, "schedule", _catalog);
        Assert.Contains("中场定制与买饮（中场技能卡定制=关、未满体力自动回体、回体留 P=120）", sSumWithRevert);
        Assert.EndsWith("，随机撤回=强化/换卡", sSumWithRevert, StringComparison.Ordinal);

        var aSum = HifPriorityShare.SummarizeModule(pkg, "acquisition", _catalog);
        Assert.Contains("自动清理烦恼卡=关", aSum);

        var dSum = HifPriorityShare.SummarizeModule(pkg, "drinks", _catalog);
        Assert.Contains("单独设置 1 种", dSum);
        Assert.Contains("商店购买 0 种", dSum);
        Assert.Contains("保留 2 种", dSum);
        Assert.Contains("禁用 1 种", dSum);
        Assert.Contains("含选卡顺位 1 条", dSum);
        Assert.Contains("一战总上限=最多 1 瓶，未配置饮料一战使用=关（单种上限=最多 0 瓶）", dSum);
        Assert.Contains("默认时机=每场第 1 回合", dSum);
    }
}
}

namespace MFAAvalonia.Helper
{
    // Provide isolated HifLayout paths in Core.Tests without pulling Avalonia/MaaFW dependencies.
    internal static class HifLayout
    {
        public static string PersonalPath(string name) => Path.Combine(AppPaths.DataRoot, "config", "hif", name);
        public static string CatalogPath(string name) => Path.Combine(AppPaths.DataRoot, "extensions", "hif", "catalog", name);
    }
}
