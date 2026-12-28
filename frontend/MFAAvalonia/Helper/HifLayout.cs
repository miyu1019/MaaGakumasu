using MFAAvalonia.Extensions.MaaFW;
using Newtonsoft.Json.Linq;
using System;
using System.IO;
using System.Linq;

namespace MFAAvalonia.Helper;

/// <summary>Single-layer HIF layout owns tasks/resources; updates use this Fork's HIF Releases.</summary>
public static class HifLayout
{
    public static bool IsIndependent =>
        File.Exists(Path.Combine(AppPaths.DataRoot, "tasks", "produce_hif.json"))
        || File.Exists(Path.Combine(AppPaths.DataRoot, "assets", "tasks", "produce_hif.json"))
        || File.Exists(Path.Combine(AppPaths.DataRoot, "hif-build-info.json"));

    public static string ImageRoot
    {
        get
        {
            var runtime = Path.Combine(AppPaths.DataRoot, "resource", "base", "image");
            if (Directory.Exists(runtime)) return runtime;
            var source = Path.Combine(AppPaths.DataRoot, "assets", "resource", "base", "image");
            return Directory.Exists(source) ? source : runtime;
        }
    }
    public static string PersonalPath(string name) => Path.Combine(AppPaths.DataRoot, "config", "hif", name);
    public static string CatalogPath(string name) => Path.Combine(AppPaths.DataRoot, "extensions", "hif", "catalog", name);
    public static string? LegacyOptionName(string? name) => name?.StartsWith("HIF.", StringComparison.Ordinal) == true ? name[4..] : name;

    /// <summary>任务选项「角色职业」当前选中的职业；未选择时取默认项，无法确定时为集中。</summary>
    public static string ProfessionOf(Extensions.MaaFW.MaaInterface.MaaInterfaceTask? task)
    {
        var selected = task?.Option?.FirstOrDefault(item => item.Name == "HIF.角色职业");
        if (MaaProcessor.Interface?.Option?.TryGetValue("HIF.角色职业", out var definition) != true || definition?.Cases is not { } cases)
            return "集中";
        var index = selected?.Index ?? cases.FindIndex(item => item.Name == definition.DefaultCase);
        return index >= 0 && index < cases.Count ? cases[index].Name ?? "集中" : "集中";
    }

    /// <summary>当前实例任务列表中「HIF本战」所选的职业。</summary>
    public static string ActiveTaskProfession()
    {
        try
        {
            return ProfessionOf(Instances.InstanceTabBarViewModel.ActiveTab?.TaskQueueViewModel
                .TaskItemViewModels.Select(item => item.InterfaceItem).FirstOrDefault(item => item?.Entry == "ProduceHIF"));
        }
        catch (InvalidOperationException)
        {
            // 实例列表尚未初始化时按集中显示。
            return "集中";
        }
    }
    public static string BuildVersionDisplay(string version)
    {
        if (!IsIndependent || string.IsNullOrWhiteSpace(version)) return version;
        var path = Path.Combine(AppPaths.DataRoot, "hif-build-info.json");
        if (!File.Exists(path)) return version;
        try
        {
            var info = JObject.Parse(File.ReadAllText(path));
            var localChanges = info.Value<bool?>("source_dirty") == true ? "（含本地修改）" : "";
            if (info.Value<string>("build_channel") != "autobuild") return version + localChanges;
            var commit = info.Value<string>("source_commit") ?? "";
            var identity = commit[..Math.Min(commit.Length, 7)];
            return $"{version} · AutoBuild 测试版" + (string.IsNullOrWhiteSpace(identity) ? "" : $" · {identity}") + localChanges;
        }
        catch (Exception ex)
        {
            LoggerHelper.Warning($"读取测试版构建标识失败：{ex.Message}");
            return version;
        }
    }
}
