using System.Globalization;
using System.Text;
using System.Xml.Linq;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.LogicalTree;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using MFAAvalonia.Helper;
using MFAAvalonia.Views.Pages.Hif;
using Newtonsoft.Json.Linq;

/// <summary>专项 QA ③：独立侧栏「HIF 战绩」页读取真 data/hif/run_history.jsonl、筛选、KPI 汇总、挂机不锁定、路径防穿越与 CSV/JSON 安全导出。</summary>
internal static class HistoryViewQa
{
    static void Check(bool valid, string message) { if (!valid) throw new Exception(message); }
    static void Pump() { for (var i = 0; i < 3; i++) Dispatcher.UIThread.RunJobs(); }

    public static void Run(string root)
    {
        var tempRoot = Path.Combine(root, "temp", "history-view-qa-" + Guid.NewGuid().ToString("N")[..8]);
        var dataHif = Path.Combine(tempRoot, "data", "hif");
        var shotsDir = Path.Combine(dataHif, "screenshots");
        Directory.CreateDirectory(shotsDir);

        // 写一张真实的 1x1 PNG 完结截图在 data/hif/screenshots/ 内。
        var validShotPath = Path.Combine(shotsDir, "run-win-1.png");
        File.WriteAllBytes(validShotPath, Convert.FromBase64String(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="));
        // 写一张位于 data/hif/ 外部的越界 PNG，验证路径穿越拦截。
        var outsideShotPath = Path.Combine(tempRoot, "secret.png");
        File.WriteAllBytes(outsideShotPath, File.ReadAllBytes(validShotPath));

        var now = DateTimeOffset.UtcNow;
        string Iso(DateTimeOffset dto) => dto.ToString("yyyy-MM-ddTHH:mm:ssZ", CultureInfo.InvariantCulture);

        var lines = new List<string>
        {
            // 1. 今日 集中 优胜 SS+（带公式注入载荷于 detail + 合法截图 + 事件流水）
            new JObject
            {
                ["run_id"] = "run-001",
                ["started_at"] = Iso(now.AddHours(-2).AddMinutes(-12)),
                ["finished_at"] = Iso(now.AddHours(-2)),
                ["duration_sec"] = 720.0,
                ["profession"] = "集中",
                ["outcome"] = "win",
                ["rank"] = "SS+",
                ["final_score"] = 24500,
                ["exam1_score"] = 810000,
                ["exam1_retries"] = 0,
                ["exam2_score"] = 1420000,
                ["exam2_retries"] = 1,
                ["events"] = new JArray(
                    new JObject { ["kind"] = "card_swap", ["detail"] = "=CMD|' /C calc'!A0" },
                    new JObject { ["kind"] = "customize", ["card"] = "国民的アイドル+", ["option"] = "打点+10" },
                    new JObject { ["kind"] = "exam2_retry", ["attempt"] = 1 }),
                ["finish_screenshot"] = "screenshots/run-win-1.png"
            }.ToString(Newtonsoft.Json.Formatting.None),
            // 损坏行 1：截断 JSON
            "{\"run_id\":\"corrupt-truncated\"",
            // 2. 2 天前 集中 本战2败退（越界路径穿越截图）
            new JObject
            {
                ["run_id"] = "=HYPERLINK(\"http://evil\",\"bad\")",
                ["started_at"] = Iso(now.AddDays(-2).AddMinutes(-10)),
                ["finished_at"] = Iso(now.AddDays(-2)),
                ["duration_sec"] = 600.0,
                ["profession"] = "集中",
                ["outcome"] = "exam2_fail",
                ["rank"] = "S+",
                ["final_score"] = 18200,
                ["exam1_score"] = 750000,
                ["exam1_retries"] = 1,
                ["exam2_score"] = 980000,
                ["exam2_retries"] = 2,
                ["events"] = new JArray(new JObject { ["kind"] = "exam2_defeat", ["detail"] = "重试耗尽" }),
                ["finish_screenshot"] = "../../secret.png"
            }.ToString(Newtonsoft.Json.Formatting.None),
            // 损坏行 2：尾随非法 token
            "{\"run_id\":\"bad-trailing\"} trailing",
            // 3. 12 天前 全力 优胜 SSS（绝对路径截图）
            new JObject
            {
                ["run_id"] = "run-003",
                ["started_at"] = Iso(now.AddDays(-12).AddMinutes(-15)),
                ["finished_at"] = Iso(now.AddDays(-12)),
                ["duration_sec"] = 900.0,
                ["profession"] = "全力",
                ["outcome"] = "win",
                ["rank"] = "SSS",
                ["final_score"] = 29800,
                ["exam1_score"] = 920000,
                ["exam1_retries"] = 0,
                ["exam2_score"] = 1850000,
                ["exam2_retries"] = 0,
                ["events"] = new JArray(new JObject { ["kind"] = "use_drink", ["drink"] = "初星黒酢" }),
                ["finish_screenshot"] = validShotPath // 绝对路径必须被拒
            }.ToString(Newtonsoft.Json.Formatting.None),
            // 4. 45 天前 好印象 本战1失败
            new JObject
            {
                ["run_id"] = "run-004",
                ["started_at"] = Iso(now.AddDays(-45).AddMinutes(-8)),
                ["finished_at"] = Iso(now.AddDays(-45)),
                ["duration_sec"] = 480.0,
                ["profession"] = "好印象",
                ["outcome"] = "exam1_fail",
                ["rank"] = "A+",
                ["final_score"] = 12000,
                ["exam1_score"] = 510000,
                ["exam1_retries"] = 0,
                ["exam2_score"] = JValue.CreateNull(),
                ["exam2_retries"] = 0,
                ["events"] = new JArray(),
                ["finish_screenshot"] = "screenshots/not-an-image.exe"
            }.ToString(Newtonsoft.Json.Formatting.None),
            // 损坏行 3：非对象
            "[\"not-an-object\"]",
            // 5. 5 天前 集中 手动停止
            new JObject
            {
                ["run_id"] = "run-005",
                ["started_at"] = Iso(now.AddDays(-5).AddMinutes(-5)),
                ["finished_at"] = Iso(now.AddDays(-5)),
                ["duration_sec"] = 300.0,
                ["profession"] = "集中",
                ["outcome"] = "stopped",
                ["rank"] = JValue.CreateNull(),
                ["final_score"] = JValue.CreateNull(),
                ["exam1_score"] = JValue.CreateNull(),
                ["exam1_retries"] = 0,
                ["exam2_score"] = JValue.CreateNull(),
                ["exam2_retries"] = 0,
                ["events"] = new JArray(new JObject { ["kind"] = "recall_swap_pause", ["mode"] = "manual_first" }),
                ["finish_screenshot"] = JValue.CreateNull()
            }.ToString(Newtonsoft.Json.Formatting.None)
        };

        var historyPath = Path.Combine(dataHif, "run_history.jsonl");
        File.WriteAllLines(historyPath, lines, new UTF8Encoding(false));

        Window? host = null;
        var originalIdle = Instances.RootViewModel.Idle;
        try
        {
            // 1. 验证独立侧栏入口声明（位于 RootViewContent.axaml，与 HifStrategyMenuItem 并列且独立于策略页）。
            var rootContentAxaml = XDocument.Load(Path.Combine(root, "frontend", "MFAAvalonia", "Views", "Mobile", "RootViewContent.axaml"));
            var sideItems = rootContentAxaml.Descendants().Where(e => e.Name.LocalName == "SukiSideMenuItem").ToList();
            var strategyIdx = sideItems.FindIndex(e => e.Attributes().Any(a => a.Name.LocalName == "Name" && a.Value == "HifStrategyMenuItem"));
            var historyIdx = sideItems.FindIndex(e => e.Attributes().Any(a => a.Name.LocalName == "Name" && a.Value == "HifHistoryMenuItem"));
            Check(strategyIdx >= 0 && historyIdx == strategyIdx + 1, "HifHistoryMenuItem missing or not placed right beside HifStrategyMenuItem");

            // 2. 加载 HifHistoryView：断言加载 5 条有效记录、跳过 3 条损坏行、按时间倒序。
            var view = new HifHistoryView(tempRoot);
            host = QaHost.Window(view);
            host.Width = 1120; host.Height = 760; host.Background = Brushes.White;
            host.Show(); Pump();

            Check(view.AllRecords.Count == 5, $"Expected 5 valid runs, got {view.AllRecords.Count}");
            Check(view.CorruptLineCount == 3, $"Expected 3 corrupt lines skipped, got {view.CorruptLineCount}");
            Check(view.FilteredRecords[0].RunId == "run-001" && view.FilteredRecords[^1].RunId == "run-004",
                "Records were not ordered reverse-chronologically");

            // 3. 验证全量 KPI 汇总口径。
            var s = view.CurrentSummary;
            Check(s.TotalRuns == 5 && s.WinCount == 2 && Math.Abs(s.WinRate - 0.4) < 1e-6, $"Win KPI mismatch: {s.WinCount}/{s.TotalRuns} ({s.WinRate})");
            Check(s.Exam1FailCount == 1 && s.Exam2FailCount == 1 && s.StoppedCount == 1 && s.ErrorCount == 0, "Outcome counts mismatch");
            Check(s.FinalScoreMax == 29800 && s.Exam1ScoreMax == 920000 && s.Exam2ScoreMax == 1850000, "Score max mismatch");
            Check(s.TotalRetries == 4 && Math.Abs(s.RetryRate - 0.4) < 1e-6, $"Retry KPI mismatch: total={s.TotalRetries}, rate={s.RetryRate}");
            Check(Math.Abs((s.AvgDurationSec ?? 0) - 600.0) < 1e-6, $"Avg duration mismatch: {s.AvgDurationSec}");
            // 评级分布必须按 SSS > SS+ > S+ > A+ 排序。
            Check(s.RankDistribution.Select(kv => kv.Key).SequenceEqual(new[] { "SSS", "SS+", "S+", "A+" }),
                "Rank distribution order wrong: " + string.Join(",", s.RankDistribution.Select(kv => kv.Key)));

            // 4. 筛选验证：职业 / 结局 / 时间范围（近7天 / 近30天）/ 重置筛选。
            view.SetFilters(profession: "集中");
            Check(view.FilteredRecords.Count == 3 && view.CurrentSummary.WinCount == 1, "Profession filter 集中 failed");
            view.SetFilters(outcome: "win");
            Check(view.FilteredRecords.Count == 1 && view.FilteredRecords[0].RunId == "run-001", "Combined profession+outcome filter failed");
            view.ResetFilters();
            Check(view.FilteredRecords.Count == 5, "ResetFilters did not restore all 5 records");
            view.SetFilters(timeRange: HifHistoryTimeRange.Last7Days);
            Check(view.FilteredRecords.Count == 3, $"Last7Days expected 3 runs, got {view.FilteredRecords.Count}");
            view.SetFilters(timeRange: HifHistoryTimeRange.Last30Days);
            Check(view.FilteredRecords.Count == 4, $"Last30Days expected 4 runs, got {view.FilteredRecords.Count}");
            view.ResetFilters();

            // 5. 完结截图路径防穿越验证。
            var resolvedValid = HifRunHistoryStore.TryResolveScreenshotPath("screenshots/run-win-1.png", tempRoot);
            Check(resolvedValid != null && string.Equals(Path.GetFullPath(resolvedValid), Path.GetFullPath(validShotPath), StringComparison.OrdinalIgnoreCase),
                "Valid screenshot inside data/hif/ failed to resolve");
            foreach (var attack in new[] { "../../secret.png", "../secret.png", validShotPath, "screenshots/not-an-image.exe", "screenshots/missing.png", "/etc/passwd.png" })
                Check(HifRunHistoryStore.TryResolveScreenshotPath(attack, tempRoot) == null, "Path traversal or invalid screenshot was allowed: " + attack);

            // 6. 任务运行中（Idle == false）不锁定刷新/筛选/导出，并能即时读取新落盘记录！
            Instances.RootViewModel.Idle = false;
            Pump();
            var refreshBtn = view.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "刷新");
            var exportCsvBtn = view.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "导出 CSV");
            var exportJsonBtn = view.GetLogicalDescendants().OfType<Button>().Single(b => b.Content as string == "导出 JSON");
            Check(refreshBtn.IsEnabled && exportCsvBtn.IsEnabled && exportJsonBtn.IsEnabled,
                "HifHistoryView locked controls while task is running (Idle == false)");

            // 追加第 6 条实时战绩并点击刷新按钮。
            File.AppendAllText(historyPath, new JObject
            {
                ["run_id"] = "run-live-006",
                ["started_at"] = Iso(now.AddMinutes(-9)),
                ["finished_at"] = Iso(now.AddMinutes(-1)),
                ["duration_sec"] = 480.0,
                ["profession"] = "集中",
                ["outcome"] = "win",
                ["rank"] = "SSS+",
                ["final_score"] = 31200,
                ["exam1_score"] = 950000,
                ["exam1_retries"] = 0,
                ["exam2_score"] = 1980000,
                ["exam2_retries"] = 0,
                ["events"] = new JArray()
            }.ToString(Newtonsoft.Json.Formatting.None) + "\n", new UTF8Encoding(false));
            refreshBtn.RaiseEvent(new RoutedEventArgs(Button.ClickEvent));
            Pump();
            Check(view.AllRecords.Count == 6 && view.FilteredRecords[0].RunId == "run-live-006"
                && view.CurrentSummary.FinalScoreMax == 31200,
                "Live refresh while running failed to pick up appended JSONL run");

            // 7. 安全 CSV（UTF-8 BOM + 15 列 + 公式注入转义）与 JSON（schema_version=1 + summary）导出验证。
            var csvPath = Path.Combine(tempRoot, "export.csv");
            var jsonPath = Path.Combine(tempRoot, "export.json");
            HifRunHistoryStore.WriteCsvFile(csvPath, view.FilteredRecords);
            HifRunHistoryStore.WriteJsonFile(jsonPath, view.FilteredRecords, includeSummary: true);

            var csvBytes = File.ReadAllBytes(csvPath);
            Check(csvBytes.Length > 3 && csvBytes[0] == 0xEF && csvBytes[1] == 0xBB && csvBytes[2] == 0xBF,
                "Exported CSV missing UTF-8 BOM");
            var csvText = Encoding.UTF8.GetString(csvBytes, 3, csvBytes.Length - 3);
            var csvLines = csvText.Split(["\r\n"], StringSplitOptions.RemoveEmptyEntries);
            Check(csvLines.Length == 7, $"Expected 1 header + 6 CSV rows, got {csvLines.Length}");
            Check(csvLines[0] == string.Join(",", HifRunHistoryStore.CsvColumns), "CSV header columns drifted from run_history.py");
            Check(csvText.Contains("'=HYPERLINK("), "Formula injection in run_id was not neutralized with leading apostrophe");
            Check(!csvLines.Skip(1).Any(l => l.StartsWith("=", StringComparison.Ordinal)), "Unescaped '=' formula cell in CSV");

            var exportedJson = JObject.Parse(File.ReadAllText(jsonPath, Encoding.UTF8));
            Check((int?)exportedJson["schema_version"] == 1
                && ((JArray)exportedJson["records"]!).Count == 6
                && (int?)exportedJson["summary"]!["total_runs"] == 6
                && (int?)exportedJson["summary"]!["win_count"] == 3,
                "Exported JSON payload or summary mismatch");

            // 8. S5 / S4+ / S4 / F 完整评级集合加载与从高到低排序校验（与 run_history.py 严格同步）。
            var extRanksPath = Path.Combine(tempRoot, "ext_ranks.jsonl");
            var extRankCases = new (string Id, string Rank, int Score)[]
            {
                ("rank-f", "F", 1200),
                ("rank-s4", "S4", 27500),
                ("rank-s5", "S5", 36800),
                ("rank-s4p", "S4＋", 31500),
                ("rank-sssp", "SSS+", 24100),
            };
            File.WriteAllLines(extRanksPath, extRankCases.Select(c => new JObject
            {
                ["run_id"] = c.Id,
                ["started_at"] = Iso(now.AddMinutes(-20)),
                ["finished_at"] = Iso(now.AddMinutes(-15)),
                ["duration_sec"] = 300.0,
                ["profession"] = "集中",
                ["outcome"] = "win",
                ["rank"] = c.Rank,
                ["final_score"] = c.Score,
                ["events"] = new JArray()
            }.ToString(Newtonsoft.Json.Formatting.None)), new UTF8Encoding(false));
            var extLoaded = HifRunHistoryStore.LoadFromFile(extRanksPath);
            Check(extLoaded.Records.Count == 5 && extLoaded.CorruptLineCount == 0,
                $"Extended rank JSONL expected 5 valid records, got {extLoaded.Records.Count} (corrupt={extLoaded.CorruptLineCount})");
            var extSummary = HifRunHistoryStore.Summarize(extLoaded.Records);
            var orderedRankKeys = extSummary.RankDistribution.Select(p => p.Key).ToArray();
            var expectedOrder = new[] { "S5", "S4+", "S4", "SSS+", "F" };
            Check(orderedRankKeys.SequenceEqual(expectedOrder),
                $"Extended rank ordering mismatch: expected [{string.Join(", ", expectedOrder)}], got [{string.Join(", ", orderedRankKeys)}]");

            using (var shot = new RenderTargetBitmap(new PixelSize((int)host.Width, (int)host.Height)))
            {
                shot.Render(host);
                shot.Save(Path.Combine(root, "debug", "history-view.png"), new PngBitmapEncoderOptions());
            }

            Console.WriteLine("History view QA passed: independent sidebar entry, JSONL load + 3 corrupt lines skipped, KPI math, filters, unlocked live refresh while Idle=false, screenshot traversal guard, UTF-8 BOM CSV formula sanitization and JSON export.");
        }
        finally
        {
            Instances.RootViewModel.Idle = originalIdle;
            host?.Close();
            Pump();
            if (Directory.Exists(tempRoot)) Directory.Delete(tempRoot, recursive: true);
        }
    }
}
