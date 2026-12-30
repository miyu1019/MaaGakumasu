using MFAAvalonia.Helper;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Text;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public sealed class HifBattleV2SchemaTests : IDisposable
{
    private static readonly string[] BannedUiTerms =
    [
        "HUD", "覆写", "提权", "降权", "回血", "兜底", "早中期压缩", "自动压缩", "每回合最多", "门控", "落盘"
    ];

    private readonly DirectoryInfo _sandbox = Directory.CreateTempSubdirectory("hif_battle_v2_schema_");
    private readonly string? _previousRoot;
    private readonly HifStrategyCatalog _catalog;

    public HifBattleV2SchemaTests()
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

    private static JObject MakeBattleWithEdc(JToken edc)
    {
        var battle = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["battle"]!;
        battle["early_deck_compression"] = edc;
        return battle;
    }

    private static JObject MakeDrinksWithRule(JObject rule)
    {
        var drinks = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["drinks"]!;
        drinks["battle_rules"] = new JArray(rule);
        return drinks;
    }

    private static JObject MakeDrinkRule(int drinkId = 22, JToken? maxUsesPerTurn = null)
    {
        var rule = new JObject
        {
            ["id"] = $"dr_{drinkId}",
            ["drink_id"] = drinkId,
            ["trigger"] = "first_turn",
            ["conditions"] = new JArray(),
            ["retrieve_card_ids"] = new JArray()
        };
        if (maxUsesPerTurn != null)
            rule["max_uses_per_turn"] = maxUsesPerTurn;
        return rule;
    }

    private static void AssertNoBannedTerms(string text)
    {
        foreach (var term in BannedUiTerms)
            Assert.DoesNotContain(term, text, StringComparison.OrdinalIgnoreCase);
    }

    [Fact]
    public void LockedConstantsAndChineseLabels_MatchProtocol285And203()
    {
        Assert.Equal(
            ["prefer_unupgraded", "inherit_for_preferred", "prefer_upgraded"],
            HifStrategyV2Store.ValidSwapOutUpgradePolicies);
        Assert.Equal(
            ["inherit", "prefer_unupgraded", "prefer_upgraded"],
            HifStrategyV2Store.ValidSwapOutCardUpgradePrefs);

        Assert.Equal(3, HifStrategyV2Store.SwapOutUpgradePolicyLabels.Count);
        Assert.Equal("不继承 +：优先换出未强化版", HifStrategyV2Store.SwapOutUpgradePolicyLabels["prefer_unupgraded"]);
        Assert.Equal("仅优先获取卡继承 +：换出强化版（其余换未强化版）", HifStrategyV2Store.SwapOutUpgradePolicyLabels["inherit_for_preferred"]);
        Assert.Equal("全部继承 +：优先换出强化版", HifStrategyV2Store.SwapOutUpgradePolicyLabels["prefer_upgraded"]);

        Assert.Equal(3, HifStrategyV2Store.SwapOutCardUpgradePrefLabels.Count);
        Assert.Equal("跟随全局", HifStrategyV2Store.SwapOutCardUpgradePrefLabels["inherit"]);
        Assert.Equal("优先换出未强化版", HifStrategyV2Store.SwapOutCardUpgradePrefLabels["prefer_unupgraded"]);
        Assert.Equal("优先换出强化版", HifStrategyV2Store.SwapOutCardUpgradePrefLabels["prefer_upgraded"]);

        foreach (var label in HifStrategyV2Store.SwapOutUpgradePolicyLabels.Values
                     .Concat(HifStrategyV2Store.SwapOutCardUpgradePrefLabels.Values))
        {
            AssertNoBannedTerms(label);
        }
    }

    [Fact]
    public void EarlyDeckCompression_ValidationAcceptsValidBoundariesAndRejectsInvalidValues()
    {
        var validCases = new JObject[]
        {
            new() { ["enabled"] = false },
            new() { ["enabled"] = true },
            new()
            {
                ["enabled"] = true,
                ["min_remaining_turns"] = 2,
                ["scope"] = "unconfigured_only",
                ["priority"] = JValue.CreateNull(),
                ["prioritize_safe_extra_play"] = true,
                ["exclude_card_ids"] = new JArray()
            },
            new()
            {
                ["enabled"] = true,
                ["min_remaining_turns"] = 12,
                ["scope"] = "include_configured",
                ["priority"] = 0,
                ["prioritize_safe_extra_play"] = false,
                ["exclude_card_ids"] = new JArray(816, 762)
            },
            new()
            {
                ["enabled"] = true,
                ["priority"] = 11.5,
                ["exclude_card_ids"] = new JArray(163)
            }
        };

        foreach (var edc in validCases)
            Assert.Empty(HifStrategyV2Store.ValidateBattle(MakeBattleWithEdc(edc), _catalog, "professions.集中.battle"));

        // Invalid priority
        foreach (JToken badPriority in new JToken[]
        {
            new JValue(-0.1),
            new JValue(-1),
            new JValue(true),
            new JValue(false),
            new JValue("11.5"),
            new JArray(),
            new JObject(),
            new JValue(double.NaN),
            new JValue(double.PositiveInfinity),
            new JValue(double.NegativeInfinity)
        })
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattleWithEdc(new JObject { ["enabled"] = true, ["priority"] = badPriority }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains("professions.集中.battle.early_deck_compression.priority: 必须是非负数字或 null", errs);
        }

        // Invalid prioritize_safe_extra_play
        foreach (JToken badSafe in new JToken[]
        {
            JValue.CreateNull(),
            new JValue(1),
            new JValue(0),
            new JValue("true"),
            new JArray(),
            new JObject()
        })
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattleWithEdc(new JObject { ["enabled"] = true, ["prioritize_safe_extra_play"] = badSafe }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains("professions.集中.battle.early_deck_compression.prioritize_safe_extra_play: 必须是布尔值", errs);
        }

        // Invalid exclude_card_ids
        foreach (JToken badExclude in new JToken[]
        {
            JValue.CreateNull(),
            new JValue("816"),
            new JValue(816),
            new JObject(),
            new JArray(0),
            new JArray(-1),
            new JArray(999999),
            new JArray("816"),
            new JArray(true),
            new JArray(816.5),
            new JArray(816, 816)
        })
        {
            var errs = HifStrategyV2Store.ValidateBattle(
                MakeBattleWithEdc(new JObject { ["enabled"] = true, ["exclude_card_ids"] = badExclude }),
                _catalog,
                "professions.集中.battle");
            Assert.Contains(errs, e => e.Contains("early_deck_compression.exclude_card_ids", StringComparison.Ordinal));
        }

        // Unknown field still rejected
        var unknownErrs = HifStrategyV2Store.ValidateBattle(
            MakeBattleWithEdc(new JObject { ["enabled"] = true, ["unknown_knob"] = 1 }),
            _catalog,
            "professions.集中.battle");
        Assert.Contains(unknownErrs, e => e.Contains("含不支持的字段 [unknown_knob]", StringComparison.Ordinal));
    }

    [Fact]
    public void EarlyDeckCompression_NormalizeOmitsDefaultsDeduplicatesAndNeverSwallowsInvalid()
    {
        // 1. enabled=true with explicit defaults -> omits priority, prioritize_safe_extra_play, exclude_card_ids
        var defaultOn = MakeBattleWithEdc(new JObject
        {
            ["enabled"] = true,
            ["priority"] = JValue.CreateNull(),
            ["prioritize_safe_extra_play"] = true,
            ["exclude_card_ids"] = new JArray()
        });
        HifStrategyV2Store.NormalizeBattleOptionalFields(defaultOn);
        var edcDefaultOn = Assert.IsType<JObject>(defaultOn["early_deck_compression"]);
        Assert.Equal(["enabled", "min_remaining_turns", "scope"], edcDefaultOn.Properties().Select(p => p.Name).ToArray());
        Assert.True((bool)edcDefaultOn["enabled"]!);
        Assert.Equal(4, (int)edcDefaultOn["min_remaining_turns"]!);
        Assert.Equal("unconfigured_only", (string?)edcDefaultOn["scope"]);

        // 2. enabled=true with non-default fields -> preserves canonical priority, false flag, deduped exclude_card_ids
        var customOn = MakeBattleWithEdc(new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 5,
            ["scope"] = "include_configured",
            ["priority"] = 11.0,
            ["prioritize_safe_extra_play"] = false,
            ["exclude_card_ids"] = new JArray(816, 762, 816, 163)
        });
        HifStrategyV2Store.NormalizeBattleOptionalFields(customOn);
        var edcCustom = Assert.IsType<JObject>(customOn["early_deck_compression"]);
        Assert.Equal(JTokenType.Integer, edcCustom["priority"]!.Type);
        Assert.Equal(11L, (long)edcCustom["priority"]!);
        Assert.False((bool)edcCustom["prioritize_safe_extra_play"]!);
        Assert.Equal([816, 762, 163], ((JArray)edcCustom["exclude_card_ids"]!).Select(t => (int)t!).ToArray());

        // 3. enabled=true with decimal priority 11.5 and -0.0 -> 11.5 stays Float, -0.0 becomes Integer 0
        var decOn = MakeBattleWithEdc(new JObject { ["enabled"] = true, ["priority"] = 11.5 });
        HifStrategyV2Store.NormalizeBattleOptionalFields(decOn);
        Assert.Equal(JTokenType.Float, decOn["early_deck_compression"]!["priority"]!.Type);
        Assert.Equal(11.5, (double)decOn["early_deck_compression"]!["priority"]!, 9);

        var negZeroOn = MakeBattleWithEdc(new JObject { ["enabled"] = true, ["priority"] = -0.0 });
        HifStrategyV2Store.NormalizeBattleOptionalFields(negZeroOn);
        Assert.Equal(JTokenType.Integer, negZeroOn["early_deck_compression"]!["priority"]!.Type);
        Assert.Equal(0L, (long)negZeroOn["early_deck_compression"]!["priority"]!);

        // 4. enabled=false with valid fields -> omits entire early_deck_compression
        var disabled = MakeBattleWithEdc(new JObject
        {
            ["enabled"] = false,
            ["priority"] = 11.5,
            ["prioritize_safe_extra_play"] = false,
            ["exclude_card_ids"] = new JArray(816)
        });
        HifStrategyV2Store.NormalizeBattleOptionalFields(disabled);
        Assert.Null(disabled["early_deck_compression"]);

        // 5. Fail-safe: malformed values are NOT swallowed by NormalizeBattleOptionalFields
        var invalidEdc = MakeBattleWithEdc(new JObject
        {
            ["enabled"] = false,
            ["priority"] = -1
        });
        HifStrategyV2Store.NormalizeBattleOptionalFields(invalidEdc);
        Assert.NotNull(invalidEdc["early_deck_compression"]);
        Assert.NotEmpty(HifStrategyV2Store.ValidateBattle(invalidEdc, _catalog));
    }

    [Fact]
    public void EarlyDeckCompression_PublicHelpersReadWriteCleanly()
    {
        var battle = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["battle"]!;

        Assert.Null(HifStrategyV2Store.GetCompressionPriority(battle));
        Assert.True(HifStrategyV2Store.GetCompressionPrioritizeSafeExtraPlay(battle));
        Assert.Empty(HifStrategyV2Store.GetCompressionExcludeCardIds(battle));
        Assert.False(HifStrategyV2Store.IsCompressionExcluded(battle, 816));

        HifStrategyV2Store.SetEarlyDeckCompression(
            battle,
            new HifEarlyDeckCompressionConfig(true, 6, "include_configured", 11.5, false, [816, 762, 816]));
        var eff = HifStrategyV2Store.EffectiveEarlyDeckCompression(battle);
        Assert.True(eff.Enabled);
        Assert.Equal(6, eff.MinRemainingTurns);
        Assert.Equal("include_configured", eff.Scope);
        Assert.Equal(11.5, eff.Priority);
        Assert.False(eff.PrioritizeSafeExtraPlay);
        Assert.Equal([816, 762], eff.ExcludeCardIds);
        Assert.True(HifStrategyV2Store.IsCompressionExcluded(battle, 816));
        Assert.False(HifStrategyV2Store.IsCompressionExcluded(battle, 163));

        HifStrategyV2Store.SetCompressionPriority(battle, null);
        Assert.Null(HifStrategyV2Store.GetCompressionPriority(battle));
        Assert.Null(battle["early_deck_compression"]!["priority"]);

        HifStrategyV2Store.SetCompressionPrioritizeSafeExtraPlay(battle, true);
        Assert.True(HifStrategyV2Store.GetCompressionPrioritizeSafeExtraPlay(battle));
        Assert.Null(battle["early_deck_compression"]!["prioritize_safe_extra_play"]);

        HifStrategyV2Store.SetCompressionExcluded(battle, 816, false);
        Assert.Equal([762], HifStrategyV2Store.GetCompressionExcludeCardIds(battle));
        HifStrategyV2Store.SetCompressionExcluded(battle, 762, false);
        Assert.Empty(HifStrategyV2Store.GetCompressionExcludeCardIds(battle));
        Assert.Null(battle["early_deck_compression"]!["exclude_card_ids"]);
        HifStrategyV2Store.SetCompressionExcluded(battle, 163, true);
        Assert.Equal([163], HifStrategyV2Store.GetCompressionExcludeCardIds(battle));

        Assert.Throws<ArgumentOutOfRangeException>(() => HifStrategyV2Store.SetCompressionPriority(battle, -0.5));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifStrategyV2Store.SetCompressionPriority(battle, double.NaN));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifStrategyV2Store.SetCompressionExcluded(battle, 0, true));

        HifStrategyV2Store.SetEarlyDeckCompression(
            battle,
            new HifEarlyDeckCompressionConfig(false, 4, "unconfigured_only"));
        Assert.Null(battle["early_deck_compression"]);
    }

    [Fact]
    public void AcquisitionSwapOutUpgradeFields_ValidationNormalizationAndHelpers()
    {
        // Valid global policies & per-card preferences
        foreach (var globalPolicy in HifStrategyV2Store.ValidSwapOutUpgradePolicies)
        {
            foreach (var cardPref in HifStrategyV2Store.ValidSwapOutCardUpgradePrefs)
            {
                var acq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
                acq["swap_out_upgrade_policy"] = globalPolicy;
                acq["swap_out_options"] = new JObject
                {
                    ["667"] = new JObject
                    {
                        ["prefer_uncustomized"] = true,
                        ["allow_customized"] = false,
                        ["upgrade_preference"] = cardPref
                    }
                };
                Assert.Empty(HifStrategyV2Store.ValidateAcquisition(acq, _catalog, "professions.集中.acquisition"));
            }
        }

        // Invalid global swap_out_upgrade_policy
        foreach (JToken badGlobal in new JToken[]
        {
            JValue.CreateNull(),
            new JValue(""),
            new JValue("inherit"),
            new JValue("always"),
            new JValue(true),
            new JValue(1),
            new JArray(),
            new JObject()
        })
        {
            var acq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
            acq["swap_out_upgrade_policy"] = badGlobal;
            var errs = HifStrategyV2Store.ValidateAcquisition(acq, _catalog, "professions.集中.acquisition");
            Assert.Contains(errs, e => e.Contains("swap_out_upgrade_policy: 无效换出强化卡策略", StringComparison.Ordinal));
        }

        // Invalid per-card upgrade_preference
        foreach (JToken badPref in new JToken[]
        {
            JValue.CreateNull(),
            new JValue(""),
            new JValue("inherit_for_preferred"),
            new JValue("always"),
            new JValue(false),
            new JValue(2),
            new JArray(),
            new JObject()
        })
        {
            var acq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
            acq["swap_out_options"] = new JObject
            {
                ["667"] = new JObject { ["upgrade_preference"] = badPref }
            };
            var errs = HifStrategyV2Store.ValidateAcquisition(acq, _catalog, "professions.集中.acquisition");
            Assert.Contains(errs, e => e.Contains("swap_out_options.667.upgrade_preference: 无效强化偏好", StringComparison.Ordinal));
        }

        // Normalization omits defaults, prunes empty card entry, and preserves existing allow_customized/prefer_uncustomized
        var normAcq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
        normAcq["swap_out_upgrade_policy"] = "prefer_unupgraded";
        normAcq["swap_out_options"] = new JObject
        {
            ["667"] = new JObject
            {
                ["prefer_uncustomized"] = true,
                ["allow_customized"] = true,
                ["upgrade_preference"] = "inherit"
            },
            ["111"] = new JObject
            {
                ["upgrade_preference"] = "inherit"
            },
            ["2"] = new JObject
            {
                ["upgrade_preference"] = "prefer_upgraded"
            }
        };
        HifStrategyV2Store.NormalizeAcquisitionOptionalFields(normAcq);
        Assert.Null(normAcq["swap_out_upgrade_policy"]);
        var normOpts = Assert.IsType<JObject>(normAcq["swap_out_options"]);
        Assert.NotNull(normOpts["667"]);
        Assert.True((bool)normOpts["667"]!["prefer_uncustomized"]!);
        Assert.True((bool)normOpts["667"]!["allow_customized"]!);
        Assert.Null(normOpts["667"]!["upgrade_preference"]);
        Assert.Null(normOpts["111"]); // became empty after removing default "inherit"
        Assert.Equal("prefer_upgraded", (string?)normOpts["2"]?["upgrade_preference"]);

        // Non-canonical key with empty entry must NOT be swallowed by NormalizeAcquisitionOptionalFields
        var badKeyAcq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
        badKeyAcq["swap_out_options"] = new JObject
        {
            ["bad_key"] = new JObject { ["upgrade_preference"] = "inherit" }
        };
        HifStrategyV2Store.NormalizeAcquisitionOptionalFields(badKeyAcq);
        Assert.NotNull(badKeyAcq["swap_out_options"]!["bad_key"]);
        Assert.Contains(
            HifStrategyV2Store.ValidateAcquisition(badKeyAcq, _catalog, "professions.集中.acquisition"),
            e => e.Contains("swap_out_options.bad_key: 键必须是整数 card_id", StringComparison.Ordinal));

        // Public helpers
        var helperAcq = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["acquisition"]!;
        Assert.Equal("prefer_unupgraded", HifStrategyV2Store.GetSwapOutUpgradePolicy(helperAcq));
        Assert.Equal("inherit", HifStrategyV2Store.GetSwapOutCardUpgradePreference(helperAcq, 667));

        HifStrategyV2Store.SetSwapOutUpgradePolicy(helperAcq, "inherit_for_preferred");
        Assert.Equal("inherit_for_preferred", HifStrategyV2Store.GetSwapOutUpgradePolicy(helperAcq));
        HifStrategyV2Store.SetSwapOutUpgradePolicy(helperAcq, "prefer_unupgraded");
        Assert.Null(helperAcq["swap_out_upgrade_policy"]);

        HifStrategyV2Store.SetSwapOutCardUpgradePreference(helperAcq, 667, "prefer_upgraded");
        Assert.Equal("prefer_upgraded", HifStrategyV2Store.GetSwapOutCardUpgradePreference(helperAcq, 667));
        HifStrategyV2Store.SetSwapOutCardUpgradePreference(helperAcq, 667, "inherit");
        Assert.Null(helperAcq["swap_out_options"]!["667"]);

        // Preserve sibling keys when clearing upgrade_preference
        ((JObject)helperAcq["swap_out_options"]!)["667"] = new JObject
        {
            ["prefer_uncustomized"] = false,
            ["upgrade_preference"] = "prefer_unupgraded"
        };
        HifStrategyV2Store.SetSwapOutCardUpgradePreference(helperAcq, 667, "inherit");
        Assert.NotNull(helperAcq["swap_out_options"]!["667"]);
        Assert.False((bool)helperAcq["swap_out_options"]!["667"]!["prefer_uncustomized"]!);
        Assert.Null(helperAcq["swap_out_options"]!["667"]!["upgrade_preference"]);

        Assert.Throws<ArgumentException>(() => HifStrategyV2Store.SetSwapOutUpgradePolicy(helperAcq, "invalid"));
        Assert.Throws<ArgumentException>(() => HifStrategyV2Store.SetSwapOutCardUpgradePreference(helperAcq, 667, "invalid"));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifStrategyV2Store.SetSwapOutCardUpgradePreference(helperAcq, 0, "prefer_upgraded"));
    }

    [Fact]
    public void DrinkBattleRules_MaxUsesPerTurn_ValidationNormalizationAndHelpers()
    {
        // Valid values
        foreach (JToken? validCap in new JToken?[] { null, JValue.CreateNull(), new JValue(1), new JValue(2), new JValue(9), new JValue(99) })
        {
            var drinks = MakeDrinksWithRule(MakeDrinkRule(22, validCap));
            Assert.Empty(HifStrategyV2Store.ValidateDrinks(drinks, _catalog, "professions.集中.drinks"));
        }

        // Invalid values
        foreach (JToken badCap in new JToken[]
        {
            new JValue(0),
            new JValue(-1),
            new JValue(1.5),
            new JValue(1.0),
            new JValue(true),
            new JValue(false),
            new JValue("1"),
            new JArray(),
            new JObject()
        })
        {
            var drinks = MakeDrinksWithRule(MakeDrinkRule(22, badCap));
            var errs = HifStrategyV2Store.ValidateDrinks(drinks, _catalog, "professions.集中.drinks");
            Assert.Contains("professions.集中.drinks.battle_rules[0].max_uses_per_turn: 必须是正整数或 null", errs);
        }

        // Normalize omits null, keeps >= 1, and does not swallow invalid 0
        var normDrinks = (JObject)HifStrategyV2Store.BlankProfessionStrategy("集中")["drinks"]!;
        normDrinks["battle_rules"] = new JArray(
            MakeDrinkRule(22, JValue.CreateNull()),
            MakeDrinkRule(12, new JValue(2)),
            MakeDrinkRule(14, new JValue(0)));
        HifStrategyV2Store.NormalizeDrinkRuleOptionalFields(normDrinks);
        var rules = (JArray)normDrinks["battle_rules"]!;
        Assert.Null(((JObject)rules[0])["max_uses_per_turn"]);
        Assert.Equal(2, (int)((JObject)rules[1])["max_uses_per_turn"]!);
        Assert.Equal(0, (int)((JObject)rules[2])["max_uses_per_turn"]!);

        // Public helpers
        var helperRule = MakeDrinkRule(22);
        Assert.Null(HifStrategyV2Store.GetDrinkRuleMaxUsesPerTurn(helperRule));
        HifStrategyV2Store.SetDrinkRuleMaxUsesPerTurn(helperRule, 1);
        Assert.Equal(1, HifStrategyV2Store.GetDrinkRuleMaxUsesPerTurn(helperRule));
        Assert.Equal(1, (int)helperRule["max_uses_per_turn"]!);
        HifStrategyV2Store.SetDrinkRuleMaxUsesPerTurn(helperRule, 0);
        Assert.Null(helperRule["max_uses_per_turn"]);
        HifStrategyV2Store.SetDrinkRuleMaxUsesPerTurn(helperRule, 3);
        HifStrategyV2Store.SetDrinkRuleMaxUsesPerTurn(helperRule, null);
        Assert.Null(helperRule["max_uses_per_turn"]);
    }

    [Fact]
    public void NormalizeStrategyV2_IsPureOmitsAllFiveDefaultsAndLeavesBuiltInDefaultByteIdentical()
    {
        var realDefault = JObject.Parse(File.ReadAllText(HifStrategyV2Store.DefaultStrategyPath, Encoding.UTF8));
        Assert.Empty(HifStrategyV2Store.ValidateStrategyV2(realDefault, _catalog));
        var normalizedDefault = HifStrategyV2Store.NormalizeStrategyV2(realDefault);
        Assert.True(JToken.DeepEquals(realDefault, normalizedDefault));

        var doc = HifStrategyV2Store.BlankStrategyV2();
        var shuchu = (JObject)doc["professions"]!["集中"]!;
        shuchu["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 4,
            ["scope"] = "unconfigured_only",
            ["priority"] = JValue.CreateNull(),
            ["prioritize_safe_extra_play"] = true,
            ["exclude_card_ids"] = new JArray()
        };
        shuchu["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
        shuchu["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["upgrade_preference"] = "inherit" }
        };
        shuchu["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22, JValue.CreateNull()));

        var inputSnapshot = doc.ToString();
        var normalized = HifStrategyV2Store.NormalizeStrategyV2(doc);
        Assert.Equal(inputSnapshot, doc.ToString());

        var normShuchu = (JObject)normalized["professions"]!["集中"]!;
        var normEdc = Assert.IsType<JObject>(normShuchu["battle"]!["early_deck_compression"]);
        Assert.Null(normEdc["priority"]);
        Assert.Null(normEdc["prioritize_safe_extra_play"]);
        Assert.Null(normEdc["exclude_card_ids"]);
        Assert.Null(normShuchu["acquisition"]!["swap_out_upgrade_policy"]);
        Assert.Empty((JObject)normShuchu["acquisition"]!["swap_out_options"]!);
        Assert.Null(normShuchu["drinks"]!["battle_rules"]![0]!["max_uses_per_turn"]);
    }

    [Fact]
    public void StoreSaveAndReload_RoundTripsAllFiveFieldsUnderInvariantAndCommaDecimalCultures()
    {
        var prevCulture = CultureInfo.CurrentCulture;
        try
        {
            CultureInfo.CurrentCulture = CultureInfo.GetCultureInfo("de-DE");
            var store = HifStrategyV2Store.Load();

            var battle = store.Battle("集中");
            HifStrategyV2Store.SetEarlyDeckCompression(
                battle,
                new HifEarlyDeckCompressionConfig(true, 5, "include_configured", 11.5, false, [816, 762, 816]));

            var acq = store.Acquisition("集中");
            HifStrategyV2Store.SetSwapOutUpgradePolicy(acq, "inherit_for_preferred");
            HifStrategyV2Store.SetSwapOutCardUpgradePreference(acq, 667, "prefer_upgraded");
            ((JObject)acq["swap_out_options"]!)["111"] = new JObject { ["upgrade_preference"] = "inherit" };

            var drinks = store.Drinks("集中");
            drinks["battle_rules"] = new JArray(
                MakeDrinkRule(22, new JValue(1)),
                MakeDrinkRule(12, JValue.CreateNull()));

            store.Save();

            var reloaded = HifStrategyV2Store.Load();
            var rEdc = HifStrategyV2Store.EffectiveEarlyDeckCompression(reloaded.Battle("集中"));
            Assert.True(rEdc.Enabled);
            Assert.Equal(5, rEdc.MinRemainingTurns);
            Assert.Equal("include_configured", rEdc.Scope);
            Assert.Equal(11.5, rEdc.Priority!.Value, 9);
            Assert.False(rEdc.PrioritizeSafeExtraPlay);
            Assert.Equal([816, 762], rEdc.ExcludeCardIds);

            Assert.Equal("inherit_for_preferred", HifStrategyV2Store.GetSwapOutUpgradePolicy(reloaded.Acquisition("集中")));
            Assert.Equal("prefer_upgraded", HifStrategyV2Store.GetSwapOutCardUpgradePreference(reloaded.Acquisition("集中"), 667));
            Assert.Null(reloaded.Acquisition("集中")["swap_out_options"]!["111"]);

            var rRules = (JArray)reloaded.Drinks("集中")["battle_rules"]!;
            Assert.Equal(1, HifStrategyV2Store.GetDrinkRuleMaxUsesPerTurn((JObject)rRules[0]));
            Assert.Null(((JObject)rRules[1])["max_uses_per_turn"]);

            // Invalid save must be blocked without touching disk
            var diskBefore = File.ReadAllBytes(HifStrategyV2Store.StrategyPath);
            reloaded.Drinks("集中")["battle_rules"]![0]!["max_uses_per_turn"] = 0;
            Assert.Throws<InvalidOperationException>(() => reloaded.Save());
            Assert.Equal(diskBefore, File.ReadAllBytes(HifStrategyV2Store.StrategyPath));
        }
        finally
        {
            CultureInfo.CurrentCulture = prevCulture;
        }
    }

    [Fact]
    public void DefaultStrategyDiff_DisplaysAllFiveFieldsCleanlyAndOmitsDefaultsWithoutPollution()
    {
        // 1. Blank profession with explicit default values remains blank
        var blankWithExplicitDefaults = HifStrategyV2Store.BlankStrategyV2();
        var blankProf = (JObject)blankWithExplicitDefaults["professions"]!["好调"]!;
        blankProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = false,
            ["priority"] = 11.5,
            ["prioritize_safe_extra_play"] = false,
            ["exclude_card_ids"] = new JArray(816)
        };
        blankProf["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
        blankProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["upgrade_preference"] = "inherit" }
        };
        Assert.True(HifDefaultStrategyDiff.IsBlankDefaultProfession(blankProf, "好调"));

        // 2. Non-default values produce accurate diffs, clean Chinese summaries, and converge on ApplySelected
        var defaultDoc = HifStrategyV2Store.BlankStrategyV2();
        var defProf = (JObject)defaultDoc["professions"]!["集中"]!;
        defProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 4,
            ["scope"] = "unconfigured_only",
            ["priority"] = 11.5,
            ["prioritize_safe_extra_play"] = false,
            ["exclude_card_ids"] = new JArray(816, 762)
        };
        defProf["acquisition"]!["swap_out_upgrade_policy"] = "inherit_for_preferred";
        defProf["acquisition"]!["swap_out_card_ids"] = new JArray(667);
        defProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject
            {
                ["prefer_uncustomized"] = true,
                ["allow_customized"] = false,
                ["upgrade_preference"] = "prefer_upgraded"
            }
        };
        defProf["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22, new JValue(1)));

        var userDoc = HifStrategyV2Store.BlankStrategyV2();
        userDoc["professions"]!["集中"]!["acquisition"]!["swap_out_card_ids"] = new JArray(667);
        userDoc["professions"]!["集中"]!["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["prefer_uncustomized"] = true, ["allow_customized"] = false }
        };
        userDoc["professions"]!["集中"]!["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22));

        var report = HifDefaultStrategyDiff.BuildDiff(
            userDoc,
            defaultDoc,
            "集中",
            cardNameResolver: _catalog.CardName,
            drinkNameResolver: _catalog.DrinkName);

        var battleEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyBattleSettings);
        Assert.Equal(HifDefaultDiffKind.Modified, battleEntry.Kind);
        Assert.Contains("限1回卡插入位=11.5", battleEntry.DefaultSummary);
        Assert.Contains("先打安全再动卡=关", battleEntry.DefaultSummary);
        Assert.Contains("不参与早中期优先出限1回卡 2 张", battleEntry.DefaultSummary);
        AssertNoBannedTerms(battleEntry.DefaultSummary);
        AssertNoBannedTerms(battleEntry.UserSummary);

        var acqSettingsEntry = Assert.Single(report.Entries, e => e.Key == HifDefaultStrategyDiff.KeyAcquisitionSettings);
        Assert.Equal(HifDefaultDiffKind.Modified, acqSettingsEntry.Kind);
        Assert.Contains("换出强化卡策略=不继承 +：优先换出未强化版", acqSettingsEntry.UserSummary);
        Assert.Contains("换出强化卡策略=仅优先获取卡继承 +：换出强化版（其余换未强化版）", acqSettingsEntry.DefaultSummary);
        AssertNoBannedTerms(acqSettingsEntry.DefaultSummary);
        AssertNoBannedTerms(acqSettingsEntry.UserSummary);

        var swap667Entry = Assert.Single(report.Entries, e => e.Key == "swap_out_cards:667");
        Assert.Equal(HifDefaultDiffKind.Modified, swap667Entry.Kind);
        Assert.DoesNotContain("强化偏好", swap667Entry.UserSummary);
        Assert.Contains("强化偏好=优先换出强化版", swap667Entry.DefaultSummary);
        AssertNoBannedTerms(swap667Entry.DefaultSummary);

        var drink22Entry = Assert.Single(report.Entries, e => e.Key == "drink_rules:22");
        Assert.Equal(HifDefaultDiffKind.Modified, drink22Entry.Kind);
        Assert.DoesNotContain("单回合最多", drink22Entry.UserSummary);
        Assert.Contains("单回合最多 1 瓶", drink22Entry.DefaultSummary);
        AssertNoBannedTerms(drink22Entry.DefaultSummary);

        var allKeys = report.Entries.Select(e => e.Key).ToHashSet(StringComparer.Ordinal);
        var applied = HifDefaultStrategyDiff.ApplySelected(userDoc, defaultDoc, "集中", allKeys);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(applied, defaultDoc, "集中").HasChanges);

        // 3. Explicit default values in defaultDoc vs omitted in userDoc -> zero false diffs
        var equivDefault = HifStrategyV2Store.BlankStrategyV2();
        var eqProf = (JObject)equivDefault["professions"]!["集中"]!;
        eqProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 4,
            ["scope"] = "unconfigured_only",
            ["priority"] = JValue.CreateNull(),
            ["prioritize_safe_extra_play"] = true,
            ["exclude_card_ids"] = new JArray()
        };
        eqProf["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
        eqProf["acquisition"]!["swap_out_card_ids"] = new JArray(667);
        eqProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject
            {
                ["prefer_uncustomized"] = true,
                ["allow_customized"] = false,
                ["upgrade_preference"] = "inherit"
            }
        };
        eqProf["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22, JValue.CreateNull()));

        var equivUser = HifStrategyV2Store.BlankStrategyV2();
        var eqUserProf = (JObject)equivUser["professions"]!["集中"]!;
        eqUserProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 4,
            ["scope"] = "unconfigured_only"
        };
        eqUserProf["acquisition"]!["swap_out_card_ids"] = new JArray(667);
        eqUserProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject
            {
                ["prefer_uncustomized"] = true,
                ["allow_customized"] = false
            }
        };
        eqUserProf["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22));

        Assert.False(HifDefaultStrategyDiff.BuildDiff(equivUser, equivDefault, "集中").HasChanges);

        // 4. Applying explicit default swap_out_upgrade_policy removes key cleanly
        eqUserProf["acquisition"]!["swap_out_upgrade_policy"] = "prefer_upgraded";
        var resetPolicyDiff = HifDefaultStrategyDiff.BuildDiff(equivUser, equivDefault, "集中");
        Assert.Single(resetPolicyDiff.Entries, e => e.Key == HifDefaultStrategyDiff.KeyAcquisitionSettings);
        var resetApplied = HifDefaultStrategyDiff.ApplySelected(
            equivUser,
            equivDefault,
            "集中",
            new HashSet<string>(StringComparer.Ordinal) { HifDefaultStrategyDiff.KeyAcquisitionSettings });
        Assert.Null(resetApplied["professions"]!["集中"]!["acquisition"]!["swap_out_upgrade_policy"]);
        Assert.False(HifDefaultStrategyDiff.BuildDiff(resetApplied, equivDefault, "集中").HasChanges);
    }

    [Fact]
    public void PriorityShare_RoundTripsSummarizesOmitsDefaultsAndRejectsInvalidForAllFiveFields()
    {
        // 1. Default values do not pollute module summaries and are omitted on Export
        var defaultValDoc = HifStrategyV2Store.BlankStrategyV2();
        var dProf = (JObject)defaultValDoc["professions"]!["集中"]!;
        dProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["priority"] = JValue.CreateNull(),
            ["prioritize_safe_extra_play"] = true,
            ["exclude_card_ids"] = new JArray()
        };
        dProf["acquisition"]!["swap_out_upgrade_policy"] = "prefer_unupgraded";
        dProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject { ["upgrade_preference"] = "inherit" }
        };
        dProf["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22, JValue.CreateNull()));

        var defaultPkg = HifPriorityShare.Export(defaultValDoc, "集中", HifPriorityShare.AllModules, _catalog);
        var defaultEdc = Assert.IsType<JObject>(defaultPkg["data"]!["battle"]!["early_deck_compression"]);
        Assert.Null(defaultEdc["priority"]);
        Assert.Null(defaultEdc["prioritize_safe_extra_play"]);
        Assert.Null(defaultEdc["exclude_card_ids"]);
        Assert.Null(defaultPkg["data"]!["acquisition"]!["swap_out_upgrade_policy"]);
        Assert.Empty((JObject)defaultPkg["data"]!["acquisition"]!["swap_out_options"]!);
        Assert.Null(defaultPkg["data"]!["drinks"]!["battle_rules"]![0]!["max_uses_per_turn"]);

        var defaultBattleSummary = HifPriorityShare.SummarizeModule(defaultPkg, "battle", _catalog);
        Assert.Contains("早中期优先出限1回卡（剩余回合≥4，仅未配置的限1回卡）", defaultBattleSummary);
        Assert.DoesNotContain("限1回卡插入位", defaultBattleSummary);
        Assert.DoesNotContain("先打安全再动卡", defaultBattleSummary);
        Assert.DoesNotContain("不参与早中期优先出限1回卡", defaultBattleSummary);
        Assert.DoesNotContain("换出强化卡策略", HifPriorityShare.SummarizeModule(defaultPkg, "acquisition", _catalog));
        Assert.DoesNotContain("单卡换出强化偏好", HifPriorityShare.SummarizeModule(defaultPkg, "acquisition", _catalog));
        Assert.DoesNotContain("单回合最多", HifPriorityShare.SummarizeModule(defaultPkg, "drinks", _catalog));

        // 2. Non-default values round-trip cleanly and appear in summaries
        var richDoc = HifStrategyV2Store.BlankStrategyV2();
        var rProf = (JObject)richDoc["professions"]!["集中"]!;
        rProf["battle"]!["early_deck_compression"] = new JObject
        {
            ["enabled"] = true,
            ["min_remaining_turns"] = 5,
            ["scope"] = "include_configured",
            ["priority"] = 11.5,
            ["prioritize_safe_extra_play"] = false,
            ["exclude_card_ids"] = new JArray(816, 762)
        };
        rProf["acquisition"]!["swap_out_upgrade_policy"] = "prefer_upgraded";
        rProf["acquisition"]!["swap_out_card_ids"] = new JArray(667);
        rProf["acquisition"]!["swap_out_options"] = new JObject
        {
            ["667"] = new JObject
            {
                ["prefer_uncustomized"] = true,
                ["allow_customized"] = false,
                ["upgrade_preference"] = "prefer_unupgraded"
            }
        };
        rProf["drinks"]!["battle_rules"] = new JArray(
            MakeDrinkRule(22, new JValue(1)),
            MakeDrinkRule(12, new JValue(2)));

        var richPkg = HifPriorityShare.Export(richDoc, "集中", HifPriorityShare.AllModules, _catalog);
        var battleSummary = HifPriorityShare.SummarizeModule(richPkg, "battle", _catalog);
        var acqSummary = HifPriorityShare.SummarizeModule(richPkg, "acquisition", _catalog);
        var drinksSummary = HifPriorityShare.SummarizeModule(richPkg, "drinks", _catalog);

        Assert.Contains("限1回卡插入位=11.5", battleSummary);
        Assert.Contains("先打安全再动卡=关", battleSummary);
        Assert.Contains("不参与早中期优先出限1回卡 2 张", battleSummary);
        Assert.Contains("换出强化卡策略=全部继承 +：优先换出强化版", acqSummary);
        Assert.Contains("单卡换出强化偏好 1 张", acqSummary);
        Assert.Contains("单回合最多 1/2 瓶（2 条）", drinksSummary);

        AssertNoBannedTerms(battleSummary);
        AssertNoBannedTerms(acqSummary);
        AssertNoBannedTerms(drinksSummary);

        // Single drink rule summary uses exact concise format "单回合最多 1 瓶"
        var singleDrinkPkg = (JObject)richPkg.DeepClone();
        singleDrinkPkg["data"]!["drinks"]!["battle_rules"] = new JArray(MakeDrinkRule(22, new JValue(1)));
        Assert.Contains("单回合最多 1 瓶", HifPriorityShare.SummarizeModule(singleDrinkPkg, "drinks", _catalog));
        Assert.DoesNotContain("（1 条）", HifPriorityShare.SummarizeModule(singleDrinkPkg, "drinks", _catalog));

        // Round-trip Import -> Export
        var imported = HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), richPkg, "集中", HifPriorityShare.AllModules, _catalog);
        var reExported = HifPriorityShare.Export(imported, "集中", HifPriorityShare.AllModules, _catalog);
        Assert.True(JToken.DeepEquals(richPkg, reExported));

        // 3. Invalid share payloads rejected by ValidateErrors & Import
        var invalidMutations = new Action<JObject>[]
        {
            p => p["data"]!["battle"]!["early_deck_compression"]!["priority"] = -1,
            p => p["data"]!["battle"]!["early_deck_compression"]!["prioritize_safe_extra_play"] = "false",
            p => p["data"]!["battle"]!["early_deck_compression"]!["exclude_card_ids"] = new JArray(999999),
            p => p["data"]!["acquisition"]!["swap_out_upgrade_policy"] = "bogus_policy",
            p => p["data"]!["acquisition"]!["swap_out_options"]!["667"]!["upgrade_preference"] = "bogus_pref",
            p => p["data"]!["drinks"]!["battle_rules"]![0]!["max_uses_per_turn"] = 0
        };
        foreach (var mutate in invalidMutations)
        {
            var badPkg = (JObject)richPkg.DeepClone();
            mutate(badPkg);
            Assert.NotEmpty(HifPriorityShare.ValidateErrors(badPkg, "集中", _catalog));
            Assert.Throws<InvalidOperationException>(() =>
                HifPriorityShare.Import(HifStrategyV2Store.BlankStrategyV2(), badPkg, "集中", HifPriorityShare.AllModules, _catalog));
        }
    }

    [Fact]
    public void HudMetricLabelsAndStanceBadges_UseUnifiedPlayerTerminology()
    {
        Assert.Equal("是否与末回合同属性", HifStrategyV2Store.HudMetricLabels["is_final_attr_turn"]);
        Assert.Equal("当前得分倍率", HifStrategyV2Store.HudMetricLabels["multiplier_pct"]);
        Assert.Equal("体力百分比", HifStrategyV2Store.HudMetricLabels["stamina_pct"]);
        Assert.DoesNotContain("%", HifStrategyV2Store.HudMetricLabels["multiplier_pct"], StringComparison.Ordinal);
        Assert.DoesNotContain("%", HifStrategyV2Store.HudMetricLabels["stamina_pct"], StringComparison.Ordinal);

        var tempSemPath = Path.Combine(_sandbox.FullName, "temp_semantics.json");
        File.WriteAllText(tempSemPath, """
        {
          "cards": {
            "100": {
              "rarity": "SR",
              "traits": {
                "stance_change": "strong"
              }
            }
          },
          "customizations": {}
        }
        """, Encoding.UTF8);
        var sem = HifCardSemanticsCatalog.LoadOptional(tempSemPath);
        var badges = sem.GetSemanticBadges(100);
        Assert.Contains("強気", badges);
        Assert.DoesNotContain("强气", badges);
    }

    [Fact]
    public void FormatValidationErrorForUser_TranslatesPathsIdsAndTermsWhilePreservingRawValidators()
    {
        // 1. 饮料规则 hud_condition 缺少战斗条件
        var hudCondRaw = "professions.集中.drinks.battle_rules[0].conditions: hud_condition 触发至少需要 1 条战斗条件";
        var hudCondUser = HifStrategyV2Store.FormatValidationErrorForUser(hudCondRaw, _catalog);
        Assert.Equal("【集中 · 饮料规则 #1】按战斗条件触发至少需要 1 条战斗条件", hudCondUser);
        AssertNoBannedTerms(hudCondUser);

        // 2. 饮料规则 remaining_turn 缺少 turn
        var remTurnRaw = "professions.集中.drinks.battle_rules[1].turn: remaining_turn 触发必须提供 turn 或 remaining_turns 条件";
        var remTurnUser = HifStrategyV2Store.FormatValidationErrorForUser(remTurnRaw, _catalog);
        Assert.Contains("【集中 · 饮料规则 #2】", remTurnUser);
        Assert.Contains("按剩余回合触发", remTurnUser);
        Assert.Contains("剩余回合", remTurnUser);
        Assert.DoesNotContain("remaining_turn", remTurnUser);
        AssertNoBannedTerms(remTurnUser);

        // 3. 编排重复起始卡：card_id 解析为目录卡名；无 catalog 时回退为 卡牌 #ID
        var dupSeqRaw = "professions.集中.battle.play_sequences[0]: 重复起始卡 card_id=163（同一起始卡仅允许一条编排）";
        var dupSeqUser = HifStrategyV2Store.FormatValidationErrorForUser(dupSeqRaw, _catalog);
        Assert.Contains("【集中 · 出牌编排 #1】", dupSeqUser);
        Assert.Contains($"「{_catalog.CardName(163)}」", dupSeqUser);
        Assert.DoesNotContain("card_id=", dupSeqUser);
        AssertNoBannedTerms(dupSeqUser);

        var dupSeqNoCatalog = HifStrategyV2Store.FormatValidationErrorForUser(dupSeqRaw, catalog: null);
        Assert.Contains("卡牌 #163", dupSeqNoCatalog);
        Assert.DoesNotContain("card_id=", dupSeqNoCatalog);

        // 4. 左侧状态 Fail-Safe：底层 ValidateHudCondition 仍保留原始 Fail-Safe 文本，用户格式化层转为中文玩家措辞
        var rawFailSafeErrs = HifStrategyV2Store.ValidateHudCondition(
            new JObject { ["metric"] = "buff:concentration", ["op"] = "==", ["value"] = 0 },
            "professions.集中.battle.card_rules[0].conditions[2]");
        var rawFailSafe = Assert.Single(rawFailSafeErrs);
        Assert.Contains("Fail-Safe", rawFailSafe);
        var userFailSafe = HifStrategyV2Store.FormatValidationErrorForUser(rawFailSafe, _catalog);
        Assert.Contains("【集中 · 单卡条件规则 #1 · 战斗条件 #3】", userFailSafe);
        Assert.Contains("左侧状态 · 集中", userFailSafe);
        Assert.Contains("不支持判断为 0 或不存在，阈值至少为 1", userFailSafe);
        Assert.DoesNotContain("（≥ 1）", userFailSafe);
        Assert.DoesNotContain("Fail-Safe", userFailSafe, StringComparison.OrdinalIgnoreCase);
        Assert.DoesNotContain("buff:concentration", userFailSafe);
        AssertNoBannedTerms(userFailSafe);

        // 5. null 与 -1..4 范围、饮料名、授业分类、share.data 定位
        var nullErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.drinks.battle_rules[0].max_uses_per_turn: 必须是正整数或 null", _catalog);
        Assert.Equal("【集中 · 饮料规则 #1 · 单回合最多使用瓶数】必须是正整数或留空（不限）", nullErr);
        Assert.DoesNotContain("null", nullErr, StringComparison.OrdinalIgnoreCase);
        AssertNoBannedTerms(nullErr);

        var rangeErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.drinks.battle_rules[0].first_battle_max_uses: 必须是 -1..4 整数", _catalog);
        Assert.Contains("【集中 · 饮料规则 #1 · 本战 1 用饮上限】", rangeErr);
        Assert.Contains("-1 表示不限", rangeErr);
        AssertNoBannedTerms(rangeErr);

        var limitErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.drinks.drink_limits.22.max: 必须是 1..4 整数或 null", _catalog);
        Assert.Contains($"【集中 · 饮料持有上限（{_catalog.DrinkName(22)}） · 持有上限】", limitErr);
        Assert.Contains("留空（不限）", limitErr);
        AssertNoBannedTerms(limitErr);

        var catErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.好印象.schedule.lesson1_category: 必须是 好调/集中/不限 之一", _catalog);
        Assert.Contains("【好印象 · 本战流程 · 第 1 次授业分类】", catErr);
        Assert.Contains("好调/好印象/強気", catErr);
        Assert.Contains("集中/元気/全力", catErr);
        AssertNoBannedTerms(catErr);

        var shareErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "share.data.battle.play_sequences[0].pull_source.drink_ids: 配置缺起始卡用饮条件或满5张先腾空位时至少需要 1 瓶饮料", _catalog);
        Assert.Contains("【分享配置 · 出牌编排 #1 · 缺起始卡用饮】", shareErr);
        AssertNoBannedTerms(shareErr);

        // 6. 批量格式化与前缀拼接消息
        var combined = HifStrategyV2Store.FormatValidationErrorForUser(
            $"strategy_v2.json 配置检查失败：{hudCondRaw}；{dupSeqRaw}", _catalog);
        Assert.StartsWith("策略配置检查失败：", combined);
        Assert.Contains("【集中 · 饮料规则 #1】", combined);
        Assert.Contains("【集中 · 出牌编排 #1】", combined);

        var many = Enumerable.Range(0, 7)
            .Select(i => $"professions.集中.drinks.battle_rules[{i}].conditions: hud_condition 触发至少需要 1 条战斗条件")
            .ToList();
        var batch = HifStrategyV2Store.FormatValidationErrorsForUser(many, _catalog);
        Assert.Contains("【集中 · 饮料规则 #1】", batch);
        Assert.Contains("【集中 · 饮料规则 #5】", batch);
        Assert.DoesNotContain("饮料规则 #6", batch);
        Assert.Contains("（另有 2 项错误）", batch);
        AssertNoBannedTerms(batch);

        // 7. 术语修正：烦恼卡、有追加回合 (+N) 时不使用列表、custom_shop 字段、wait_after_success 及普通中文提示透传
        var troubleErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.acquisition.auto_clear_trouble: 必须是布尔值", _catalog);
        Assert.Contains("【集中 · 获取、换出与定制 · 自动清理烦恼卡】", troubleErr);
        Assert.DoesNotContain("困扰", troubleErr);
        AssertNoBannedTerms(troubleErr);

        var noExtraErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.battle.no_extra_turn_card_ids[0]: 无效 card_id 999999", _catalog);
        Assert.Contains("【集中 · 出牌策略 · 有追加回合 (+N) 时不使用列表第 1 项】", noExtraErr);
        Assert.DoesNotContain("不触发追加回合", noExtraErr);
        AssertNoBannedTerms(noExtraErr);

        var shopConsultErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.schedule.custom_shop.consult_buy_drink: 必须是布尔值", _catalog);
        Assert.Contains("【集中 · 本战流程 · 中场定制与商店 · 相谈购买饮料】", shopConsultErr);
        var shopCustomEndErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.schedule.custom_shop.custom_end_buy_drink: 必须是布尔值", _catalog);
        Assert.Contains("【集中 · 本战流程 · 中场定制与商店 · 定制结束后购买饮料】", shopCustomEndErr);
        var shopDrinkReserveErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.schedule.custom_shop.drink_reserve: 必须是非负整数", _catalog);
        Assert.Contains("【集中 · 本战流程 · 中场定制与商店 · 买饮保留 P 点数】", shopDrinkReserveErr);

        var waitAfterErr = HifStrategyV2Store.FormatValidationErrorForUser(
            "professions.集中.battle.play_sequences[0].wait_after_success: 必须是布尔值", _catalog);
        Assert.Contains("【集中 · 出牌编排 #1 · 组合完成后，再次打出起始卡仍空过等待】", waitAfterErr);
        AssertNoBannedTerms(waitAfterErr);

        const string extModMsg = "策略文件已在外部被修改，本次未保存。请点击「放弃修改」重新加载后再编辑。";
        Assert.Equal(extModMsg, HifStrategyV2Store.FormatValidationErrorForUser(extModMsg, _catalog));
        const string cycleMsg = "应用所选出牌编排后将与现有编排形成循环编排，请取消冲突项或先调整已有编排。";
        Assert.Equal(cycleMsg, HifStrategyV2Store.FormatValidationErrorForUser(cycleMsg, _catalog));
    }

    [Fact]
    public void CatalogCustomOptionName_ResolvesKnownOptionAndFallsBackToId()
    {
        var sample = _catalog.CustomOptionsByCardId.First();
        var cardId = sample.Key;
        var opt = sample.Value.First();
        Assert.Equal(opt.Name, _catalog.CustomOptionName(cardId, opt.Id));
        Assert.Equal("#999999", _catalog.CustomOptionName(cardId, 999999));
        Assert.Equal("#101", _catalog.CustomOptionName(999999, 101));
    }

    [Fact]
    public void StoreSave_ExternalModificationMessage_MentionsExternalInsteadOfOtherWindow()
    {
        var store = HifStrategyV2Store.Load();
        var content = File.ReadAllText(HifStrategyV2Store.StrategyPath, Encoding.UTF8);
        File.WriteAllText(HifStrategyV2Store.StrategyPath, content + "\n", Encoding.UTF8);

        var ex = Assert.Throws<InvalidOperationException>(() => store.Save());
        Assert.Contains("外部", ex.Message);
        Assert.DoesNotContain("其他窗口", ex.Message);
    }
}
