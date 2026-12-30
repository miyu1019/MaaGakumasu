using System.Reflection;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>专项 QA ①：旧 v1 策略文件自动原样归档至 backup/legacy_v1_*、初始化 strategy_v2.json 与顶部可关闭横幅验证。</summary>
internal static class LegacyV1ArchiveQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static object Field(object instance, string name) =>
        instance.GetType().GetField(name, BindingFlags.NonPublic | BindingFlags.Instance)!.GetValue(instance)!;
    static void Pump() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }

    public static void Run(string root)
    {
        var hifConfigDir = Path.Combine(root, "config", "hif");
        var backupRoot = Path.Combine(root, "backup");
        var backupExistedBefore = Directory.Exists(backupRoot);
        var existingBackups = backupExistedBefore
            ? Directory.GetDirectories(backupRoot).ToHashSet(StringComparer.OrdinalIgnoreCase)
            : new HashSet<string>(StringComparer.OrdinalIgnoreCase);

        var originalFiles = Directory.Exists(hifConfigDir)
            ? Directory.GetFiles(hifConfigDir).ToDictionary(p => p, File.ReadAllBytes)
            : new Dictionary<string, byte[]>();

        string? createdArchiveDir = null;
        Window? host1 = null;
        Window? host2 = null;
        Window? host3 = null;
        try
        {
            // 模拟旧版 v1 升级用户目录：无 strategy_v2.json，仅含 3 份旧 v1 个人策略文件。
            Directory.CreateDirectory(hifConfigDir);
            foreach (var file in Directory.GetFiles(hifConfigDir)) File.Delete(file);

            var legacyPayloads = new Dictionary<string, byte[]>(StringComparer.Ordinal)
            {
                ["cards_priority.json"] = System.Text.Encoding.UTF8.GetBytes("{\"priority_profiles\":{\"集中\":[{\"key\":\"脚光+\",\"priority\":1}]}}\n"),
                ["hif_drink_profiles.json"] = System.Text.Encoding.UTF8.GetBytes("{\"schema_version\":1,\"profiles\":{\"集中\":[{\"id\":22}]}}\n"),
                ["hif_custom_card_selection.json"] = System.Text.Encoding.UTF8.GetBytes("{\"version\":2,\"profiles\":{\"集中\":{\"547\":{\"73\":2}}}}\n")
            };
            foreach (var (name, bytes) in legacyPayloads)
                File.WriteAllBytes(Path.Combine(hifConfigDir, name), bytes);

            // 打开「HIF 策略」页：应自动原样归档旧文件、生成 strategy_v2.json、写 .legacy_v1_archived.json 并展示顶部横幅。
            var view = new HifStrategyView();
            host1 = QaHost.Window(view);
            host1.Width = 1100; host1.Height = 760; host1.Background = Brushes.White;
            host1.Show(); Pump();

            var banner = (Border)Field(view, "_legacyBanner");
            var titleText = ((TextBlock)Field(view, "_legacyBannerTitle")).Text ?? "";
            var bodyText = ((TextBlock)Field(view, "_legacyBannerBody")).Text ?? "";
            Check(banner.Name == "LegacyV1ArchiveBanner" && banner.IsVisible, "Legacy v1 archive banner was not shown");
            Check(titleText.Contains("新版策略格式") && titleText.Contains("归档"), "Banner title missing upgrade/archive wording: " + titleText);
            Check(bodyText.Contains("convert_legacy_config_转换旧版配置.bat", StringComparison.Ordinal),
                "Banner body missing legacy converter batch script hint: " + bodyText);
            foreach (var name in legacyPayloads.Keys)
                Check(bodyText.Contains(name), "Banner body did not list archived legacy file: " + name);

            // 验证磁盘归档内容逐字节一致，且原 config/hif/ 下的旧 v1 文件已移除。
            Check(File.Exists(HifStrategyV2Store.ArchiveMarkerPath), ".legacy_v1_archived.json marker was not created");
            var marker = HifStrategyV2Store.ReadLegacyArchiveMarker();
            Check(marker != null && marker.LegacyFiles.Count == 3 && !string.IsNullOrWhiteSpace(marker.ArchiveDir),
                "Archive marker metadata incomplete");
            createdArchiveDir = marker!.ArchiveDir;
            Check(Directory.Exists(createdArchiveDir) && marker.ArchiveRelDir.StartsWith("backup/legacy_v1_", StringComparison.Ordinal),
                "Archive directory path invalid: " + marker.ArchiveRelDir);
            Check(bodyText.Contains(marker.ArchiveRelDir), "Banner body did not show archive path: " + bodyText);

            foreach (var (name, expectedBytes) in legacyPayloads)
            {
                var archivedFile = Path.Combine(createdArchiveDir, name);
                Check(File.Exists(archivedFile) && File.ReadAllBytes(archivedFile).SequenceEqual(expectedBytes),
                    "Archived legacy file missing or bytes altered: " + name);
                Check(!File.Exists(Path.Combine(hifConfigDir, name)),
                    "Legacy v1 file was not removed from config/hif after archiving: " + name);
            }

            // 验证新生成的 strategy_v2.json 合法且为整数主键。
            Check(File.Exists(HifStrategyV2Store.StrategyPath), "strategy_v2.json was not initialized");
            var catalog = HifStrategyCatalog.Load();
            var initializedDoc = JObject.Parse(File.ReadAllText(HifStrategyV2Store.StrategyPath));
            var validationErrors = HifStrategyV2Store.ValidateStrategyV2(initializedDoc, catalog);
            Check(validationErrors.Count == 0, "Initialized strategy_v2.json failed validation: " + string.Join("; ", validationErrors));

            using (var shot = new RenderTargetBitmap(new PixelSize((int)host1.Width, (int)host1.Height)))
            {
                shot.Render(host1);
                shot.Save(Path.Combine(root, "debug", "legacy-v1-archive-banner.png"), new PngBitmapEncoderOptions());
            }

            // 点击「知道了（关闭提示）」按钮：隐藏横幅并删除 .legacy_v1_archived.json。
            var dismissBtn = banner.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "DismissLegacyBannerButton");
            dismissBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Pump();
            Check(!banner.IsVisible, "Dismissing banner did not hide LegacyV1ArchiveBanner");
            Check(!File.Exists(HifStrategyV2Store.ArchiveMarkerPath), "Dismissing banner did not delete .legacy_v1_archived.json");

            // 修改并保存 strategy_v2.json 后重新打开策略页：横幅保持隐藏且不覆写用户修改。
            var store = (HifStrategyV2Store)Field(view, "_store");
            store.Battle("集中")["unknown_priority"] = 9.5m;
            store.MarkDirty("battle", "集中");
            store.Save();
            host1.Close();
            host1 = null;

            var reopened = new HifStrategyView();
            host2 = QaHost.Window(reopened);
            host2.Show(); Pump();
            Check(!((Border)Field(reopened, "_legacyBanner")).IsVisible, "Dismissed archive banner reappeared on reopen");
            var reopenedStore = (HifStrategyV2Store)Field(reopened, "_store");
            Check((decimal)reopenedStore.Battle("集中")["unknown_priority"]! == 9.5m, "Reopening overwrote user strategy_v2.json");
            host2.Close();
            host2 = null;

            // 场景 2：strategy_v2.json 已存在（且含用户修改 9.5）后，再经 import_settings.ps1 导回旧 v1 文件。
            // 仍须自动原样归档全部旧 v1 文件（含 cards_priority.before_visual_editor.json）、保留已有 strategy_v2.json 并重新展示横幅。
            var reimportedPayloads = new Dictionary<string, byte[]>(StringComparer.Ordinal)
            {
                ["cards_priority.json"] = System.Text.Encoding.UTF8.GetBytes("{\"priority_profiles\":{\"集中\":[{\"key\":\"脚光+\",\"priority\":2}]}}\n"),
                ["cards_priority.before_visual_editor.json"] = System.Text.Encoding.UTF8.GetBytes("{\"snapshot\":true}\n"),
                ["hif_custom_card_selection.json"] = System.Text.Encoding.UTF8.GetBytes("{\"version\":2,\"profiles\":{\"集中\":{\"547\":{\"73\":1}}}}\n"),
                ["hif_drink_profiles.json"] = System.Text.Encoding.UTF8.GetBytes("{\"schema_version\":1,\"profiles\":{\"集中\":[{\"id\":12}]}}\n")
            };
            foreach (var (name, bytes) in reimportedPayloads)
                File.WriteAllBytes(Path.Combine(hifConfigDir, name), bytes);

            var afterImport = new HifStrategyView();
            host3 = QaHost.Window(afterImport);
            host3.Show(); Pump();

            var banner3 = (Border)Field(afterImport, "_legacyBanner");
            var bodyText3 = ((TextBlock)Field(afterImport, "_legacyBannerBody")).Text ?? "";
            Check(banner3.IsVisible, "Legacy v1 archive banner was not shown when strategy_v2.json already existed");
            var marker3 = HifStrategyV2Store.ReadLegacyArchiveMarker();
            Check(marker3 != null && marker3.LegacyFiles.Count == reimportedPayloads.Count,
                "Archive marker missing reimported legacy files");
            Check(Directory.Exists(marker3!.ArchiveDir) && marker3.ArchiveRelDir.StartsWith("backup/legacy_v1_", StringComparison.Ordinal),
                "Second archive directory invalid: " + marker3.ArchiveRelDir);
            Check(bodyText3.Contains(marker3.ArchiveRelDir), "Banner body did not show second archive path: " + bodyText3);
            foreach (var (name, expectedBytes) in reimportedPayloads)
            {
                Check(bodyText3.Contains(name), "Second banner body missing file: " + name);
                var archivedFile = Path.Combine(marker3.ArchiveDir, name);
                Check(File.Exists(archivedFile) && File.ReadAllBytes(archivedFile).SequenceEqual(expectedBytes),
                    "Reimported archived legacy file missing or bytes altered: " + name);
                Check(!File.Exists(Path.Combine(hifConfigDir, name)),
                    "Reimported legacy v1 file was not removed from config/hif: " + name);
            }
            var afterImportStore = (HifStrategyV2Store)Field(afterImport, "_store");
            Check((decimal)afterImportStore.Battle("集中")["unknown_priority"]! == 9.5m,
                "Archiving reimported v1 files overwrote existing user strategy_v2.json");

            var dismissBtn3 = banner3.GetLogicalDescendants().OfType<Button>().Single(b => b.Name == "DismissLegacyBannerButton");
            dismissBtn3.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Pump();
            Check(!banner3.IsVisible && !File.Exists(HifStrategyV2Store.ArchiveMarkerPath),
                "Dismissing second banner failed to clear marker");

            Console.WriteLine("Legacy v1 archive & banner QA passed: byte-identical backup/legacy_v1_*, v2 default init, existing-v2 reimport archive preservation, visible dismissible banner, marker cleanup and reopen preservation.");
        }
        finally
        {
            host1?.Close();
            host2?.Close();
            host3?.Close();
            Pump();

            if (Directory.Exists(hifConfigDir))
            {
                foreach (var file in Directory.GetFiles(hifConfigDir)) File.Delete(file);
                foreach (var (filePath, bytes) in originalFiles) File.WriteAllBytes(filePath, bytes);
            }
            if (createdArchiveDir != null && Directory.Exists(createdArchiveDir))
                Directory.Delete(createdArchiveDir, recursive: true);
            if (Directory.Exists(backupRoot))
            {
                foreach (var dir in Directory.GetDirectories(backupRoot))
                    if (!existingBackups.Contains(dir) && Path.GetFileName(dir).StartsWith("legacy_v1_", StringComparison.Ordinal))
                        Directory.Delete(dir, recursive: true);
                if (!backupExistedBefore && !Directory.EnumerateFileSystemEntries(backupRoot).Any())
                    Directory.Delete(backupRoot);
            }
        }
    }
}
