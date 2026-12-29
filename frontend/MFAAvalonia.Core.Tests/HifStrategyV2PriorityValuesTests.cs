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
