// Temporary offline entry point. Only the test driver advances the protocol clock.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using cartservice.cartstore;
using Microsoft.Extensions.Caching.Distributed;

sealed class CartSegments : IDistributedCache
{
    // Drain runnable continuations to distinguish an awaited gate from a pending
    // callback. The store itself is the original RedisCartStore implementation.
    sealed class Pump : SynchronizationContext
    {
        readonly Queue<Action> ready = new();
        public override void Post(SendOrPostCallback cb, object state) => ready.Enqueue(() => cb(state));
        public void Drain()
        {
            while (ready.TryDequeue(out var callback)) callback();
        }
    }

    const string Sku = "item";
    readonly string request;
    readonly Pump pump = new();
    readonly TaskCompletionSource<bool> dispatch = new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly TaskCompletionSource<byte[]> get = new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly TaskCompletionSource<bool> set = new(TaskCreationOptions.RunContinuationsAsynchronously);
    readonly int[] outer = new int[2], caller = new int[2], store = new int[2];
    readonly int[] read = new int[2], write = new int[2];
    byte[] value, staged;
    bool measuring;
    int now, reads, writes, commits;
    string sequence = "";

    CartSegments(string id) => request = id;

    static void Require(bool condition)
    {
        if (!condition) throw new InvalidOperationException();
    }

    int Quantity(Hipstershop.Cart cart)
    {
        Require(cart.UserId == request && cart.Items.Count == 1 && cart.Items[0].ProductId == Sku);
        return cart.Items[0].Quantity;
    }

    int Cached() => Quantity(Hipstershop.Cart.Parser.ParseFrom(value));

    public Task<byte[]> GetAsync(string key, CancellationToken token = default)
    {
        Require(key == request);
        if (!measuring) return Task.FromResult((byte[])value?.Clone());
        Require(dispatch.Task.IsCompletedSuccessfully && reads == 0 && writes == 0);
        sequence += "R";
        reads++;
        read[0] = now;
        return get.Task;
    }

    public Task SetAsync(string key, byte[] data, DistributedCacheEntryOptions options, CancellationToken token = default)
    {
        Require(key == request && data != null);
        if (!measuring)
        {
            Require(value == null);
            value = (byte[])data.Clone();
            return Task.CompletedTask;
        }
        Require(get.Task.IsCompletedSuccessfully && reads == 1 && writes == 0);
        sequence += "W";
        writes++;
        write[0] = now;
        staged = (byte[])data.Clone();
        return set.Task;
    }

    public byte[] Get(string key) => throw new NotSupportedException();
    public void Set(string key, byte[] data, DistributedCacheEntryOptions options) => throw new NotSupportedException();
    public void Remove(string key) => throw new NotSupportedException();
    public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
    public void Refresh(string key) => throw new NotSupportedException();
    public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();

    async Task Call(RedisCartStore cart)
    {
        outer[0] = caller[0] = now;
        await dispatch.Task;
        caller[1] = store[0] = now;
        await cart.AddItemAsync(request, Sku, 2);
        store[1] = outer[1] = now;
    }

    object Run(int dispatchMs, int readMs, int writeMs, int resumeMs = 0)
    {
        SynchronizationContext.SetSynchronizationContext(pump);
        var cart = new RedisCartStore(this);
        Require(cart.AddItemAsync(request, Sku, 2).IsCompletedSuccessfully);
        int before = Cached();
        Require(before == 2);

        measuring = true;
        Task call = Call(cart);
        pump.Drain();
        Require(!call.IsCompleted && reads == 0 && writes == 0);
        now += dispatchMs;
        dispatch.SetResult(true);
        pump.Drain();
        Require(!call.IsCompleted && reads == 1 && writes == 0 && Cached() == before);
        now += readMs;
        read[1] = now;
        get.SetResult((byte[])value.Clone());
        // The cache task has completed, but its continuation is still queued.
        // Advancing here leaves the interval outside both cache calls.
        Require(get.Task.IsCompletedSuccessfully && !call.IsCompleted && writes == 0);
        now += resumeMs;
        pump.Drain();
        Require(!call.IsCompleted && writes == 1 && commits == 0 && Cached() == before);
        Require(write[0] - read[1] == resumeMs);
        Require(Quantity(Hipstershop.Cart.Parser.ParseFrom(staged)) == before + 2);
        now += writeMs;
        value = staged;
        commits++;
        write[1] = now;
        set.SetResult(true);
        pump.Drain();
        Require(call.IsCompletedSuccessfully && sequence == "RW" && commits == 1);
        measuring = false;

        var check = cart.GetCartAsync(request);
        Require(check.IsCompletedSuccessfully);
        int after = Quantity(check.Result);
        Require(after == 4 && Cached() == after);
        return new { request, outer, caller, store, read, write, reads, writes, commits, before, after, sequence };
    }

    static int Main()
    {
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        try
        {
            var rows = new[] {
                new CartSegments("S01").Run(400, 0, 0),
                new CartSegments("S02").Run(0, 400, 0),
                new CartSegments("S03").Run(0, 0, 400),
                new CartSegments("S04").Run(200, 200, 0),
                new CartSegments("S05").Run(200, 0, 200),
                new CartSegments("S06").Run(0, 200, 200),
                new CartSegments("S07").Run(137, 263, 0),
                new CartSegments("S08").Run(0, 319, 81),
                new CartSegments("S09").Run(0, 0, 0),
                new CartSegments("G01").Run(0, 200, 0, resumeMs: 200),
                new CartSegments("G02").Run(0, 0, 0, resumeMs: 400),
                new CartSegments("G03").Run(0, 200, 100, resumeMs: 100),
            };
            output.WriteLine("CART_SEGMENTS=" + JsonSerializer.Serialize(new { rows }));
            return 0;
        }
        catch (Exception) { return 1; }
    }
}
