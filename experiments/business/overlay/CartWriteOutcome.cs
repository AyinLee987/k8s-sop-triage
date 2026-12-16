// Local entry point for the locked RedisCartStore. The cache is private to each trial.
using System;
using System.IO;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using cartservice.cartstore;
using Grpc.Core;
using Microsoft.Extensions.Caching.Distributed;

sealed class CartWriteOutcome : IDistributedCache
{
    const string User = "synthetic";
    const string Sku = "item";
    enum Fault { None, Read, BeforeSet, AfterSet }

    sealed class Cell
    {
        public byte[] Value;
        public int Releases;
    }

    readonly Cell cell;
    readonly TaskCompletionSource<bool> gate;
    Fault fault;
    int reads, writes, commits;
    int readQuantity, stagedQuantity, releaseOrder;
    Task addition;
    Status result;

    CartWriteOutcome(byte[] initial = null)
    {
        cell = new Cell { Value = (byte[])initial?.Clone() };
    }

    // Distinct client views share only the persisted value and the release counter.
    CartWriteOutcome(Cell shared, bool save)
    {
        cell = shared;
        fault = save ? Fault.AfterSet : Fault.BeforeSet;
        gate = new TaskCompletionSource<bool>();
    }

    static void Require(bool ok)
    {
        if (!ok) throw new InvalidOperationException();
    }

    static IOException Failure() => new IOException("synthetic cache failure");

    public Task<byte[]> GetAsync(string key, CancellationToken token = default)
    {
        Require(key == User);
        reads++;
        if (fault == Fault.Read) return Task.FromException<byte[]>(Failure());
        var snapshot = (byte[])cell.Value?.Clone();
        if (gate != null) readQuantity = Quantity(Hipstershop.Cart.Parser.ParseFrom(snapshot));
        return Task.FromResult(snapshot);
    }

    public Task SetAsync(string key, byte[] data, DistributedCacheEntryOptions options, CancellationToken token = default)
    {
        Require(key == User && data != null);
        writes++;
        var staged = (byte[])data.Clone();
        return gate == null ? FinishWrite(staged) : WaitForRelease(staged);
    }

    async Task WaitForRelease(byte[] staged)
    {
        stagedQuantity = Quantity(Hipstershop.Cart.Parser.ParseFrom(staged));
        await gate.Task;
        await FinishWrite(staged);
    }

    Task FinishWrite(byte[] staged)
    {
        if (fault != Fault.BeforeSet)
        {
            cell.Value = staged;
            commits++;
        }
        // A single failure site keeps the exception identical on both sides of the write.
        if (fault == Fault.BeforeSet || fault == Fault.AfterSet) return Task.FromException(Failure());
        return Task.CompletedTask;
    }

    public byte[] Get(string key) => throw new NotSupportedException();
    public void Set(string key, byte[] data, DistributedCacheEntryOptions options) => throw new NotSupportedException();
    public void Remove(string key) => throw new NotSupportedException();
    public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
    public void Refresh(string key) => throw new NotSupportedException();
    public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();

    static int Quantity(Hipstershop.Cart cart)
    {
        Require(cart.UserId == User && cart.Items.Count == 1 && cart.Items[0].ProductId == Sku);
        return cart.Items[0].Quantity;
    }

    int CachedQuantity() => Quantity(Hipstershop.Cart.Parser.ParseFrom(cell.Value));

    async Task<(object Row, StatusCode Code, string Detail)> Trial(string name, Fault scenario)
    {
        var store = new RedisCartStore(this);
        await store.AddItemAsync(User, Sku, 2);
        int initial = Quantity(await store.GetCartAsync(User));
        Require(initial == 2 && CachedQuantity() == initial && reads == 2 && writes == 1 && commits == 1);

        // Count only the attempted addition, excluding seeding, verification and replay.
        reads = writes = commits = 0;
        fault = scenario;
        var code = StatusCode.OK;
        string detail = null;
        try
        {
            await store.AddItemAsync(User, Sku, 2);
        }
        catch (RpcException ex)
        {
            code = ex.StatusCode;
            detail = ex.Status.Detail;
        }
        fault = Fault.None;
        var counts = (reads, writes, commits);
        Require(code == (scenario == Fault.None ? StatusCode.OK : StatusCode.FailedPrecondition));
        Require(reads == 1 && writes == (scenario == Fault.Read ? 0 : 1));
        Require(commits == (scenario == Fault.AfterSet || scenario == Fault.None ? 1 : 0));

        int cached = CachedQuantity();
        var replay = new CartWriteOutcome(cell.Value);
        int observed = Quantity(await new RedisCartStore(this).GetCartAsync(User));
        Require(observed == cached && observed == initial + 2 * counts.commits);
        Require(reads == counts.reads + 1 && writes == counts.writes && commits == counts.commits);

        // Repeat on a copy of the bytes left by the measured operation.
        var retry = new RedisCartStore(replay);
        await retry.AddItemAsync(User, Sku, 2);
        int repeated = Quantity(await retry.GetCartAsync(User));
        Require(replay.reads == 2 && replay.writes == 1 && replay.commits == 1);
        Require(repeated == observed + 2 && repeated == replay.CachedQuantity() && CachedQuantity() == cached);
        var row = new {
            @case = name, status = code.ToString(), counts.reads, counts.writes, counts.commits,
            initial, observed, cached, repeated
        };
        return (row, code, detail);
    }

    void Start() => addition = new RedisCartStore(this).AddItemAsync(User, Sku, 2);

    bool Waiting => !gate.Task.IsCompleted && !addition.IsCompleted && reads == 1 && writes == 1 &&
                    commits == 0 && readQuantity == 2 && stagedQuantity == 4;

    async Task Release()
    {
        Require(Waiting);
        releaseOrder = ++cell.Releases;
        gate.SetResult(true);
        try
        {
            await addition;
            throw new InvalidOperationException();
        }
        catch (RpcException ex)
        {
            result = ex.Status;
        }
        Require(result.StatusCode == StatusCode.FailedPrecondition);
    }

    static async Task<object> Overlap(bool releaseTargetFirst, bool saveTarget)
    {
        var seed = new CartWriteOutcome();
        var store = new RedisCartStore(seed);
        await store.AddItemAsync(User, Sku, 2);
        int initial = Quantity(await store.GetCartAsync(User));
        Require(initial == 2 && seed.CachedQuantity() == initial && seed.commits == 1);

        var target = new CartWriteOutcome(seed.cell, saveTarget);
        var peer = new CartWriteOutcome(seed.cell, !saveTarget);
        // Reads complete inline. Both callers reach their own pending SetAsync
        // before either staged value can replace the shared bytes.
        target.Start();
        peer.Start();
        Require(target.Waiting && peer.Waiting && seed.CachedQuantity() == initial);
        var first = releaseTargetFirst ? target : peer;
        var second = releaseTargetFirst ? peer : target;
        await first.Release();
        Require(first.addition.IsFaulted && second.Waiting && seed.cell.Releases == 1);
        Require(seed.CachedQuantity() == initial + 2 * first.commits);
        await second.Release();
        Require(second.addition.IsFaulted && seed.cell.Releases == 2);
        Require(target.result.StatusCode == peer.result.StatusCode && !string.IsNullOrEmpty(target.result.Detail) &&
                string.Equals(target.result.Detail, peer.result.Detail, StringComparison.Ordinal));

        int cached = seed.CachedQuantity();
        int observed = Quantity(await store.GetCartAsync(User));
        Require(cached == 4 && observed == cached && target.commits + peer.commits == 1);
        Require(target.commits == (saveTarget ? 1 : 0));
        return new {
            target_first = target.releaseOrder < peer.releaseOrder,
            target_status = target.result.StatusCode.ToString(),
            peer_status = peer.result.StatusCode.ToString(),
            reads = target.reads + peer.reads, writes = target.writes + peer.writes,
            commits = target.commits + peer.commits, initial, observed, cached,
            target_commits = target.commits, peer_commits = peer.commits
        };
    }

    static async Task<int> Main()
    {
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        try
        {
            var read = await new CartWriteOutcome().Trial("read_failed", Fault.Read);
            var before = await new CartWriteOutcome().Trial("before_set", Fault.BeforeSet);
            var after = await new CartWriteOutcome().Trial("after_set", Fault.AfterSet);
            var success = await new CartWriteOutcome().Trial("success", Fault.None);

            // Fail closed on a mismatch. Never serialize exception details or stacks.
            Require(before.Code == after.Code && !string.IsNullOrEmpty(before.Detail) &&
                    string.Equals(before.Detail, after.Detail, StringComparison.Ordinal));
            var single = new[] { read.Row, before.Row, after.Row, success.Row };
            var overlap = new[] {
                await Overlap(true, false), await Overlap(true, true),
                await Overlap(false, false), await Overlap(false, true)
            };
            output.WriteLine("CART_WRITE_OUTCOME=" + JsonSerializer.Serialize(new { single, overlap }));
            return 0;
        }
        catch (Exception) { return 1; }
    }
}
