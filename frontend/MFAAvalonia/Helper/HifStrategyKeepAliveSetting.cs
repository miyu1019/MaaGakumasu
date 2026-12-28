using MFAAvalonia.Configuration;
using System;

namespace MFAAvalonia.Helper;

public static class HifStrategyKeepAliveSetting
{
    public static bool Enabled => ConfigurationManager.Current.GetValue(ConfigurationKeys.HifStrategyKeepAlive, true);

    public static event Action<bool>? Changed;

    public static void Apply(bool enabled) => Changed?.Invoke(enabled);
}
