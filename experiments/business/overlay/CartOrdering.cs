// Temporary entry point for the locked project. No web host, Redis or clock.
using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using cartservice.cartstore;
using Grpc.Core;
using Microsoft.Extensions.Caching.Distributed;

// Drain all runnable continuations before looking at the still-blocked task.
sealed class Pump : SynchronizationContext
{
    readonly Queue<Action> ready = new();
    public override void Post(SendOrPostCallback callback, object state) => ready.Enqueue(() => callback(state));
    public void Drain()
    {
        while (ready.TryDequeue(out var action)) action();
    }
}

sealed class GatedCache : IDistributedCache
{
    const string User = "synthetic";
    const string Sku = "item";
    readonly Pump pump = new();
    readonly Dictionary<string, object> calls = new();
    TaskCompletionSource<byte[]> read;
    TaskCompletionSource<bool> write;
    byte[] value, pending;
    int reads, writes;
    int orderedAdds, blockedWrites, propagated;

    static void Require(bool ok)
    {
        if (!ok) throw new InvalidOperationException();
    }

    public Task<byte[]> GetAsync(string key, CancellationToken token = default)
    {
        reads++;
        Require(key == User && read == null && write == null);
        read = new(TaskCreationOptions.RunContinuationsAsynchronously);
        return read.Task;
    }

    public Task SetAsync(string key, byte[] data, DistributedCacheEntryOptions options, CancellationToken token = default)
    {
        writes++;
        Require(key == User && read == null && write == null);
        pending = (byte[])data.Clone();
        write = new(TaskCreationOptions.RunContinuationsAsynchronously);
        return write.Task;
    }

    public byte[] Get(string key) => throw new NotSupportedException();
    public void Set(string key, byte[] data, DistributedCacheEntryOptions options) => throw new NotSupportedException();
    public void Remove(string key) => throw new NotSupportedException();
    public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
    public void Refresh(string key) => throw new NotSupportedException();
    public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();

    T Step<T>(string name, Func<T> invoke, bool get, bool set, bool fault = false) where T : Task
    {
        reads = writes = 0;
        T task = invoke();
        pump.Drain();
        if (get)
        {
            Require(!task.IsCompleted && read != null && reads == 1 && write == null && writes == 0);
            if (set) orderedAdds++;
            var gate = read;
            read = null;
            if (fault && !set) gate.SetException(new IOException());
            else gate.SetResult((byte[])value?.Clone());
            pump.Drain();
        }
        if (set)
        {
            Require(!task.IsCompleted && read == null && write != null && writes == 1);
            blockedWrites++;
            var gate = write;
            write = null;
            if (fault) gate.SetException(new IOException());
            else
            {
                value = pending;
                gate.SetResult(true);
            }
            pending = null;
            pump.Drain();
        }
        Require(read == null && write == null && reads == (get ? 1 : 0) && writes == (set ? 1 : 0));
        if (fault)
        {
            Require(task.IsFaulted && task.Exception.InnerException is RpcException ex &&
                    ex.StatusCode == StatusCode.FailedPrecondition);
            propagated++;
        }
        else Require(task.IsCompletedSuccessfully);
        calls.Add(name, new { reads, writes });
        return task;
    }

    object Run()
    {
        SynchronizationContext.SetSynchronizationContext(pump);
        var store = new RedisCartStore(this);
        Hipstershop.Cart Get(string step) => Step(step, () => store.GetCartAsync(User), true, false).Result;
        Task Add() => store.AddItemAsync(User, Sku, 3);

        Require(value == null);
        Step("add_miss", () => store.AddItemAsync(User, Sku, 2), true, true);
        var first = Get("get");
        Require(first.Items.Count == 1 && first.Items[0].ProductId == Sku && first.Items[0].Quantity == 2);
        Step("add_hit", Add, true, true);
        var merged = Get("get_merged");
        bool mergedCorrectly = merged.Items.Count == 1 && merged.Items[0].ProductId == Sku &&
                               merged.Items[0].Quantity == 5;
        Require(mergedCorrectly);

        Step("read_failure", Add, true, false, fault: true);
        Step("write_failure", Add, true, true, fault: true);
        var unchanged = Get("get_after_failures");
        Require(unchanged.Items.Count == 1 && unchanged.Items[0].Quantity == 5);
        Step("empty", () => store.EmptyCartAsync(User), false, true);
        // EmptyCart writes an empty protobuf. A missing key would also return an empty cart.
        bool readEmpty = value != null && Get("get_empty").Items.Count == 0;
        Require(readEmpty);
        return new {
            calls,
            checks = new {
                read_before_write = orderedAdds == 3, wait_for_write = blockedWrites == 4,
                quantity_merged = mergedCorrectly, failures_propagated = propagated == 2,
                empty_value_read = readEmpty
            }
        };
    }

    static int Main()
    {
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        try
        {
            output.WriteLine(JsonSerializer.Serialize(new GatedCache().Run()));
            return 0;
        }
        catch (Exception) { return 1; }
    }
}
