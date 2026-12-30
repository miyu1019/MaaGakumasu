using MFAAvalonia.Helper;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public class HifDefaultStrategyDiffTests
{
    private static readonly string[] AllProfessions = ["好调", "集中", "好印象", "元気", "全力", "強気"];

    private static string LocateRepoRoot()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir != null)
        {
            var candidate = Path.Combine(dir.FullName, "extensions", "hif", "defaults", "strategy_v2.json");
            if (File.Exists(candidate))
                return dir.FullName;
            dir = dir.Parent;
        }
        throw new DirectoryNotFoundException("未找到仓库根目录下的 extensions/hif/defaults/strategy_v2.json");
    }

    private static JObject LoadRealDefaultStrategy()
    {
        var path = Path.Combine(LocateRepoRoot(), "extensions", "hif", "defaults", "strategy_v2.json");
        return JObject.Parse(File.ReadAllText(path, Encoding.UTF8));
    }

    private static JObject CreateBlankStrategyV2()
    {
        var realDefault = LoadRealDefaultStrategy();
        var doc = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject()
        };
        var profs = (JObject)doc["professions"]!;
        foreach (var prof in AllProfessions)
        {
            // 使用真实默认中的空白职业结构（好调为 11.0，全力为 8.0）
            var templateProf = prof == "全力" ? "全力" : "好调";
            profs[prof] = realDefault["professions"]![templateProf]!.DeepClone();
        }
        return doc;
    }

    private static JObject BuildRichDefaultDoc(string profession = "集中")
    {
        var doc = CreateBlankStrategyV2();
        var prof = (JObject)doc["professions"]![profession]!;
        var battle = (JObject)prof["battle"]!;
        battle["priority_card_ids"] = new JArray(816, 762, 818, 117);
        battle["unknown_priority"] = 13.0;
        battle["no_extra_turn_card_ids"] = new JArray(585);
        battle["hold_priority_card_ids"] = new JArray(165, 87);
        battle["hold_priority_ordered"] = true;
        battle["card_rules"] = new JArray(
            new JObject
            {
                ["card_id"] = 816,
                ["priority_override"] = 1.0,
                ["max_uses_per_battle"] = 1,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "remaining_turns", ["op"] = ">=", ["value"] = 3 })
            });
        battle["play_sequences"] = new JArray(
            new JObject
            {
                ["id"] = "seq_kokuminteki_kyakkou",
                ["name"] = "国民的アイドル+ -> 脚光+",
                ["source_card_id"] = 163,
                ["target_card_ids"] = new JArray(762),
                ["wait_turns"] = 3,
                ["wait_after_success"] = false,
                ["target_policy"] = "reserve_first",
                ["steps"] = new JArray(
                    new JObject { ["kind"] = "card", ["card_id"] = 163 },
                    new JObject { ["kind"] = "drink", ["drink_id"] = 22 },
                    new JObject { ["kind"] = "card", ["card_id"] = 762 }),
                ["drinks"] = new JObject
                {
                    ["before"] = new JArray(),
                    ["after"] = new JArray(),
                    ["waiting"] = new JArray(22),
                    ["targets"] = new JObject
                    {
                        ["762"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray() }
                    }
                },
                ["conditions"] = new JArray()
            });

        var acq = (JObject)prof["acquisition"]!;
        acq["preferred_card_ids"] = new JArray(111, 301);
        acq["swap_out_card_ids"] = new JArray(667, 668);
        acq["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["prefer_uncustomized"] = true, ["allow_customized"] = false }
        };
        acq["customizations"] = new JArray(
            new JObject
            {
                ["card_id"] = 762,
                ["options"] = new JObject { ["101"] = 2 },
                ["protect_from_swap_out"] = true
            });

        var drinks = (JObject)prof["drinks"]!;
        drinks["preferred_drink_ids"] = new JArray(22, 12, 14);
        drinks["keep_drink_ids"] = new JArray(22, 12);
        drinks["shop_buy_drink_ids"] = new JArray(22);
        drinks["disabled_drink_ids"] = new JArray(19);
        drinks["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_22",
                ["drink_id"] = 22,
                ["trigger"] = "combo_only",
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            },
            new JObject
            {
                ["id"] = "dr_12",
                ["drink_id"] = 12,
                ["trigger"] = "remaining_turn",
                ["turn"] = 4,
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });

        var schedule = (JObject)prof["schedule"]!;
        schedule["day3_action"] = "go_out";
        schedule["rest_days"] = new JArray(6);
        ((JObject)schedule["custom_shop"]!)["heal_reserve"] = 120;
        return doc;
    }

    [Fact]
    public void BuildDiff_AddedEntriesAreDefaultSelected_AndModifiedEntriesAreUncheckedByDefault()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var userProf = (JObject)userDoc["professions"]!["集中"]!;
        // 已有部分默认项但内容不同（应判 Modified + DefaultSelected=false）
        userProf["battle"]!["priority_card_ids"] = new JArray(816, 818, 762); // 762 相对内置顺序不同，117 缺失
        userProf["battle"]!["card_rules"] = new JArray(
            new JObject
            {
                ["card_id"] = 816,
                ["priority_override"] = 5.0,
                ["conditions"] = new JArray()
            });
        userProf["drinks"]!["preferred_drink_ids"] = new JArray(12);
        userProf["drinks"]!["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_12",
                ["drink_id"] = 12,
                ["trigger"] = "first_turn",
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });

        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc,
            defaultDoc,
            "集中",
            cardNameResolver: id => $"卡{id}",
            drinkNameResolver: id => $"饮{id}");

        Assert.True(report.HasChanges);
        Assert.False(report.IsDefaultEmpty);
        Assert.All(report.Entries.Where(e => e.Kind == HifDefaultDiffKind.Added), e => Assert.True(e.DefaultSelected));
        Assert.All(report.Entries.Where(e => e.Kind == HifDefaultDiffKind.Modified), e => Assert.False(e.DefaultSelected));

        var addedPriority = Assert.Single(report.Entries, e => e.Key == "priority_cards:117");
        Assert.Equal(HifDefaultDiffKind.Added, addedPriority.Kind);
        Assert.True(addedPriority.DefaultSelected);
        Assert.Equal(HifDefaultStrategyDiff.SectionPriorityCards, addedPriority.Section);
        Assert.Equal("卡117", addedPriority.DisplayName);

        var modifiedPriority = Assert.Single(report.Entries, e => e.Key == "priority_cards:818");
        Assert.Equal(HifDefaultDiffKind.Modified, modifiedPriority.Kind);
        Assert.False(modifiedPriority.DefaultSelected);
        Assert.Equal("卡818", modifiedPriority.DisplayName);

        var modifiedCardRule = Assert.Single(report.Entries, e => e.Key == "card_rules:816");
        Assert.Equal(HifDefaultDiffKind.Modified, modifiedCardRule.Kind);
        Assert.False(modifiedCardRule.DefaultSelected);

        var addedSeq = Assert.Single(report.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        Assert.Equal(HifDefaultDiffKind.Added, addedSeq.Kind);
        Assert.True(addedSeq.DefaultSelected);
        Assert.Equal(HifDefaultStrategyDiff.SectionPlaySequences, addedSeq.Section);
        Assert.Contains("卡163", addedSeq.DisplayName);
        Assert.Contains("卡762", addedSeq.DisplayName);
        Assert.Contains("缺后续卡用饮=饮22", addedSeq.DefaultSummary);
        Assert.DoesNotContain("等待饮=", addedSeq.DefaultSummary);
        Assert.DoesNotContain("缺后续饮=", addedSeq.DefaultSummary);

        var addedDrink = Assert.Single(report.Entries, e => e.Key == "drink_rules:22");
        Assert.Equal(HifDefaultDiffKind.Added, addedDrink.Kind);
        Assert.True(addedDrink.DefaultSelected);
        Assert.Equal("饮22", addedDrink.DisplayName);

        var modifiedDrink = Assert.Single(report.Entries, e => e.Key == "drink_rules:12");
        Assert.Equal(HifDefaultDiffKind.Modified, modifiedDrink.Kind);
        Assert.False(modifiedDrink.DefaultSelected);

        var modifiedSchedule = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal(HifDefaultDiffKind.Modified, modifiedSchedule.Kind);
        Assert.False(modifiedSchedule.DefaultSelected);
        Assert.Equal(HifDefaultStrategyDiff.SectionScheduleAndShop, modifiedSchedule.Section);

        var modifiedShop = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyShop);
        Assert.Equal(HifDefaultDiffKind.Modified, modifiedShop.Kind);
        Assert.False(modifiedShop.DefaultSelected);
        Assert.Contains("120", modifiedShop.DefaultSummary);

        Assert.Equal(report.Entries.Count(e => e.Kind == HifDefaultDiffKind.Added), report.AddedCount);
        Assert.Equal(report.Entries.Count(e => e.Kind == HifDefaultDiffKind.Modified), report.ModifiedCount);
        Assert.True(report.DefaultSelectedKeys.SetEquals(
            report.Entries.Where(e => e.Kind == HifDefaultDiffKind.Added).Select(e => e.Key)));
    }

    [Theory]
    [InlineData("好调")]
    [InlineData("好印象")]
    [InlineData("元気")]
    [InlineData("全力")]
    [InlineData("強気")]
    public void BlankDefaultProfession_ReturnsEmptyDiffAndNeverDeletesUserConfig(string blankProfession)
    {
        var realDefault = LoadRealDefaultStrategy();
        var userDoc = CreateBlankStrategyV2();
        var userProf = (JObject)userDoc["professions"]![blankProfession]!;
        userProf["battle"]!["priority_card_ids"] = new JArray(101, 202, 303);
        userProf["battle"]!["unknown_priority"] = 19.0;
        userProf["acquisition"]!["preferred_card_ids"] = new JArray(404);
        userProf["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 101, ["options"] = new JObject { ["1"] = 2 }, ["protect_from_swap_out"] = true });
        userProf["drinks"]!["preferred_drink_ids"] = new JArray(22, 12);
        userProf["schedule"]!["day3_action"] = "go_out";
        userProf["schedule"]!["rest_days"] = new JArray(6);
        ((JObject)userProf["schedule"]!["custom_shop"]!)["heal_reserve"] = 250;

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, realDefault, blankProfession);

        Assert.True(report.IsDefaultEmpty);
        Assert.False(report.HasChanges);
        Assert.Empty(report.Entries);
        Assert.Empty(report.DefaultSelectedKeys);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc,
            realDefault,
            blankProfession,
            new HashSet<string>(StringComparer.Ordinal) { "schedule", "shop", "battle_settings", "priority_cards:101" });

        Assert.True(JToken.DeepEquals(userDoc, applied));
    }

    [Fact]
    public void MissingOrEmptyObjectDefaultProfession_ReturnsEmptyDiff()
    {
        var userDoc = BuildRichDefaultDoc("好调");
        var defaultDocMissing = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject()
        };
        var defaultDocEmptyObj = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject { ["好调"] = new JObject() }
        };

        var r1 = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDocMissing, "好调");
        var r2 = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDocEmptyObj, "好调");

        Assert.True(r1.IsDefaultEmpty);
        Assert.False(r1.HasChanges);
        Assert.True(r2.IsDefaultEmpty);
        Assert.False(r2.HasChanges);
    }

    [Fact]
    public void ApplySelected_NeverTouchesOtherFiveProfessions()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();

        // 给其余 5 个职业写入各异的用户自定义配置
        foreach (var other in AllProfessions.Where(p => p != "集中"))
        {
            var prof = (JObject)userDoc["professions"]![other]!;
            prof["battle"]!["priority_card_ids"] = new JArray(901, 902);
            prof["acquisition"]!["preferred_card_ids"] = new JArray(903);
            prof["drinks"]!["preferred_drink_ids"] = new JArray(9);
            prof["schedule"]!["day3_action"] = "supply";
            prof["schedule"]!["rest_days"] = new JArray(6);
        }

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var allKeys = report.Entries.Select(e => e.Key).ToHashSet(StringComparer.Ordinal);
        var applied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", allKeys);

        foreach (var other in AllProfessions.Where(p => p != "集中"))
            Assert.True(JToken.DeepEquals(userDoc["professions"]![other], applied["professions"]![other]));
    }

    [Fact]
    public void ApplySelected_PreservesAllUserCustomItemsAcrossEverySection()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var prof = (JObject)userDoc["professions"]!["集中"]!;

        // 注入大量用户独有自定义项
        prof["battle"]!["priority_card_ids"] = new JArray(9001, 816, 9002);
        prof["battle"]!["no_extra_turn_card_ids"] = new JArray(9003);
        prof["battle"]!["hold_priority_card_ids"] = new JArray(9004);
        prof["battle"]!["card_rules"] = new JArray(
            new JObject { ["card_id"] = 9001, ["priority_boost"] = 2.0, ["conditions"] = new JArray() });
        prof["battle"]!["play_sequences"] = new JArray(
            new JObject
            {
                ["id"] = "seq_user_custom",
                ["name"] = "用户自建编排",
                ["source_card_id"] = 9005,
                ["target_card_ids"] = new JArray(9006),
                ["wait_turns"] = 2,
                ["wait_after_success"] = false,
                ["target_policy"] = "normal",
                ["steps"] = new JArray(
                    new JObject { ["kind"] = "card", ["card_id"] = 9005 },
                    new JObject { ["kind"] = "card", ["card_id"] = 9006 }),
                ["drinks"] = new JObject
                {
                    ["before"] = new JArray(),
                    ["after"] = new JArray(),
                    ["waiting"] = new JArray(),
                    ["targets"] = new JObject
                    {
                        ["9006"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray() }
                    }
                },
                ["conditions"] = new JArray()
            });
        prof["acquisition"]!["preferred_card_ids"] = new JArray(9010);
        prof["acquisition"]!["swap_out_card_ids"] = new JArray(9011);
        prof["acquisition"]!["swap_out_options"] = new JObject
        {
            ["9011"] = new JObject { ["prefer_uncustomized"] = true }
        };
        prof["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 9012, ["options"] = new JObject { ["5"] = 1 }, ["protect_from_swap_out"] = true });
        prof["drinks"]!["preferred_drink_ids"] = new JArray(99);
        prof["drinks"]!["keep_drink_ids"] = new JArray(99);
        prof["drinks"]!["shop_buy_drink_ids"] = new JArray(99);
        prof["drinks"]!["disabled_drink_ids"] = new JArray(98);
        prof["drinks"]!["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_99",
                ["drink_id"] = 99,
                ["trigger"] = "first_turn",
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var allKeys = report.Entries.Select(e => e.Key).ToHashSet(StringComparer.Ordinal);
        var applied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", allKeys);

        var appliedProf = (JObject)applied["professions"]!["集中"]!;
        var appliedPriority = ((JArray)appliedProf["battle"]!["priority_card_ids"]!).Select(t => (int)t!).ToList();
        Assert.Contains(9001, appliedPriority);
        Assert.Contains(9002, appliedPriority);
        Assert.Equal([816, 762, 818, 117], appliedPriority.Where(id => id is 816 or 762 or 818 or 117).ToList());

        Assert.Contains(9003, ((JArray)appliedProf["battle"]!["no_extra_turn_card_ids"]!).Select(t => (int)t!));
        Assert.Contains(9004, ((JArray)appliedProf["battle"]!["hold_priority_card_ids"]!).Select(t => (int)t!));
        Assert.Contains(appliedProf["battle"]!["card_rules"]!.OfType<JObject>(), r => (int)r["card_id"]! == 9001);
        Assert.Contains(appliedProf["battle"]!["play_sequences"]!.OfType<JObject>(), s => (string?)s["id"] == "seq_user_custom");
        Assert.Contains(9010, ((JArray)appliedProf["acquisition"]!["preferred_card_ids"]!).Select(t => (int)t!));
        Assert.Contains(9011, ((JArray)appliedProf["acquisition"]!["swap_out_card_ids"]!).Select(t => (int)t!));
        Assert.NotNull(appliedProf["acquisition"]!["swap_out_options"]!["9011"]);
        Assert.Contains(appliedProf["acquisition"]!["customizations"]!.OfType<JObject>(), c => (int)c["card_id"]! == 9012);
        Assert.Contains(99, ((JArray)appliedProf["drinks"]!["preferred_drink_ids"]!).Select(t => (int)t!));
        Assert.Contains(99, ((JArray)appliedProf["drinks"]!["keep_drink_ids"]!).Select(t => (int)t!));
        Assert.Contains(99, ((JArray)appliedProf["drinks"]!["shop_buy_drink_ids"]!).Select(t => (int)t!));
        Assert.Contains(98, ((JArray)appliedProf["drinks"]!["disabled_drink_ids"]!).Select(t => (int)t!));
        Assert.Contains(appliedProf["drinks"]!["battle_rules"]!.OfType<JObject>(), r => (int)r["drink_id"]! == 99);

        // 全选合入后再次比对无任何差异，且用户自增项仍全部保留
        var afterReport = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.False(afterReport.HasChanges);
        Assert.Empty(afterReport.Entries);
    }

    [Fact]
    public void ApplySelected_SelectiveSubset_EliminatesOnlySelectedKeysFromNextDiff()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var userProf = (JObject)userDoc["professions"]!["集中"]!;
        // 故意制造 3 个乱序与缺失混合，以及 schedule / shop 各自改动
        userProf["battle"]!["priority_card_ids"] = new JArray(117, 818, 816); // 缺失 762，且 117/818 乱序
        userProf["schedule"]!["day3_action"] = "supply";
        ((JObject)userProf["schedule"]!["custom_shop"]!)["heal_reserve"] = 50;

        var initial = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        // 只选默认勾选的新增项 + 显式多勾一个 shop（不勾 schedule、不勾乱序的 priority_cards）
        var chosen = new HashSet<string>(initial.DefaultSelectedKeys, StringComparer.Ordinal)
        {
            HifDefaultStrategyDiff.KeyShop
        };

        var applied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", chosen);
        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");

        // 所有选中的键都已消失
        foreach (var key in chosen)
            Assert.DoesNotContain(next.Entries, e => e.Key == key);

        // 未勾选的 Modified 项依然保留在 diff 中且用户原值未动
        Assert.Contains(next.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule && e.Kind == HifDefaultDiffKind.Modified);
        Assert.Equal("supply", (string?)applied["professions"]!["集中"]!["schedule"]!["day3_action"]);
        Assert.Equal(120, (int)applied["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"]!);
    }

    [Fact]
    public void ApplySelected_PartialReorderSelection_ConvergesMonotonicallyWithoutIntroducingNewDiffs()
    {
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(10, 20, 30, 40, 50);

        var userDoc = CreateBlankStrategyV2();
        // 含用户自定义卡 901/902 与乱序默认卡 [901, 50, 20, 40, 902, 10]（缺 30；LIS=[20,40]，乱序={50,10}）
        userDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(901, 50, 20, 40, 902, 10);

        var d1 = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.Equal(
            ["priority_cards:10", "priority_cards:30", "priority_cards:50"],
            d1.Entries.Select(e => e.Key).OrderBy(k => k, StringComparer.Ordinal).ToList());
        Assert.Equal(HifDefaultDiffKind.Added, d1.Entries.Single(e => e.Key == "priority_cards:30").Kind);
        Assert.Equal(HifDefaultDiffKind.Modified, d1.Entries.Single(e => e.Key == "priority_cards:10").Kind);
        Assert.Equal(HifDefaultDiffKind.Modified, d1.Entries.Single(e => e.Key == "priority_cards:50").Kind);

        // 仅应用新增项 30
        var step1 = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:30" });
        var d2 = HifDefaultStrategyDiff.BuildDiff(step1, defaultDoc, "集中");
        Assert.Equal(
            ["priority_cards:10", "priority_cards:50"],
            d2.Entries.Select(e => e.Key).OrderBy(k => k, StringComparer.Ordinal).ToList());

        // 再仅应用 50
        var step2 = HifDefaultStrategyDiff.ApplySelected(
            step1, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:50" });
        var d3 = HifDefaultStrategyDiff.BuildDiff(step2, defaultDoc, "集中");
        Assert.Single(d3.Entries, e => e.Key == "priority_cards:10");

        // 最后应用 10
        var step3 = HifDefaultStrategyDiff.ApplySelected(
            step2, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:10" });
        var d4 = HifDefaultStrategyDiff.BuildDiff(step3, defaultDoc, "集中");
        Assert.False(d4.HasChanges);

        var finalIds = ((JArray)step3["professions"]!["集中"]!["battle"]!["priority_card_ids"]!).Select(t => (int)t!).ToList();
        Assert.Contains(901, finalIds);
        Assert.Contains(902, finalIds);
        Assert.Equal([10, 20, 30, 40, 50], finalIds.Where(id => id is 10 or 20 or 30 or 40 or 50).ToList());
    }

    [Fact]
    public void BuildDiffAndApplySelected_ArePureAndStrictlyIdempotent()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(9001, 816, 9002);

        var userSnapshot = userDoc.ToString();
        var defaultSnapshot = defaultDoc.ToString();

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.Equal(userSnapshot, userDoc.ToString());
        Assert.Equal(defaultSnapshot, defaultDoc.ToString());

        var keys = new HashSet<string>(report.DefaultSelectedKeys, StringComparer.Ordinal)
        {
            "priority_cards:816", // 已在正确相对位置，应严格幂等不动其与 9001/9002 的相对位置
            "unknown_nonexistent:999"
        };

        var once = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", keys);
        var twice = HifDefaultStrategyDiff.ApplySelected(once, defaultDoc, "集中", keys);

        // 原输入零修改
        Assert.Equal(userSnapshot, userDoc.ToString());
        Assert.Equal(defaultSnapshot, defaultDoc.ToString());
        // 重复合入完全幂等
        Assert.True(JToken.DeepEquals(once, twice));
    }

    [Fact]
    public void PlaySequence_SameSourceCardDifferentId_IsDetectedAsModifiedAndReplacesWithoutDuplicateSource()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        // 用户通过面板新建了同起始卡 163 但不同随机 id 的编排
        userDoc["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            new JObject
            {
                ["id"] = "seq_163_user99",
                ["name"] = "用户魔改国民衔接",
                ["source_card_id"] = 163,
                ["target_card_ids"] = new JArray(818),
                ["wait_turns"] = 2,
                ["wait_after_success"] = false,
                ["target_policy"] = "normal",
                ["steps"] = new JArray(
                    new JObject { ["kind"] = "card", ["card_id"] = 163 },
                    new JObject { ["kind"] = "card", ["card_id"] = 818 }),
                ["drinks"] = new JObject
                {
                    ["before"] = new JArray(),
                    ["after"] = new JArray(),
                    ["waiting"] = new JArray(),
                    ["targets"] = new JObject
                    {
                        ["818"] = new JObject { ["before"] = new JArray(), ["after"] = new JArray() }
                    }
                },
                ["conditions"] = new JArray()
            });

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var seqEntry = Assert.Single(report.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        // 同起始卡必须识别为 Modified（默认不勾选），防止盲目新增导致重复起始卡非法 Schema
        Assert.Equal(HifDefaultDiffKind.Modified, seqEntry.Kind);
        Assert.False(seqEntry.DefaultSelected);

        // 用户显式勾选后，旧条目被替换而非并存，起始卡唯一性保持合法
        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { seqEntry.Key });
        var seqs = ((JArray)applied["professions"]!["集中"]!["battle"]!["play_sequences"]!).OfType<JObject>().ToList();
        Assert.Single(seqs);
        Assert.Equal("seq_kokuminteki_kyakkou", (string?)seqs[0]["id"]);
        Assert.Equal(163, (int)seqs[0]["source_card_id"]!);

        var after = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(after.Entries, e => e.Key == seqEntry.Key);
    }

    [Fact]
    public void ScheduleAndShop_AreIndependentDuringSelectiveApply()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var userSched = (JObject)userDoc["professions"]!["集中"]!["schedule"]!;
        userSched["day3_action"] = "rest";
        userSched["rest_days"] = new JArray(3, 6);
        ((JObject)userSched["custom_shop"]!)["heal_reserve"] = 77;

        // 仅应用 schedule：custom_shop.heal_reserve 保持 77
        var onlySched = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule });
        Assert.Equal("go_out", (string?)onlySched["professions"]!["集中"]!["schedule"]!["day3_action"]);
        Assert.Equal(77, (int)onlySched["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"]!);

        // 仅应用 shop：day3_action 保持 rest
        var onlyShop = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeyShop });
        Assert.Equal("rest", (string?)onlyShop["professions"]!["集中"]!["schedule"]!["day3_action"]);
        Assert.Equal(120, (int)onlyShop["professions"]!["集中"]!["schedule"]!["custom_shop"]!["heal_reserve"]!);
    }

    [Fact]
    public void DrinkSettings_FollowDefaultSync_AndRuleIdCollisionSafety()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        defaultDoc["professions"]!["集中"]!["drinks"]!["default_timing"] = new JObject
        {
            ["mode"] = "remaining_turn",
            ["turn"] = 5
        };

        var userDoc = CreateBlankStrategyV2();
        var userDrinks = (JObject)userDoc["professions"]!["集中"]!["drinks"]!;
        // 另一个用户自建饮料占用了 "dr_22"，验证合入 22 号饮料规则时不制造重复 id 且可收敛
        userDrinks["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_22",
                ["drink_id"] = 99,
                ["trigger"] = "remaining_turn",
                ["turn"] = 4,
                ["follow_default"] = true,
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc,
            defaultDoc,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { "drink_rules:22", HifDefaultStrategyDiff.KeyDrinkSettings });

        var rules = ((JArray)applied["professions"]!["集中"]!["drinks"]!["battle_rules"]!).OfType<JObject>().ToList();
        Assert.Equal(2, rules.Count);
        // 规则 ID 全局唯一
        Assert.Equal(2, rules.Select(r => (string?)r["id"]).Distinct(StringComparer.Ordinal).Count());
        // follow_default 规则跟随 default_timing 同步到 turn=5
        var userRule99 = Assert.Single(rules, r => (int)r["drink_id"]! == 99);
        Assert.Equal(5, (int)userRule99["turn"]!);

        // 再次比对：drink_rules:22 与 drink_settings 均已收敛为无差异
        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key is "drink_rules:22" or HifDefaultStrategyDiff.KeyDrinkSettings);
    }

    [Fact]
    public void RealDefaultStrategyV2_RoundTripVerification()
    {
        var realDefault = LoadRealDefaultStrategy();

        // 1. 自身比对自身：6 个职业全部无差异
        foreach (var prof in AllProfessions)
        {
            var selfReport = HifDefaultStrategyDiff.BuildDiff(realDefault, realDefault, prof);
            Assert.False(selfReport.HasChanges);
            Assert.Equal(prof != "集中", selfReport.IsDefaultEmpty);
        }

        // 2. 空白用户配置 vs 真实内置默认（集中）
        var blankUser = CreateBlankStrategyV2();
        var report = HifDefaultStrategyDiff.BuildDiff(blankUser, realDefault, "集中");
        Assert.False(report.IsDefaultEmpty);
        Assert.True(report.HasChanges);

        // 真实集中默认含：13 张优先卡、1 条卡规则、1 条出牌编排、1 张优先获卡、1 张授业换出卡、6 瓶饮料规则（全为 Added），
        // 以及 unknown_priority 11.0 vs 13.0（battle_settings 为 Modified，默认不勾）
        Assert.Equal(13, report.Entries.Count(e => e.Key.StartsWith("priority_cards:", StringComparison.Ordinal)));
        Assert.Single(report.Entries, e => e.Key == "card_rules:163");
        Assert.Single(report.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        Assert.Single(report.Entries, e => e.Key == "target_cards:111");
        Assert.Single(report.Entries, e => e.Key == "swap_out_cards:667");
        Assert.Equal(6, report.Entries.Count(e => e.Key.StartsWith("drink_rules:", StringComparison.Ordinal)));
        var battleSettings = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
        Assert.Equal(HifDefaultDiffKind.Modified, battleSettings.Kind);
        Assert.False(battleSettings.DefaultSelected);
        Assert.Equal(23, report.AddedCount);
        Assert.Equal(1, report.ModifiedCount);

        // 3. 仅合入默认勾选（全部 Added）：新增项全部消失，仅余未勾选的 battle_settings
        var appliedAddedOnly = HifDefaultStrategyDiff.ApplySelected(blankUser, realDefault, "集中", report.DefaultSelectedKeys);
        var afterAdded = HifDefaultStrategyDiff.BuildDiff(appliedAddedOnly, realDefault, "集中");
        var remaining = Assert.Single(afterAdded.Entries);
        Assert.Equal(HifDefaultStrategyDiff.KeyBattleSettings, remaining.Key);
        Assert.Equal(11.0, (double)appliedAddedOnly["professions"]!["集中"]!["battle"]!["unknown_priority"]!);

        // 4. 再合入 battle_settings：完全与真实内置默认一致，且满足 Schema v2 结构不变量
        var appliedAll = HifDefaultStrategyDiff.ApplySelected(
            appliedAddedOnly,
            realDefault,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeyBattleSettings });
        var finalReport = HifDefaultStrategyDiff.BuildDiff(appliedAll, realDefault, "集中");
        Assert.False(finalReport.HasChanges);
        Assert.True(JToken.DeepEquals(realDefault, appliedAll));
    }

    [Fact]
    public void BuildDiff_NumericTypeTolerance_TreatsInt13AndDouble13Point0AsEqual()
    {
        var defaultDoc = LoadRealDefaultStrategy();
        var userDoc = (JObject)defaultDoc.DeepClone();
        userDoc["professions"]!["集中"]!["battle"]!["unknown_priority"] = 13; // JTokenType.Integer vs Float 13.0

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.False(report.HasChanges);
    }

    [Fact]
    public void SwapOutOptionsAndCustomCards_DiffAndSelectiveApplyPreserveUnselectedItems()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var userAcq = (JObject)userDoc["professions"]!["集中"]!["acquisition"]!;
        userAcq["swap_out_card_ids"] = new JArray(667, 9999);
        userAcq["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["prefer_uncustomized"] = false, ["allow_customized"] = true },
            ["9999"] = new JObject { ["prefer_uncustomized"] = true }
        };
        userAcq["customizations"] = new JArray(
            new JObject { ["card_id"] = 762, ["options"] = new JObject { ["101"] = 1 }, ["protect_from_swap_out"] = false },
            new JObject { ["card_id"] = 8888, ["options"] = new JObject { ["202"] = 1 }, ["protect_from_swap_out"] = true });

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var swap667 = Assert.Single(report.Entries, e => e.Key == "swap_out_cards:667");
        Assert.Equal(HifDefaultDiffKind.Modified, swap667.Kind);
        Assert.False(swap667.DefaultSelected);

        var swap668 = Assert.Single(report.Entries, e => e.Key == "swap_out_cards:668");
        Assert.Equal(HifDefaultDiffKind.Added, swap668.Kind);
        Assert.True(swap668.DefaultSelected);

        var custom762 = Assert.Single(report.Entries, e => e.Key == "custom_cards:762");
        Assert.Equal(HifDefaultDiffKind.Modified, custom762.Kind);
        Assert.False(custom762.DefaultSelected);
        Assert.Equal(HifDefaultStrategyDiff.SectionCustomCards, custom762.Section);

        // 仅勾选 667 与 762：667 选项与 762 定制同步，用户 9999 与 8888 完整保留
        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc,
            defaultDoc,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { "swap_out_cards:667", "custom_cards:762" });

        var appliedAcq = (JObject)applied["professions"]!["集中"]!["acquisition"]!;
        Assert.True((bool)appliedAcq["swap_out_options"]!["667"]!["prefer_uncustomized"]!);
        Assert.NotNull(appliedAcq["swap_out_options"]!["9999"]);
        Assert.Contains(9999, ((JArray)appliedAcq["swap_out_card_ids"]!).Select(t => (int)t!));
        Assert.DoesNotContain(668, ((JArray)appliedAcq["swap_out_card_ids"]!).Select(t => (int)t!));

        var custs = ((JArray)appliedAcq["customizations"]!).OfType<JObject>().ToList();
        Assert.Equal(2, custs.Count);
        Assert.Equal(2, (int)custs.Single(c => (int)c["card_id"]! == 762)["options"]!["101"]!);
        Assert.Contains(custs, c => (int)c["card_id"]! == 8888);

        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key is "swap_out_cards:667" or "custom_cards:762");
        Assert.Contains(next.Entries, e => e.Key == "swap_out_cards:668");
    }

    [Fact]
    public void DrinkRules_DisabledAndKeepMismatch_DetectedAsModifiedAndRestoredOnApply()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = CreateBlankStrategyV2();
        var userDrinks = (JObject)userDoc["professions"]!["集中"]!["drinks"]!;
        // 默认 19 是禁用，用户把 19 放入 preferred 且未禁用；同时用户保留独有饮料 77
        userDrinks["preferred_drink_ids"] = new JArray(77, 19);
        userDrinks["disabled_drink_ids"] = new JArray(88);

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var drink19 = Assert.Single(report.Entries, e => e.Key == "drink_rules:19");
        Assert.Equal(HifDefaultDiffKind.Modified, drink19.Kind);
        Assert.False(drink19.DefaultSelected);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:19" });
        var appliedDrinks = (JObject)applied["professions"]!["集中"]!["drinks"]!;
        var pref = ((JArray)appliedDrinks["preferred_drink_ids"]!).Select(t => (int)t!).ToList();
        var disabled = ((JArray)appliedDrinks["disabled_drink_ids"]!).Select(t => (int)t!).ToList();
        Assert.DoesNotContain(19, pref);
        Assert.Contains(77, pref);
        Assert.Contains(19, disabled);
        Assert.Contains(88, disabled);

        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key == "drink_rules:19");
    }

    [Fact]
    public void PartialCuratedFutureProfession_OnlyDiffsCustomizedSectionAndPreservesUserCards()
    {
        // 假设未来版本为「好调」仅提供了定制日程，未提供出牌列表
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["好调"]!["schedule"]!["day3_action"] = "go_out";
        defaultDoc["professions"]!["好调"]!["schedule"]!["rest_days"] = new JArray(6);

        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["好调"]!["battle"]!["priority_card_ids"] = new JArray(501, 502);

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "好调");
        Assert.False(report.IsDefaultEmpty);
        var entry = Assert.Single(report.Entries);
        Assert.Equal(HifDefaultStrategyDiff.KeySchedule, entry.Key);
        Assert.Equal(HifDefaultDiffKind.Modified, entry.Kind);
        Assert.False(entry.DefaultSelected);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "好调", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule });
        Assert.Equal("go_out", (string?)applied["professions"]!["好调"]!["schedule"]!["day3_action"]);
        Assert.Equal([501, 502], ((JArray)applied["professions"]!["好调"]!["battle"]!["priority_card_ids"]!).Select(t => (int)t!).ToList());
    }

    [Fact]
    public void MissingResolvers_FallbackToHashIdLabels_AndMissingUserProfessionCreatesValidV2Structure()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var sparseUserDoc = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject()
        };

        var report = HifDefaultStrategyDiff.BuildDiff(sparseUserDoc, defaultDoc, "集中");
        Assert.Contains(report.Entries, e => e.Key == "priority_cards:816" && e.DisplayName == "#816");
        Assert.Contains(report.Entries, e => e.Key == "drink_rules:22" && e.DisplayName == "#22");

        var applied = HifDefaultStrategyDiff.ApplySelected(
            sparseUserDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:816" });

        var prof = Assert.IsType<JObject>(applied["professions"]!["集中"]);
        Assert.NotNull(prof["schedule"]);
        Assert.NotNull(prof["battle"]);
        Assert.NotNull(prof["acquisition"]);
        Assert.NotNull(prof["drinks"]);
        Assert.Equal([816], ((JArray)prof["battle"]!["priority_card_ids"]!).Select(t => (int)t!).ToList());

        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key == "priority_cards:816");
    }

    private static JObject MakeSequence(string id, int sourceCardId, params int[] targetCardIds)
    {
        var steps = new JArray { new JObject { ["kind"] = "card", ["card_id"] = sourceCardId } };
        var perTargets = new JObject();
        foreach (var tid in targetCardIds)
        {
            steps.Add(new JObject { ["kind"] = "card", ["card_id"] = tid });
            perTargets[tid.ToString()] = new JObject { ["before"] = new JArray(), ["after"] = new JArray() };
        }
        return new JObject
        {
            ["id"] = id,
            ["name"] = $"#{sourceCardId} -> {string.Join("/", targetCardIds.Select(t => $"#{t}"))}",
            ["source_card_id"] = sourceCardId,
            ["target_card_ids"] = new JArray(targetCardIds),
            ["wait_turns"] = 2,
            ["wait_after_success"] = false,
            ["target_policy"] = "normal",
            ["steps"] = steps,
            ["drinks"] = new JObject
            {
                ["before"] = new JArray(),
                ["after"] = new JArray(),
                ["waiting"] = new JArray(),
                ["targets"] = perTargets
            },
            ["conditions"] = new JArray()
        };
    }

    [Fact]
    public void PlaySequence_TwoNodeCycleWithUserSequence_DisablesDefaultSelectAndRejectsExplicitApply()
    {
        var defaultDoc = BuildRichDefaultDoc("集中"); // 含 163 -> 762
        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            MakeSequence("seq_user_reverse", 762, 163));

        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc, defaultDoc, "集中", cardNameResolver: id => $"卡{id}");
        var seqEntry = Assert.Single(report.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        Assert.Equal(HifDefaultDiffKind.Added, seqEntry.Kind);
        Assert.False(seqEntry.DefaultSelected);
        Assert.Contains("循环冲突", seqEntry.UserSummary);
        Assert.Contains("卡762", seqEntry.UserSummary);
        Assert.DoesNotContain(seqEntry.Key, report.DefaultSelectedKeys);

        // 一键合入默认勾选不会触发循环冲突，且保留用户自建编排
        var safeApplied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", report.DefaultSelectedKeys);
        var safeSeqs = ((JArray)safeApplied["professions"]!["集中"]!["battle"]!["play_sequences"]!).OfType<JObject>().ToList();
        Assert.Single(safeSeqs);
        Assert.Equal("seq_user_reverse", (string?)safeSeqs[0]["id"]);

        // 显式强制勾选成环项时抛中文 InvalidOperationException，不污染输入文档
        var snapshot = userDoc.ToString();
        var ex = Assert.Throws<InvalidOperationException>(() => HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { seqEntry.Key }));
        Assert.Contains("循环编排", ex.Message);
        Assert.Equal(snapshot, userDoc.ToString());
    }

    [Fact]
    public void PlaySequence_ThreeNodeCycle_BothUserChainAndMultiDefaultSelection_PreventedSafely()
    {
        // 场景 A：用户已有 762 -> 818 与 818 -> 163，默认含 163 -> 762（构成三元环）
        var defaultA = CreateBlankStrategyV2();
        defaultA["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            MakeSequence("seq_163_762", 163, 762));
        var userA = CreateBlankStrategyV2();
        userA["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            MakeSequence("seq_u_762_818", 762, 818),
            MakeSequence("seq_u_818_163", 818, 163));

        var reportA = HifDefaultStrategyDiff.BuildDiff(userA, defaultA, "集中");
        var entryA = Assert.Single(reportA.Entries, e => e.Key == "play_sequences:seq_163_762");
        Assert.False(entryA.DefaultSelected);
        Assert.Contains("循环冲突", entryA.UserSummary);
        Assert.Throws<InvalidOperationException>(() => HifDefaultStrategyDiff.ApplySelected(
            userA, defaultA, "集中", new HashSet<string>(StringComparer.Ordinal) { entryA.Key }));

        // 场景 B：用户已有 818 -> 163，默认同时含 163 -> 762 与 762 -> 818（单独均无环，合并成三元环）
        var defaultB = CreateBlankStrategyV2();
        defaultB["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            MakeSequence("seq_def_1", 163, 762),
            MakeSequence("seq_def_2", 762, 818));
        var userB = CreateBlankStrategyV2();
        userB["professions"]!["集中"]!["battle"]!["play_sequences"] = new JArray(
            MakeSequence("seq_u_818_163", 818, 163));

        var reportB = HifDefaultStrategyDiff.BuildDiff(userB, defaultB, "集中");
        var def1 = Assert.Single(reportB.Entries, e => e.Key == "play_sequences:seq_def_1");
        var def2 = Assert.Single(reportB.Entries, e => e.Key == "play_sequences:seq_def_2");
        Assert.True(def1.DefaultSelected);
        Assert.False(def2.DefaultSelected);
        Assert.Contains("循环冲突", def2.UserSummary);

        // 应用默认勾选安全通过（只合入 def1）
        var safeB = HifDefaultStrategyDiff.ApplySelected(userB, defaultB, "集中", reportB.DefaultSelectedKeys);
        Assert.Equal(2, ((JArray)safeB["professions"]!["集中"]!["battle"]!["play_sequences"]!).Count);

        // 同时强选 def1 + def2 抛出循环引用异常
        Assert.Throws<InvalidOperationException>(() => HifDefaultStrategyDiff.ApplySelected(
            userB,
            defaultB,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { def1.Key, def2.Key }));
    }

    [Fact]
    public void ScheduleAndShop_KeyScopedMerge_PreservesUserOptionalKeysAndSyncsRestDays()
    {
        // 部分内置默认仅声明 day3_action 与 custom_shop.heal_reserve（未显式声明 rest_days）
        var defaultDoc = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject
            {
                ["集中"] = new JObject
                {
                    ["schedule"] = new JObject
                    {
                        ["day3_action"] = "go_out",
                        ["custom_shop"] = new JObject
                        {
                            ["heal_reserve"] = 180
                        }
                    }
                }
            }
        };

        var userDoc = CreateBlankStrategyV2();
        var userSched = (JObject)userDoc["professions"]!["集中"]!["schedule"]!;
        userSched["day3_action"] = "rest";
        userSched["day6_action"] = "rest";
        userSched["rest_days"] = new JArray(3, 6);
        userSched["legacy_custom_flag"] = true;
        var userShop = (JObject)userSched["custom_shop"]!;
        userShop["heal_reserve"] = 60;
        userShop["drink_reserve"] = 90;
        userShop["legacy_shop_note"] = "keep_me";

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.Equal(2, report.Entries.Count);
        Assert.Contains(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule && e.Kind == HifDefaultDiffKind.Modified && !e.DefaultSelected);
        Assert.Contains(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyShop && e.Kind == HifDefaultDiffKind.Modified && !e.DefaultSelected);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc,
            defaultDoc,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule, HifDefaultStrategyDiff.KeyShop });

        var mergedSched = (JObject)applied["professions"]!["集中"]!["schedule"]!;
        Assert.Equal("go_out", (string?)mergedSched["day3_action"]);
        // 未在默认中声明的 rest_days 按 Schema v2 同步移除第 3 天、保留第 6 天
        Assert.Equal([6], ((JArray)mergedSched["rest_days"]!).Select(t => (int)t!).ToList());
        // 用户可选/历史键与其他未涉及键全部保留
        Assert.True((bool)mergedSched["legacy_custom_flag"]!);
        Assert.Equal("rest", (string?)mergedSched["day6_action"]);

        var mergedShop = (JObject)mergedSched["custom_shop"]!;
        Assert.Equal(180, (int)mergedShop["heal_reserve"]!);
        Assert.Equal(90, (int)mergedShop["drink_reserve"]!);
        Assert.Equal("keep_me", (string?)mergedShop["legacy_shop_note"]);

        // 再次比对：即便用户保留了历史额外键，依然无差异
        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.False(next.HasChanges);
    }

    [Fact]
    public void ApplyDrinks_FollowDefaultRuleWithoutDrinkSettings_SyncsToUserDefaultTimingAndConverges()
    {
        var defaultDoc = CreateBlankStrategyV2();
        var defDrinks = (JObject)defaultDoc["professions"]!["集中"]!["drinks"]!;
        defDrinks["preferred_drink_ids"] = new JArray(12);
        defDrinks["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 4 };
        defDrinks["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_12",
                ["drink_id"] = 12,
                ["trigger"] = "remaining_turn",
                ["turn"] = 4,
                ["follow_default"] = true,
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });

        var userDoc = CreateBlankStrategyV2();
        var userDrinks = (JObject)userDoc["professions"]!["集中"]!["drinks"]!;
        userDrinks["default_timing"] = new JObject { ["mode"] = "remaining_turn", ["turn"] = 2 };

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.Contains(report.Entries, e => e.Key == "drink_rules:12" && e.DefaultSelected);
        Assert.Contains(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyDrinkSettings && !e.DefaultSelected);

        // 仅勾选 drink_rules:12（不勾 drink_settings）
        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:12" });

        var rule12 = Assert.Single(
            ((JArray)applied["professions"]!["集中"]!["drinks"]!["battle_rules"]!).OfType<JObject>(),
            r => (int)r["drink_id"]! == 12);
        Assert.True((bool)rule12["follow_default"]!);
        Assert.Equal("remaining_turn", (string?)rule12["trigger"]);
        // 已立即同步到用户当前的 default_timing.turn = 2，避免内存态冲突
        Assert.Equal(2, (int)rule12["turn"]!);

        // 再次比对：drink_rules:12 已收敛无差异，仅余未勾选的 drink_settings
        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key == "drink_rules:12");
        Assert.Single(next.Entries, e => e.Key == HifDefaultStrategyDiff.KeyDrinkSettings);
    }

    [Fact]
    public void DrinkLimits_AddedModifiedApplyAndPreserveCustomLimits()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var defDrinks = (JObject)defaultDoc["professions"]!["集中"]!["drinks"]!;
        // 22 在既有饮料名单内，28 仅出现在 drink_limits（验证 CollectDefaultDrinkIds 纳入）
        defDrinks["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 2, ["pre_battle2_max"] = 1 },
            ["28"] = new JObject { ["pre_battle2_max"] = 0 }
        };

        var userDoc = CreateBlankStrategyV2();
        var userDrinks = (JObject)userDoc["professions"]!["集中"]!["drinks"]!;
        userDrinks["preferred_drink_ids"] = new JArray(22);
        userDrinks["keep_drink_ids"] = new JArray(22);
        userDrinks["shop_buy_drink_ids"] = new JArray(22);
        userDrinks["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_22",
                ["drink_id"] = 22,
                ["trigger"] = "combo_only",
                ["conditions"] = new JArray(),
                ["retrieve_card_ids"] = new JArray()
            });
        // 用户 22 已有不同持有上限，且有独有饮料 99 的持有上限
        userDrinks["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 1 },
            ["99"] = new JObject { ["max"] = 3 }
        };

        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc, defaultDoc, "集中", drinkNameResolver: id => $"饮{id}");

        var mod22 = Assert.Single(report.Entries, e => e.Key == "drink_rules:22");
        Assert.Equal(HifDefaultDiffKind.Modified, mod22.Kind);
        Assert.False(mod22.DefaultSelected);
        Assert.Contains("持有≤1", mod22.UserSummary);
        Assert.Contains("持有≤2", mod22.DefaultSummary);
        Assert.Contains("本战 2 前≤1", mod22.DefaultSummary);

        var add28 = Assert.Single(report.Entries, e => e.Key == "drink_rules:28");
        Assert.Equal(HifDefaultDiffKind.Added, add28.Kind);
        Assert.True(add28.DefaultSelected);
        Assert.Equal("饮28", add28.DisplayName);
        Assert.Contains("本战 2 前≤0", add28.DefaultSummary);

        // 先仅合入默认勾选（28 新增，不含 22 修改）
        var appliedAdded = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:28" });
        var limitsAfterAdded = Assert.IsType<JObject>(appliedAdded["professions"]!["集中"]!["drinks"]!["drink_limits"]);
        Assert.Equal(1, (int)limitsAfterAdded["22"]!["max"]!);
        Assert.Null(limitsAfterAdded["22"]!["pre_battle2_max"]);
        Assert.Equal(0, (int)limitsAfterAdded["28"]!["pre_battle2_max"]!);
        Assert.Equal(3, (int)limitsAfterAdded["99"]!["max"]!);

        // 再合入 22 修改：22 同步为默认上限、99 保留、下次比对 22 与 28 均收敛
        var appliedBoth = HifDefaultStrategyDiff.ApplySelected(
            appliedAdded, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:22" });
        var limitsAfterBoth = Assert.IsType<JObject>(appliedBoth["professions"]!["集中"]!["drinks"]!["drink_limits"]);
        Assert.Equal(2, (int)limitsAfterBoth["22"]!["max"]!);
        Assert.Equal(1, (int)limitsAfterBoth["22"]!["pre_battle2_max"]!);
        Assert.Equal(0, (int)limitsAfterBoth["28"]!["pre_battle2_max"]!);
        Assert.Equal(3, (int)limitsAfterBoth["99"]!["max"]!);

        var next = HifDefaultStrategyDiff.BuildDiff(appliedBoth, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key is "drink_rules:22" or "drink_rules:28");
    }

    [Fact]
    public void DrinkLimits_ClearRemovesEmptyContainerAndPreservesOtherUserLimits()
    {
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["drinks"]!["preferred_drink_ids"] = new JArray(22);

        // 场景 A：用户仅有 22 的持有上限，合入默认后清空并删除 drink_limits 键
        var userOnly22 = CreateBlankStrategyV2();
        userOnly22["professions"]!["集中"]!["drinks"]!["preferred_drink_ids"] = new JArray(22);
        userOnly22["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 2 }
        };

        var r1 = HifDefaultStrategyDiff.BuildDiff(userOnly22, defaultDoc, "集中");
        var e22 = Assert.Single(r1.Entries, e => e.Key == "drink_rules:22");
        Assert.Equal(HifDefaultDiffKind.Modified, e22.Kind);
        Assert.False(e22.DefaultSelected);
        Assert.Contains("持有≤2", e22.UserSummary);

        var applied1 = HifDefaultStrategyDiff.ApplySelected(
            userOnly22, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:22" });
        Assert.Null(applied1["professions"]!["集中"]!["drinks"]!["drink_limits"]);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(applied1, defaultDoc, "集中").HasChanges);

        // 场景 B：用户同时有 22 与独有 99 的持有上限，合入 22 后仅删 22 并保留 99
        var userWithCustom = (JObject)userOnly22.DeepClone();
        ((JObject)userWithCustom["professions"]!["集中"]!["drinks"]!["drink_limits"]!)["99"] = new JObject { ["pre_battle2_max"] = 1 };
        var applied2 = HifDefaultStrategyDiff.ApplySelected(
            userWithCustom, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "drink_rules:22" });
        var remainingLimits = Assert.IsType<JObject>(applied2["professions"]!["集中"]!["drinks"]!["drink_limits"]);
        Assert.Null(remainingLimits["22"]);
        Assert.Equal(1, (int)remainingLimits["99"]!["pre_battle2_max"]!);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(applied2, defaultDoc, "集中").HasChanges);
    }

    [Fact]
    public void DrinkLimits_NormalizationEquivalenceAndBlankProfessionCompatibility()
    {
        // 1. 缺省 / 空对象 / null 子字段在比对中视为等价
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 2 }
        };
        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["集中"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = 2, ["pre_battle2_max"] = JValue.CreateNull() },
            ["12"] = new JObject()
        };
        Assert.False(HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中").HasChanges);

        // 2. 空白职业含空 drink_limits: {} 或仅含 null 子字段时仍视为空白默认职业
        var blankDefaultWithEmptyLimits = CreateBlankStrategyV2();
        blankDefaultWithEmptyLimits["professions"]!["好调"]!["drinks"]!["drink_limits"] = new JObject();
        Assert.True(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)blankDefaultWithEmptyLimits["professions"]!["好调"]!, "好调"));
        var blankReport = HifDefaultStrategyDiff.BuildDiff(userDoc, blankDefaultWithEmptyLimits, "好调");
        Assert.True(blankReport.IsDefaultEmpty);
        Assert.False(blankReport.HasChanges);

        blankDefaultWithEmptyLimits["professions"]!["好调"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["22"] = new JObject { ["max"] = JValue.CreateNull() }
        };
        Assert.True(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)blankDefaultWithEmptyLimits["professions"]!["好调"]!, "好调"));

        // 3. 空白职业仅配置一条有效 drink_limits 时不再视为空白，正常检出 Added
        var limitOnlyDefault = CreateBlankStrategyV2();
        limitOnlyDefault["professions"]!["好调"]!["drinks"]!["drink_limits"] = new JObject
        {
            ["28"] = new JObject { ["pre_battle2_max"] = 0 }
        };
        var limitOnlyReport = HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), limitOnlyDefault, "好调");
        Assert.False(limitOnlyReport.IsDefaultEmpty);
        var only28 = Assert.Single(limitOnlyReport.Entries, e => e.Key == "drink_rules:28");
        Assert.Equal(HifDefaultDiffKind.Added, only28.Kind);
        Assert.True(only28.DefaultSelected);
    }

    [Fact]
    public void ScheduleOptionalRevertFlags_DefaultFalseVsUserOmitted_NoFalseModifiedAndCleanApply()
    {
        // 1. default 显式 false vs user 缺省：视为等价，不误报 Modified
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = (JObject)defaultDoc.DeepClone();
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = false;
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_change"] = false;

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        Assert.False(report.HasChanges);
        Assert.Empty(report.Entries);

        // 2. 其他日程键不同且 default 含显式 false 时，仅报其他键差异且合入后不写回 false 键
        userDoc["professions"]!["集中"]!["schedule"]!["day3_action"] = "rest";
        userDoc["professions"]!["集中"]!["schedule"]!["rest_days"] = new JArray(3, 6);
        var diff = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var schedEntry = Assert.Single(diff.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal(HifDefaultDiffKind.Modified, schedEntry.Kind);
        Assert.DoesNotContain("随机强化事件自动撤回", schedEntry.UserSummary);
        Assert.DoesNotContain("随机换卡事件自动撤回", schedEntry.UserSummary);
        Assert.DoesNotContain("随机强化事件自动撤回", schedEntry.DefaultSummary);
        Assert.DoesNotContain("随机换卡事件自动撤回", schedEntry.DefaultSummary);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule });
        var appliedSched = (JObject)applied["professions"]!["集中"]!["schedule"]!;
        Assert.Equal("go_out", (string?)appliedSched["day3_action"]);
        Assert.Null(appliedSched["revert_random_upgrade"]);
        Assert.Null(appliedSched["revert_random_change"]);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中").HasChanges);
    }

    [Fact]
    public void ScheduleOptionalRevertFlags_DefaultTrueVsUserOmitted_ShowsOffToOnAndSelectiveApply()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = (JObject)defaultDoc.DeepClone();
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = true;
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_change"] = true;
        ((JObject)defaultDoc["professions"]!["集中"]!["schedule"]!["custom_shop"]!)["heal_reserve"] = 200;

        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var schedEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal(HifDefaultDiffKind.Modified, schedEntry.Kind);
        Assert.False(schedEntry.DefaultSelected);
        Assert.Contains("随机强化事件自动撤回=关", schedEntry.UserSummary);
        Assert.Contains("随机换卡事件自动撤回=关", schedEntry.UserSummary);
        Assert.DoesNotContain("未设置", schedEntry.UserSummary);
        Assert.Contains("随机强化事件自动撤回=开", schedEntry.DefaultSummary);
        Assert.Contains("随机换卡事件自动撤回=开", schedEntry.DefaultSummary);

        // 仅勾选 schedule，不勾 shop：两开关落盘为 true，custom_shop.heal_reserve 维持原值 120
        var appliedSchedOnly = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule });
        var appliedSched = (JObject)appliedSchedOnly["professions"]!["集中"]!["schedule"]!;
        Assert.True((bool)appliedSched["revert_random_upgrade"]!);
        Assert.True((bool)appliedSched["revert_random_change"]!);
        Assert.Equal(120, (int)appliedSched["custom_shop"]!["heal_reserve"]!);
        var afterSchedOnly = HifDefaultStrategyDiff.BuildDiff(appliedSchedOnly, defaultDoc, "集中");
        var remaining = Assert.Single(afterSchedOnly.Entries);
        Assert.Equal(HifDefaultStrategyDiff.KeyShop, remaining.Key);

        // 仅勾选 shop，不勾 schedule：两开关保持缺省
        var appliedShopOnly = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeyShop });
        var shopOnlySched = (JObject)appliedShopOnly["professions"]!["集中"]!["schedule"]!;
        Assert.Null(shopOnlySched["revert_random_upgrade"]);
        Assert.Null(shopOnlySched["revert_random_change"]);
        Assert.Equal(200, (int)shopOnlySched["custom_shop"]!["heal_reserve"]!);
    }

    [Fact]
    public void ScheduleOptionalRevertFlags_DefaultFalseVsUserTrue_NormalizesByRemovingKeyOnApply()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var userDoc = (JObject)defaultDoc.DeepClone();
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = false;
        defaultDoc["professions"]!["集中"]!["schedule"]!["revert_random_change"] = true;
        userDoc["professions"]!["集中"]!["schedule"]!["revert_random_upgrade"] = true;
        userDoc["professions"]!["集中"]!["schedule"]!["revert_random_change"] = false;

        var userSnapshot = userDoc.ToString();
        var report = HifDefaultStrategyDiff.BuildDiff(userDoc, defaultDoc, "集中");
        var schedEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal(HifDefaultDiffKind.Modified, schedEntry.Kind);
        Assert.False(schedEntry.DefaultSelected);
        Assert.Contains("随机强化事件自动撤回=开", schedEntry.UserSummary);
        Assert.Contains("随机换卡事件自动撤回=关", schedEntry.UserSummary);
        Assert.Contains("随机强化事件自动撤回=关", schedEntry.DefaultSummary);
        Assert.Contains("随机换卡事件自动撤回=开", schedEntry.DefaultSummary);

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeySchedule });
        var appliedSched = (JObject)applied["professions"]!["集中"]!["schedule"]!;
        // 合入 false 规范化移除键，合入 true 保留
        Assert.Null(appliedSched["revert_random_upgrade"]);
        Assert.True((bool)appliedSched["revert_random_change"]!);
        Assert.Equal(userSnapshot, userDoc.ToString());

        // 再次比对收敛无差异
        Assert.False(HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中").HasChanges);
    }

    [Fact]
    public void ScheduleOptionalRevertFlags_MatchesBlankSubset_ExplicitFalseIsBlankAndTrueIsNonBlank()
    {
        // 1. 空白职业含显式 false 时仍视为空白默认职业
        var blankWithFalse = CreateBlankStrategyV2();
        blankWithFalse["professions"]!["好调"]!["schedule"]!["revert_random_upgrade"] = false;
        blankWithFalse["professions"]!["好调"]!["schedule"]!["revert_random_change"] = false;
        Assert.True(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)blankWithFalse["professions"]!["好调"]!, "好调"));
        var blankReport = HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), blankWithFalse, "好调");
        Assert.True(blankReport.IsDefaultEmpty);
        Assert.False(blankReport.HasChanges);

        // 2. 仅开启 revert_random_upgrade = true 不再视为空白，正常检出 Modified（关 → 开）
        var upgradeOnlyDefault = CreateBlankStrategyV2();
        upgradeOnlyDefault["professions"]!["好调"]!["schedule"]!["revert_random_upgrade"] = true;
        Assert.False(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)upgradeOnlyDefault["professions"]!["好调"]!, "好调"));
        var upgradeReport = HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), upgradeOnlyDefault, "好调");
        Assert.False(upgradeReport.IsDefaultEmpty);
        var upgradeEntry = Assert.Single(upgradeReport.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal(HifDefaultDiffKind.Modified, upgradeEntry.Kind);
        Assert.Equal("随机强化事件自动撤回=关", upgradeEntry.UserSummary);
        Assert.Equal("随机强化事件自动撤回=开", upgradeEntry.DefaultSummary);

        // 3. 仅开启 revert_random_change = true 同样非空白
        var changeOnlyDefault = CreateBlankStrategyV2();
        changeOnlyDefault["professions"]!["好调"]!["schedule"]!["revert_random_change"] = true;
        Assert.False(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)changeOnlyDefault["professions"]!["好调"]!, "好调"));
        var changeReport = HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), changeOnlyDefault, "好调");
        var changeEntry = Assert.Single(changeReport.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Equal("随机换卡事件自动撤回=关", changeEntry.UserSummary);
        Assert.Equal("随机换卡事件自动撤回=开", changeEntry.DefaultSummary);

        // 4. 非 schedule 对象（如 battle）中出现的同名键不享受空白豁免
        var nonScheduleFalse = CreateBlankStrategyV2();
        nonScheduleFalse["professions"]!["好调"]!["battle"]!["revert_random_upgrade"] = false;
        Assert.False(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)nonScheduleFalse["professions"]!["好调"]!, "好调"));
    }

    [Fact]
    public void ScheduleOptionalRevertFlags_SummarizeScheduleCore_AppendsOnlyWhenEnabled()
    {
        var sparseUserDoc = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject()
        };

        string GetAddedScheduleSummary(bool? upgrade, bool? change)
        {
            var defaultDoc = BuildRichDefaultDoc("集中");
            var sch = (JObject)defaultDoc["professions"]!["集中"]!["schedule"]!;
            if (upgrade.HasValue) sch["revert_random_upgrade"] = upgrade.Value;
            if (change.HasValue) sch["revert_random_change"] = change.Value;
            var report = HifDefaultStrategyDiff.BuildDiff(sparseUserDoc, defaultDoc, "集中");
            var entry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
            Assert.Equal(HifDefaultDiffKind.Added, entry.Kind);
            return entry.DefaultSummary;
        }

        Assert.DoesNotContain("随机撤回", GetAddedScheduleSummary(null, null));
        Assert.DoesNotContain("随机撤回", GetAddedScheduleSummary(false, false));
        Assert.EndsWith("，随机撤回=强化", GetAddedScheduleSummary(true, null));
        Assert.EndsWith("，随机撤回=强化", GetAddedScheduleSummary(true, false));
        Assert.EndsWith("，随机撤回=换卡", GetAddedScheduleSummary(null, true));
        Assert.EndsWith("，随机撤回=换卡", GetAddedScheduleSummary(false, true));
        Assert.EndsWith("，随机撤回=强化/换卡", GetAddedScheduleSummary(true, true));

        // 稀疏用户 + 仅含显式 false 可选键的部分日程默认：不产生误报 Added
        var partialFalseDefault = new JObject
        {
            ["schema_version"] = 2,
            ["professions"] = new JObject
            {
                ["集中"] = new JObject
                {
                    ["battle"] = new JObject { ["priority_card_ids"] = new JArray(816) },
                    ["schedule"] = new JObject { ["revert_random_upgrade"] = false }
                }
            }
        };
        var partialReport = HifDefaultStrategyDiff.BuildDiff(sparseUserDoc, partialFalseDefault, "集中");
        Assert.DoesNotContain(partialReport.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
    }

    [Fact]
    public void PriorityValues_UserCustomValuesProtectedAndNewDefaultCardsIncremented()
    {
        var defaultDoc = BuildRichDefaultDoc("集中"); // priority_card_ids: [816, 762, 818, 117], 无自定义 priority_values
        var userDoc = CreateBlankStrategyV2();
        var userBattle = (JObject)userDoc["professions"]!["集中"]!["battle"]!;
        userBattle["priority_card_ids"] = new JArray(9001, 816, 9002);
        userBattle["priority_values"] = new JObject
        {
            ["9001"] = 0,
            ["816"] = 5.5,
            ["9002"] = 20.5,
            ["9999"] = 99 // 孤儿键，合入后应顺带清理
        };

        var userSnapshot = userDoc.ToString();
        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc, defaultDoc, "集中", cardNameResolver: id => $"卡{id}");

        // 816 相对顺位正确且内置无自定义数值，不误报 Modified；缺失卡 762/818/117 报 Added
        Assert.DoesNotContain(report.Entries, e => e.Key == "priority_cards:816");
        Assert.Equal(
            ["priority_cards:117", "priority_cards:762", "priority_cards:818"],
            report.Entries
                .Where(e => e.Key.StartsWith("priority_cards:", StringComparison.Ordinal))
                .Select(e => e.Key)
                .OrderBy(k => k, StringComparer.Ordinal)
                .ToList());

        var selected = new HashSet<string>(StringComparer.Ordinal)
        {
            "priority_cards:762",
            "priority_cards:818",
            "priority_cards:117"
        };
        var applied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", selected);
        Assert.Equal(userSnapshot, userDoc.ToString());

        var appliedBattle = (JObject)applied["professions"]!["集中"]!["battle"]!;
        var mergedIds = ((JArray)appliedBattle["priority_card_ids"]!).Select(t => (int)t!).ToList();
        Assert.Equal([9001, 816, 762, 818, 117, 9002], mergedIds);

        var pv = Assert.IsType<JObject>(appliedBattle["priority_values"]);
        // 既有用户自定义值严格不漂移；孤儿键清理；新增默认卡在 816(5.5) 与 9002(20.5) 间单调插值为 6/7/8，保存按值重排零倒序
        Assert.Null(pv["9999"]);
        Assert.Equal(JTokenType.Integer, pv["9001"]!.Type);
        Assert.Equal(0L, (long)pv["9001"]!);
        Assert.Equal(5.5, (double)pv["816"]!, 9);
        Assert.Equal(6L, (long)pv["762"]!);
        Assert.Equal(7L, (long)pv["818"]!);
        Assert.Equal(8L, (long)pv["117"]!);
        Assert.Equal(20.5, (double)pv["9002"]!, 9);

        // 模拟顶部保存（SortPriorityCardsByValues）：顺位与数值保持单调，完全不回滚
        HifStrategyV2Store.SortPriorityCardsByValues(appliedBattle);
        Assert.Equal([9001, 816, 762, 818, 117, 9002], ((JArray)appliedBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());

        // 收敛且严格幂等
        var next = HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中");
        Assert.DoesNotContain(next.Entries, e => e.Key.StartsWith("priority_cards:", StringComparison.Ordinal));
        var twice = HifDefaultStrategyDiff.ApplySelected(applied, defaultDoc, "集中", selected);
        Assert.True(JToken.DeepEquals(applied, twice));
    }

    [Fact]
    public void PriorityValues_FrontInsertAndReorder_MonotonicAfterSaveSortAndConverges()
    {
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816, 762);

        // 1a) Modified 后移：用户 [762(2), 816(5)] vs 内置 [816, 762]，BuildDiff 报 762 Modified -> 762 升至 6 (> 816=5)，保存不回滚且一步收敛
        var reorderUser = CreateBlankStrategyV2();
        var reorderBattle = (JObject)reorderUser["professions"]!["集中"]!["battle"]!;
        reorderBattle["priority_card_ids"] = new JArray(762, 816);
        reorderBattle["priority_values"] = new JObject { ["762"] = 2, ["816"] = 5 };

        var reorderReport = HifDefaultStrategyDiff.BuildDiff(reorderUser, defaultDoc, "集中");
        Assert.Contains(reorderReport.Entries, e => e.Key == "priority_cards:762" && e.Kind == HifDefaultDiffKind.Modified);

        var appliedReorder = HifDefaultStrategyDiff.ApplySelected(
            reorderUser, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:762" });
        var appliedReorderBattle = (JObject)appliedReorder["professions"]!["集中"]!["battle"]!;
        Assert.Equal([816, 762], ((JArray)appliedReorderBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.Equal(5L, (long)appliedReorderBattle["priority_values"]!["816"]!);
        Assert.Equal(6L, (long)appliedReorderBattle["priority_values"]!["762"]!);
        HifStrategyV2Store.SortPriorityCardsByValues(appliedReorderBattle);
        Assert.Equal([816, 762], ((JArray)appliedReorderBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.False(HifDefaultStrategyDiff.BuildDiff(appliedReorder, defaultDoc, "集中").HasChanges);

        // 1b) Modified 前移：内置 [816, 762, 818]，用户 [762(2), 818(3), 816(5)]，BuildDiff 报 816 Modified -> 816 降至 1 (< 762=2)，保存不回滚且一步收敛
        var defaultDoc3 = CreateBlankStrategyV2();
        defaultDoc3["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816, 762, 818);
        var moveFrontUser = CreateBlankStrategyV2();
        var moveFrontBattle = (JObject)moveFrontUser["professions"]!["集中"]!["battle"]!;
        moveFrontBattle["priority_card_ids"] = new JArray(762, 818, 816);
        moveFrontBattle["priority_values"] = new JObject { ["762"] = 2, ["818"] = 3, ["816"] = 5 };

        var moveFrontReport = HifDefaultStrategyDiff.BuildDiff(moveFrontUser, defaultDoc3, "集中");
        Assert.Contains(moveFrontReport.Entries, e => e.Key == "priority_cards:816" && e.Kind == HifDefaultDiffKind.Modified);
        var appliedMoveFront = HifDefaultStrategyDiff.ApplySelected(
            moveFrontUser, defaultDoc3, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:816" });
        var appliedMoveFrontBattle = (JObject)appliedMoveFront["professions"]!["集中"]!["battle"]!;
        Assert.Equal([816, 762, 818], ((JArray)appliedMoveFrontBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.Equal(1L, (long)appliedMoveFrontBattle["priority_values"]!["816"]!);
        Assert.Equal(2L, (long)appliedMoveFrontBattle["priority_values"]!["762"]!);
        Assert.Equal(3L, (long)appliedMoveFrontBattle["priority_values"]!["818"]!);
        HifStrategyV2Store.SortPriorityCardsByValues(appliedMoveFrontBattle);
        Assert.Equal([816, 762, 818], ((JArray)appliedMoveFrontBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.False(HifDefaultStrategyDiff.BuildDiff(appliedMoveFront, defaultDoc3, "集中").HasChanges);

        // 2) Added 前插：用户仅有 [762(5)]，勾选新增内置首位 816 -> 816 得 4 (< 762=5)，保存不倒置且一步收敛
        var frontUser = CreateBlankStrategyV2();
        var frontBattle = (JObject)frontUser["professions"]!["集中"]!["battle"]!;
        frontBattle["priority_card_ids"] = new JArray(762);
        frontBattle["priority_values"] = new JObject { ["762"] = 5 };

        var appliedFront = HifDefaultStrategyDiff.ApplySelected(
            frontUser, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:816" });
        var appliedFrontBattle = (JObject)appliedFront["professions"]!["集中"]!["battle"]!;
        Assert.Equal([816, 762], ((JArray)appliedFrontBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.Equal(4L, (long)appliedFrontBattle["priority_values"]!["816"]!);
        Assert.Equal(5L, (long)appliedFrontBattle["priority_values"]!["762"]!);
        HifStrategyV2Store.SortPriorityCardsByValues(appliedFrontBattle);
        Assert.Equal([816, 762], ((JArray)appliedFrontBattle["priority_card_ids"]!).Select(t => (int)t!).ToList());
        Assert.False(HifDefaultStrategyDiff.BuildDiff(appliedFront, defaultDoc, "集中").HasChanges);
    }

    [Fact]
    public void PriorityValues_NewDefaultCardIncrementClampsAt9999()
    {
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816, 762, 818);

        var userDoc = CreateBlankStrategyV2();
        var userBattle = (JObject)userDoc["professions"]!["集中"]!["battle"]!;
        userBattle["priority_card_ids"] = new JArray(816);
        userBattle["priority_values"] = new JObject { ["816"] = 9999 };

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc,
            defaultDoc,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { "priority_cards:762", "priority_cards:818" });

        var pv = Assert.IsType<JObject>(applied["professions"]!["集中"]!["battle"]!["priority_values"]);
        Assert.Equal(9999L, (long)pv["816"]!);
        Assert.Equal(9999L, (long)pv["762"]!);
        Assert.Equal(9999L, (long)pv["818"]!);
    }

    [Fact]
    public void PriorityValues_DefaultWithCustomValues_DiffsSelectivelyAndConverges()
    {
        var defaultDoc = CreateBlankStrategyV2();
        var defBattle = (JObject)defaultDoc["professions"]!["集中"]!["battle"]!;
        defBattle["priority_card_ids"] = new JArray(816, 762, 117);
        defBattle["priority_values"] = new JObject
        {
            ["816"] = 0,
            ["762"] = 2.5,
            ["117"] = 20
        };

        var userDoc = CreateBlankStrategyV2();
        var userBattle = (JObject)userDoc["professions"]!["集中"]!["battle"]!;
        userBattle["priority_card_ids"] = new JArray(9001, 816, 762);
        userBattle["priority_values"] = new JObject
        {
            ["9001"] = 0,
            ["816"] = 5,
            ["762"] = 2.5
        };

        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc, defaultDoc, "集中", cardNameResolver: id => $"卡{id}");

        // 762 顺位与数值均匹配 -> 无差异；816 数值 5 != 0 -> Modified；117 缺失 -> Added
        Assert.DoesNotContain(report.Entries, e => e.Key == "priority_cards:762");
        var mod816 = Assert.Single(report.Entries, e => e.Key == "priority_cards:816");
        Assert.Equal(HifDefaultDiffKind.Modified, mod816.Kind);
        Assert.False(mod816.DefaultSelected);
        Assert.Contains("优先级 5", mod816.UserSummary);
        Assert.Contains("优先级 0", mod816.DefaultSummary);

        var add117 = Assert.Single(report.Entries, e => e.Key == "priority_cards:117");
        Assert.Equal(HifDefaultDiffKind.Added, add117.Kind);
        Assert.True(add117.DefaultSelected);
        Assert.Contains("优先级 20", add117.DefaultSummary);

        // 先仅合入默认勾选（117）：9001 与 816 均保留原值，117 写入 20
        var appliedAdded = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", report.DefaultSelectedKeys);
        var pv1 = Assert.IsType<JObject>(appliedAdded["professions"]!["集中"]!["battle"]!["priority_values"]);
        Assert.Equal(0L, (long)pv1["9001"]!);
        Assert.Equal(5L, (long)pv1["816"]!);
        Assert.Equal(2.5, (double)pv1["762"]!, 9);
        Assert.Equal(20L, (long)pv1["117"]!);

        // 再合入 816：全部收敛无差异且 9001 保留
        var appliedAll = HifDefaultStrategyDiff.ApplySelected(
            appliedAdded, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:816" });
        var pv2 = Assert.IsType<JObject>(appliedAll["professions"]!["集中"]!["battle"]!["priority_values"]);
        Assert.Equal(0L, (long)pv2["9001"]!);
        Assert.Equal(0L, (long)pv2["816"]!);
        Assert.Equal(2.5, (double)pv2["762"]!, 9);
        Assert.Equal(20L, (long)pv2["117"]!);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(appliedAll, defaultDoc, "集中").HasChanges);
    }

    [Fact]
    public void PriorityValues_BlankProfessionWithEmptyObjectRemainsBlank_AndTrivialValuesRemovedOnMerge()
    {
        var blankWithEmptyPv = CreateBlankStrategyV2();
        blankWithEmptyPv["professions"]!["好调"]!["battle"]!["priority_values"] = new JObject();
        Assert.True(HifDefaultStrategyDiff.IsBlankDefaultProfession(
            (JObject)blankWithEmptyPv["professions"]!["好调"]!, "好调"));

        // 用户与默认均为连续 0..N-1（用户带冗余 priority_values），合并后省略 priority_values
        var defaultDoc = CreateBlankStrategyV2();
        defaultDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816, 762);
        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(816);
        userDoc["professions"]!["集中"]!["battle"]!["priority_values"] = new JObject { ["816"] = 0 };

        var applied = HifDefaultStrategyDiff.ApplySelected(
            userDoc, defaultDoc, "集中", new HashSet<string>(StringComparer.Ordinal) { "priority_cards:762" });
        Assert.Null(applied["professions"]!["集中"]!["battle"]!["priority_values"]);
    }

    [Fact]
    public void DiffSummaries_TranslateEnumsAndUnlimitedSentinels_AndAlignUnifiedGameTerminology()
    {
        var defaultDoc = BuildRichDefaultDoc("集中");
        var defBattle = (JObject)defaultDoc["professions"]!["集中"]!["battle"]!;
        defBattle["unconfigured_card_policy"] = "remaining_turns";
        defBattle["unconfigured_card_preference"] = new JObject
        {
            ["mode"] = "remaining_turns",
            ["early"] = "mental",
            ["late"] = "active",
            ["remaining_turns_lte"] = 3,
            ["prefer_upgraded"] = true
        };
        defBattle["card_rules"] = new JArray(
            new JObject
            {
                ["card_id"] = 816,
                ["priority_override"] = 1.0,
                ["priority_boost"] = 5,
                ["max_uses_per_battle"] = 2,
                ["gate"] = false,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "pointer_state", ["op"] = "==", ["value"] = "strong" },
                    new JObject { ["metric"] = "buff:good_condition", ["op"] = ">=", ["value"] = 2 })
            },
            new JObject
            {
                ["card_id"] = 762,
                ["priority_boost"] = -3,
                ["gate"] = true,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "is_final_attr_turn", ["op"] = "==", ["value"] = true })
            });
        var defSeq = (JObject)((JArray)defBattle["play_sequences"]!)[0]!;
        defSeq["target_policy"] = "combo_only";
        defSeq["pull_source"] = new JObject
        {
            ["drink_ids"] = new JArray(22),
            ["conditions"] = new JArray(new JObject { ["metric"] = "extra_turn", ["op"] = "==", ["value"] = 0 }),
            ["make_hand_room"] = true
        };
        var defAcq = (JObject)defaultDoc["professions"]!["集中"]!["acquisition"]!;
        defAcq["auto_clear_trouble"] = false;
        var defDrinks = (JObject)defaultDoc["professions"]!["集中"]!["drinks"]!;
        defDrinks["first_battle_policy"] = new JObject
        {
            ["enabled"] = true,
            ["max_uses"] = -1,
            ["unconfigured_max_uses"] = 2
        };
        defDrinks["default_timing"] = new JObject { ["mode"] = "never" };
        defDrinks["battle_rules"] = new JArray(
            new JObject
            {
                ["id"] = "dr_22",
                ["drink_id"] = 22,
                ["trigger"] = "hud_condition",
                ["first_battle_enabled"] = false,
                ["second_battle_enabled"] = true,
                ["first_battle_max_uses"] = 1,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "attribute", ["op"] = "==", ["value"] = "vocal" }),
                ["retrieve_card_ids"] = new JArray(762, 163),
                ["min_playable_cards"] = 2,
                ["make_hand_room"] = true
            });
        var defSched = (JObject)defaultDoc["professions"]!["集中"]!["schedule"]!;
        defSched["teacher_event"] = true;
        defSched["lesson_redraw"] = true;
        defSched["supply_redraw"] = true;
        defSched["second_swap_mode"] = "prefer_first_out";
        defSched["exam1_retry_threshold"] = 700000;
        defSched["exam2_fail_policy"] = "retry_then_continue";
        var defShop = (JObject)defSched["custom_shop"]!;
        defShop["interval_heal"] = true;
        defShop["keep_drink_by_priority"] = true;

        var userDoc = CreateBlankStrategyV2();
        userDoc["professions"]!["集中"]!["drinks"]!["first_battle_policy"] = new JObject
        {
            ["enabled"] = true,
            ["max_uses"] = 1,
            ["unconfigured_max_uses"] = -1
        };
        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc,
            defaultDoc,
            "集中",
            cardNameResolver: id => $"卡{id}",
            drinkNameResolver: id => $"饮{id}");

        var battleSettings = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
        Assert.Contains("未配置卡默认优先级=", battleSettings.DefaultSummary);
        Assert.Contains("前精神卡 (M)/后行动卡 (A)", battleSettings.DefaultSummary);
        Assert.DoesNotContain("未配置卡偏好=", battleSettings.DefaultSummary);
        Assert.DoesNotContain("mental", battleSettings.DefaultSummary, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("active", battleSettings.DefaultSummary, StringComparison.OrdinalIgnoreCase);

        var rule816 = Assert.Single(report.Entries, e => e.Key == "card_rules:816");
        Assert.Contains("指定优先级=1", rule816.DefaultSummary);
        Assert.Contains("提前 +5", rule816.DefaultSummary);
        Assert.Contains("本场限 2 次", rule816.DefaultSummary);
        Assert.Contains("指针状态=強気", rule816.DefaultSummary);
        Assert.Contains("左侧状态 · 好调≥2", rule816.DefaultSummary);
        Assert.DoesNotContain("覆写", rule816.DefaultSummary);
        Assert.DoesNotContain("加权", rule816.DefaultSummary);
        Assert.DoesNotContain("强气", rule816.DefaultSummary);

        var rule762 = Assert.Single(report.Entries, e => e.Key == "card_rules:762");
        Assert.Contains("延后 3", rule762.DefaultSummary);
        Assert.DoesNotContain("延后 -3", rule762.DefaultSummary);
        Assert.Contains("满足条件才出牌", rule762.DefaultSummary);

        var seqEntry = Assert.Single(report.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        Assert.Contains("只用于衔接", seqEntry.DefaultSummary);
        Assert.Contains("缺起始卡用饮=饮22", seqEntry.DefaultSummary);
        Assert.Contains("剩余追加回合 (+N)=0回合", seqEntry.DefaultSummary);
        Assert.Contains("满 5 张先腾空位", seqEntry.DefaultSummary);
        Assert.DoesNotContain("仅用于衔接", seqEntry.DefaultSummary);
        Assert.DoesNotContain("用饮检索起始卡", seqEntry.DefaultSummary);

        var acqSettings = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyAcquisitionSettings);
        Assert.Contains("自动清理烦恼卡=关", acqSettings.DefaultSummary);
        Assert.DoesNotContain("麻烦卡", acqSettings.DefaultSummary);

        var drink22 = Assert.Single(report.Entries, e => e.Key == "drink_rules:22");
        Assert.Contains("按战斗条件触发", drink22.DefaultSummary);
        Assert.Contains("本战 1 禁用", drink22.DefaultSummary);
        Assert.Contains("本战 1 上限 1 瓶", drink22.DefaultSummary);
        Assert.Contains("当前回合属性 (Vo/Da/Vi)=Vo", drink22.DefaultSummary);
        Assert.Contains("选卡目标顺位 2 张（卡762/卡163）", drink22.DefaultSummary);
        Assert.Contains("可出牌≥2张", drink22.DefaultSummary);
        Assert.Contains("满 5 张先腾空位", drink22.DefaultSummary);
        Assert.DoesNotContain("HUD", drink22.DefaultSummary);

        var drinkSettings = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyDrinkSettings);
        Assert.Contains("一战饮料总上限=不限量，未配置饮料一战使用=开（单种上限=最多 2 瓶）", drinkSettings.DefaultSummary);
        Assert.Contains("不限量", drinkSettings.UserSummary);
        Assert.DoesNotContain("-1", drinkSettings.DefaultSummary);
        Assert.DoesNotContain("-1", drinkSettings.UserSummary);
        Assert.Contains("不自动使用", drinkSettings.DefaultSummary);

        var schedEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Contains("老师活动（4 选 1 候选卡）=开", schedEntry.DefaultSummary);
        Assert.Contains("授业再抽选=开", schedEntry.DefaultSummary);
        Assert.DoesNotContain("重抽", schedEntry.DefaultSummary);
        Assert.DoesNotContain("休息日=", schedEntry.DefaultSummary);

        // 单独校验其余日程字段（避免 SummarizeObjectDiff 的 4 项预览截断）
        var schedFocusDefault = CreateBlankStrategyV2();
        var sfd = (JObject)schedFocusDefault["professions"]!["集中"]!["schedule"]!;
        sfd["supply_redraw"] = true;
        sfd["second_swap_mode"] = "prefer_first_out";
        sfd["exam1_retry_threshold"] = 700000;
        sfd["exam2_fail_policy"] = "retry_then_continue";
        var schedFocusReport = HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), schedFocusDefault, "集中");
        var schedFocusEntry = Assert.Single(schedFocusReport.Entries, e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Contains("支给再抽选=开", schedFocusEntry.DefaultSummary);
        Assert.Contains("二次换卡=优先换出首次换入卡", schedFocusEntry.DefaultSummary);
        Assert.Contains("本战 1 再挑战分数线=700000", schedFocusEntry.DefaultSummary);
        Assert.Contains("本战 2 败退=再挑战后继续下一局", schedFocusEntry.DefaultSummary);
        Assert.DoesNotContain("重抽", schedFocusEntry.DefaultSummary);
        Assert.DoesNotContain("首入卡", schedFocusEntry.DefaultSummary);
        Assert.DoesNotContain("重试", schedFocusEntry.DefaultSummary);

        var shopEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyShop);
        Assert.Contains("中场未满体力自动回体=开", shopEntry.DefaultSummary);
        Assert.Contains("饮料栏满按优先级留饮=开", shopEntry.DefaultSummary);
        Assert.Contains("回体保留 P 点数=120", shopEntry.DefaultSummary);
        Assert.DoesNotContain("回血", shopEntry.DefaultSummary);

        // 依赖 fix-ux-store-ops 同步更新 HifStrategyV2Store.HudMetricLabels["is_final_attr_turn"]
        Assert.Contains("是否与末回合同属性=是", rule762.DefaultSummary);
    }

    [Fact]
    public void DiffSummaries_FixP0MisleadingText_ShopSwitches_ProtectDefaultTrue_AutoTier_TargetDrinks_AndRankPrefixes()
    {
        Assert.Equal("优先获取", HifDefaultStrategyDiff.SectionTargetCards);
        Assert.Equal("本战流程", HifDefaultStrategyDiff.SectionScheduleAndShop);

        // 1. P0-04: SummarizeShopFull 改名「启用中场技能卡定制」并补齐 4 个已开启开关与 P 点数统一写法
        var sparseUser = new JObject { ["schema_version"] = 2, ["professions"] = new JObject() };
        var shopDefault = BuildRichDefaultDoc("集中");
        var defShop = (JObject)shopDefault["professions"]!["集中"]!["schedule"]!["custom_shop"]!;
        defShop["enabled"] = false;
        defShop["interval_heal"] = true;
        defShop["consult_buy_drink"] = true;
        defShop["custom_end_buy_drink"] = true;
        defShop["keep_drink_by_priority"] = true;
        defShop["drink_reserve"] = 80;
        var shopAddedReport = HifDefaultStrategyDiff.BuildDiff(sparseUser, shopDefault, "集中");
        var shopAdded = Assert.Single(shopAddedReport.Entries, e => e.Key == HifDefaultStrategyDiff.KeyShop);
        Assert.Contains("启用中场技能卡定制=关", shopAdded.DefaultSummary);
        Assert.DoesNotContain("定制商店=", shopAdded.DefaultSummary);
        Assert.Contains("中场未满体力自动回体=开", shopAdded.DefaultSummary);
        Assert.Contains("相谈购买饮料=开", shopAdded.DefaultSummary);
        Assert.Contains("定制结束后购买饮料=开", shopAdded.DefaultSummary);
        Assert.Contains("饮料栏满按优先级留饮=开", shopAdded.DefaultSummary);
        Assert.Contains("回体保留 P 点数=120", shopAdded.DefaultSummary);
        Assert.Contains("买饮保留 P 点数=80", shopAdded.DefaultSummary);

        // 2. P0-09: protect_from_swap_out 缺省按 true 处理，名称对齐并列出定制项；省略 vs true 无虚假差异
        var custUser = CreateBlankStrategyV2();
        custUser["professions"]!["集中"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 762, ["options"] = new JObject { ["101"] = 2 } }); // 省略 protect_from_swap_out（缺省 true）
        var custDefSame = CreateBlankStrategyV2();
        custDefSame["professions"]!["集中"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 762, ["options"] = new JObject { ["101"] = 2 }, ["protect_from_swap_out"] = true });
        Assert.False(HifDefaultStrategyDiff.BuildDiff(custUser, custDefSame, "集中").HasChanges);

        var custDefFalse = CreateBlankStrategyV2();
        custDefFalse["professions"]!["集中"]!["acquisition"]!["customizations"] = new JArray(
            new JObject { ["card_id"] = 762, ["options"] = new JObject { ["102"] = 2 }, ["protect_from_swap_out"] = false });
        var custDiff = HifDefaultStrategyDiff.BuildDiff(
            custUser,
            custDefFalse,
            "集中",
            cardNameResolver: id => $"卡{id}",
            customOptionNameResolver: (_, oid) => oid == 101 ? "打点+10" : "体力-1");
        var custEntry = Assert.Single(custDiff.Entries, e => e.Key == "custom_cards:762");
        Assert.Contains("换出时保护定制版=开", custEntry.UserSummary);
        Assert.Contains("打点+10×2", custEntry.UserSummary);
        Assert.Contains("换出时保护定制版=关", custEntry.DefaultSummary);
        Assert.Contains("体力-1×2", custEntry.DefaultSummary);
        Assert.NotEqual(custEntry.UserSummary, custEntry.DefaultSummary);

        // 3. P0-09: default/smart -> 自动分层；仅改 remaining_turns_lte 两侧文案不相同；mental 不重复输出
        var tierUser = CreateBlankStrategyV2();
        var tierDef = CreateBlankStrategyV2();
        tierDef["professions"]!["集中"]!["battle"]!["unconfigured_card_preference"]!["remaining_turns_lte"] = 5;
        tierDef["professions"]!["集中"]!["battle"]!["unconfigured_card_preference"]!["prefer_upgraded"] = true;
        var tierDiff = HifDefaultStrategyDiff.BuildDiff(tierUser, tierDef, "集中");
        var tierEntry = Assert.Single(tierDiff.Entries, e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
        Assert.Contains("自动分层（收尾≤3回合）", tierEntry.UserSummary);
        Assert.Contains("自动分层（收尾≤5回合，优先使用强化卡）", tierEntry.DefaultSummary);
        Assert.NotEqual(tierEntry.UserSummary, tierEntry.DefaultSummary);

        var mentalDef = CreateBlankStrategyV2();
        mentalDef["professions"]!["集中"]!["battle"]!["unconfigured_card_policy"] = "mental";
        mentalDef["professions"]!["集中"]!["battle"]!["unconfigured_card_preference"]!["mode"] = "mental";
        var mentalEntry = Assert.Single(
            HifDefaultStrategyDiff.BuildDiff(tierUser, mentalDef, "集中").Entries,
            e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
        Assert.Equal("未配置卡策略=优先精神卡 (M)", mentalEntry.DefaultSummary);

        // 4. P0-09: SummarizeSequence 包含 drinks.targets[tid].before/after，且 wait_after_success 统一玩家文案
        var seqUser = BuildRichDefaultDoc("集中");
        var seqDef = BuildRichDefaultDoc("集中");
        var seqDefObj = (JObject)seqDef["professions"]!["集中"]!["battle"]!["play_sequences"]![0]!;
        seqDefObj["wait_after_success"] = true;
        var seqDefTargets = (JObject)seqDefObj["drinks"]!["targets"]!;
        seqDefTargets["762"]!["before"] = new JArray(14);
        seqDefTargets["762"]!["after"] = new JArray(12);
        var seqDiff = HifDefaultStrategyDiff.BuildDiff(
            seqUser,
            seqDef,
            "集中",
            cardNameResolver: id => $"卡{id}",
            drinkNameResolver: id => $"饮{id}");
        var seqMod = Assert.Single(seqDiff.Entries, e => e.Key == "play_sequences:seq_kokuminteki_kyakkou");
        Assert.Contains("后续（卡762）用饮：前置=饮14，后置=饮12", seqMod.DefaultSummary);
        Assert.Contains("组合完成后，再次打出起始卡仍空过等待", seqMod.DefaultSummary);
        Assert.DoesNotContain("完成组合后再次遇到仍等待", seqMod.DefaultSummary);
        Assert.NotEqual(seqMod.UserSummary, seqMod.DefaultSummary);

        // 5. P1-02: 去掉 当前/内置 前缀防弹窗双重重复，且 HUD 倍率无双重 %、枚举属于有空格、换出/日程术语对齐
        var rankUser = CreateBlankStrategyV2();
        rankUser["professions"]!["集中"]!["battle"]!["priority_card_ids"] = new JArray(762, 816);
        rankUser["professions"]!["集中"]!["battle"]!["hold_priority_card_ids"] = new JArray(87, 165);
        rankUser["professions"]!["集中"]!["acquisition"]!["preferred_card_ids"] = new JArray(301, 111);
        rankUser["professions"]!["集中"]!["battle"]!["card_rules"] = new JArray(
            new JObject
            {
                ["card_id"] = 816,
                ["conditions"] = new JArray(
                    new JObject { ["metric"] = "multiplier_pct", ["op"] = ">=", ["value"] = 150 },
                    new JObject { ["metric"] = "attribute", ["op"] = "in", ["value"] = new JArray("vocal", "dance") })
            });
        var rankDef = BuildRichDefaultDoc("集中");
        var rankReport = HifDefaultStrategyDiff.BuildDiff(
            rankUser, rankDef, "集中", cardNameResolver: id => $"卡{id}", drinkNameResolver: id => $"饮{id}");
        var prioMod = Assert.Single(rankReport.Entries, e => e.Key == "priority_cards:762");
        Assert.DoesNotContain("当前顺位", prioMod.UserSummary);
        Assert.DoesNotContain("内置顺位", prioMod.DefaultSummary);
        Assert.Contains("顺位 #1", prioMod.UserSummary);
        Assert.Contains("顺位 #2", prioMod.DefaultSummary);

        var holdMod = Assert.Single(rankReport.Entries, e => e.Key == "hold_priority_cards:87");
        Assert.DoesNotContain("当前保留", holdMod.UserSummary);
        Assert.DoesNotContain("内置保留", holdMod.DefaultSummary);

        var acqMod = Assert.Single(rankReport.Entries, e => e.Key == "target_cards:301");
        Assert.DoesNotContain("当前获卡", acqMod.UserSummary);
        Assert.DoesNotContain("内置获卡", acqMod.DefaultSummary);
        Assert.Contains("优先获取顺位 #1", acqMod.UserSummary);

        var hudRuleMod = Assert.Single(rankReport.Entries, e => e.Key == "card_rules:816");
        Assert.Contains("当前得分倍率≥150%", hudRuleMod.UserSummary);
        Assert.DoesNotContain("(%)", hudRuleMod.UserSummary);
        Assert.Contains(" 属于 Vo/Da", hudRuleMod.UserSummary);

        var swapAdded = Assert.Single(rankReport.Entries, e => e.Key == "swap_out_cards:667");
        Assert.Contains("优先换出未定制版=开", swapAdded.DefaultSummary);
        Assert.Contains("允许换出定制版=关", swapAdded.DefaultSummary);

        // 6. P1-02: 日程分类、recall_swap_mode、second_swap_mode=none 与独立 rest_days 格式
        var schedMiscDef = CreateBlankStrategyV2();
        var smd = (JObject)schedMiscDef["professions"]!["集中"]!["schedule"]!;
        smd["lesson1_category"] = "集中";
        smd["recall_swap_mode"] = "manual_first";
        smd["exam2_fail_policy"] = "retry";
        smd["rest_days"] = new JArray(3);
        var smEntry = Assert.Single(
            HifDefaultStrategyDiff.BuildDiff(CreateBlankStrategyV2(), schedMiscDef, "集中").Entries,
            e => e.Key == HifDefaultStrategyDiff.KeySchedule);
        Assert.Contains("授业 1 分类=集中/元気/全力", smEntry.DefaultSummary);
        Assert.Contains("选拔回忆=首局暂停手动更换", smEntry.DefaultSummary);
        Assert.Contains("本战 2 败退=自动再挑战", smEntry.DefaultSummary);
        Assert.Contains("休息日=第 3 天", smEntry.DefaultSummary);
        Assert.DoesNotContain("[3]", smEntry.DefaultSummary);
    }

    [Fact]
    public void ArgumentValidation_RejectsNullInputs()
    {
        var doc = CreateBlankStrategyV2();
        Assert.Throws<ArgumentNullException>(() => HifDefaultStrategyDiff.BuildDiff(null!, doc, "集中"));
        Assert.Throws<ArgumentNullException>(() => HifDefaultStrategyDiff.BuildDiff(doc, null!, "集中"));
        Assert.Throws<ArgumentException>(() => HifDefaultStrategyDiff.BuildDiff(doc, doc, " "));
        Assert.Throws<ArgumentNullException>(() => HifDefaultStrategyDiff.ApplySelected(doc, doc, "集中", null!));
    }
}
