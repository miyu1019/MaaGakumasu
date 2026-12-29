using Avalonia.Threading;
using MFAAvalonia.Extensions;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.IO;
using System.Collections.Concurrent;
using System.Threading;

namespace MFAAvalonia.Helper;

public static class JsonHelper
{
    private static long _saveFailureCount;
    public static long SaveFailureCount => Interlocked.Read(ref _saveFailureCount);
    private static readonly ConcurrentDictionary<string, object> FileLocks = new(StringComparer.OrdinalIgnoreCase);
    private static object FileLock(string path) => FileLocks.GetOrAdd(Path.GetFullPath(path), _ => new object());
    // 加载JSON配置（自动处理线程问题，Newtonsoft.Json 反序列化到实体类时会自动忽略注释）
    public static T LoadJson<T>(string filePath, T defaultValue = default, params JsonConverter[] converters)
    {
        return LoadJson(filePath, defaultValue, null, converters);
    }

    public static T LoadJson<T>(string filePath, T defaultValue = default, Action? errorHandle = null, params JsonConverter[] converters)
    {
        try
        {
            EnsureDirectory(filePath);
            if (!File.Exists(filePath)) return defaultValue;

            string json;
            lock (FileLock(filePath))
                json = File.ReadAllText(filePath);
            // Newtonsoft.Json 反序列化到实体类时会自动忽略注释，支持 JSONC 格式
            return TryDeserialize<T>(json, converters) ?? defaultValue;
        }
        catch (Exception ex) when (IsThreadAccessException(ex) && !Avalonia.Threading.Dispatcher.UIThread.CheckAccess())
        {
            // 线程错误：切换到UI线程重试
            return DispatcherHelper.RunOnMainThread(() => LoadJson(filePath, defaultValue, errorHandle, converters));
        }
        catch (Exception ex)
        {
            errorHandle?.Invoke();
            LoggerHelper.Error($"配置加载失败：{Path.GetFileName(filePath)}", ex);
            return defaultValue;
        }
    }

    // 保存JSON配置（自动处理线程问题）
    public static void SaveJson<T>(string filePath, T config, params JsonConverter[] converters) =>
        TrySaveJson(filePath, config, converters);

    internal static bool TrySaveJson<T>(string filePath, T config, params JsonConverter[] converters)
    {
        try
        {
            WriteAtomic(filePath, TrySerialize(config, converters));
            return true;
        }
        catch (Exception ex) when (IsThreadAccessException(ex) && !Avalonia.Threading.Dispatcher.UIThread.CheckAccess())
        {
            // 线程错误：切换到UI线程重试
            if (HifUpdateService.IsCommitting) { Interlocked.Increment(ref _saveFailureCount); throw; }
            DispatcherHelper.PostOnMainThread(() => SaveJson(filePath, config, converters));
        }
        catch (Exception ex)
        {
            Interlocked.Increment(ref _saveFailureCount);
            if (HifUpdateService.IsCommitting) throw;
            LoggerHelper.Error($"配置保存失败：{Path.GetFileName(filePath)}", ex);
            DispatcherHelper.PostOnMainThread(() => ToastHelper.Error(
                $"配置保存失败：{Path.GetFileName(filePath)}", "原文件已保留，请解除文件占用后重新保存。"));
        }
        return false;
    }

    // Concurrent saves must never share a temporary file. Only serialize the rename.
    internal static void WriteAtomic(string filePath, string json)
    {
        EnsureDirectory(filePath);
        var temporary = filePath + $".{Guid.NewGuid():N}.tmp";
        try
        {
            File.WriteAllText(temporary, json);
            for (var attempt = 0; ; attempt++)
            {
                try
                {
                    lock (FileLock(filePath)) File.Move(temporary, filePath, true);
                    return;
                }
                catch (Exception ex) when (attempt < 7 && (ex is IOException or UnauthorizedAccessException))
                {
                    Thread.Sleep(10 * (attempt + 1));
                }
            }
        }
        catch
        {
            try { File.Delete(temporary); }
            catch (Exception ex) when (ex is IOException or UnauthorizedAccessException) { }
            throw;
        }
    }

    // 加载配置（基于LoadJson）
    public static T LoadConfig<T>(string configName, T defaultValue = default, params JsonConverter[] converters)
    {
        var filePath = GetConfigPath(configName);
        return LoadJson(filePath, defaultValue, converters);
    }

    // 保存配置（基于SaveJson）
    public static void SaveConfig<T>(string configName, T config, params JsonConverter[] converters)
    {
        var filePath = GetConfigPath(configName);
        SaveJson(filePath, config, converters);
    }

    // 辅助方法：确保目录存在
    private static void EnsureDirectory(string filePath)
    {
        var directory = Path.GetDirectoryName(filePath);
        if (!string.IsNullOrEmpty(directory) && !Directory.Exists(directory))
        {
            Directory.CreateDirectory(directory);
            LoggerHelper.Info($"自动创建配置目录：{directory}");
        }
    }

    // 辅助方法：获取配置文件路径
    private static string GetConfigPath(string configName)
    {
        AppPaths.Initialize();
        if (!Directory.Exists(AppPaths.ConfigDirectory))
            Directory.CreateDirectory(AppPaths.ConfigDirectory);
        return Path.Combine(AppPaths.ConfigDirectory, $"{configName}.json");
    }

    // 辅助方法：尝试序列化（带线程错误检测）
    private static string TrySerialize<T>(T value, JsonConverter[] converters)
    {
        var settings = GetSerializerSettings(converters);
        return JsonConvert.SerializeObject(value, settings);
    }

    // 辅助方法：尝试反序列化（带线程错误检测）
    private static T? TryDeserialize<T>(string json, JsonConverter[] converters)
    {
        var settings = GetDeserializerSettings(converters);
        var token = JToken.Parse(json, new JsonLoadSettings
        {
            CommentHandling = CommentHandling.Ignore
        });
        return token.ToObject<T>(JsonSerializer.Create(settings));
    }

    // 辅助方法：创建JSON序列化设置
    private static JsonSerializerSettings GetSerializerSettings(JsonConverter[] converters)
    {
        var settings = new JsonSerializerSettings
        {
            Formatting = Formatting.Indented,
            NullValueHandling = NullValueHandling.Ignore,
            DefaultValueHandling = DefaultValueHandling.Ignore
        };
        if (converters is { Length: > 0 })
        {
            settings.Converters.AddRange(converters);
        }
        return settings;
    }
    
    private static JsonSerializerSettings GetDeserializerSettings(JsonConverter[] converters)
    {
        var settings = new JsonSerializerSettings();
        if (converters is { Length: > 0 })
        {
            settings.Converters.AddRange(converters);
        }
        return settings;
    }
    
    // 辅助方法：判断是否为线程访问错误
    private static bool IsThreadAccessException(Exception ex)
    {
        // 检查是否为Avalonia线程访问异常
        return ex is InvalidOperationException 
            && ex.Message.Contains("Call from invalid thread") 
            || (ex.InnerException != null && IsThreadAccessException(ex.InnerException));
    }
}
