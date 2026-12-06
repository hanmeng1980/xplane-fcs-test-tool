using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Http;
using System.Net.Sockets;
using System.Text;
using System.Text.RegularExpressions;
using System.Runtime.InteropServices;
using System.Threading;

// ============================================================================
// xpctl —— X-Plane 12 飞控验证测试工具 V1 的 IO 基座（C#，.NET Framework 4.8，csc 编译）
//
// 职责：把「X-Plane 12 的 UDP(RREF/DREF) + Web API(REST v3)」封装成稳定的控制接口，
//       作为外部控制律（可替换）与模拟器之间的中转层。通讯接口是稳定资产，控制律可插拔。
//
// 运行模式（Main 按 argv 分派）：
//   state    — 打印一次状态（诊断）
//   latency  — 测量闭环时延
//   takeoff / land / hold / nav — 内置控制律（黄金基线，历史遗留）
//   serve    — ★ 正式模式：IO + UDP 状态流 + 看门狗 + REST + 故障注入（不含内嵌控制律）
//
// serve 模式接口：
//   REST  :8090  /health /state /schema /events /wait /mission /command /fault /reset
//   UDP   :8092  状态流（每 20 ms 一帧 JSON {"t":"state",...}，供外部控制器读取）
//   UDP   :8091  控制回写（外部控制器 → xpctl → 转发 DREF 到 X-Plane）
//   X-Plane :8086 Web API + :49000 UDP（RREF 订阅读状态、DREF 写舵面/故障）
//
// 单位契约（contract/README.md）：deg / ft / kt / fpm / NM / kg / hPa；内部几何用 SI。
// 看门狗：控制器 250 ms 无回写 → 舵面回中（failsafe，防失控）。
// 故障注入：/fault 端点，7 类故障映射到 X-Plane failure dataref（rel_*）。
// ============================================================================
class XpCtl
{
    const string RestBase = "http://127.0.0.1:8086/api/v3";
    const string XpHost = "127.0.0.1";
    const int XpPort = 49000;

    static HttpClient http;
    static Stopwatch clock = Stopwatch.StartNew();
    static UdpLink udp;

    [DllImport("winmm.dll")] static extern uint timeBeginPeriod(uint ms);

    static void HighResWait(long targetTicks)
    {
        while (true)
        {
            long rem = targetTicks - clock.ElapsedTicks;
            if (rem <= 0) return;
            double ms = rem * 1000.0 / Stopwatch.Frequency;
            if (ms > 3.0) Thread.Sleep((int)(ms - 2.0));
            else Thread.SpinWait(30);
        }
    }

    static void Main(string[] args)
    {
        ServicePointManager.DefaultConnectionLimit = 64;
        ServicePointManager.Expect100Continue = false;
        ServicePointManager.UseNagleAlgorithm = false;
        var handler = new HttpClientHandler();
        handler.UseProxy = false;
        handler.AllowAutoRedirect = false;
        http = new HttpClient(handler);
        http.Timeout = TimeSpan.FromSeconds(90);

        string mode = args.Length > 0 ? args[0] : "state";
        timeBeginPeriod(1);
        try
        {
            switch (mode)
            {
                case "state": State(); break;
                case "watch": Watch(args.Length > 1 ? int.Parse(args[1]) : 20); break;
                case "reset": ResetOnly(); break;
                case "latency": Latency(); break;
                case "steer": Steer(); break;
                case "air": AirTest(); break;
                case "land": Land(); break;
                case "nav": Nav(args.Length > 1 ? double.Parse(args[1], CultureInfo.InvariantCulture) : 1.0); break;
                case "takeoff": Takeoff(); break;
                case "hold": Hold(); break;
                case "serve": Serve(); break;
                default: Console.WriteLine("unknown mode " + mode); break;
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine("FATAL " + ex);
            Environment.Exit(2);
        }
    }

    // ---------------- REST helpers ----------------
    static string RestGet(string path)
    {
        return http.GetStringAsync(RestBase + path).Result;
    }

    static long[] ResolveDatarefs(string[] names)
    {
        var sb = new StringBuilder(RestBase + "/datarefs?");
        for (int i = 0; i < names.Length; i++)
        {
            if (i > 0) sb.Append('&');
            sb.Append("filter[name]=").Append(Uri.EscapeDataString(names[i]));
        }
        sb.Append("&limit=300");
        string json = RestGet(sb.ToString().Substring(RestBase.Length));
        var res = new long[names.Length];
        for (int i = 0; i < res.Length; i++) res[i] = -1;
        foreach (Match m in Regex.Matches(json, "\"id\":(\\d+),[^{}]*?\"name\":\"([^\"]+)\""))
        {
            string n = m.Groups[2].Value;
            for (int i = 0; i < names.Length; i++) if (names[i] == n) res[i] = long.Parse(m.Groups[1].Value);
        }
        return res;
    }

    static double RestValue(string name)
    {
        long id = ResolveDatarefs(new[] { name })[0];
        if (id < 0) throw new Exception("unresolved " + name);
        string json = RestGet("/datarefs/" + id + "/value");
        var m = Regex.Match(json, "\"data\"\\s*:\\s*(-?[0-9]+(?:\\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)");
        if (!m.Success) throw new Exception("bad value " + name + ": " + json);
        return double.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
    }

    static void RestSet(string name, double v)
    {
        long id = ResolveDatarefs(new[] { name })[0];
        if (id < 0) throw new Exception("unresolved " + name);
        string body = "{\"data\":" + v.ToString("R", CultureInfo.InvariantCulture) + "}";
        var req = new HttpRequestMessage(new HttpMethod("PATCH"), RestBase + "/datarefs/" + id + "/value");
        req.Content = new StringContent(body, Encoding.UTF8, "application/json");
        var resp = http.SendAsync(req).Result;
        resp.EnsureSuccessStatusCode();
    }

    static void RestCommand(string name, double duration)
    {
        string json = RestGet("/commands?filter[name]=" + Uri.EscapeDataString(name) + "&limit=5");
        var m = Regex.Match(json, "\"id\":(\\d+)");
        if (!m.Success) throw new Exception("command not found " + name);
        string body = "{\"duration\":" + duration.ToString("R", CultureInfo.InvariantCulture) + "}";
        var resp = http.PostAsync(RestBase + "/command/" + m.Groups[1].Value + "/activate",
            new StringContent(body, Encoding.UTF8, "application/json")).Result;
        resp.EnsureSuccessStatusCode();
    }

    // ---------------- UDP RREF/DREF link ----------------
    class UdpLink
    {
        Socket sock;
        IPEndPoint xp = new IPEndPoint(IPAddress.Parse("127.0.0.1"), 49000);
        public string[] Names;
        Dictionary<string, int> index = new Dictionary<string, int>();
        float[] vals;
        long[] stamps;
        volatile bool running = true;
        Thread rx;
        public long LastPacketTicks = 0;
        public int Packets, Bad, Drefs;

        public UdpLink(string[] names)
        {
            Names = names;
            vals = new float[names.Length];
            stamps = new long[names.Length];
            for (int i = 0; i < names.Length; i++) { index[names[i]] = i; vals[i] = float.NaN; }
            sock = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp);
            sock.Bind(new IPEndPoint(IPAddress.Any, 0));
            sock.ReceiveTimeout = 100;
            rx = new Thread(ReceiveLoop); rx.IsBackground = true; rx.Start();
        }

        public void Subscribe(int freq)
        {
            for (int i = 0; i < Names.Length; i++)
            {
                byte[] p = new byte[413];
                Encoding.ASCII.GetBytes("RREF").CopyTo(p, 0);
                p[4] = 0;
                BitConverter.GetBytes(freq).CopyTo(p, 5);
                BitConverter.GetBytes(i + 1).CopyTo(p, 9);
                Encoding.ASCII.GetBytes(Names[i]).CopyTo(p, 13);
                sock.SendTo(p, xp);
            }
        }

        public void Dref(string name, double value)
        {
            byte[] p = new byte[509];
            Encoding.ASCII.GetBytes("DREF").CopyTo(p, 0);
            p[4] = 0;
            BitConverter.GetBytes((float)value).CopyTo(p, 5);
            byte[] nb = Encoding.ASCII.GetBytes(name);
            nb.CopyTo(p, 9);
            p[9 + nb.Length] = 0;
            sock.SendTo(p, xp);
            Drefs++;
        }

        void ReceiveLoop()
        {
            byte[] buf = new byte[8192];
            EndPoint ep = new IPEndPoint(IPAddress.Any, 0);
            while (running)
            {
                int n;
                try { n = sock.ReceiveFrom(buf, ref ep); }
                catch (SocketException) { continue; }
                catch { break; }
                if (n >= 13 && buf[0] == 'R' && buf[1] == 'R' && buf[2] == 'E' && buf[3] == 'F')
                {
                    long now = clock.ElapsedTicks;
                    int off = 5;
                    while (off + 8 <= n)
                    {
                        int idx = BitConverter.ToInt32(buf, off);
                        float v = BitConverter.ToSingle(buf, off + 4);
                        if (idx >= 1 && idx <= Names.Length) { vals[idx - 1] = v; stamps[idx - 1] = now; }
                        off += 8;
                    }
                    LastPacketTicks = now;
                    Interlocked.Increment(ref Packets);
                }
                else Interlocked.Increment(ref Bad);
            }
        }

        public float Get(string name) { return vals[index[name]]; }
        public double Age(string name) { long t = stamps[index[name]]; return t == 0 ? 9999 : (clock.ElapsedTicks - t) * 1000.0 / Stopwatch.Frequency; }
        public void Stop() { running = false; try { sock.Close(); } catch { } }
    }

    static string[] Refs = {
        "sim/flightmodel/position/latitude",
        "sim/flightmodel/position/longitude",
        "sim/flightmodel/position/elevation",
        "sim/flightmodel/position/psi",
        "sim/flightmodel/position/theta",
        "sim/flightmodel/position/phi",
        "sim/flightmodel/position/phi_dot",
        "sim/flightmodel/position/psi_dot",
        "sim/flightmodel/position/hpath",
        "sim/flightmodel/position/theta_dot",
        "sim/flightmodel/position/indicated_airspeed",
        "sim/flightmodel/position/groundspeed",
        "sim/flightmodel/position/vh_ind_fpm",
        "sim/flightmodel/failures/onground_any",
        "sim/flightmodel/controls/ldruddef",
        "sim/flightmodel/controls/rdruddef",
        "sim/flightmodel/controls/lail1def",
        "sim/cockpit2/engine/actuators/throttle_ratio[0]",
        "sim/cockpit2/engine/indicators/engine_speed_rpm[0]",
        "sim/cockpit2/controls/parking_brake_ratio",
        "sim/cockpit2/controls/flap_handle_request_ratio",
        "sim/cockpit2/controls/wheel_brake_ratio",
        "sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot",
        "sim/flightmodel/controls/parkbrake",
        "sim/time/sim_speed",
        "sim/flightmodel/position/beta",
        "sim/time/framerate_period",
        "sim/weather/aircraft/wind_now_speed_msc",
        "sim/weather/aircraft/wind_now_direction_degt",
        "sim/weather/temperature_ambient_c"
    };

    static UdpLink StartUdp()
    {
        var u = new UdpLink(Refs);
        u.Subscribe(100);
        Thread.Sleep(600);
        return u;
    }

    // ---------------- modes ----------------
    static void State()
    {
        udp = StartUdp();
        Thread.Sleep(300);
        foreach (var n in Refs)
        {
            Console.WriteLine("{0} = {1}  (age {2:F1} ms)", n, udp.Get(n), udp.Age(n));
        }
        Console.WriteLine("packets={0} bad={1}", udp.Packets, udp.Bad);
        udp.Stop();
    }

    static void Latency()
    {
        // subscribe rudder + attitude + speed
        var names = new[] {
            "sim/flightmodel/controls/ldruddef","sim/flightmodel/position/psi",
            "sim/flightmodel/position/psi_dot","sim/flightmodel/position/indicated_airspeed",
            "sim/time/framerate_period"
        };
        udp = new UdpLink(names);
        udp.Subscribe(100);
        Thread.Sleep(800);
        Console.WriteLine("packets={0} bad={1} frame={2:F1}ms", udp.Packets, udp.Bad, udp.Get("sim/time/framerate_period") * 1000);
        udp.Dref("sim/operation/override/override_joystick", 1);
        var surf = new List<double>();
        var psi = new List<double>();
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Thread.Sleep(300);
        var latLog = new StreamWriter("latency.csv", false);
        latLog.WriteLine("trial,latency_ms");
        for (int trial = 0; trial < 25; trial++)
        {
            udp.Dref("sim/joystick/yoke_heading_ratio", -0.4);
            Thread.Sleep(250);
            float baseDef = udp.Get("sim/flightmodel/controls/ldruddef");
            long t0 = clock.ElapsedTicks;
            udp.Dref("sim/joystick/yoke_heading_ratio", 0.4);
            while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < 500)
            {
                float d = udp.Get("sim/flightmodel/controls/ldruddef");
                if (Math.Abs(d - baseDef) > 1.0) break;
                Thread.SpinWait(20);
            }
            surf.Add((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency);
            latLog.WriteLine(string.Format(CultureInfo.InvariantCulture, "{0},{1:F3}", trial, surf[surf.Count - 1]));
            Thread.Sleep(200);
        }
        latLog.Close();
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Report("DREF command -> rudder surface >1deg (ms)", surf);
        udp.Stop();
    }

    static void Report(string label, List<double> v)
    {
        var s = v.OrderBy(x => x).ToArray();
        Console.WriteLine("{0}: n={1} min={2:F2} p50={3:F2} p90={4:F2} max={5:F2} avg={6:F2}",
            label, s.Length, s[0], s[(int)(s.Length * 0.5)], s[(int)(s.Length * 0.9)], s[s.Length - 1], s.Average());
    }

    // ---------------- diagnostics ----------------
    static void Watch(int seconds)
    {
        udp = StartUdp();
        long t0 = clock.ElapsedTicks;
        while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < seconds * 1000.0)
        {
            Console.WriteLine("t={0,5:F0} lat={1:F6} lon={2:F6} psi={3,6:F2} ias={4,5:F1} thr={5:F2} rpm={6,5:F0} brk={7:F2} ong={8} age={9:F1}",
                (clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency,
                udp.Get("sim/flightmodel/position/latitude"),
                udp.Get("sim/flightmodel/position/longitude"),
                udp.Get("sim/flightmodel/position/psi"),
                udp.Get("sim/flightmodel/position/indicated_airspeed"),
                udp.Get("sim/cockpit2/engine/actuators/throttle_ratio[0]"),
                udp.Get("sim/cockpit2/engine/indicators/engine_speed_rpm[0]"),
                udp.Get("sim/cockpit2/controls/parking_brake_ratio"),
                udp.Get("sim/flightmodel/failures/onground_any"),
                udp.Age("sim/flightmodel/position/psi"));
            Thread.Sleep(500);
        }
        udp.Stop();
    }

    static void ResetOnly()
    {
        Console.WriteLine("reset ...");
        Neutralize();
        StartRunwayFlight();
        WaitLoaded(45);
        Thread.Sleep(1000);
        Console.WriteLine("lat={0:F6} lon={1:F6} psi={2:F2} ias={3:F1} onground={4}",
            RestValue("sim/flightmodel/position/latitude"),
            RestValue("sim/flightmodel/position/longitude"),
            RestValue("sim/flightmodel/position/psi"),
            RestValue("sim/flightmodel/position/indicated_airspeed"),
            RestValue("sim/flightmodel/failures/onground_any"));
    }

    // ---------------- air control sign test ----------------
    static void AirTest()
    {
        Console.WriteLine("air start ...");
        Neutralize();
        StartAirFlight();
        // wait for altitude > 1000 m
        long t0 = clock.ElapsedTicks;
        while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < 45000)
        {
            try
            {
                if (RestValue("sim/flightmodel/position/elevation") > 1000) break;
            }
            catch { }
            Thread.Sleep(500);
        }
        Thread.Sleep(3000);
        udp = StartUdp();
        Thread.Sleep(300);
        udp.Dref("sim/operation/override/override_joystick", 1);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0.1);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        Thread.Sleep(500);
        Console.WriteLine("start psi={0:F2} ias={1:F1} alt={2:F0} ong={3}",
            udp.Get("sim/flightmodel/position/psi"), udp.Get("sim/flightmodel/position/indicated_airspeed"),
            udp.Get("sim/flightmodel/position/elevation"), udp.Get("sim/flightmodel/failures/onground_any"));

        double a = udp.Get("sim/flightmodel/position/psi");
        udp.Dref("sim/joystick/yoke_heading_ratio", 0.4);
        for (int i = 0; i < 12; i++) { Thread.Sleep(100); Console.WriteLine("  +0.4 psi={0,7:F2} dot={1,6:F2} phi={2,6:F2}", udp.Get("sim/flightmodel/position/psi"), udp.Get("sim/flightmodel/position/psi_dot"), udp.Get("sim/flightmodel/position/phi")); }
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Thread.Sleep(400);
        double b = udp.Get("sim/flightmodel/position/psi");
        Console.WriteLine("dpsi(+) = {0:F2} deg", Wrap180(b - a));

        udp.Dref("sim/joystick/yoke_heading_ratio", -0.4);
        for (int i = 0; i < 12; i++) { Thread.Sleep(100); Console.WriteLine("  -0.4 psi={0,7:F2} dot={1,6:F2} phi={2,6:F2}", udp.Get("sim/flightmodel/position/psi"), udp.Get("sim/flightmodel/position/psi_dot"), udp.Get("sim/flightmodel/position/phi")); }
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Thread.Sleep(400);
        double c = udp.Get("sim/flightmodel/position/psi");
        Console.WriteLine("dpsi(-) = {0:F2} deg", Wrap180(c - b));
        udp.Stop();
    }

    // ---------------- steering sign / authority test ----------------
    static void Steer()
    {
        Console.WriteLine("resetting flight ...");
        Neutralize();
        StartRunwayFlight();
        WaitLoaded(30);
        udp = StartUdp();
        Thread.Sleep(300);
        udp.Dref("sim/operation/override/override_joystick", 1);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        udp.Dref("sim/cockpit2/controls/elevator_trim", 0);
        RestCommand("sim/flight_controls/park_brake_release", 0);
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0.4);

        long t0 = clock.ElapsedTicks;
        while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < 20000)
        {
            if (udp.Get("sim/flightmodel/position/indicated_airspeed") >= 8) break;
            Thread.Sleep(50);
        }
        Console.WriteLine("rolling ias={0:F1} psi={1:F2}", udp.Get("sim/flightmodel/position/indicated_airspeed"), udp.Get("sim/flightmodel/position/psi"));
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0.22);
        Thread.Sleep(200);

        double psiA = udp.Get("sim/flightmodel/position/psi");
        udp.Dref("sim/joystick/yoke_heading_ratio", 0.6);
        for (int i = 0; i < 15; i++)
        {
            Thread.Sleep(100);
            Console.WriteLine("  +0.6  psi={0,7:F2} psiDot={1,6:F2} ias={2,5:F1}", udp.Get("sim/flightmodel/position/psi"), udp.Get("sim/flightmodel/position/psi_dot"), udp.Get("sim/flightmodel/position/indicated_airspeed"));
        }
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Thread.Sleep(400);
        double psiB = udp.Get("sim/flightmodel/position/psi");
        Console.WriteLine("delta(+) = {0:F2} deg", Wrap180(psiB - psiA));

        udp.Dref("sim/joystick/yoke_heading_ratio", -0.6);
        for (int i = 0; i < 15; i++)
        {
            Thread.Sleep(100);
            Console.WriteLine("  -0.6  psi={0,7:F2} psiDot={1,6:F2} ias={2,5:F1}", udp.Get("sim/flightmodel/position/psi"), udp.Get("sim/flightmodel/position/psi_dot"), udp.Get("sim/flightmodel/position/indicated_airspeed"));
        }
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        Thread.Sleep(400);
        double psiC = udp.Get("sim/flightmodel/position/psi");
        Console.WriteLine("delta(-) = {0:F2} deg", Wrap180(psiC - psiB));

        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
        RestCommand("sim/flight_controls/brakes_max", 6);
        udp.Stop();
    }

    // ---------------- flight setup ----------------
    const string AircraftPath = "Aircraft/Laminar Research/Cessna 172 SP/Cessna_172SP.acf";

    static void StartRunwayFlight()
    {
        string body = "{\"data\":{\"runway_start\":{\"airport_id\":\"LOWS\",\"runway\":\"15\"}," +
            "\"aircraft\":{\"path\":\"" + AircraftPath + "\"}," +
            "\"engine_status\":{\"all_engines\":{\"running\":true}},\"time_enum\":\"day\"," +
            "\"weather\":{\"definition\":{\"latitude_in_degrees\":47.7933,\"longitude_in_degrees\":13.0043,\"elevation_in_meters\":430," +
            "\"visibility_in_kilometers\":8,\"temperature_in_degrees_celsius\":12,\"altimeter_setting_in_hpa\":1008,\"precipitation_ratio\":0.4," +
            "\"clouds\":[{\"type\":\"stratus\",\"cover_ratio\":0.7,\"bases_in_feet_msl\":2500,\"tops_in_feet_msl\":4500}," +
            "{\"type\":\"cumulus\",\"cover_ratio\":0.3,\"bases_in_feet_msl\":5000,\"tops_in_feet_msl\":8000}]," +
            "\"wind\":[{\"altitude_in_feet_msl\":0,\"speed_in_knots\":12,\"direction_in_degrees_true\":120,\"gust_increase_in_knots\":5,\"turbulence_ratio\":0.15}," +
            "{\"altitude_in_feet_msl\":3000,\"speed_in_knots\":16,\"direction_in_degrees_true\":125,\"gust_increase_in_knots\":4,\"turbulence_ratio\":0.12}," +
            "{\"altitude_in_feet_msl\":6500,\"speed_in_knots\":20,\"direction_in_degrees_true\":130,\"gust_increase_in_knots\":3,\"turbulence_ratio\":0.08}]}," +
            "\"vertical_speed_in_thermal_in_feet_per_minute\":0,\"wave_height_in_meters\":0," +
            "\"wave_direction_in_degrees\":0,\"terrain_state\":\"lightly_wet\",\"variation_across_region_percentage\":0,\"evolution_over_time_enum\":\"static\"}}}";
        var resp = http.PostAsync(RestBase + "/flight", new StringContent(body, Encoding.UTF8, "application/json")).Result;
        if (!resp.IsSuccessStatusCode)
            throw new Exception("start flight failed: " + resp.StatusCode + " " + resp.Content.ReadAsStringAsync().Result);
    }

    static void StartAirFlight()
    {
        string body = "{\"data\":{\"lle_air_start\":{\"latitude\":47.7933,\"longitude\":13.0043,\"elevation_in_meters\":1000," +
            "\"heading_true\":157,\"speed_in_meters_per_second\":46,\"pitch_in_degrees\":2}," +
            "\"aircraft\":{\"path\":\"" + AircraftPath + "\"}," +
            "\"engine_status\":{\"all_engines\":{\"running\":true}},\"time_enum\":\"day\"," +
            "\"weather\":{\"definition\":{\"latitude_in_degrees\":47.7933,\"longitude_in_degrees\":13.0043,\"elevation_in_meters\":430," +
            "\"visibility_in_kilometers\":8,\"temperature_in_degrees_celsius\":12,\"altimeter_setting_in_hpa\":1008,\"precipitation_ratio\":0.4," +
            "\"clouds\":[{\"type\":\"stratus\",\"cover_ratio\":0.7,\"bases_in_feet_msl\":2500,\"tops_in_feet_msl\":4500}," +
            "{\"type\":\"cumulus\",\"cover_ratio\":0.3,\"bases_in_feet_msl\":5000,\"tops_in_feet_msl\":8000}]," +
            "\"wind\":[{\"altitude_in_feet_msl\":0,\"speed_in_knots\":12,\"direction_in_degrees_true\":120,\"gust_increase_in_knots\":5,\"turbulence_ratio\":0.15}," +
            "{\"altitude_in_feet_msl\":3000,\"speed_in_knots\":16,\"direction_in_degrees_true\":125,\"gust_increase_in_knots\":4,\"turbulence_ratio\":0.12}," +
            "{\"altitude_in_feet_msl\":6500,\"speed_in_knots\":20,\"direction_in_degrees_true\":130,\"gust_increase_in_knots\":3,\"turbulence_ratio\":0.08}]}," +
            "\"vertical_speed_in_thermal_in_feet_per_minute\":0,\"wave_height_in_meters\":0," +
            "\"wave_direction_in_degrees\":0,\"terrain_state\":\"lightly_wet\",\"variation_across_region_percentage\":0,\"evolution_over_time_enum\":\"static\"}}}";
        try
        {
            var resp = http.PostAsync(RestBase + "/flight", new StringContent(body, Encoding.UTF8, "application/json")).Result;
            if (!resp.IsSuccessStatusCode)
                throw new Exception("start flight failed: " + resp.StatusCode + " " + resp.Content.ReadAsStringAsync().Result);
        }
        catch (Exception ex)
        {
            Console.WriteLine("start runway flight: " + ex.Message);
        }
    }

    static void WaitLoaded(int seconds)
    {
        // wait for the new flight to actually be at the LOWS 15 threshold
        Thread.Sleep(6000);
        long t0 = clock.ElapsedTicks;
        while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < seconds * 1000.0)
        {
            try
            {
                double lat = RestValue("sim/flightmodel/position/latitude");
                double lon = RestValue("sim/flightmodel/position/longitude");
                double psi = RestValue("sim/flightmodel/position/psi");
                double ias = RestValue("sim/flightmodel/position/indicated_airspeed");
                double ground = RestValue("sim/flightmodel/failures/onground_any");
                if (ground > 0.5 && ias < 0.5 &&
                    Math.Abs(lat - 47.8046) < 0.003 && Math.Abs(lon - 12.9968) < 0.003 &&
                    Math.Abs(Wrap180(psi - 157.0)) < 12.0)
                {
                    Thread.Sleep(2000);
                    return;
                }
            }
            catch { }
            Thread.Sleep(300);
        }
        Console.WriteLine("WARNING: runway position not confirmed");
    }

    static double Wrap180(double d)
    {
        while (d > 180) d -= 360;
        while (d < -180) d += 360;
        return d;
    }

    static double Clamp(double v, double lo, double hi) { return v < lo ? lo : (v > hi ? hi : v); }

    static void DrefOnce(string name, double value)
    {
        using (var s = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp))
        {
            byte[] p = new byte[509];
            Encoding.ASCII.GetBytes("DREF").CopyTo(p, 0);
            p[4] = 0;
            BitConverter.GetBytes((float)value).CopyTo(p, 5);
            byte[] nb = Encoding.ASCII.GetBytes(name);
            nb.CopyTo(p, 9);
            p[9 + nb.Length] = 0;
            s.SendTo(p, new IPEndPoint(IPAddress.Parse(XpHost), XpPort));
        }
    }

    static void Neutralize()
    {
        DrefOnce("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
        DrefOnce("sim/joystick/yoke_heading_ratio", 0);
        DrefOnce("sim/joystick/yoke_pitch_ratio", 0);
        DrefOnce("sim/joystick/yoke_roll_ratio", 0);
    }

    // ---------------- takeoff ----------------
    static void Takeoff()
    {
        Console.WriteLine("resetting flight to LOWS 15 ...");
        Neutralize();
        StartRunwayFlight();
        WaitLoaded(30);
        Thread.Sleep(3000);

        udp = StartUdp();
        Thread.Sleep(500);
        float lat0 = udp.Get("sim/flightmodel/position/latitude");
        float lon0 = udp.Get("sim/flightmodel/position/longitude");
        float psi0 = udp.Get("sim/flightmodel/position/psi");
        double elev0 = udp.Get("sim/flightmodel/position/elevation");
        Console.WriteLine("ref: lat={0:F7} lon={1:F7} psi={2:F3} elev={3:F1} onground={4} ias={5:F1} frame={6:F1}ms",
            lat0, lon0, psi0, elev0, udp.Get("sim/flightmodel/failures/onground_any"),
            udp.Get("sim/flightmodel/position/indicated_airspeed"), udp.Get("sim/time/framerate_period") * 1000);

        // prepare controls
        udp.Dref("sim/operation/override/override_joystick", 1);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        udp.Dref("sim/cockpit2/controls/elevator_trim", 0);
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
        Thread.Sleep(300);

        RestCommand("sim/flight_controls/park_brake_release", 0);
        Thread.Sleep(300);

        var log = new StreamWriter("takeoff_log.csv", false);
        log.WriteLine("t_ms,dt_ms,age_ms,phase,psi,he,xt_m,ias,theta,phi,vs,alt_agl,onground,rudder,pitch,roll,throttle,ldrud");

        double lastHe = 0;
        long prevTicks = clock.ElapsedTicks;
        long startTicks = clock.ElapsedTicks;
        bool airborne = false;
        double maxXt = 0, maxHe = 0, liftoffIas = 0, maxAlt = 0;
        int phase = 0;
        long lastPrint = 0;
        double throttleCmd = 1.0;
        bool leveled = false;
        long levelTicks = 0;

        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 1.0);
        Console.WriteLine("throttle full, starting roll");

        while (true)
        {
            long now = clock.ElapsedTicks;
            double t = (now - startTicks) * 1000.0 / Stopwatch.Frequency;
            if (t > 118000) { Console.WriteLine("timeout"); break; }

            double lat = udp.Get("sim/flightmodel/position/latitude");
            double lon = udp.Get("sim/flightmodel/position/longitude");
            double elev = udp.Get("sim/flightmodel/position/elevation");
            double psi = udp.Get("sim/flightmodel/position/psi");
            double theta = udp.Get("sim/flightmodel/position/theta");
            double phi = udp.Get("sim/flightmodel/position/phi");
            double psiDot = udp.Get("sim/flightmodel/position/psi_dot");
            double thetaDot = udp.Get("sim/flightmodel/position/theta_dot");
            double ias = udp.Get("sim/flightmodel/position/indicated_airspeed");
            double vs = udp.Get("sim/flightmodel/position/vh_ind_fpm");
            double ground = udp.Get("sim/flightmodel/failures/onground_any");
            double age = udp.Age("sim/flightmodel/position/psi");

            double xt = CrossTrack(lat, lon, lat0, lon0, psi0);
            double he = Wrap180(psi - psi0);
            double altAgl = elev - elev0;
            maxXt = Math.Max(maxXt, Math.Abs(xt));
            maxHe = Math.Max(maxHe, Math.Abs(he));
            maxAlt = Math.Max(maxAlt, altAgl);

            if (ground > 0.5) airborne = false; else airborne = true;
            if (airborne && liftoffIas == 0) { liftoffIas = ias; Console.WriteLine("LIFTOFF at {0:F1} kt, t={1:F0} ms", ias, t); }

            // ----- phase logic -----
            if (!leveled && airborne && altAgl > 304.8)
            {
                leveled = true;
                levelTicks = now;
                Console.WriteLine("LEVEL-OFF at {0:F0} m AGL, t={1:F0} ms", altAgl, t);
            }
            if (ground > 0.5)
            {
                phase = 1;
                if (ias >= 52) phase = 2;
            }
            else phase = leveled ? 4 : 3;

            // ----- rudder / heading control -----
            double heDot = (he - lastHe) / Math.Max(0.001, (now - prevTicks) / (double)Stopwatch.Frequency);
            lastHe = he;
            double rudder;
            if (ground > 0.5)
            {
                double bias = 0.25 * Clamp(1.0 - ias / 12.0, 0.0, 1.0);
                rudder = -(0.070 * he + 0.045 * xt + 0.040 * heDot) + bias;
            }
            else
                rudder = -(0.045 * he + 0.010 * xt + 0.030 * heDot);
            rudder = Clamp(rudder, -0.6, 0.6);

            // ----- pitch -----
            double pitchTarget = 0;
            if (ground > 0.5)
            {
                if (ias >= 52) pitchTarget = Clamp((ias - 52) * 0.8, 0, 8);
            }
            else if (leveled)
            {
                pitchTarget = Clamp(2.0 + 0.04 * ((304.8 - altAgl) * 3.28084), -3.0, 8.0);
                throttleCmd = 0.68;
            }
            else
            {
                pitchTarget = Clamp(9.0 - 0.10 * (ias - 70.0), 4.0, 12.0);
                if (vs > 900) pitchTarget -= 1.0;
            }
            double pitchCmd = 0.18 * (pitchTarget - theta) - 0.03 * thetaDot;
            pitchCmd = Clamp(pitchCmd, -0.8, 0.8);

            // ----- roll: wings level in the air -----
            double rollCmd = 0;
            if (ground < 0.5)
            {
                double phiDot = udp.Get("sim/flightmodel/position/phi_dot");
                rollCmd = Clamp(-(0.05 * phi + 0.012 * phiDot), -0.5, 0.5);
            }

            udp.Dref("sim/joystick/yoke_heading_ratio", rudder);
            udp.Dref("sim/joystick/yoke_pitch_ratio", pitchCmd);
            udp.Dref("sim/joystick/yoke_roll_ratio", rollCmd);
            udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", throttleCmd);

            log.WriteLine(string.Format(CultureInfo.InvariantCulture,
                "{0:F0},{1:F1},{2:F1},{3},{4:F2},{5:F2},{6:F2},{7:F1},{8:F2},{9:F2},{10:F0},{11:F1},{12},{13:F3},{14:F3},{15:F3},{16:F2},{17:F2}",
                t, (now - prevTicks) * 1000.0 / Stopwatch.Frequency, age, phase, psi, he, xt, ias, theta, phi, vs, altAgl, ground, rudder, pitchCmd, rollCmd, throttleCmd, udp.Get("sim/flightmodel/controls/ldruddef")));
            prevTicks = now;

            if (now - lastPrint > Stopwatch.Frequency)
            {
                lastPrint = now;
                Console.WriteLine("t={0,6:F0}ms ph={1} ias={2,5:F1} psi={3,6:F1} he={4,5:F1} xt={5,5:F1} th={6,5:F1} vs={7,5:F0} agl={8,5:F0} ong={9} rud={10,5:F2}",
                    t, phase, ias, psi, he, xt, theta, vs, altAgl, ground, rudder);
            }

            // abort if we leave the runway while still on the ground
            if (ground > 0.5 && Math.Abs(xt) > 22)
            {
                Console.WriteLine("ABORT: cross-track {0:F1} m", xt);
                udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
                RestCommand("sim/flight_controls/brakes_max", 5);
                break;
            }
            // done
            if (leveled && (now - levelTicks) > 15L * Stopwatch.Frequency)
            {
                Console.WriteLine("hold complete (15 s at 1000 ft AGL)");
                break;
            }
            if (t > 120000) { Console.WriteLine("timeout"); break; }

            // 50 Hz schedule
            long next = prevTicks + Stopwatch.Frequency / 50;
            HighResWait(next);
        }

        log.Close();
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0.75);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0.05);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        Console.WriteLine("controls frozen (throttle 75%, wings level)");
        udp.Stop();
        Console.WriteLine("summary: maxXt={0:F1}m maxHe={1:F1}deg liftoffIas={2:F1}kt maxAgl={3:F0}m", maxXt, maxHe, liftoffIas, maxAlt);
    }

    static double CrossTrack(double lat, double lon, double lat0, double lon0, double psi0)
    {
        double mPerDegLat = 111132.0;
        double mPerDegLon = 111320.0 * Math.Cos(lat0 * Math.PI / 180.0);
        double east = (lon - lon0) * mPerDegLon;
        double north = (lat - lat0) * mPerDegLat;
        double rad = psi0 * Math.PI / 180.0;
        // right-hand normal of runway direction (east, north)
        double xt = east * Math.Cos(rad) - north * Math.Sin(rad);
        return xt;
    }

    // ---------------- navigation / landing ----------------
    const double LOWL_LAT = 48.232529;
    const double LOWL_LON = 14.167662;
    const double LOWL_ELEV = 295.3;
    const double LOWL_HDG = 86.90;
    const double D2R = Math.PI / 180.0;

    static double HaversineM(double lat1, double lon1, double lat2, double lon2)
    {
        double R = 6371000.0;
        double p1 = lat1 * D2R, p2 = lat2 * D2R;
        double dp = p2 - p1, dl = (lon2 - lon1) * D2R;
        double a = Math.Sin(dp / 2) * Math.Sin(dp / 2) + Math.Cos(p1) * Math.Cos(p2) * Math.Sin(dl / 2) * Math.Sin(dl / 2);
        return 2 * R * Math.Asin(Math.Sqrt(a));
    }

    static double BearingDeg(double lat1, double lon1, double lat2, double lon2)
    {
        double p1 = lat1 * D2R, p2 = lat2 * D2R;
        double dl = (lon2 - lon1) * D2R;
        double y = Math.Sin(dl) * Math.Cos(p2);
        double x = Math.Cos(p1) * Math.Sin(p2) - Math.Sin(p1) * Math.Cos(p2) * Math.Cos(dl);
        return (Math.Atan2(y, x) / D2R + 360.0) % 360.0;
    }

    static void DestPoint(double lat, double lon, double bearing, double distM, out double lat2, out double lon2)
    {
        double R = 6371000.0;
        double br = bearing * D2R;
        double p1 = lat * D2R, l1 = lon * D2R;
        double p2 = Math.Asin(Math.Sin(p1) * Math.Cos(distM / R) + Math.Cos(p1) * Math.Sin(distM / R) * Math.Cos(br));
        double l2 = l1 + Math.Atan2(Math.Sin(br) * Math.Sin(distM / R) * Math.Cos(p1), Math.Cos(distM / R) - Math.Sin(p1) * Math.Sin(p2));
        lat2 = p2 / D2R;
        lon2 = l2 / D2R;
    }

    static void RunwayOffset(double lat, double lon, out double along, out double xt)
    {
        double mPerDegLat = 111132.0;
        double mPerDegLon = 111320.0 * Math.Cos(LOWL_LAT * D2R);
        double east = (lon - LOWL_LON) * mPerDegLon;
        double north = (lat - LOWL_LAT) * mPerDegLat;
        double h = LOWL_HDG * D2R;
        along = east * Math.Sin(h) + north * Math.Cos(h);
        xt = east * Math.Cos(h) - north * Math.Sin(h);
    }

    static void StartAirFlightAt(double lat, double lon, double elevM, double hdg, double speedMs, double pitchDeg)
    {
        string body = "{\"data\":{\"lle_air_start\":{\"latitude\":" + lat.ToString("F7", CultureInfo.InvariantCulture) +
            ",\"longitude\":" + lon.ToString("F7", CultureInfo.InvariantCulture) +
            ",\"elevation_in_meters\":" + elevM.ToString("F1", CultureInfo.InvariantCulture) +
            ",\"heading_true\":" + hdg.ToString("F1", CultureInfo.InvariantCulture) +
            ",\"speed_in_meters_per_second\":" + speedMs.ToString("F1", CultureInfo.InvariantCulture) +
            ",\"pitch_in_degrees\":" + pitchDeg.ToString("F1", CultureInfo.InvariantCulture) + "}," +
            "\"aircraft\":{\"path\":\"" + AircraftPath + "\"}," +
            "\"engine_status\":{\"all_engines\":{\"running\":true}},\"time_enum\":\"day\"," +
            "\"weather\":{\"definition\":{\"latitude_in_degrees\":48.2325,\"longitude_in_degrees\":14.1673,\"elevation_in_meters\":298," +
            "\"visibility_in_kilometers\":8,\"temperature_in_degrees_celsius\":12,\"altimeter_setting_in_hpa\":1008,\"precipitation_ratio\":0.4," +
            "\"clouds\":[{\"type\":\"stratus\",\"cover_ratio\":0.7,\"bases_in_feet_msl\":2500,\"tops_in_feet_msl\":4500}," +
            "{\"type\":\"cumulus\",\"cover_ratio\":0.3,\"bases_in_feet_msl\":5000,\"tops_in_feet_msl\":8000}]," +
            "\"wind\":[{\"altitude_in_feet_msl\":0,\"speed_in_knots\":12,\"direction_in_degrees_true\":120,\"gust_increase_in_knots\":5,\"turbulence_ratio\":0.15}," +
            "{\"altitude_in_feet_msl\":3000,\"speed_in_knots\":16,\"direction_in_degrees_true\":125,\"gust_increase_in_knots\":4,\"turbulence_ratio\":0.12}," +
            "{\"altitude_in_feet_msl\":6500,\"speed_in_knots\":20,\"direction_in_degrees_true\":130,\"gust_increase_in_knots\":3,\"turbulence_ratio\":0.08}]}," +
            "\"vertical_speed_in_thermal_in_feet_per_minute\":0,\"wave_height_in_meters\":0," +
            "\"wave_direction_in_degrees\":0,\"terrain_state\":\"lightly_wet\",\"variation_across_region_percentage\":0,\"evolution_over_time_enum\":\"static\"}}}";
        var resp = http.PostAsync(RestBase + "/flight", new StringContent(body, Encoding.UTF8, "application/json")).Result;
        if (!resp.IsSuccessStatusCode)
            throw new Exception("start air flight failed: " + resp.StatusCode + " " + resp.Content.ReadAsStringAsync().Result);
    }

    static void WaitAirLoaded(double elevM)
    {
        Thread.Sleep(5000);
        long t0 = clock.ElapsedTicks;
        while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < 90000)
        {
            try
            {
                double e = RestValue("sim/flightmodel/position/elevation");
                double ias = RestValue("sim/flightmodel/position/indicated_airspeed");
                double g = RestValue("sim/flightmodel/failures/onground_any");
                if (g < 0.5 && e > 200 && ias > 20) { Thread.Sleep(1500); return; }
            }
            catch { }
            Thread.Sleep(400);
        }
        Console.WriteLine("WARNING: air start not confirmed");
    }

    static void Land()
    {
        double distM = 3 * 1852.0;
        double lat, lon;
        DestPoint(LOWL_LAT, LOWL_LON, LOWL_HDG + 180.0, distM, out lat, out lon);
        double elev = LOWL_ELEV + 0.0524 * distM + 20.0;
        Console.WriteLine("air start 3 nm final LOWL 08: {0:F6},{1:F6} elev {2:F0} hdg {3:F1}", lat, lon, elev, LOWL_HDG);
        Neutralize();
        StartAirFlightAt(lat, lon, elev, LOWL_HDG, 40.0, -1.0);
        WaitAirLoaded(elev);
        udp = StartUdp();
        Thread.Sleep(400);
        udp.Dref("sim/operation/override/override_joystick", 1);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/cockpit2/controls/flap_handle_request_ratio", 0.33);
        udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", 0);
        RunApproach();
    }

    static void RunApproach()
    {
        var log = new StreamWriter("land_log.csv", false);
        log.WriteLine("t,dt,phase,dist_m,xt_m,agl_m,ias,gs,psi,hdg_cmd,theta,phi,vs,thr,pitch,roll,rud,brake,onground");
        long start = clock.ElapsedTicks, prev = start, lastPrint = 0;
        int phase = 5;
        bool touched = false;
        bool flareLatched = false;
        double spdInt = 0;
        double crabF = 0, crabTO = 0;
        double maxXt = 0, minAgl = 9999, tdVs = 0;

        while (true)
        {
            long now = clock.ElapsedTicks;
            double t = (now - start) * 1000.0 / Stopwatch.Frequency;
            if (t > 300000) { Console.WriteLine("timeout"); break; }

            double lat = udp.Get("sim/flightmodel/position/latitude");
            double lon = udp.Get("sim/flightmodel/position/longitude");
            double elev = udp.Get("sim/flightmodel/position/elevation");
            double psi = udp.Get("sim/flightmodel/position/psi");
            double hpath = udp.Get("sim/flightmodel/position/hpath");
            double crab = Wrap180(psi - hpath);
            crabF = 0.92 * crabF + 0.08 * crab;
            double theta = udp.Get("sim/flightmodel/position/theta");
            double phi = udp.Get("sim/flightmodel/position/phi");
            double phiDot = udp.Get("sim/flightmodel/position/phi_dot");
            double psiDot = udp.Get("sim/flightmodel/position/psi_dot");
            double thetaDot = udp.Get("sim/flightmodel/position/theta_dot");
            double ias = udp.Get("sim/flightmodel/position/indicated_airspeed");
            double gs = udp.Get("sim/flightmodel/position/groundspeed");
            double vs = udp.Get("sim/flightmodel/position/vh_ind_fpm");
            double ground = udp.Get("sim/flightmodel/failures/onground_any");
            double agl = elev - LOWL_ELEV;
            double radio = udp.Get("sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot");
            if (radio > 1 && radio < 3000) agl = radio / 3.28084;
            double along, xt;
            RunwayOffset(lat, lon, out along, out xt);
            double dist = -along;
            double dt = (now - prev) / (double)Stopwatch.Frequency;
            prev = now;
            if (dt <= 0 || dt > 0.2) dt = 0.02;
            maxXt = Math.Max(maxXt, Math.Abs(xt));
            minAgl = Math.Min(minAgl, agl);

            if (ground > 0.5 && !touched) crabTO = crabF;
            if (ground > 0.5) touched = true;
            if (touched) phase = 7;
            else if (flareLatched) phase = 6;
            else if (agl < 10.0) { flareLatched = true; phase = 6; }
            else phase = 5;

            double hdgCmd, pitchCmd = 0, thr = 0, roll = 0, rud = 0, brake = 0;

            if (phase == 7)
            {
                hdgCmd = LOWL_HDG + Clamp(0.3 * crabTO, -3, 3);
                double he = Wrap180(hdgCmd - psi);
                rud = Clamp(0.15 * he - 0.10 * xt, -0.7, 0.7);
                pitchCmd = Clamp(-0.15 * theta - 0.02 * thetaDot, -0.6, 0.6);
                double gsKt = gs * 1.94384;
                brake = Clamp((gsKt - 5.0) / 60.0, 0, 0.7);
                thr = 0;
            }
            else
            {
                double L1 = Math.Max(180.0, 0.20 * Math.Max(100.0, dist));
                double corr = Math.Atan2(xt, L1) / D2R;
                hdgCmd = LOWL_HDG - Clamp(corr, -28, 28) + Clamp(crabF, -12, 12);
                double he = Wrap180(hdgCmd - psi);
                double phiCmd = Clamp(1.6 * he, -22, 22);
                roll = Clamp(0.06 * (phiCmd - phi) - 0.025 * phiDot, -0.7, 0.7);
                rud = Clamp(0.004 * phiCmd - 0.03 * psiDot, -0.3, 0.3);

                if (phase == 6)
                {
                    thr = 0;
                    double pitchTarget = agl > 1.5 ? 4.0 : 2.5;
                    if (vs > 150) pitchTarget = 1.0;
                    pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                }
                else
                {
                    double altTarget = LOWL_ELEV + 0.0524 * Math.Max(0.0, dist);
                    double altErrFt = (altTarget - elev) * 3.28084;
                    double vsCmd = -0.0524 * gs * 196.85;
                    double vsErr = vsCmd - vs;
                    double pitchTarget = Clamp(2.0 + 0.03 * altErrFt + 0.004 * vsErr, -6.0, 10.0);
                    pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                    double spdErr = 70.0 - ias;
                    spdInt = Clamp(spdInt + spdErr * dt, -80.0, 80.0);
                    thr = Clamp(0.42 + 0.020 * spdErr + 0.004 * spdInt, 0.0, 1.0);
                }
            }

            udp.Dref("sim/joystick/yoke_heading_ratio", rud);
            udp.Dref("sim/joystick/yoke_pitch_ratio", pitchCmd);
            udp.Dref("sim/joystick/yoke_roll_ratio", roll);
            udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", thr);
            udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", brake);

            log.WriteLine(string.Format(CultureInfo.InvariantCulture,
                "{0:F0},{1:F1},{2},{3:F0},{4:F1},{5:F1},{6:F1},{7:F1},{8:F1},{9:F1},{10:F1},{11:F1},{12:F0},{13:F2},{14:F2},{15:F2},{16:F2},{17:F2},{18}",
                t, dt * 1000, phase, dist, xt, agl, ias, gs, psi, hdgCmd, theta, phi, vs, thr, pitchCmd, roll, rud, brake, ground));

            if (now - lastPrint > Stopwatch.Frequency / 2)
            {
                lastPrint = now;
                Console.WriteLine("t={0,5:F0} ph={1} dist={2,6:F0} xt={3,5:F0} agl={4,5:F0} ias={5,4:F0} vs={6,5:F0} psi={7,5:F0} thr={8:F2} brk={9:F2}",
                    t, phase, dist, xt, agl, ias, vs, psi, thr, brake);
            }

            if (phase == 7 && gs < 1.2 && ground > 0.5)
            {
                udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
                udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", 1.0);
                udp.Dref("sim/flightmodel/controls/parkbrake", 1);
                Console.WriteLine("STOPPED at xt={0:F1} m, dist past threshold {1:F0} m", xt, -dist);
                break;
            }
            HighResWait(prev + Stopwatch.Frequency / 50);
        }

        log.Close();
        udp.Stop();
        Console.WriteLine("summary: maxXt={0:F1} m minAgl={1:F1} m", maxXt, minAgl);
    }

    // ---------------- full flight: LOWS 15 -> LOWL 08 ----------------
    static void LineOffset(double lat, double lon, double lat0, double lon0, double course, out double along, out double xt)
    {
        double mPerDegLat = 111132.0;
        double mPerDegLon = 111320.0 * Math.Cos(lat0 * D2R);
        double east = (lon - lon0) * mPerDegLon;
        double north = (lat - lat0) * mPerDegLat;
        double h = course * D2R;
        along = east * Math.Sin(h) + north * Math.Cos(h);
        xt = east * Math.Cos(h) - north * Math.Sin(h);
    }

    static void Nav(double fastFactor)
    {
        double iafLat, iafLon;
        DestPoint(LOWL_LAT, LOWL_LON, LOWL_HDG + 180.0, 15 * 1852.0, out iafLat, out iafLon);
        Console.WriteLine("NAV LOWS 15 -> LOWL 08; IAF {0:F5},{1:F5}", iafLat, iafLon);

        Neutralize();
        StartRunwayFlight();
        WaitLoaded(45);
        Thread.Sleep(1000);
        udp = StartUdp();
        Thread.Sleep(400);

        float lat0 = udp.Get("sim/flightmodel/position/latitude");
        float lon0 = udp.Get("sim/flightmodel/position/longitude");
        float psi0 = udp.Get("sim/flightmodel/position/psi");
        double course = BearingDeg(lat0, lon0, iafLat, iafLon);
        Console.WriteLine("ref {0:F6},{1:F6} psi {2:F2} course {3:F1} fast {4}", lat0, lon0, psi0, course, fastFactor);

        udp.Dref("sim/operation/override/override_joystick", 1);
        udp.Dref("sim/joystick/yoke_heading_ratio", 0);
        udp.Dref("sim/joystick/yoke_pitch_ratio", 0);
        udp.Dref("sim/joystick/yoke_roll_ratio", 0);
        udp.Dref("sim/cockpit2/controls/elevator_trim", 0);
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
        udp.Dref("sim/cockpit2/controls/flap_handle_request_ratio", 0);
        RestCommand("sim/flight_controls/park_brake_release", 0);
        Thread.Sleep(300);

        var log = new StreamWriter("flight_log.csv", false);
        log.WriteLine("t,dt,phase,dist_nm,xt_m,agl_m,ias,alt_m,psi,hdg_cmd,theta,phi,vs,thr,brake,simspeed");

        long start = clock.ElapsedTicks, prev = start, lastPrint = 0;
        int phase = 1;
        bool flareLatched = false, touched = false;
        double spdInt = 0, lastHe = 0, simSpeed = 1, crabF = 0, crabTO = 0;
        double maxXtGround = 0, maxXtAir = 0, liftoffIas = 0;
        bool flapsSet = false;

        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 1.0);

        while (true)
        {
            long now = clock.ElapsedTicks;
            double t = (now - start) * 1000.0 / Stopwatch.Frequency;
            if (t > 3600000) { Console.WriteLine("timeout"); break; }

            double lat = udp.Get("sim/flightmodel/position/latitude");
            double lon = udp.Get("sim/flightmodel/position/longitude");
            double elev = udp.Get("sim/flightmodel/position/elevation");
            double psi = udp.Get("sim/flightmodel/position/psi");
            double hpath = udp.Get("sim/flightmodel/position/hpath");
            double crab = Wrap180(psi - hpath);
            crabF = 0.92 * crabF + 0.08 * crab;
            double theta = udp.Get("sim/flightmodel/position/theta");
            double phi = udp.Get("sim/flightmodel/position/phi");
            double phiDot = udp.Get("sim/flightmodel/position/phi_dot");
            double psiDot = udp.Get("sim/flightmodel/position/psi_dot");
            double thetaDot = udp.Get("sim/flightmodel/position/theta_dot");
            double ias = udp.Get("sim/flightmodel/position/indicated_airspeed");
            double gs = udp.Get("sim/flightmodel/position/groundspeed");
            double vs = udp.Get("sim/flightmodel/position/vh_ind_fpm");
            double ground = udp.Get("sim/flightmodel/failures/onground_any");
            double radio = udp.Get("sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot");
            double agl = elev - LOWL_ELEV;
            if (radio > 1 && radio < 3000) agl = radio / 3.28084;
            double alongC, xtC, alongR, xtR, along0, xt0;
            LineOffset(lat, lon, lat0, lon0, course, out alongC, out xtC);
            LineOffset(lat, lon, lat0, lon0, psi0, out along0, out xt0);
            RunwayOffset(lat, lon, out alongR, out xtR);
            double dist = -alongR;
            double distNm = dist / 1852.0;
            double dt = (now - prev) / (double)Stopwatch.Frequency;
            prev = now;
            if (dt <= 0 || dt > 0.5) dt = 0.02;

            if (phase == 1 && ground < 0.5)
            {
                phase = 2;
                liftoffIas = ias;
                Console.WriteLine("LIFTOFF {0:F1} kt t={1:F1}s", ias, t / 1000);
            }
            if (phase == 2 && elev >= 1981.2 - 30) { phase = 3; Console.WriteLine("CRUISE ALT t={0:F0}s", t / 1000); }
            if (phase == 3 && distNm < 18.5) { phase = 4; Console.WriteLine("TOP OF DESCENT t={0:F0}s dist={1:F1}nm", t / 1000, distNm); }
            if (phase == 4 && distNm < 10.0) { phase = 5; Console.WriteLine("APPROACH t={0:F0}s dist={1:F1}nm", t / 1000, distNm); }
            if (phase == 5 && agl < 10.0) { flareLatched = true; phase = 6; Console.WriteLine("FLARE t={0:F0}s agl={1:F0}m", t / 1000, agl); }
            if (phase == 6 && ground > 0.5) { crabTO = crabF; touched = true; phase = 7; Console.WriteLine("TOUCHDOWN t={0:F0}s ias={1:F0}kt vs={2:F0}fpm", t / 1000, ias, vs); }

            double hdgCmd = psi0;
            double pitchCmd = 0, roll = 0, rud = 0, thr = 1, brake = 0;

            if (phase >= 3)
            {
                maxXtAir = Math.Max(maxXtAir, Math.Abs(xtR));
                if (distNm > 18.5) { maxXtAir = Math.Max(maxXtAir, Math.Abs(xtC)); }
            }
            else if (phase == 1 && ground > 0.5)
            {
                maxXtGround = Math.Max(maxXtGround, Math.Abs(xt0));
            }

            // ---------- lateral ----------
            if (phase == 1)
            {
                double he = Wrap180(psi - psi0);
                double heDot = (he - lastHe) / dt;
                lastHe = he;
                rud = Clamp(-(0.070 * he + 0.045 * xt0 + 0.040 * heDot) + 0.25 * Clamp(1.0 - ias / 12.0, 0, 1), -0.6, 0.6);
                hdgCmd = psi0;
            }
            else if (phase == 2)
            {
                if (agl > 80) hdgCmd = course - Clamp(Math.Atan2(xtC, 1200.0) / D2R, -35, 35) + Clamp(crabF, -12, 12);
                else hdgCmd = psi0;
                rud = 0;
            }
            else if (phase <= 4)
            {
                if (distNm > 18.5)
                    hdgCmd = course - Clamp(Math.Atan2(xtC, 1200.0) / D2R, -35, 35) + Clamp(crabF, -12, 12);
                else
                    hdgCmd = LOWL_HDG - Clamp(Math.Atan2(xtR, Math.Max(180.0, 0.20 * Math.Max(100.0, dist))) / D2R, -28, 28) + Clamp(crabF, -12, 12);
            }
            else if (phase <= 6)
            {
                hdgCmd = LOWL_HDG - Clamp(Math.Atan2(xtR, Math.Max(180.0, 0.20 * Math.Max(100.0, dist))) / D2R, -28, 28) + Clamp(crabF, -12, 12);
            }

            if (phase >= 2 && phase <= 6)
            {
                double he = Wrap180(hdgCmd - psi);
                double maxBank = phase == 2 ? 20 : (phase == 3 ? 20 : 15);
                double phiCmd = Clamp(1.5 * he, -maxBank, maxBank);
                roll = Clamp(0.06 * (phiCmd - phi) - 0.025 * phiDot, -0.7, 0.7);
                rud = Clamp(0.004 * phiCmd - 0.03 * psiDot, -0.3, 0.3);
            }
            else if (phase == 7)
            {
                roll = 0;
            }

            // ---------- vertical / throttle ----------
            if (phase == 1)
            {
                double pitchTarget = 0;
                if (ias >= 52) pitchTarget = Clamp((ias - 52) * 0.8, 0, 8);
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                thr = 1.0;
            }
            else if (phase == 2)
            {
                double pitchTarget = Clamp(9.0 - 0.10 * (ias - 75.0), 4.0, 12.0);
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                thr = 1.0;
            }
            else if (phase == 3)
            {
                double altErrFt = (1981.2 - elev) * 3.28084;
                double pitchTarget = Clamp(2.5 + 0.020 * altErrFt - 0.003 * vs, -3.0, 8.0);
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                double spdErr = 110.0 - ias;
                spdInt = Clamp(spdInt + spdErr * dt, -100.0, 100.0);
                thr = Clamp(0.50 + 0.018 * spdErr + 0.003 * spdInt, 0.0, 1.0);
            }
            else if (phase == 4)
            {
                double altTarget = Math.Min(1981.2, LOWL_ELEV + 0.0524 * Math.Max(0.0, dist));
                double altErrFt = (altTarget - elev) * 3.28084;
                double vsCmd = -0.0524 * gs * 196.85;
                double pitchTarget = Clamp(2.0 + 0.03 * altErrFt + 0.004 * (vsCmd - vs), -6.0, 10.0);
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                double spdErr = 95.0 - ias;
                spdInt = Clamp(spdInt + spdErr * dt, -100.0, 100.0);
                thr = Clamp(0.45 + 0.018 * spdErr + 0.003 * spdInt, 0.0, 1.0);
            }
            else if (phase == 5)
            {
                double altTarget = LOWL_ELEV + 0.0524 * Math.Max(0.0, dist);
                double altErrFt = (altTarget - elev) * 3.28084;
                double vsCmd = -0.0524 * gs * 196.85;
                double pitchTarget = Clamp(2.0 + 0.03 * altErrFt + 0.004 * (vsCmd - vs), -6.0, 10.0);
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
                double spdErr = 70.0 - ias;
                spdInt = Clamp(spdInt + spdErr * dt, -100.0, 100.0);
                thr = Clamp(0.42 + 0.020 * spdErr + 0.004 * spdInt, 0.0, 1.0);
                if (!flapsSet) { udp.Dref("sim/cockpit2/controls/flap_handle_request_ratio", 0.33); flapsSet = true; }
            }
            else if (phase == 6)
            {
                thr = 0;
                double pitchTarget = agl > 1.5 ? 4.0 : 2.5;
                if (vs > 150) pitchTarget = 1.0;
                pitchCmd = Clamp(0.18 * (pitchTarget - theta) - 0.03 * thetaDot, -0.8, 0.8);
            }
            else if (phase == 7)
            {
                thr = 0;
                hdgCmd = LOWL_HDG + Clamp(0.3 * crabTO, -3, 3);
                double he = Wrap180(hdgCmd - psi);
                rud = Clamp(0.15 * he - 0.10 * xtR, -0.7, 0.7);
                pitchCmd = Clamp(-0.15 * theta - 0.02 * thetaDot, -0.6, 0.6);
                double gsKt = gs * 1.94384;
                brake = Clamp((gsKt - 5.0) / 60.0, 0, 0.7);
            }

            // ---------- time acceleration ----------
            double wantSpeed = 1;
            if (fastFactor > 1 && (phase == 2 || phase == 3) && Math.Abs(xtC) < 250 && Math.Abs(vs) < 600 && t > 20000)
                wantSpeed = fastFactor;
            if (phase >= 4) wantSpeed = 1;
            if (wantSpeed != simSpeed)
            {
                simSpeed = wantSpeed;
                udp.Dref("sim/time/sim_speed", simSpeed);
                Console.WriteLine("SIM SPEED {0}x", simSpeed);
            }

            udp.Dref("sim/joystick/yoke_heading_ratio", rud);
            udp.Dref("sim/joystick/yoke_pitch_ratio", pitchCmd);
            udp.Dref("sim/joystick/yoke_roll_ratio", roll);
            udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", thr);
            udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", brake);

            double xtShow = phase <= 2 ? xt0 : xtR;
            log.WriteLine(string.Format(CultureInfo.InvariantCulture,
                "{0:F0},{1:F1},{2},{3:F2},{4:F1},{5:F1},{6:F1},{7:F0},{8:F1},{9:F1},{10:F1},{11:F1},{12:F0},{13:F2},{14:F2},{15:F0}",
                t, dt * 1000, phase, distNm, xtShow, agl, ias, elev, psi, hdgCmd, theta, phi, vs, thr, brake, simSpeed));

            if (now - lastPrint > Stopwatch.Frequency)
            {
                lastPrint = now;
                Console.WriteLine("t={0,5:F0}s ph={1} d={2,5:F1}nm xt={3,5:F0} agl={4,5:F0} ias={5,3:F0} vs={6,5:F0} psi={7,3:F0} cmd={8,3:F0} thr={9:F2} spd={10}x",
                    t / 1000, phase, distNm, xtShow, agl, ias, vs, psi, hdgCmd, thr, simSpeed);
            }

            if (phase == 7 && gs < 1.2 && ground > 0.5)
            {
                udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
                udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", 1.0);
                udp.Dref("sim/flightmodel/controls/parkbrake", 1);
                Console.WriteLine("STOPPED at LOWL, xt={0:F1} m, dist past threshold {1:F0} m", xtR, -dist);
                break;
            }
            HighResWait(prev + Stopwatch.Frequency / 50);
        }

        log.Close();
        udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", 0);
        udp.Stop();
        Console.WriteLine("summary: liftoff={0:F1}kt maxXtGround={1:F1}m maxXtAir={2:F1}m", liftoffIas, maxXtGround, maxXtAir);
    }

    // ---------------- air hold (not yet used) ----------------
    static void Hold()
    {
        Console.WriteLine("air start ...");
        StartAirFlightAt(47.7933, 13.0043, 1000, 157, 46, 2);
        WaitAirLoaded(1000);
        udp = StartUdp();
        Thread.Sleep(500);
        udp.Dref("sim/operation/override/override_joystick", 1);
        double psi0 = udp.Get("sim/flightmodel/position/psi");
        double alt0 = udp.Get("sim/flightmodel/position/elevation");
        Console.WriteLine("air start psi={0:F1} alt={1:F0}", psi0, alt0);
        udp.Stop();
    }

    // ---------------- serve: IO + UDP bridge + watchdog + REST ----------------
    static object srvLock = new object();
    static long evSeq = 0;
    class Ev { public long seq; public string json; }
    static List<Ev> evList = new List<Ev>();
    static string missionJson = "null";
    static string targetMode = "IDLE";
    static double? targetAlt = null, targetSpd = null, targetHdg = null;
    static volatile int ctrlSeq = -1;
    static double cAil = 0, cElev = 0, cRud = 0, cThr = 0, cFlap = 0, cBrake = 0;
    static long lastCtrlTicks = 0;
    static volatile bool ctrlActive = false, lostEmitted = false, overrideOn = true;
    static volatile string ctrlPhase = "IDLE";
    static volatile string lastStateJson = "{}";
    static readonly string SchemaPath = @"F:\模拟飞行\contract\schemas.json";
    static Dictionary<string, double> faultState = new Dictionary<string, double>();

    static string FaultVal(string name) { lock (srvLock) { return faultState.ContainsKey(name) ? faultState[name].ToString("F0", CultureInfo.InvariantCulture) : "0"; } }

    // 注入/清除故障：type→rel_* dataref 映射，value 6=失效、0=清除；更新 faultState 并发 FAULT 事件
    static void ApplyFault(string type, double value)
    {
        if (udp == null) return;
        string[] refs;
        switch (type)
        {
            case "eng_fail": refs = new[] { "sim/operation/failures/rel_bird_strike_eng1" }; break;
            case "ail_jam": refs = new[] { "sim/operation/failures/rel_ail_L_jam", "sim/operation/failures/rel_ail_R_jam" }; break;
            case "elv_jam": refs = new[] { "sim/operation/failures/rel_elv_L_jam", "sim/operation/failures/rel_elv_R_jam" }; break;
            case "rud_jam": refs = new[] { "sim/operation/failures/rel_rud_L_jam", "sim/operation/failures/rel_rud_R_jam" }; break;
            case "pitot_block": refs = new[] { "sim/operation/failures/rel_pitot" }; break;
            case "wind_shear": refs = new[] { "sim/operation/failures/rel_wind_shear" }; break;
            case "flap_fail": refs = new[] { "sim/operation/failures/rel_flap_act" }; break;
            default: return;
        }
        foreach (var r in refs) udp.Dref(r, value);
        lock (srvLock) { faultState[type] = value; }
        Emit("FAULT", type + "=" + value.ToString("F0", CultureInfo.InvariantCulture));
    }

    static string Num(double v, string f) { return double.IsNaN(v) ? "null" : v.ToString(f, CultureInfo.InvariantCulture); }

    static void Emit(string kind, string msg)
    {
        lock (srvLock)
        {
            evSeq++;
            double t = clock.ElapsedTicks * 1000.0 / Stopwatch.Frequency / 1000.0;
            evList.Add(new Ev { seq = evSeq, json =
                "{\"seq\":" + evSeq + ",\"kind\":\"" + kind + "\",\"sim_t\":" + t.ToString("F2", CultureInfo.InvariantCulture) +
                ",\"phase\":\"" + ctrlPhase + "\",\"msg\":\"" + msg + "\"}" });
            if (evList.Count > 500) evList.RemoveRange(0, evList.Count - 500);
        }
    }

    static string EventsSince(long since)
    {
        lock (srvLock)
        {
            var sb = new StringBuilder("[");
            int cnt = 0;
            foreach (var e in evList)
                if (e.seq > since) { if (cnt++ > 0) sb.Append(','); sb.Append(e.json); if (cnt >= 50) break; }
            sb.Append(']');
            return sb.ToString();
        }
    }

    static double Val(string s, string key, double def)
    {
        var m = Regex.Match(s, "\"" + key + "\"\\s*:\\s*(-?[0-9]+(?:\\.[0-9]+)?(?:[eE][-+]?[0-9]+)?)");
        return m.Success ? double.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture) : def;
    }

    // 解析外部控制器回写的 ctrl JSON：缓存舵面/油门/襟翼/刹车 + 记 seq 与时间戳（看门狗据此判断掉线）
    static void HandleCtrl(string line)
    {
        var m = Regex.Match(line, "\"t\"\\s*:\\s*\"([a-z]+)\"");
        if (!m.Success || m.Groups[1].Value != "ctrl") return;
        try
        {
            ctrlSeq = (int)Val(line, "seq", -1);
            cAil = Clamp(Val(line, "ail", 0), -1, 1);
            cElev = Clamp(Val(line, "elev", 0), -1, 1);
            cRud = Clamp(Val(line, "rud", 0), -1, 1);
            cThr = Clamp(Val(line, "thr", 0), 0, 1);
            cFlap = Clamp(Val(line, "flap", 0), 0, 1);
            cBrake = Clamp(Val(line, "brake", 0), 0, 1);
            lastCtrlTicks = clock.ElapsedTicks;
            ctrlActive = true;
            var pm = Regex.Match(line, "\"phase\"\\s*:\\s*\"([^\"]+)\"");
            if (pm.Success && pm.Groups[1].Value != ctrlPhase) { ctrlPhase = pm.Groups[1].Value; Emit("PHASE", ctrlPhase); }
        }
        catch { }
    }

    // 组装 /state JSON 帧：读 RREF 状态 + 故障/目标/任务 + 序列号；该帧同时推 UDP 8092 给外部控制器
    static string BuildState(long seq, double t0ms)
    {
        double lat = udp.Get("sim/flightmodel/position/latitude");
        double lon = udp.Get("sim/flightmodel/position/longitude");
        double elevM = udp.Get("sim/flightmodel/position/elevation");
        double psi = udp.Get("sim/flightmodel/position/psi");
        double theta = udp.Get("sim/flightmodel/position/theta");
        double phi = udp.Get("sim/flightmodel/position/phi");
        double p = udp.Get("sim/flightmodel/position/phi_dot");
        double q = udp.Get("sim/flightmodel/position/theta_dot");
        double r = udp.Get("sim/flightmodel/position/psi_dot");
        double ias = udp.Get("sim/flightmodel/position/indicated_airspeed");
        double gs = udp.Get("sim/flightmodel/position/groundspeed") * 1.94384;
        double vs = udp.Get("sim/flightmodel/position/vh_ind_fpm");
        double hpath = udp.Get("sim/flightmodel/position/hpath");
        double onG = udp.Get("sim/flightmodel/failures/onground_any");
        double agl = udp.Get("sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot");
        double thr = udp.Get("sim/cockpit2/engine/actuators/throttle_ratio[0]");
        double flap = udp.Get("sim/cockpit2/controls/flap_handle_request_ratio");
        double rud = (udp.Get("sim/flightmodel/controls/ldruddef") + udp.Get("sim/flightmodel/controls/rdruddef")) / 2;
        double ail = udp.Get("sim/flightmodel/controls/lail1def");
        double wind = udp.Get("sim/weather/aircraft/wind_now_speed_msc") * 1.94384;
        double windDir = udp.Get("sim/weather/aircraft/wind_now_direction_degt");
        double temp = udp.Get("sim/weather/temperature_ambient_c");
        double fp = udp.Get("sim/time/framerate_period");
        double fps = fp > 0 ? 1.0 / fp : 0;
        double nowMs = clock.ElapsedTicks * 1000.0 / Stopwatch.Frequency;
        double xpAge = udp.LastPacketTicks == 0 ? 9999 : nowMs - (udp.LastPacketTicks * 1000.0 / Stopwatch.Frequency);
        string xplane = xpAge < 1000 ? "ready" : "down";
        string tgt, m;
        lock (srvLock)
        {
            tgt = "{\"mode\":\"" + targetMode + "\",\"alt_ft\":" + (targetAlt.HasValue ? Num(targetAlt.Value, "F0") : "null")
                + ",\"spd_kt\":" + (targetSpd.HasValue ? Num(targetSpd.Value, "F0") : "null")
                + ",\"hdg_deg\":" + (targetHdg.HasValue ? Num(targetHdg.Value, "F1") : "null") + "}";
            m = missionJson;
        }
        double simT = (nowMs - t0ms) / 1000.0;
        return "{\"t\":\"state\",\"schema_version\":1,\"xplane\":\"" + xplane + "\",\"seq\":" + seq +
            ",\"sim_t\":" + simT.ToString("F2", CultureInfo.InvariantCulture) + ",\"fps\":" + Num(fps, "F1") +
            ",\"phase\":\"" + ctrlPhase + "\",\"mode\":\"MISSION\",\"on_ground\":" + (onG > 0.5 ? "true" : "false") +
            ",\"att\":{\"phi\":" + Num(phi, "F2") + ",\"theta\":" + Num(theta, "F2") + ",\"psi\":" + Num(psi, "F2") +
            ",\"p\":" + Num(p, "F3") + ",\"q\":" + Num(q, "F3") + ",\"r\":" + Num(r, "F3") + "}" +
            ",\"pos\":{\"lat\":" + Num(lat, "F6") + ",\"lon\":" + Num(lon, "F6") + ",\"alt_msl_ft\":" + Num(elevM * 3.28084, "F0") +
            ",\"agl_ft\":" + Num(agl, "F0") + "}" +
            ",\"vel\":{\"ias_kt\":" + Num(ias, "F1") + ",\"gs_kt\":" + Num(gs, "F1") + ",\"vs_fpm\":" + Num(vs, "F0") + "}" +
            ",\"nav\":{\"heading_deg\":" + Num(psi, "F2") + ",\"track_deg\":" + Num(hpath, "F2") + "}" +
            ",\"surf\":{\"ail\":" + Num(Clamp(ail / 20.0, -1, 1), "F3") + ",\"elev\":null,\"rud\":" + Num(Clamp(rud / 30.0, -1, 1), "F3") +
            ",\"thr\":" + Num(thr, "F2") + ",\"flap\":" + Num(flap, "F2") + ",\"gear\":1}" +
            ",\"mass\":{\"weight_kg\":1150,\"cg\":0.25,\"fuel_kg\":90}" +
            ",\"env\":{\"wind_kt\":" + Num(wind, "F1") + ",\"wind_dir_deg\":" + Num(windDir, "F1") +
            ",\"turb\":0.1,\"temp_c\":" + Num(temp, "F1") + "}" +
            ",\"faults\":{\"eng_fail\":" + FaultVal("eng_fail") + ",\"ail_jam\":" + FaultVal("ail_jam") + ",\"elv_jam\":" + FaultVal("elv_jam") + ",\"rud_jam\":" + FaultVal("rud_jam") + ",\"pitot_block\":" + FaultVal("pitot_block") + ",\"wind_shear\":" + FaultVal("wind_shear") + ",\"flap_fail\":" + FaultVal("flap_fail") + "}" +
            ",\"target\":" + tgt + ",\"mission\":" + m + ",\"events_tail\":[]}";
    }

    // serve 模式主循环：复位飞行 → 订阅 RREF → 清故障 → 50Hz 循环（收控制→建状态→发状态→写舵面→看门狗）→ CSV 日志
    static void Serve()
    {
        Console.WriteLine("serve: reset flight ...");
        Neutralize();
        try { StartRunwayFlight(); } catch (Exception ex) { Console.WriteLine("start: " + ex.Message); }
        WaitLoaded(90);
        Thread.Sleep(3000);
        udp = StartUdp();
        Thread.Sleep(500);
        udp.Dref("sim/operation/override/override_joystick", 1);
        try { RestCommand("sim/flight_controls/park_brake_release", 0); } catch { }
        // 清除所有故障注入（防跨用例/跨重启泄漏）
        foreach (var f in new[] { "eng_fail", "ail_jam", "elv_jam", "rud_jam", "pitot_block", "wind_shear", "flap_fail" })
            ApplyFault(f, 0);

        var ctrlSock = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp);
        ctrlSock.Bind(new IPEndPoint(IPAddress.Parse("127.0.0.1"), 8091));
        ctrlSock.ReceiveTimeout = 1;
        var stateSock = new Socket(AddressFamily.InterNetwork, SocketType.Dgram, ProtocolType.Udp);
        var stateEp = new IPEndPoint(IPAddress.Parse("127.0.0.1"), 8092);

        var ht = new Thread(HttpLoop); ht.IsBackground = true; ht.Start();

        double t0ms = clock.ElapsedTicks * 1000.0 / Stopwatch.Frequency;
        long seq = 0;
        var csv = new StreamWriter("serve_log.csv");
        csv.WriteLine("seq,sim_t,phase,ias,alt_msl_ft,agl_ft,hdg,vs,thr,loop_ms,ctrl_lost,phi,theta,lat,lon,onground");
        Console.WriteLine("serve ready on 8090/8091/8092");

        while (true)
        {
            long loopStart = clock.ElapsedTicks;
            byte[] buf = new byte[2048];
            while (true)
            {
                try
                {
                    EndPoint from = new IPEndPoint(IPAddress.Any, 0);
                    int n = ctrlSock.ReceiveFrom(buf, ref from);
                    if (n > 0) HandleCtrl(Encoding.UTF8.GetString(buf, 0, n));
                    else break;
                }
                catch (SocketException) { break; }
                catch { break; }
            }

            string st = BuildState(seq, t0ms);
            lastStateJson = st;
            try { byte[] sb = Encoding.UTF8.GetBytes(st + "\n"); stateSock.SendTo(sb, stateEp); } catch { }

            double nowMs = clock.ElapsedTicks * 1000.0 / Stopwatch.Frequency;
            double age = lastCtrlTicks == 0 ? 9999 : nowMs - (lastCtrlTicks * 1000.0 / Stopwatch.Frequency);
            bool lost = age > 250;
            if (lost && ctrlActive)
            {
                if (!lostEmitted) { Emit("CTRL_LOST", "controller timeout"); lostEmitted = true; }
                udp.Dref("sim/joystick/yoke_heading_ratio", 0);
                udp.Dref("sim/joystick/yoke_pitch_ratio", 0);
                udp.Dref("sim/joystick/yoke_roll_ratio", 0);
            }
            else if (!lost)
            {
                if (lostEmitted) { Emit("CTRL_RESUME", "controller reconnected"); lostEmitted = false; }
                if (overrideOn && ctrlActive)
                {
                    udp.Dref("sim/joystick/yoke_heading_ratio", cRud);
                    udp.Dref("sim/joystick/yoke_pitch_ratio", cElev);
                    udp.Dref("sim/joystick/yoke_roll_ratio", cAil);
                    udp.Dref("sim/cockpit2/engine/actuators/throttle_ratio[0]", cThr);
                    udp.Dref("sim/cockpit2/controls/flap_handle_request_ratio", cFlap);
                    udp.Dref("sim/cockpit2/controls/wheel_brake_ratio", cBrake);
                }
            }

            double loopMs = (clock.ElapsedTicks - loopStart) * 1000.0 / Stopwatch.Frequency;
            double simT = (nowMs - t0ms) / 1000.0;
            csv.WriteLine(seq + "," + simT.ToString("F2", CultureInfo.InvariantCulture) + "," + ctrlPhase + "," +
                Num(udp.Get("sim/flightmodel/position/indicated_airspeed"), "F1") + "," +
                Num(udp.Get("sim/flightmodel/position/elevation") * 3.28084, "F0") + "," +
                Num(udp.Get("sim/cockpit2/gauges/indicators/radio_altimeter_height_ft_pilot"), "F0") + "," +
                Num(udp.Get("sim/flightmodel/position/psi"), "F1") + "," +
                Num(udp.Get("sim/flightmodel/position/vh_ind_fpm"), "F0") + "," +
                Num(udp.Get("sim/cockpit2/engine/actuators/throttle_ratio[0]"), "F2") + "," +
                loopMs.ToString("F2", CultureInfo.InvariantCulture) + "," + (lost ? "1" : "0") + "," +
                Num(udp.Get("sim/flightmodel/position/phi"), "F2") + "," +
                Num(udp.Get("sim/flightmodel/position/theta"), "F2") + "," +
                Num(udp.Get("sim/flightmodel/position/latitude"), "F6") + "," +
                Num(udp.Get("sim/flightmodel/position/longitude"), "F6") + "," +
                Num(udp.Get("sim/flightmodel/failures/onground_any"), "F0"));
            if (seq % 50 == 0) csv.Flush();

            seq++;
            HighResWait(loopStart + Stopwatch.Frequency / 50);
        }
    }

    static void HttpLoop()
    {
        try
        {
            var l = new TcpListener(IPAddress.Parse("127.0.0.1"), 8090);
            l.Start();
            while (true)
            {
                TcpClient c = l.AcceptTcpClient();
                ThreadPool.QueueUserWorkItem(_ => { try { HandleHttp(c); } catch { } });
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine("HTTP server failed: " + ex.Message);
        }
    }

    static void Resp(NetworkStream s, string body, int code)
    {
        string reason = code == 200 ? "OK" : code == 202 ? "Accepted" : code == 409 ? "Conflict" : code == 400 ? "Bad Request" : "Error";
        byte[] b = Encoding.UTF8.GetBytes(body);
        string h = "HTTP/1.1 " + code + " " + reason + "\r\nContent-Type: application/json\r\nContent-Length: " + b.Length + "\r\nConnection: close\r\n\r\n";
        byte[] hb = Encoding.UTF8.GetBytes(h);
        s.Write(hb, 0, hb.Length); s.Write(b, 0, b.Length);
    }

    static string ReadHttp(NetworkStream s)
    {
        s.ReadTimeout = 5000;
        var ms = new MemoryStream();
        byte[] buf = new byte[8192];
        while (true)
        {
            int n;
            try { n = s.Read(buf, 0, buf.Length); } catch { break; }
            if (n <= 0) break;
            ms.Write(buf, 0, n);
            string sofar = Encoding.UTF8.GetString(ms.ToArray());
            int hi = sofar.IndexOf("\r\n\r\n");
            if (hi >= 0)
            {
                int cl = 0;
                var m = Regex.Match(sofar.Substring(0, hi), "(?i)content-length:\\s*(\\d+)");
                if (m.Success) cl = int.Parse(m.Groups[1].Value);
                if (ms.Length >= hi + 4 + cl) break;
            }
        }
        return Encoding.UTF8.GetString(ms.ToArray());
    }

    // REST 路由：/health /state /schema /events /wait /mission /command /fault /reset（读 HTTP 请求体并分派）
    static void HandleHttp(TcpClient c)
    {
        var s = c.GetStream();
        string req = ReadHttp(s);
        if (req.Length == 0) { c.Close(); return; }
        string first = req.Replace("\r\n", "\n").Split('\n')[0];
        int sp = first.IndexOf(' ');
        if (sp < 0) { c.Close(); return; }
        string method = first.Substring(0, sp);
        string rest = first.Substring(sp + 1);
        int sp2 = rest.IndexOf(' ');
        string path = sp2 >= 0 ? rest.Substring(0, sp2) : rest;
        string q = "";
        int qi = path.IndexOf('?');
        if (qi >= 0) { q = path.Substring(qi + 1); path = path.Substring(0, qi); }
        int bodyIdx = req.IndexOf("\r\n\r\n");
        string body = bodyIdx >= 0 ? req.Substring(bodyIdx + 4) : "";

        try
        {
            if (path == "/health") Resp(s, "{\"ok\":true,\"schema_version\":1}", 200);
            else if (path == "/state") Resp(s, lastStateJson, 200);
            else if (path == "/schema") Resp(s, File.ReadAllText(SchemaPath), 200);
            else if (path == "/events") Resp(s, "{\"events\":" + EventsSince(Q(q, "since", 0)) + "}", 200);
            else if (path == "/wait")
            {
                long since = Q(q, "since", 0); int timeout = (int)Math.Min(Q(q, "timeout", 10), 30);
                long t0 = clock.ElapsedTicks;
                while ((clock.ElapsedTicks - t0) * 1000.0 / Stopwatch.Frequency < timeout * 1000.0)
                {
                    string ev = EventsSince(since);
                    if (ev != "[]") { Resp(s, "{\"events\":" + ev + "}", 200); return; }
                    Thread.Sleep(100);
                }
                Resp(s, "{\"timeout\":true,\"state\":" + lastStateJson + "}", 200);
            }
            else if (path == "/mission" && method == "POST")
            {
                if (body.IndexOf("\"request_id\"") < 0) { Resp(s, "{\"error\":\"request_id required\"}", 400); }
                else
                {
                    lock (srvLock)
                    {
                        missionJson = body.Trim();
                        double ca = Val(body, "cruise_alt_ft", double.NaN);
                        double cs = Val(body, "cruise_ias_kt", double.NaN);
                        targetMode = "MISSION";
                        if (!double.IsNaN(ca)) targetAlt = ca;
                        if (!double.IsNaN(cs)) targetSpd = cs;
                    }
                    double wkt = Val(body, "wind_kt", double.NaN);
                    double wdir = Val(body, "wind_dir_deg", double.NaN);
                    if (udp != null && !double.IsNaN(wkt) && !double.IsNaN(wdir))
                    {
                        udp.Dref("sim/weather/region/wind_speed_msc[0]", wkt * 0.514444);  // kt → m/s
                        udp.Dref("sim/weather/region/wind_direction_degt[0]", wdir);
                        udp.Dref("sim/weather/region/update_immediately", 1.0);
                    }
                    Emit("MISSION_START", "mission accepted");
                    string id = Regex.Match(body, "\"request_id\"\\s*:\\s*\"([^\"]+)\"").Groups[1].Value;
                    Resp(s, "{\"mission_id\":\"" + id + "\",\"schema_version\":1}", 202);
                }
            }
            else if (path == "/command" && method == "POST")
            {
                string t = Regex.Match(body, "\"type\"\\s*:\\s*\"([a-z_]+)\"").Groups[1].Value;
                if (t == "set_target")
                {
                    lock (srvLock)
                    {
                        double a = Val(body, "alt_ft", double.NaN); if (!double.IsNaN(a)) targetAlt = a;
                        double s2 = Val(body, "spd_kt", double.NaN); if (!double.IsNaN(s2)) targetSpd = s2;
                        double h2 = Val(body, "hdg_deg", double.NaN); if (!double.IsNaN(h2)) targetHdg = h2;
                    }
                    Emit("WARN", "set_target");
                    Resp(s, "{\"ok\":true,\"schema_version\":1}", 200);
                }
                else if (t == "handover")
                {
                    overrideOn = Regex.IsMatch(body, "\"resume\"\\s*:\\s*true");
                    udp.Dref("sim/operation/override/override_joystick", overrideOn ? 1 : 0);
                    Emit("WARN", overrideOn ? "resume" : "handover");
                    Resp(s, "{\"ok\":true,\"schema_version\":1}", 200);
                }
                else if (t == "go_around") { targetMode = "GO_AROUND"; Emit("WARN", "go_around"); Resp(s, "{\"ok\":true,\"schema_version\":1}", 200); }
                else if (t == "hold") { targetMode = "HOLD"; Emit("WARN", "hold"); Resp(s, "{\"ok\":true,\"schema_version\":1}", 200); }
                else if (t == "abort") { targetMode = "ABORT"; Emit("CRITICAL", "abort"); Resp(s, "{\"ok\":true,\"schema_version\":1}", 200); }
                else if (t == "reset") { try { StartRunwayFlight(); } catch { } Resp(s, "{\"ok\":true,\"schema_version\":1}", 200); }
                else Resp(s, "{\"reasons\":[\"bad type\"]}", 409);
            }
            else if (path == "/fault" && method == "POST")
            {
                string ft = Regex.Match(body, "\"type\"\\s*:\\s*\"([a-z_]+)\"").Groups[1].Value;
                double fv = Val(body, "value", 6);
                ApplyFault(ft, fv);
                Resp(s, "{\"ok\":true,\"schema_version\":1}", 200);
            }
            else if (path == "/reset" && method == "POST") { try { StartRunwayFlight(); } catch { } Resp(s, "{\"ok\":true,\"schema_version\":1}", 200); }
            else Resp(s, "{\"error\":\"not found\"}", 404);
        }
        catch (Exception ex) { try { Resp(s, "{\"error\":\"" + ex.Message.Replace("\"", "'") + "\"}", 500); } catch { } }
        c.Close();
    }

    static long Q(string q, string key, long def)
    {
        var m = Regex.Match(q, "(?:^|&)" + key + "=([^&]+)");
        if (!m.Success) return def;
        long v; return long.TryParse(m.Groups[1].Value, out v) ? v : def;
    }
}
