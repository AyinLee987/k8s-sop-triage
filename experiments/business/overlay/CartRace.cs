// Disposable, single-process in-memory experiment. Leave the pinned cart logic unchanged.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Caching.Distributed;

namespace cartservice.cartstore
{
    // An optional per-commit intervention cannot see the requested schedule.
    internal interface ITrial
    {
        void Read(string order, string key, string op, byte[] value);
        Task<byte[]> Write(string order, string key, string op, string sku, int delta,
                           IDistributedCache cache, byte[] proposed, CancellationToken token);
    }

    internal sealed class RaceStore : ICartStore
    {
        private readonly IDistributedCache cache;
        private readonly RedisCartStore original;
        private readonly string path = Environment.GetEnvironmentVariable("BOUTIQUE_PROBE_CONTROL");
        private readonly SemaphoreSlim access = new(1, 1);
        private readonly Dictionary<string, int> versions = new();
        private Schedule current;
        private readonly ITrial trial;

        public RaceStore(IDistributedCache cache, ITrial trial = null)
        {
            this.cache = cache;
            this.trial = trial;
            original = new RedisCartStore(cache);
        }

        private RedisCartStore For(string user, string op, int delta = 0, string sku = "", string order = "")
        {
            if (string.IsNullOrEmpty(path) || !user.StartsWith("b05e0001-", StringComparison.Ordinal))
                return original;
            return new RedisCartStore(new Access(this, user, op, delta, sku, order));
        }

        public Task AddItemAsync(string userId, string productId, int quantity) =>
            For(userId, "add", quantity, productId).AddItemAsync(userId, productId, quantity);
        public Task EmptyCartAsync(string userId) => For(userId, "empty").EmptyCartAsync(userId);
        public Task<Hipstershop.Cart> GetCartAsync(string userId) => For(userId, "get").GetCartAsync(userId);
        public Task<Hipstershop.Cart> GetForOrder(string user, string order) =>
            For(user, "get", order: order).GetCartAsync(user);
        public Task EmptyForOrder(string user, string order) =>
            For(user, "empty", order: order).EmptyCartAsync(user);
        public bool Ping() => original.Ping();

        // One launch file and one synthetic key at a time. All state transitions are
        // protected by access. Only an individual cache call, never a pause, holds it.
        private sealed class Schedule
        {
            public readonly Access Owner;
            public readonly string Order;
            public readonly Stopwatch Clock = Stopwatch.StartNew();
            public int Next;
            public char Checkout = 'C';
            public bool Failed;

            public Schedule(Access owner, string code)
            {
                if (code.Length != 6 || code[0] != 'S' ||
                    new string(code[1..].OrderBy(c => c).ToArray()) != "ABCDE" ||
                    code.IndexOf('A') > code.IndexOf('B') ||
                    code.IndexOf('C') > code.IndexOf('D') || code.IndexOf('D') > code.IndexOf('E'))
                    throw new InvalidOperationException("Invalid cache schedule");
                Owner = owner;
                Order = code[1..];
            }

            public void Check()
            {
                if (Failed) throw new InvalidOperationException("Aborted cache schedule");
                if (Clock.ElapsedMilliseconds >= 6000)
                    throw new TimeoutException("Cache schedule did not complete");
            }

            public void Complete(char step)
            {
                Check();
                Next++;
                if (step == 'C') Checkout = 'D';
                if (step == 'D') Checkout = 'E';
                if (step == 'E') Checkout = '-';
            }
        }

        // A fresh adapter per invocation keeps the add's read and write in the same control
        // even when other requests use this singleton before the add has completed.
        private sealed class Access : IDistributedCache
        {
            private readonly RaceStore store;
            private readonly string op, correlation, control, sku, order;
            private readonly int delta;

            public Access(RaceStore store, string user, string op, int delta, string sku, string order)
            {
                this.store = store;
                this.op = op;
                this.delta = delta;
                this.sku = sku;
                this.order = order;
                correlation = Digest(user);
                control = op == "add" ? Probe.ActiveCase(user) : "";
            }

            private static string Digest(string key) => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(key)));

            // Executed once on entry to each access. Reserve C and E separately:
            // only a completed empty write can admit the second GetCart RPC.
            private char Register(string action)
            {
                if (op == "add" && action == "read" && control != "")
                {
                    if (store.current != null || File.Exists(store.path + ".release"))
                        throw new InvalidOperationException("Overlapping schedule or stale release marker");
                    store.current = new Schedule(this, control);
                    using (File.Open(store.path + ".blocked", FileMode.CreateNew, FileAccess.Write)) { }
                    return 'A';
                }
                var plan = store.current;
                if (plan == null)
                {
                    if (control != "") throw new InvalidOperationException("Missing cache schedule");
                    return '\0';
                }
                if (plan.Owner.correlation != correlation)
                    throw new InvalidOperationException("Mixed cache keys");
                if (this == plan.Owner && action == "write") return 'B';
                char step = plan.Checkout;
                if (!((op == "get" && action == "read" && (step == 'C' || step == 'E')) ||
                      (op == "empty" && action == "write" && step == 'D')))
                    throw new InvalidOperationException("Unexpected cache operation");
                plan.Checkout = '?'; // reserve the turn until the cache access has succeeded
                return step;
            }

            // Called under access, after the cache operation succeeds. A miss and the
            // empty protobuf both have zero lines, but an empty write advances the version.
            private void Record(string action, byte[] value)
            {
                store.versions.TryGetValue(correlation, out int version);
                if (action == "write") store.versions[correlation] = ++version;
                var cart = value == null ? new Hipstershop.Cart() : Hipstershop.Cart.Parser.ParseFrom(value);
                var row = new {
                    op, action, version,
                    lines = cart.Items.Count,
                    quantity = cart.Items.Sum(item => item.Quantity),
                    delta, correlation
                };
                File.AppendAllText(store.path + ".race", JsonSerializer.Serialize(row) + "\n");
            }

            private async Task<byte[]> Visit(string key, string action, Func<Task<byte[]>> visit, CancellationToken token)
            {
                char step = '\0';
                bool committed = false;
                while (true)
                {
                    await store.access.WaitAsync(token);
                    try
                    {
                        if (step == '\0')
                        {
                            if (Digest(key) != correlation) throw new InvalidOperationException("Unexpected cache key");
                            step = Register(action);
                        }
                        var plan = store.current;
                        plan?.Check();
                        if (plan != null && plan.Checkout != '-' && File.Exists(store.path + ".release"))
                            throw new InvalidOperationException("Release precedes the intermediate read");
                        if (committed)
                        {
                            // B can commit before C, between C/D/E, or after E. Its RPC
                            // stays pending until the intermediate HTTP read has returned.
                            if (plan.Next == plan.Order.Length && File.Exists(store.path + ".release"))
                            {
                                store.current = null;
                                return null;
                            }
                        }
                        else if (plan == null || plan.Order[plan.Next] == step)
                        {
                            var value = await visit();
                            if (action == "read") store.trial?.Read(order, key, op, value);
                            Record(action, value);
                            plan?.Complete(step);
                            if (step != 'B') return value;
                            committed = true; // never perform the write again while waiting
                        }
                    }
                    catch
                    {
                        if (store.current != null) store.current.Failed = true;
                        throw;
                    }
                    finally { store.access.Release(); }
                    await Task.Delay(5, token);
                }
            }

            public Task<byte[]> GetAsync(string key, CancellationToken token = default) =>
                Visit(key, "read", () => store.cache.GetAsync(key, token), token);

            public Task SetAsync(string key, byte[] value, DistributedCacheEntryOptions options,
                                 CancellationToken token = default) =>
                Visit(key, "write", async () =>
                {
                    if (store.trial != null)
                        value = await store.trial.Write(order, key, op, sku, delta, store.cache, value, token);
                    await store.cache.SetAsync(key, value, options, token);
                    return value;
                }, token);

            // Fail the experiment if a different implementation bypasses the measured methods.
            public byte[] Get(string key) => throw new NotSupportedException();
            public void Set(string key, byte[] value, DistributedCacheEntryOptions options) => throw new NotSupportedException();
            public void Remove(string key) => throw new NotSupportedException();
            public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
            public void Refresh(string key) => throw new NotSupportedException();
            public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
        }
    }
}
