using System.Collections.Concurrent;
using System.Text;
using Avalonia.Logging;

/// <summary>
/// PanelQa 的 Avalonia 零告警门禁：捕获 Binding / Property / Layout 域下的 Warning 及以上日志，
/// 按 mode 隔离缓冲，存在非预期告警时打印详情并判失败。
/// </summary>
internal sealed class AvaloniaLogGuard : ILogSink
{
    private readonly ILogSink? _inner;
    private readonly ConcurrentQueue<string> _entries = new();

    private AvaloniaLogGuard(ILogSink? inner)
    {
        _inner = inner;
    }

    public static AvaloniaLogGuard Install()
    {
        if (Logger.Sink is AvaloniaLogGuard existing)
            return existing;

        var guard = new AvaloniaLogGuard(Logger.Sink);
        Logger.Sink = guard;
        return guard;
    }

    public void Clear()
    {
        while (_entries.TryDequeue(out _)) { }
    }

    public IReadOnlyList<string> Drain()
    {
        var drained = new List<string>();
        while (_entries.TryDequeue(out var entry))
            drained.Add(entry);
        return drained;
    }

    public void ThrowIfAny(string mode)
    {
        var entries = Drain();
        if (entries.Count == 0)
            return;

        Console.Error.WriteLine($"[PanelQa][AvaloniaLogGuard] mode={mode} captured {entries.Count} unexpected Avalonia warning/error log(s):");
        for (var i = 0; i < entries.Count; i++)
            Console.Error.WriteLine($"  [{i + 1}] {entries[i]}");

        throw new InvalidOperationException(
            $"PanelQa mode '{mode}' emitted {entries.Count} unexpected Avalonia log(s):\n" + string.Join("\n", entries));
    }

    public bool IsEnabled(LogEventLevel level, string area)
        => IsCaptured(level, area) || (_inner?.IsEnabled(level, area) ?? false);

    public void Log(LogEventLevel level, string area, object? source, string messageTemplate)
        => Log(level, area, source, messageTemplate, []);

    public void Log(LogEventLevel level, string area, object? source, string messageTemplate, params object?[] propertyValues)
    {
        if (IsCaptured(level, area))
        {
            var formatted = FormatMessage(messageTemplate, propertyValues);
            var sourceType = source?.GetType().Name ?? "null";
            _entries.Enqueue($"{area} {level}: {formatted} (source={sourceType})");
        }

        if (_inner?.IsEnabled(level, area) == true)
            _inner.Log(level, area, source, messageTemplate, propertyValues);
    }

    private static bool IsCaptured(LogEventLevel level, string area)
        => level >= LogEventLevel.Warning
            && area is LogArea.Binding or LogArea.Property or LogArea.Layout;

    private static string FormatMessage(string template, object?[] propertyValues)
    {
        if (string.IsNullOrEmpty(template) || propertyValues.Length == 0)
            return template ?? string.Empty;

        var builder = new StringBuilder(template.Length + 32);
        var valueIndex = 0;
        var i = 0;
        while (i < template.Length)
        {
            if (template[i] == '{')
            {
                if (i + 1 < template.Length && template[i + 1] == '{')
                {
                    builder.Append('{');
                    i += 2;
                    continue;
                }

                if (valueIndex < propertyValues.Length)
                {
                    var close = template.IndexOf('}', i + 1);
                    if (close > i)
                    {
                        builder.Append(propertyValues[valueIndex++]);
                        i = close + 1;
                        continue;
                    }
                }
            }
            else if (template[i] == '}' && i + 1 < template.Length && template[i + 1] == '}')
            {
                builder.Append('}');
                i += 2;
                continue;
            }

            builder.Append(template[i++]);
        }

        return builder.ToString();
    }
}
