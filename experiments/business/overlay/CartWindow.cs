// Single-process overlay for two synthetic requests and the in-memory cache.
using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using Microsoft.Extensions.Caching.Distributed;

namespace cartservice.cartstore
{
    internal sealed class WindowStore : ICartStore
    {
        readonly IDistributedCache cache;
        readonly RedisCartStore original;
        readonly string path = Environment.GetEnvironmentVariable("BOUTIQUE_PROBE_CONTROL");
        readonly object sync = new();
        Window waiting;

        public WindowStore(IDistributedCache cache)
        {
            this.cache = cache;
            original = new RedisCartStore(cache);
        }

        RedisCartStore For(string user, bool fail)
        {
            string prefix = fail ? "b05e0031-" : "b05e0032-";
            if (string.IsNullOrEmpty(path) || !user.StartsWith(prefix, StringComparison.Ordinal) || !File.Exists(path))
                return original;
            return new RedisCartStore(new Access(this, fail));
        }

        public Task<Hipstershop.Cart> GetCartAsync(string userId) => For(userId, true).GetCartAsync(userId);
        public Task AddItemAsync(string userId, string productId, int quantity) =>
            (quantity == 2 ? For(userId, false) : original).AddItemAsync(userId, productId, quantity);
        public Task EmptyCartAsync(string userId) => original.EmptyCartAsync(userId);
        public bool Ping() => original.Ping();

        bool Shared()
        {
            // No BOM handling, whitespace trimming or interpretation of other input.
            return Encoding.ASCII.GetString(File.ReadAllBytes(path)) switch
            {
                "shared" => true,
                "isolated" => false,
                _ => throw new InvalidOperationException("Invalid window control")
            };
        }

        sealed class Window
        {
            readonly Stopwatch clock = Stopwatch.StartNew();
            public readonly SemaphoreSlim FailSlot = new(1, 1);
            public readonly SemaphoreSlim AddSlot;
            public readonly TaskCompletionSource<bool> Attempt = new(TaskCreationOptions.RunContinuationsAsynchronously);
            public readonly TaskCompletionSource<bool> Released = new(TaskCreationOptions.RunContinuationsAsynchronously);
            public int FailEnter, AddWait, FailRelease, AddAcquired, SetEnter, SetDone;

            public Window(bool shared) => AddSlot = shared ? FailSlot : new SemaphoreSlim(1, 1);
            public bool Shared => ReferenceEquals(FailSlot, AddSlot);
            public int Now => checked((int)(clock.Elapsed.Ticks / 10));

            public async Task EnterAdd(CancellationToken token)
            {
                AddWait = Now;
                await AddSlot.WaitAsync(token);
                AddAcquired = Now;
            }

            public CancellationTokenSource Limit(CancellationToken token)
            {
                var remaining = TimeSpan.FromSeconds(4) - clock.Elapsed;
                if (remaining <= TimeSpan.Zero) throw new TimeoutException("Window expired");
                var limit = CancellationTokenSource.CreateLinkedTokenSource(token);
                limit.CancelAfter(remaining);
                return limit;
            }
        }

        Window Begin()
        {
            lock (sync)
            {
                if (waiting != null || File.Exists(path + ".ready") || File.Exists(path + ".times"))
                    throw new InvalidOperationException("Window already started");
                return waiting = new Window(Shared());
            }
        }

        Window Join()
        {
            lock (sync)
            {
                if (waiting == null || !File.Exists(path + ".ready") || Shared() != waiting.Shared)
                    throw new InvalidOperationException("Missing matching window");
                var window = waiting;
                waiting = null; // Only one add can join this read.
                return window;
            }
        }

        async Task<byte[]> FailedRead(CancellationToken token)
        {
            var window = Begin();
            try
            {
                using var limit = window.Limit(token);
                await window.FailSlot.WaitAsync(limit.Token);
                try
                {
                    window.FailEnter = window.Now;
                    using (File.Open(path + ".ready", FileMode.CreateNew, FileAccess.Write)) { }
                    await window.Attempt.Task.WaitAsync(limit.Token);
                    await Task.Delay(85, limit.Token);
                    window.FailRelease = window.Now;
                }
                finally { window.FailSlot.Release(); }
                window.Released.SetResult(true);
            }
            finally
            {
                // A timed-out read must not be eligible for a later add.
                lock (sync)
                {
                    if (ReferenceEquals(waiting, window)) waiting = null;
                }
            }
            throw new IOException("Synthetic cache read failure");
        }

        // The same adapter carries a specific add from GetAsync through SetAsync.
        sealed class Access : IDistributedCache
        {
            readonly WindowStore store;
            readonly bool fail;
            Window add;

            public Access(WindowStore store, bool fail)
            {
                this.store = store;
                this.fail = fail;
            }

            public async Task<byte[]> GetAsync(string key, CancellationToken token = default)
            {
                if (fail) return await store.FailedRead(token);
                if (add != null) throw new InvalidOperationException("Repeated add read");
                add = store.Join();
                using var limit = add.Limit(token);
                var admission = add.EnterAdd(limit.Token);
                // The actual wait has been submitted before starting the 85 ms delay.
                add.Attempt.SetResult(true);
                await admission;
                try { return await store.cache.GetAsync(key, limit.Token); }
                finally { add.AddSlot.Release(); }
            }

            public async Task SetAsync(string key, byte[] value, DistributedCacheEntryOptions options,
                                       CancellationToken token = default)
            {
                var window = add ?? throw new InvalidOperationException("Missing add read");
                window.SetEnter = window.Now;
                using var limit = window.Limit(token);
                await Task.Delay(135, limit.Token);
                await store.cache.SetAsync(key, value, options, limit.Token);
                window.SetDone = window.Now;

                // Only publication awaits the release marker. The underlying cache
                // write and its timestamp are already complete at this point.
                await window.Released.Task.WaitAsync(limit.Token);
                using var output = File.Open(store.path + ".times", FileMode.CreateNew, FileAccess.Write);
                JsonSerializer.Serialize(output, new {
                    fail_enter = window.FailEnter, add_wait = window.AddWait, fail_release = window.FailRelease,
                    add_acquired = window.AddAcquired, set_enter = window.SetEnter, set_done = window.SetDone
                });
                output.WriteByte((byte)'\n');
            }

            public byte[] Get(string key) => throw new NotSupportedException();
            public void Set(string key, byte[] value, DistributedCacheEntryOptions options) => throw new NotSupportedException();
            public void Remove(string key) => throw new NotSupportedException();
            public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
            public void Refresh(string key) => throw new NotSupportedException();
            public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
        }
    }
}
