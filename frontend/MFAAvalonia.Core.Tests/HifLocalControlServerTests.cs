using MFAAvalonia.Helper;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using Xunit;

namespace MFAAvalonia.Core.Tests;

public sealed class HifLocalControlServerTests : IDisposable
{
    private readonly DirectoryInfo _sandbox = Directory.CreateTempSubdirectory("hif_local_ctrl_");

    private string CreateStateFilePath(string subName = "default") =>
        Path.Combine(_sandbox.FullName, subName, "config", "hif", HifLocalControlServer.StateFileName);

    private static JObject ParseRawJson(string json)
    {
        using var stringReader = new StringReader(json);
        using var jsonReader = new JsonTextReader(stringReader)
        {
            DateParseHandling = DateParseHandling.None,
        };
        return JObject.Load(jsonReader);
    }

    private static JObject ReadStateFile(string path) =>
        ParseRawJson(File.ReadAllText(path, Encoding.UTF8));

    private static HttpClient CreateHttpClient() =>
        new(new SocketsHttpHandler { UseProxy = false, AllowAutoRedirect = false })
        {
            Timeout = TimeSpan.FromSeconds(10),
        };

    private static HttpRequestMessage CreateAuthedRequest(HttpMethod method, Uri uri, string token, string? jsonBody = null)
    {
        var request = new HttpRequestMessage(method, uri);
        request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", token);
        if (jsonBody != null)
            request.Content = new StringContent(jsonBody, Encoding.UTF8, "application/json");
        return request;
    }

    private static async Task<(int StatusCode, Dictionary<string, string> Headers, string Body)> SendRawHttpAsync(
        int port,
        string rawRequest,
        CancellationToken ct)
    {
        using var client = new TcpClient();
        await client.ConnectAsync(IPAddress.Loopback, port, ct);
        using var stream = client.GetStream();
        var requestBytes = Encoding.UTF8.GetBytes(rawRequest);
        await stream.WriteAsync(requestBytes, ct);
        await stream.FlushAsync(ct);

        using var ms = new MemoryStream();
        var buffer = new byte[4096];
        while (true)
        {
            var read = await stream.ReadAsync(buffer, ct);
            if (read == 0)
                break;
            ms.Write(buffer, 0, read);
        }

        var responseText = Encoding.UTF8.GetString(ms.ToArray());
        var split = responseText.IndexOf("\r\n\r\n", StringComparison.Ordinal);
        Assert.True(split > 0, $"Invalid raw HTTP response: {responseText}");
        var head = responseText[..split];
        var body = responseText[(split + 4)..];
        var lines = head.Split("\r\n");
        var statusParts = lines[0].Split(' ', 3);
        var statusCode = int.Parse(statusParts[1], CultureInfo.InvariantCulture);
        var headers = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        for (var i = 1; i < lines.Length; i++)
        {
            var colon = lines[i].IndexOf(':');
            if (colon > 0)
                headers[lines[i][..colon].Trim()] = lines[i][(colon + 1)..].Trim();
        }
        return (statusCode, headers, body);
    }

    [Fact]
    public void Options_DefaultDisabledAndPortOnlyDoesNotEnable()
    {
        Assert.True(HifLocalControlOptions.TryParseArgs(null, out var optNull, out var errNull));
        Assert.False(optNull.Enabled);
        Assert.Null(errNull);

        Assert.True(HifLocalControlOptions.TryParseArgs(Array.Empty<string>(), out var optEmpty, out _));
        Assert.False(optEmpty.Enabled);

        Assert.True(HifLocalControlOptions.TryParseArgs(["--autostart", "--instance", "hif"], out var optOther, out _));
        Assert.False(optOther.Enabled);

        // 仅传 --local-control-port 而未带 --local-control 时必须保持完全关闭。
        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control-port=18765"], out var optPortOnly, out var errPortOnly));
        Assert.False(optPortOnly.Enabled);
        Assert.Null(errPortOnly);

        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control=false", "--local-control-port=18765"], out var optExplicitFalse, out _));
        Assert.False(optExplicitFalse.Enabled);
    }

    [Fact]
    public void Options_ParsesExplicitEnableAndPortBoundaries()
    {
        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control"], out var autoPort, out var err1));
        Assert.True(autoPort.Enabled);
        Assert.Equal(0, autoPort.Port);
        Assert.Null(err1);

        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control", "--local-control-port=1024"], out var minPort, out _));
        Assert.True(minPort.Enabled);
        Assert.Equal(1024, minPort.Port);

        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control", "--local-control-port", "65535"], out var maxPort, out _));
        Assert.True(maxPort.Enabled);
        Assert.Equal(65535, maxPort.Port);

        Assert.True(HifLocalControlOptions.TryParseArgs(["--local-control=true", "--local-control-port=0"], out var zeroPort, out _));
        Assert.True(zeroPort.Enabled);
        Assert.Equal(0, zeroPort.Port);

        // 无效端口与非法值全部 fail-closed。
        foreach (var badArgs in new[]
        {
            new[] { "--local-control", "--local-control-port=80" },
            new[] { "--local-control", "--local-control-port=1023" },
            new[] { "--local-control", "--local-control-port=65536" },
            new[] { "--local-control", "--local-control-port=-1" },
            new[] { "--local-control", "--local-control-port=abc" },
            new[] { "--local-control", "--local-control-port" },
            new[] { "--local-control", "--local-control-port", "--other" },
            new[] { "--local-control=maybe" },
        })
        {
            Assert.False(HifLocalControlOptions.TryParseArgs(badArgs, out var parsed, out var error));
            Assert.False(parsed.Enabled);
            Assert.False(string.IsNullOrWhiteSpace(error));
        }
    }

    [Fact]
    public void Start_WritesAtomicStateFile_UsesUnique256BitTokens_AndCleansOwnPidOnly()
    {
        LoggerHelper.Messages.Value = new List<string>();
        var backend = new FakeBackend();
        var statePath1 = CreateStateFilePath("lifecycle1");
        var statePath2 = CreateStateFilePath("lifecycle2");

        string token1;
        string token2;
        using (var server1 = HifLocalControlServer.Start(backend, requestedPort: 0, stateFilePath: statePath1, processId: 11111))
        using (var server2 = HifLocalControlServer.Start(backend, requestedPort: 0, stateFilePath: statePath2, processId: 22222))
        {
            Assert.True(server1.Port > 0);
            Assert.True(server2.Port > 0);
            Assert.NotEqual(server1.Port, server2.Port);
            Assert.True(File.Exists(statePath1));
            Assert.True(File.Exists(statePath2));

            // 原子写入不应残留 .tmp 文件。
            var stateDir1 = Path.GetDirectoryName(statePath1)!;
            Assert.Empty(Directory.GetFiles(stateDir1, "*.tmp"));

            var state1 = ReadStateFile(statePath1);
            var state2 = ReadStateFile(statePath2);
            Assert.Equal(1, state1["version"]!.Value<int>());
            Assert.Equal(11111, state1["pid"]!.Value<int>());
            Assert.Equal(server1.Port, state1["port"]!.Value<int>());
            Assert.Equal(server1.StartedAt, state1["started_at"]!.Value<string>());
            Assert.True(DateTimeOffset.TryParse(server1.StartedAt, CultureInfo.InvariantCulture, DateTimeStyles.RoundtripKind, out _));

            token1 = state1["token"]!.Value<string>()!;
            token2 = state2["token"]!.Value<string>()!;
            Assert.Matches(new Regex("^[0-9a-f]{64}$"), token1);
            Assert.Matches(new Regex("^[0-9a-f]{64}$"), token2);
            Assert.NotEqual(token1, token2);

            // 模拟新实例用不同 PID 覆盖了 statePath2：server2 退出时不得误删新实例的状态文件。
            var replacement = new JObject
            {
                ["version"] = 1,
                ["pid"] = 99999,
                ["port"] = 55555,
                ["token"] = new string('a', 64),
                ["started_at"] = DateTimeOffset.UtcNow.ToString("O", CultureInfo.InvariantCulture),
            };
            File.WriteAllText(statePath2, replacement.ToString(Newtonsoft.Json.Formatting.None), Encoding.UTF8);
        }

        // server1 清理了自己 PID 的文件；server2 保留了新 PID 的文件。
        Assert.False(File.Exists(statePath1));
        Assert.True(File.Exists(statePath2));
        Assert.Equal(99999, ReadStateFile(statePath2)["pid"]!.Value<int>());

        // 日志严禁出现任何 token。
        foreach (var log in LoggerHelper.Messages.Value)
        {
            Assert.DoesNotContain(token1, log, StringComparison.OrdinalIgnoreCase);
            Assert.DoesNotContain(token2, log, StringComparison.OrdinalIgnoreCase);
        }
    }

    [Fact]
    public void Start_RejectsInvalidExplicitPortRange()
    {
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("bad_port");

        Assert.Throws<ArgumentOutOfRangeException>(() => HifLocalControlServer.Start(backend, requestedPort: 80, stateFilePath: statePath));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifLocalControlServer.Start(backend, requestedPort: 1023, stateFilePath: statePath));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifLocalControlServer.Start(backend, requestedPort: 65536, stateFilePath: statePath));
        Assert.Throws<ArgumentOutOfRangeException>(() => HifLocalControlServer.Start(backend, requestedPort: -5, stateFilePath: statePath));
        Assert.False(File.Exists(statePath));
    }

    [Fact]
    public void Start_BindsExplicitLoopbackPort()
    {
        // 先借临时监听找一个可用 >= 1024 端口，再测试显式端口绑定。
        int freePort;
        using (var probe = new TcpListener(IPAddress.Loopback, 0))
        {
            probe.Start();
            freePort = ((IPEndPoint)probe.LocalEndpoint).Port;
        }

        var statePath = CreateStateFilePath("explicit_port");
        using var server = HifLocalControlServer.Start(new FakeBackend(), requestedPort: freePort, stateFilePath: statePath);
        Assert.Equal(freePort, server.Port);
        Assert.Equal(freePort, ReadStateFile(statePath)["port"]!.Value<int>());
    }

    [Fact]
    public async Task Auth_EnforcedOnAllEndpointsAndUnknownRoutes_WithoutLeakingTokenToLogs()
    {
        var ct = TestContext.Current.CancellationToken;
        LoggerHelper.Messages.Value = new List<string>();
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("auth");

        using var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);
        var token = ReadStateFile(statePath)["token"]!.Value<string>()!;
        using var client = CreateHttpClient();

        var targets = new (HttpMethod Method, string Path)[]
        {
            (HttpMethod.Get, "/v1/status"),
            (HttpMethod.Post, "/v1/task/start"),
            (HttpMethod.Post, "/v1/task/stop"),
            (HttpMethod.Post, "/v1/strategy/reload"),
            (HttpMethod.Get, "/v1/logs?limit=10"),
            (HttpMethod.Get, "/v1/nonexistent"),
        };

        foreach (var (method, path) in targets)
        {
            // 1. 缺失 Authorization 头
            using (var resp = await client.SendAsync(new HttpRequestMessage(method, new Uri(server.BaseUri, path)), ct))
            {
                Assert.Equal(HttpStatusCode.Unauthorized, resp.StatusCode);
                Assert.Contains(resp.Headers.WwwAuthenticate, h => string.Equals(h.Scheme, "Bearer", StringComparison.OrdinalIgnoreCase));
                Assert.Equal("application/json", resp.Content.Headers.ContentType?.MediaType);
                Assert.Equal("utf-8", resp.Content.Headers.ContentType?.CharSet);
                var body = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
                Assert.False(body["ok"]!.Value<bool>());
            }

            // 2. 错误 token（同长度）
            var wrongSameLen = (token[0] == 'a' ? 'b' : 'a') + token[1..];
            using (var resp = await client.SendAsync(CreateAuthedRequest(method, new Uri(server.BaseUri, path), wrongSameLen), ct))
            {
                Assert.Equal(HttpStatusCode.Unauthorized, resp.StatusCode);
            }

            // 3. 截断 token & Basic scheme
            var basicReq = new HttpRequestMessage(method, new Uri(server.BaseUri, path));
            basicReq.Headers.Authorization = new AuthenticationHeaderValue("Basic", token);
            using (var resp = await client.SendAsync(basicReq, ct))
            {
                Assert.Equal(HttpStatusCode.Unauthorized, resp.StatusCode);
            }
        }

        // 重复 Authorization 头必须拒绝。
        var dupAuth = await SendRawHttpAsync(
            server.Port,
            $"GET /v1/status HTTP/1.1\r\nHost: 127.0.0.1:{server.Port}\r\nAuthorization: Bearer {token}\r\nAuthorization: Bearer {token}\r\n\r\n",
            ct);
        Assert.Equal(401, dupAuth.StatusCode);

        // 后端一次都没被调用。
        Assert.Equal(0, backend.StatusCalls);
        Assert.Equal(0, backend.StartCalls);
        Assert.Equal(0, backend.StopCalls);
        Assert.Equal(0, backend.ReloadCalls);
        Assert.Equal(0, backend.LogsCalls);

        // 日志严禁泄漏 token。
        Assert.All(LoggerHelper.Messages.Value, msg => Assert.DoesNotContain(token, msg, StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public async Task Security_RejectsNonEmptyOriginAndNonLoopbackHostHeaders()
    {
        var ct = TestContext.Current.CancellationToken;
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("origin_host");

        using var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);
        var token = ReadStateFile(statePath)["token"]!.Value<string>()!;

        // 任何非空 Origin 头（即使同源或 Origin: null）一律 403 Forbidden。
        foreach (var origin in new[] { "http://evil.example", $"http://127.0.0.1:{server.Port}", "http://localhost:3000", "null" })
        {
            var resp = await SendRawHttpAsync(
                server.Port,
                $"GET /v1/status HTTP/1.1\r\nHost: 127.0.0.1:{server.Port}\r\nOrigin: {origin}\r\nAuthorization: Bearer {token}\r\n\r\n",
                ct);
            Assert.Equal(403, resp.StatusCode);
            var json = JObject.Parse(resp.Body);
            Assert.False(json["ok"]!.Value<bool>());
            Assert.Equal("forbidden_origin", json["error"]!.Value<string>());
        }

        // 非法 Host 头（DNS Rebinding、外部域名、0.0.0.0、缺失 Host、重复 Host）一律 403 Forbidden。
        foreach (var badHostLine in new[]
        {
            $"Host: evil.example:{server.Port}\r\n",
            $"Host: 127.0.0.1.evil.example:{server.Port}\r\n",
            $"Host: 0.0.0.0:{server.Port}\r\n",
            $"Host: [::1]:{server.Port}\r\n",
            $"Host: 127.0.0.2:{server.Port}\r\n",
            $"Host: localhost.:{server.Port}\r\n",
            $"Host: 127.0.0.1:99999\r\n",
            "", // 缺失 Host 头
            $"Host: 127.0.0.1:{server.Port}\r\nHost: evil.example:{server.Port}\r\n",
        })
        {
            var resp = await SendRawHttpAsync(
                server.Port,
                $"GET /v1/status HTTP/1.1\r\n{badHostLine}Authorization: Bearer {token}\r\n\r\n",
                ct);
            Assert.Equal(403, resp.StatusCode);
            var json = JObject.Parse(resp.Body);
            Assert.False(json["ok"]!.Value<bool>());
            Assert.Equal("forbidden_host", json["error"]!.Value<string>());
        }

        // 合法 Host（127.0.0.1 / localhost，带或不带端口）配合合法 Bearer 均应通过返回 200。
        foreach (var goodHost in new[] { $"127.0.0.1:{server.Port}", "127.0.0.1", $"localhost:{server.Port}", "LOCALHOST" })
        {
            var resp = await SendRawHttpAsync(
                server.Port,
                $"GET /v1/status HTTP/1.1\r\nHost: {goodHost}\r\nAuthorization: Bearer {token}\r\n\r\n",
                ct);
            Assert.Equal(200, resp.StatusCode);
            var json = JObject.Parse(resp.Body);
            Assert.True(json["ok"]!.Value<bool>());
        }
    }

    [Fact]
    public async Task Endpoints_AllFiveContractSchemasAndEdgeCases()
    {
        var ct = TestContext.Current.CancellationToken;
        LoggerHelper.Messages.Value = new List<string>();
        var backend = new FakeBackend
        {
            InstanceId = "inst-main",
            InstanceName = "主账号",
            Running = false,
            IsStarting = false,
            StrategyPath = @"C:\runtime\config\hif\strategy_v2.json",
            ProduceCount = new HifLocalControlProduceCount("3", false, 3, true, 1, 3, 2, "剩余 2/3 局"),
            ReloadReturns = true,
        };
        for (var i = 1; i <= 250; i++)
            backend.Logs.Add(new HifLocalControlLogEntry($"12:00:{i:D3}", $"日志条目 #{i}"));

        var statePath = CreateStateFilePath("endpoints");
        using var server = HifLocalControlServer.Start(backend, stateFilePath: statePath, processId: 42424);
        var token = ReadStateFile(statePath)["token"]!.Value<string>()!;
        using var client = CreateHttpClient();

        // 1. GET /v1/status (with produce_count object)
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/status"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            Assert.Equal("application/json", resp.Content.Headers.ContentType?.MediaType);
            Assert.Equal("utf-8", resp.Content.Headers.ContentType?.CharSet);
            var json = ParseRawJson(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal(42424, json["pid"]!.Value<int>());
            Assert.Equal("inst-main", json["instance_id"]!.Value<string>());
            Assert.Equal("主账号", json["instance_name"]!.Value<string>());
            Assert.False(json["running"]!.Value<bool>());
            Assert.False(json["is_starting"]!.Value<bool>());
            Assert.Equal(@"C:\runtime\config\hif\strategy_v2.json", json["strategy_path"]!.Value<string>());
            Assert.Equal(server.StartedAt, json["started_at"]!.Value<string>());
            var pc = Assert.IsType<JObject>(json["produce_count"]);
            Assert.Equal("3", pc["configured"]!.Value<string>());
            Assert.False(pc["infinite"]!.Value<bool>());
            Assert.Equal(3, pc["target"]!.Value<int>());
            Assert.True(pc["tracking"]!.Value<bool>());
            Assert.Equal(1, pc["completed"]!.Value<int>());
            Assert.Equal(3, pc["total"]!.Value<int>());
            Assert.Equal(2, pc["remaining"]!.Value<int>());
            Assert.Equal("剩余 2/3 局", pc["label"]!.Value<string>());
        }

        // GET /v1/status (with produce_count: null)
        backend.ProduceCount = null;
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/status"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.Equal(JTokenType.Null, json["produce_count"]!.Type);
        }

        // 2. POST /v1/task/start — 空请求体默认 resume=false, instance_id=null
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal("start", json["action"]!.Value<string>());
            Assert.False(json["already_running"]!.Value<bool>());
            Assert.Equal("inst-main", json["instance_id"]!.Value<string>());
            Assert.False(backend.LastStartResume);
            Assert.Null(backend.LastStartInstanceId);
        }

        // POST /v1/task/start — 幂等重复启动返回 already_running:true
        using (var resp = await client.SendAsync(
            CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token, """{"resume":true,"instance_id":"inst-2"}"""),
            ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal("start", json["action"]!.Value<string>());
            Assert.True(json["already_running"]!.Value<bool>());
            Assert.Equal("inst-2", json["instance_id"]!.Value<string>());
            Assert.True(backend.LastStartResume);
            Assert.Equal("inst-2", backend.LastStartInstanceId);
        }

        // 3. POST /v1/task/stop — 正在运行时停止返回 was_running:true
        using (var resp = await client.SendAsync(
            CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/stop"), token, """{"instance_id":"inst-2"}"""),
            ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal("stop", json["action"]!.Value<string>());
            Assert.True(json["was_running"]!.Value<bool>());
            Assert.Equal("inst-2", json["instance_id"]!.Value<string>());
        }

        // POST /v1/task/stop — 空闲时幂等返回 was_running:false
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/stop"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.False(json["was_running"]!.Value<bool>());
            Assert.Equal("inst-main", json["instance_id"]!.Value<string>());
        }

        // 4. POST /v1/strategy/reload — true & false
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/strategy/reload"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal("reload_strategy", json["action"]!.Value<string>());
            Assert.True(json["reloaded"]!.Value<bool>());
        }

        backend.ReloadReturns = false;
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/strategy/reload"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.False(json["reloaded"]!.Value<bool>());
        }

        // 5. GET /v1/logs — 默认 50、显式 3、下界夹紧 1、上界夹紧 200
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/logs"), token), ct))
        {
            Assert.Equal(HttpStatusCode.OK, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.True(json["ok"]!.Value<bool>());
            Assert.Equal("inst-main", json["instance_id"]!.Value<string>());
            Assert.Equal(50, json["count"]!.Value<int>());
            var items = (JArray)json["items"]!;
            Assert.Equal(50, items.Count);
            Assert.Equal("日志条目 #201", items[0]!["content"]!.Value<string>());
            Assert.Equal("日志条目 #250", items[^1]!["content"]!.Value<string>());
            Assert.Equal("12:00:250", items[^1]!["time"]!.Value<string>());
        }

        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/logs?limit=0"), token), ct))
        {
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.Equal(1, json["count"]!.Value<int>());
            Assert.Equal(1, backend.LastLogsLimit);
            Assert.Equal("日志条目 #250", json["items"]![0]!["content"]!.Value<string>());
        }

        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/logs?limit=-20"), token), ct))
        {
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.Equal(1, json["count"]!.Value<int>());
            Assert.Equal(1, backend.LastLogsLimit);
        }

        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/logs?limit=999"), token), ct))
        {
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.Equal(200, json["count"]!.Value<int>());
            Assert.Equal(200, backend.LastLogsLimit);
            Assert.Equal("日志条目 #51", json["items"]![0]!["content"]!.Value<string>());
        }

        Assert.All(LoggerHelper.Messages.Value, msg => Assert.DoesNotContain(token, msg, StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public async Task Protocol_ChunkedBody_ValidationErrors_MethodChecks_AndBackendErrors()
    {
        var ct = TestContext.Current.CancellationToken;
        LoggerHelper.Messages.Value = new List<string>();
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("errors");

        using var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);
        var token = ReadStateFile(statePath)["token"]!.Value<string>()!;
        using var client = CreateHttpClient();

        // Chunked Transfer-Encoding POST body
        var chunkBody = """{"resume":true,"instance_id":"chunk-1"}""";
        var chunkHex = Encoding.UTF8.GetByteCount(chunkBody).ToString("x", CultureInfo.InvariantCulture);
        var chunkResp = await SendRawHttpAsync(
            server.Port,
            $"POST /v1/task/start HTTP/1.1\r\nHost: 127.0.0.1:{server.Port}\r\nAuthorization: Bearer {token}\r\nTransfer-Encoding: chunked\r\n\r\n{chunkHex}\r\n{chunkBody}\r\n0\r\n\r\n",
            ct);
        Assert.Equal(200, chunkResp.StatusCode);
        Assert.True(backend.LastStartResume);
        Assert.Equal("chunk-1", backend.LastStartInstanceId);

        // 非法 JSON / 错误字段类型 -> 400
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token, "{bad-json"), ct))
            Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token, """{"resume":"yes"}"""), ct))
            Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/stop"), token, """{"instance_id":123}"""), ct))
            Assert.Equal(HttpStatusCode.BadRequest, resp.StatusCode);

        // 405 Method Not Allowed & 404 Not Found
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/status"), token), ct))
        {
            Assert.Equal(HttpStatusCode.MethodNotAllowed, resp.StatusCode);
            Assert.Contains("GET", resp.Content.Headers.Allow);
        }
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/task/start"), token), ct))
        {
            Assert.Equal(HttpStatusCode.MethodNotAllowed, resp.StatusCode);
            Assert.Contains("POST", resp.Content.Headers.Allow);
        }
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/unknown"), token), ct))
            Assert.Equal(HttpStatusCode.NotFound, resp.StatusCode);

        // 413 Payload Too Large (> 64 KiB)
        var hugeBody = new string('x', 70 * 1024);
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token, hugeBody), ct))
            Assert.Equal(HttpStatusCode.RequestEntityTooLarge, resp.StatusCode);

        // 后端业务异常（如 UI 未就绪 503）和未预期异常（500）都不应崩溃或泄漏 token。
        backend.NextException = new HifLocalControlBackendException(503, "ui_not_ready", "主界面尚未就绪");
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Post, new Uri(server.BaseUri, "/v1/task/start"), token), ct))
        {
            Assert.Equal(HttpStatusCode.ServiceUnavailable, resp.StatusCode);
            var json = JObject.Parse(await resp.Content.ReadAsStringAsync(ct));
            Assert.Equal("ui_not_ready", json["error"]!.Value<string>());
        }

        backend.NextException = new InvalidOperationException("simulated backend failure");
        using (var resp = await client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/status"), token), ct))
        {
            Assert.Equal(HttpStatusCode.InternalServerError, resp.StatusCode);
            var body = await resp.Content.ReadAsStringAsync(ct);
            Assert.DoesNotContain(token, body, StringComparison.OrdinalIgnoreCase);
            var json = JObject.Parse(body);
            Assert.Equal("internal_error", json["error"]!.Value<string>());
        }

        Assert.All(LoggerHelper.Messages.Value, msg => Assert.DoesNotContain(token, msg, StringComparison.OrdinalIgnoreCase));
    }

    [Fact]
    public async Task Dispose_WhileRequestInFlight_CancelsPromptlyWithoutDeadlockAndIsIdempotent()
    {
        var ct = TestContext.Current.CancellationToken;
        var entered = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        var backend = new FakeBackend
        {
            OnStatusAsync = async token =>
            {
                entered.TrySetResult();
                await Task.Delay(Timeout.InfiniteTimeSpan, token);
                return new HifLocalControlStatus("x", "x", false, false, null, "");
            },
        };
        var statePath = CreateStateFilePath("dispose_inflight");
        var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);
        var authToken = ReadStateFile(statePath)["token"]!.Value<string>()!;
        using var client = CreateHttpClient();

        var inFlight = client.SendAsync(CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/status"), authToken), ct);
        await entered.Task.WaitAsync(TimeSpan.FromSeconds(5), ct);

        // Dispose 必须立即返回不死锁，且幂等清理状态文件。
        server.Dispose();
        server.Dispose();
        Assert.False(File.Exists(statePath));

        await Assert.ThrowsAnyAsync<Exception>(() => inFlight.WaitAsync(TimeSpan.FromSeconds(5), ct));
    }

    [Fact]
    public void StateFilePath_ResolvesUnderAppPathsDataRoot_AndPreservesCorruptFileOnCleanup()
    {
        var fakeRoot = Directory.CreateDirectory(Path.Combine(_sandbox.FullName, "fake_runtime")).FullName;
        var prev = AppPaths.TestDataRoot.Value;
        AppPaths.TestDataRoot.Value = fakeRoot;
        try
        {
            var expected = Path.Combine(fakeRoot, "config", "hif", ".local_control.json");
            Assert.Equal(expected, HifLocalControlServer.DefaultStateFilePath);

            Directory.CreateDirectory(Path.GetDirectoryName(expected)!);
            File.WriteAllText(expected, "{not valid json", Encoding.UTF8);
            Assert.False(HifLocalControlServer.TryDeleteStateFileIfOwnedByPid(expected, Environment.ProcessId));
            Assert.True(File.Exists(expected));
        }
        finally
        {
            AppPaths.TestDataRoot.Value = prev;
        }
    }

    [Fact]
    public async Task Security_Expect100Continue_RejectsUnauthorizedBeforeContinue()
    {
        var ct = TestContext.Current.CancellationToken;
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("expect_100");
        using var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);

        var resp = await SendRawHttpAsync(
            server.Port,
            $"POST /v1/task/start HTTP/1.1\r\nHost: 127.0.0.1:{server.Port}\r\nExpect: 100-continue\r\nContent-Length: 2\r\n\r\n",
            ct);
        Assert.Equal(401, resp.StatusCode);
        Assert.Equal(0, backend.StartCalls);
    }

    [Fact]
    public async Task RunDispatchedWithTimeout_LateExecutionAfterTimeout_DoesNotThrowOrInvokeActionOrLeakUnobservedFault()
    {
        var ct = TestContext.Current.CancellationToken;

        // 1. 超时后才执行的排队回调：不访问已释放 CTS、不执行 action、不抛 ObjectDisposedException。
        Func<string>? queuedCallback = null;
        var lateResult = new TaskCompletionSource<string>(TaskCreationOptions.RunContinuationsAsynchronously);
        var actionCalled = 0;

        var ex = await Assert.ThrowsAsync<HifLocalControlBackendException>(() =>
            HifLocalControlServer.RunDispatchedWithTimeoutAsync(
                cb =>
                {
                    queuedCallback = cb;
                    return lateResult.Task;
                },
                () =>
                {
                    Interlocked.Increment(ref actionCalled);
                    return "should-not-run";
                },
                TimeSpan.FromMilliseconds(30),
                ct));

        Assert.Equal(503, ex.StatusCode);
        Assert.Equal("ui_timeout", ex.ErrorCode);
        Assert.NotNull(queuedCallback);

        // 此时 timeoutCts 已经 Dispose，晚到的 UI 回调仍必须安全返回默认值且绝不触发 action。
        var lateValue = queuedCallback!();
        Assert.Null(lateValue);
        Assert.Equal(0, Volatile.Read(ref actionCalled));
        lateResult.TrySetResult(lateValue!);

        // 2. 超时发生时底层已进入 fault 的晚到任务：异常必须被观察吸收，不触发 UnobservedTaskException。
        var lateFault = new TaskCompletionSource<int>(TaskCreationOptions.RunContinuationsAsynchronously);
        var unobserved = new List<Exception>();
        void OnUnobserved(object? _, UnobservedTaskExceptionEventArgs e)
        {
            unobserved.Add(e.Exception);
            e.SetObserved();
        }

        TaskScheduler.UnobservedTaskException += OnUnobserved;
        try
        {
            await Assert.ThrowsAsync<HifLocalControlBackendException>(() =>
                HifLocalControlServer.RunDispatchedWithTimeoutAsync(
                    _ => lateFault.Task,
                    () => 42,
                    TimeSpan.FromMilliseconds(30),
                    ct));

            lateFault.TrySetException(new InvalidOperationException("late ui failure"));
            await Task.Delay(30, ct);
            GC.Collect();
            GC.WaitForPendingFinalizers();
            GC.Collect();
            Assert.Empty(unobserved);
        }
        finally
        {
            TaskScheduler.UnobservedTaskException -= OnUnobserved;
        }
    }

    [Fact]
    public async Task Dispose_ConcurrentWithAuthChecks_DoesNotThrowOrLeakToken()
    {
        var ct = TestContext.Current.CancellationToken;
        LoggerHelper.Messages.Value = new List<string>();
        var backend = new FakeBackend();
        var statePath = CreateStateFilePath("concurrent_dispose");
        var server = HifLocalControlServer.Start(backend, stateFilePath: statePath);
        var token = ReadStateFile(statePath)["token"]!.Value<string>()!;
        using var client = CreateHttpClient();

        var requests = Enumerable.Range(0, 12).Select(async _ =>
        {
            try
            {
                using var resp = await client.SendAsync(
                    CreateAuthedRequest(HttpMethod.Get, new Uri(server.BaseUri, "/v1/status"), token),
                    ct);
                Assert.True(resp.StatusCode is HttpStatusCode.OK or HttpStatusCode.Unauthorized or HttpStatusCode.ServiceUnavailable);
            }
            catch (HttpRequestException)
            {
                // 关闭瞬间连接中断属于正常现象。
            }
        }).ToArray();

        await Task.Delay(10, ct);
        server.Dispose();
        await Task.WhenAll(requests);

        Assert.False(File.Exists(statePath));
        Assert.All(LoggerHelper.Messages.Value, msg => Assert.DoesNotContain(token, msg, StringComparison.OrdinalIgnoreCase));
    }

    public void Dispose()
    {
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

    private sealed class FakeBackend : IHifLocalControlBackend
    {
        public string InstanceId { get; set; } = "default";
        public string InstanceName { get; set; } = "配置 1";
        public bool Running { get; set; }
        public bool IsStarting { get; set; }
        public HifLocalControlProduceCount? ProduceCount { get; set; }
        public string StrategyPath { get; set; } = "config/hif/strategy_v2.json";
        public bool ReloadReturns { get; set; } = true;
        public List<HifLocalControlLogEntry> Logs { get; } = [];
        public Exception? NextException { get; set; }
        public Func<CancellationToken, Task<HifLocalControlStatus>>? OnStatusAsync { get; set; }

        public int StatusCalls { get; private set; }
        public int StartCalls { get; private set; }
        public int StopCalls { get; private set; }
        public int ReloadCalls { get; private set; }
        public int LogsCalls { get; private set; }

        public bool LastStartResume { get; private set; }
        public string? LastStartInstanceId { get; private set; }
        public int LastLogsLimit { get; private set; }

        private void ThrowIfConfigured()
        {
            if (NextException is { } ex)
            {
                NextException = null;
                throw ex;
            }
        }

        public async Task<HifLocalControlStatus> GetStatusAsync(CancellationToken cancellationToken)
        {
            StatusCalls++;
            ThrowIfConfigured();
            if (OnStatusAsync != null)
                return await OnStatusAsync(cancellationToken);

            return new HifLocalControlStatus(InstanceId, InstanceName, Running, IsStarting, ProduceCount, StrategyPath);
        }

        public Task<HifLocalControlStartResult> StartTaskAsync(bool resume, string? instanceId, CancellationToken cancellationToken)
        {
            StartCalls++;
            ThrowIfConfigured();
            LastStartResume = resume;
            LastStartInstanceId = instanceId;
            var already = Running;
            Running = true;
            return Task.FromResult(new HifLocalControlStartResult(already, instanceId ?? InstanceId));
        }

        public Task<HifLocalControlStopResult> StopTaskAsync(string? instanceId, CancellationToken cancellationToken)
        {
            StopCalls++;
            ThrowIfConfigured();
            var was = Running;
            Running = false;
            return Task.FromResult(new HifLocalControlStopResult(was, instanceId ?? InstanceId));
        }

        public Task<bool> ReloadStrategyAsync(CancellationToken cancellationToken)
        {
            ReloadCalls++;
            ThrowIfConfigured();
            return Task.FromResult(ReloadReturns);
        }

        public Task<HifLocalControlLogsResult> GetLogsAsync(int limit, string? instanceId, CancellationToken cancellationToken)
        {
            LogsCalls++;
            ThrowIfConfigured();
            LastLogsLimit = limit;
            var tail = Logs.Skip(Math.Max(0, Logs.Count - limit)).ToList();
            return Task.FromResult(new HifLocalControlLogsResult(instanceId ?? InstanceId, tail));
        }
    }
}
