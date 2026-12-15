// Only installed into the hash-checked sandbox. The cache is the demo's in-memory IDistributedCache.
using System;
using System.Diagnostics;
using System.IO;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading.Tasks;
using Microsoft.Extensions.Caching.Distributed;

namespace cartservice.cartstore
{
    internal sealed class CartDelay : IDisposable
    {
        private readonly string op, user;
        private readonly Stopwatch clock = new Stopwatch();
        private int appMs, readMs, writeMs;
        private long readUs, writeUs;
        private string sequence = "";
        private long Micros => clock.Elapsed.Ticks / 10;

        private CartDelay(string user, string op)
        {
            this.user = user;
            this.op = op;
            switch (Probe.ActiveCase(user))
            {
                case "D01": appMs = 200; break;
                case "D02": readMs = writeMs = 200; break;
                case "D03": appMs = op == "add" ? 400 : 200; break;
                case "D04": appMs = readMs = writeMs = 100; break;
                case "D05": readMs = 200; break;
                case "D06": writeMs = 200; break;
            }
        }

        public static async Task<CartDelay> Begin(string user, string op)
        {
            var trace = new CartDelay(user, op);
            trace.clock.Start();
            if (trace.appMs > 0) await Task.Delay(trace.appMs);
            return trace;
        }

        public async Task<byte[]> Read(IDistributedCache cache, string key)
        {
            sequence += "R";
            var start = Micros;
            if (readMs > 0) await Task.Delay(readMs);
            var value = await cache.GetAsync(key);
            readUs += Micros - start;
            return value;
        }

        public async Task Write(IDistributedCache cache, string key, byte[] value)
        {
            sequence += "W";
            var start = Micros;
            if (writeMs > 0) await Task.Delay(writeMs);
            await cache.SetAsync(key, value);
            writeUs += Micros - start;
        }

        public void Dispose()
        {
            clock.Stop();
            var control = Environment.GetEnvironmentVariable("BOUTIQUE_PROBE_CONTROL");
            if (string.IsNullOrEmpty(control) || !user.StartsWith("b05e0001-", StringComparison.Ordinal))
                return;
            var sample = new {
                correlation = Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(user))),
                op, sequence, totalUs = Micros, readUs, writeUs
            };
            File.AppendAllText(control + ".measurements", JsonSerializer.Serialize(sample) + "\n");
        }
    }
}
