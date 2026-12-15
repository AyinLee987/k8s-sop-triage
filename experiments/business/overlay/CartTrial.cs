// Single-process, disposable memory-cache experiment. This is not a distributed transaction.
using System;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Grpc.Core;
using Microsoft.Extensions.Caching.Distributed;

namespace cartservice.cartstore
{
    internal sealed class CartTrial : ITrial
    {
        readonly string path = Environment.GetEnvironmentVariable("BOUTIQUE_PROBE_CONTROL");
        readonly CartCommit policy = new();
        readonly System.Collections.Generic.Dictionary<string, string> bound = new();

        string Mode() => File.ReadAllText(path + ".mode");

        public static string Order(ServerCallContext context)
        {
            var tags = context.RequestHeaders.Where(e => e.Key == "x-lab-cart-order").ToList();
            if (tags.Count == 0) return "";
            if (tags.Count != 1 || !Guid.TryParseExact(tags[0].Value, "D", out var id) || id == Guid.Empty)
                throw new InvalidOperationException("Invalid order marker");
            return tags[0].Value;
        }

        public void Read(string order, string key, string op, byte[] value)
        {
            if (order != "")
            {
                if (op != "get" || !bound.TryAdd(key, order))
                    throw new InvalidOperationException("Unpaired order read");
            }
            policy.Observe(Mode(), order, key, op, value);
        }

        public async Task<byte[]> Write(string order, string key, string op, string sku, int delta,
                                        IDistributedCache cache, byte[] proposed, CancellationToken token)
        {
            string mode = Mode();
            if (order != "" && (op != "empty" || !bound.Remove(key, out var seen) || order != seen))
                throw new InvalidOperationException("Unpaired order cleanup");

            // Only B and D may change. The runner's single cache gate covers a latest
            // read and its commit, never a caller's simulated network or response wait.
            bool read = (op == "add" && (mode == "add" || mode == "both")) ||
                        (op == "empty" && order != "" && (mode == "subtract" || mode == "both"));
            var current = read ? await cache.GetAsync(key, token) : null;
            var next = policy.Commit(mode, order, key, op, sku, delta, current, proposed);
            if (order != "")
                File.AppendAllText(path + ".paired", mode + "\n");
            return next;
        }
    }
}
