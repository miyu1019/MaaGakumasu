using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System.Collections.Generic;
using System.Linq;

namespace MFAAvalonia.Extensions.MaaFW;

public class MaaToken
{
    private List<Dictionary<string, JToken>> Tokens = [];


    public void Merge(Dictionary<string, JToken> token)
    {
        Tokens.Add(CloneTokenDictionary(token));
    }

    public bool RemoveNodeProperty(string nodeName, string propertyName)
    {
        var removed = false;
        for (var i = Tokens.Count - 1; i >= 0; i--)
        {
            var layer = Tokens[i];
            if (!layer.TryGetValue(nodeName, out var nodeToken) || nodeToken is not JObject nodeObj)
                continue;

            if (!nodeObj.Remove(propertyName))
                continue;

            removed = true;
            if (nodeObj.Count == 0)
                layer.Remove(nodeName);
            if (layer.Count == 0)
                Tokens.RemoveAt(i);
        }
        return removed;
    }

    public static MaaToken FromDictionary(Dictionary<string, JToken> token)
    {
        MaaToken result = new MaaToken();
        result.Merge(token);
        return result;
    }

    public override string ToString()
    {
        var settings = new JsonSerializerSettings
        {
            Formatting = Formatting.Indented,
            NullValueHandling = NullValueHandling.Ignore,
            DefaultValueHandling = DefaultValueHandling.Ignore
        };
        return JsonConvert.SerializeObject(Tokens, settings);
    }

    private static Dictionary<string, JToken> CloneTokenDictionary(Dictionary<string, JToken> token)
    {
        return token.ToDictionary(
            kv => kv.Key,
            kv => kv.Value.DeepClone());
    }
}
