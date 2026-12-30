using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;

namespace MFAAvalonia.Helper;

public static class HifPlaySequenceConfig
{
    public const string ConfigKey = "play_sequences";
    public static readonly string[] Professions = HifStrategyV2Store.Professions;
    public static readonly string[] Policies = ["normal", "reserve_first", "combo_only"];
    public static readonly string[] PolicyLabels = ["可单独出", "首次组合前先不出", "只用于衔接"];

    public static JObject NewRule(int sourceCardId, HifStrategyCatalog catalog)
    {
        var rule = new JObject
        {
            ["id"] = $"seq_{sourceCardId}_{Guid.NewGuid().ToString("N")[..6]}",
            ["name"] = catalog.CardName(sourceCardId),
            ["source_card_id"] = sourceCardId,
            ["target_card_ids"] = new JArray(),
            ["wait_turns"] = 3,
            ["wait_after_success"] = false,
            ["target_policy"] = Policies[0],
            ["conditions"] = new JArray(),
            ["steps"] = new JArray(),
            ["drinks"] = new JObject
            {
                ["before"] = new JArray(),
                ["after"] = new JArray(),
                ["waiting"] = new JArray(),
                ["targets"] = new JObject()
            }
        };
        return Normalize(rule, catalog);
    }

    public static int SourceCardId(JObject rule)
    {
        if (HifStrategyV2Store.IsInt(rule["source_card_id"], out var cid)) return cid;
        if (rule["steps"] is JArray steps)
        {
            foreach (var step in steps.OfType<JObject>())
                if ((string?)step["kind"] == "card" && HifStrategyV2Store.IsInt(step["card_id"], out var scid))
                    return scid;
        }
        return 0;
    }

    public static List<int> Targets(JObject rule)
    {
        var source = SourceCardId(rule);
        if (rule["target_card_ids"] is JArray arr)
        {
            var result = new List<int>();
            foreach (var item in arr)
                if (HifStrategyV2Store.IsInt(item, out var cid) && cid != source && !result.Contains(cid))
                    result.Add(cid);
            return result;
        }
        if (rule["steps"] is JArray steps)
        {
            var result = new List<int>();
            var seenFirst = false;
            foreach (var step in steps.OfType<JObject>())
            {
                if ((string?)step["kind"] != "card" || !HifStrategyV2Store.IsInt(step["card_id"], out var cid)) continue;
                if (!seenFirst) { seenFirst = true; continue; }
                if (cid != source && !result.Contains(cid)) result.Add(cid);
            }
            return result;
        }
        return [];
    }

    public static JObject Normalize(JObject rule, HifStrategyCatalog? catalog = null)
    {
        var source = SourceCardId(rule);
        if (source > 0) rule["source_card_id"] = source;
        if (rule["id"]?.Type != JTokenType.String || string.IsNullOrWhiteSpace((string?)rule["id"]))
            rule["id"] = $"seq_{source}_{Guid.NewGuid().ToString("N")[..6]}";
        var targets = Targets(rule);
        rule["target_card_ids"] = new JArray(targets);
        if (!HifStrategyV2Store.IsInt(rule["wait_turns"], out var wt) || wt < 0 || wt > 6)
            rule["wait_turns"] = targets.Count > 0 ? 3 : 0;
        if (rule["wait_after_success"]?.Type != JTokenType.Boolean)
            rule["wait_after_success"] = false;
        if (rule["target_policy"]?.Type != JTokenType.String || !Policies.Contains((string)rule["target_policy"]!))
            rule["target_policy"] = Policies[0];
        if (rule["conditions"] is not JArray)
            rule["conditions"] = new JArray();

        var drinks = rule["drinks"] as JObject ?? new JObject();
        foreach (var slot in new[] { "before", "after", "waiting" })
            if (drinks[slot] is not JArray) drinks[slot] = new JArray();
        if (targets.Count == 0) drinks["waiting"] = new JArray();
        var oldTargets = drinks["targets"] as JObject ?? new JObject();
        var perTarget = new JObject();
        foreach (var targetId in targets)
        {
            var tKey = targetId.ToString(CultureInfo.InvariantCulture);
            var entry = oldTargets[tKey] as JObject ?? new JObject();
            foreach (var slot in new[] { "before", "after" })
                if (entry[slot] is not JArray) entry[slot] = new JArray();
            perTarget[tKey] = entry;
        }
        drinks["targets"] = perTarget;
        rule["drinks"] = drinks;

        var steps = new JArray();
        foreach (var d in IntIds(drinks["before"]))
            steps.Add(new JObject { ["kind"] = "drink", ["drink_id"] = d });
        if (source > 0)
            steps.Add(new JObject { ["kind"] = "card", ["card_id"] = source });
        if (targets.Count > 0)
        {
            foreach (var d in IntIds(drinks["waiting"]))
                steps.Add(new JObject { ["kind"] = "drink", ["drink_id"] = d });
            foreach (var tid in targets)
                steps.Add(new JObject { ["kind"] = "card", ["card_id"] = tid });
        }
        foreach (var d in IntIds(drinks["after"]))
            steps.Add(new JObject { ["kind"] = "drink", ["drink_id"] = d });
        rule["steps"] = steps;

        HifStrategyV2Store.NormalizePullSource(rule, removeWhenIncomplete: true);

        if (catalog != null && source > 0)
        {
            var startName = catalog.CardName(source);
            rule["name"] = targets.Count > 0
                ? $"{startName} -> {string.Join("/", targets.Take(2).Select(catalog.CardName))}"
                : startName;
        }
        return rule;
    }

    public static JArray Slot(JObject rule, string slot, int? targetCardId = null)
    {
        var drinks = rule["drinks"] as JObject ?? (JObject)(rule["drinks"] = new JObject());
        if (targetCardId is not { } tid)
        {
            if (drinks[slot] is not JArray arr) drinks[slot] = arr = new JArray();
            return arr;
        }
        var perTarget = drinks["targets"] as JObject ?? (JObject)(drinks["targets"] = new JObject());
        var key = tid.ToString(CultureInfo.InvariantCulture);
        var entry = perTarget[key] as JObject ?? (JObject)(perTarget[key] = new JObject());
        if (entry[slot] is not JArray tArr) entry[slot] = tArr = new JArray();
        return tArr;
    }

    public static JObject? GetPullSource(JObject rule) =>
        rule["pull_source"] as JObject;

    public static List<int> PullSourceDrinkIds(JObject rule)
    {
        var result = new List<int>();
        var seen = new HashSet<int>();
        foreach (var id in IntIds(GetPullSource(rule)?["drink_ids"]))
        {
            if (id > 0 && seen.Add(id))
                result.Add(id);
        }
        return result;
    }

    public static JArray PullSourceConditions(JObject rule)
    {
        if (GetPullSource(rule) is not { } ps)
            return new JArray();
        if (ps["conditions"] is not JArray arr)
            ps["conditions"] = arr = new JArray();
        return arr;
    }

    public static bool PullSourceMakeHandRoom(JObject rule) =>
        GetPullSource(rule)?["make_hand_room"] is { Type: JTokenType.Boolean } tok && (bool)tok!;

    public static void SetPullSource(JObject rule, IEnumerable<int> drinkIds, JArray? conditions = null, bool makeHandRoom = false)
    {
        var cleanDrinks = new List<int>();
        var seen = new HashSet<int>();
        foreach (var id in drinkIds)
        {
            if (id > 0 && seen.Add(id))
                cleanDrinks.Add(id);
        }
        if (Targets(rule).Count == 0 || cleanDrinks.Count == 0)
        {
            ClearPullSource(rule);
            return;
        }
        var ps = new JObject
        {
            ["drink_ids"] = new JArray(cleanDrinks),
            ["conditions"] = conditions != null ? (JArray)conditions.DeepClone() : new JArray()
        };
        if (makeHandRoom)
            ps["make_hand_room"] = true;
        rule["pull_source"] = ps;
    }

    public static void ClearPullSource(JObject rule) =>
        rule.Remove("pull_source");

    public static bool IsEmpty(JObject rule) =>
        Targets(rule).Count == 0 && Slot(rule, "before").Count == 0 && Slot(rule, "after").Count == 0;

    public static IEnumerable<int> DrinkUses(JObject rule)
    {
        foreach (var slot in new[] { "before", "after", "waiting" })
            foreach (var id in IntIds(Slot(rule, slot))) yield return id;
        foreach (var tid in Targets(rule))
            foreach (var slot in new[] { "before", "after" })
                foreach (var id in IntIds(Slot(rule, slot, tid))) yield return id;
        foreach (var id in PullSourceDrinkIds(rule))
            yield return id;
    }

    public static JObject? FindBySource(JArray sequences, int sourceCardId) =>
        sequences.OfType<JObject>().FirstOrDefault(seq => SourceCardId(seq) == sourceCardId);

    public static bool WouldCycle(JArray sequences, int startCardId, int candidateCardId)
    {
        if (candidateCardId == startCardId) return true;
        var seen = new HashSet<int>();
        var stack = new Stack<int>();
        stack.Push(candidateCardId);
        while (stack.Count > 0)
        {
            var current = stack.Pop();
            if (current == startCardId) return true;
            if (!seen.Add(current) || FindBySource(sequences, current) is not { } rule) continue;
            foreach (var next in Targets(rule)) stack.Push(next);
        }
        return false;
    }

    public static void Validate(JArray sequences, HifStrategyCatalog catalog)
    {
        var errors = HifStrategyV2Store.ValidatePlaySequences(sequences, catalog);
        if (errors.Count > 0)
            throw new InvalidOperationException(string.Join("；", errors.Take(5)));
    }

    private static IEnumerable<int> IntIds(JToken? token)
    {
        if (token is not JArray arr) yield break;
        foreach (var item in arr)
            if (HifStrategyV2Store.IsInt(item, out var id))
                yield return id;
    }
}
