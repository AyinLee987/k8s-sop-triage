// Temporary Program.cs. Exercise the commit boundary without a host, network or clock.
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading;
using System.Threading.Tasks;
using cartservice.cartstore;
using Google.Protobuf;
using Hipstershop;
using Microsoft.Extensions.Caching.Distributed;

static class CartCommitChecks
{
    const string User = "local-one", Other = "local-two";
    const string One = "11111111-1111-4111-8111-111111111111";
    const string Two = "22222222-2222-4222-8222-222222222222";
    static readonly List<string> checks = new();

    // Use the pinned store to produce proposals, including its distinct miss and empty-cart encodings.
    sealed class Wire : IDistributedCache
    {
        public byte[] Data;
        public Task<byte[]> GetAsync(string key, CancellationToken token = default) => Task.FromResult(Data);
        public Task SetAsync(string key, byte[] value, DistributedCacheEntryOptions options, CancellationToken token = default)
        {
            Data = value;
            return Task.CompletedTask;
        }
        public byte[] Get(string key) => throw new NotSupportedException();
        public void Set(string key, byte[] value, DistributedCacheEntryOptions options) => throw new NotSupportedException();
        public void Refresh(string key) => throw new NotSupportedException();
        public Task RefreshAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
        public void Remove(string key) => throw new NotSupportedException();
        public Task RemoveAsync(string key, CancellationToken token = default) => throw new NotSupportedException();
    }

    static byte[] Original(byte[] read, string sku = "", int count = 0, string user = User)
    {
        var cache = new Wire { Data = read };
        var store = new RedisCartStore(cache);
        var write = sku == "" ? store.EmptyCartAsync(user) : store.AddItemAsync(user, sku, count);
        write.GetAwaiter().GetResult();
        return cache.Data;
    }

    static void Require(bool ok)
    {
        if (!ok) throw new InvalidOperationException();
    }

    static void Check(string name, Action run)
    {
        run();
        checks.Add(name);
    }

    static void Reject(Action action)
    {
        try { action(); }
        catch (InvalidOperationException) { return; }
        catch (OverflowException) { return; }
        throw new InvalidOperationException();
    }

    static void Lines(byte[] value, params (string sku, int count)[] expected)
    {
        var items = Cart.Parser.ParseFrom(value).Items.ToDictionary(i => i.ProductId, i => i.Quantity);
        Require(items.Count == expected.Length && expected.All(p => items.TryGetValue(p.sku, out int n) && n == p.count));
    }

    static CartCommit Checkout(byte[] snapshot)
    {
        var store = new CartCommit();
        store.Observe("both", One, User, "get", snapshot);
        return store;
    }

    static byte[] Empty(CartCommit store, byte[] current, string order = One, string key = User) =>
        store.Commit("both", order, key, "empty", "", 0, current, Original(current, user: key));

    static void Run()
    {
        byte[] two = Original(null, "a", 2), three = Original(two, "a", 1), empty = Original(two);
        Check("baseline_wire", () =>
        {
            var store = new CartCommit();
            store.Observe("baseline", "", User, "add", two);
            store.Observe("baseline", One, User, "get", two);
            Require(store.Commit("baseline", One, User, "empty", "", 0, two, empty).SequenceEqual(empty));
            Require(store.Commit("baseline", "", User, "add", "a", 1, empty, three).SequenceEqual(three));
        });
        Check("first_add", () =>
        {
            var store = new CartCommit();
            store.Observe("both", "", User, "add", null);
            var added = store.Commit("both", "", User, "add", "a", 2, null, two);
            Require(added.SequenceEqual(two) && Cart.Parser.ParseFrom(added).UserId == User);
            Lines(added, ("a", 2));
        });
        Check("overlapping_adds", () =>
        {
            var store = new CartCommit();
            store.Observe("add", "", User, "add", two);
            store.Observe("add", "", User, "add", two);
            var first = store.Commit("add", "", User, "add", "a", 1, two, three);
            Lines(first, ("a", 3));
            Lines(store.Commit("add", "", User, "add", "a", 3, first, Original(two, "a", 3)), ("a", 6));
        });
        byte[] basket = Original(two, "b", 1);
        Check("preserve_other_skus", () =>
        {
            var store = new CartCommit();
            store.Observe("subtract", One, User, "get", basket);
            var current = Original(Original(basket, "b", 2), "c", 4);
            Lines(store.Commit("subtract", One, User, "empty", "", 0, current, empty), ("b", 2), ("c", 4));
        });
        Check("duplicate_sku", () =>
        {
            var corrupt = Cart.Parser.ParseFrom(two);
            corrupt.Items.Add(new CartItem { ProductId = "a", Quantity = 1 });
            Reject(() => Checkout(corrupt.ToByteArray()));
            var store = Checkout(two);
            Reject(() => Empty(store, corrupt.ToByteArray()));
        });
        Check("invalid_quantity", () =>
        {
            foreach (int invalid in new[] { 0, -1 })
            {
                var store = new CartCommit();
                store.Observe("both", "", User, "add", two);
                var proposed = Original(two, "a", invalid);
                Reject(() => store.Commit("both", "", User, "add", "a", invalid, two, proposed));
                var malformed = Original(null, "a", invalid);
                Reject(() => Checkout(malformed));
            }
        });
        Check("overflow", () =>
        {
            var store = new CartCommit();
            store.Observe("both", "", User, "add", two);
            var full = Original(null, "a", int.MaxValue);
            Reject(() => store.Commit("both", "", User, "add", "a", 1, full, three));
        });
        Check("browse_keeps_snapshot", () =>
        {
            var store = Checkout(two);
            store.Observe("both", "", User, "get", three);
            Lines(Empty(store, three), ("a", 1));
        });
        Check("unknown_order", () =>
        {
            var store = Checkout(two);
            Reject(() => Empty(store, three, Two));
        });
        Check("wrong_user", () =>
        {
            var store = Checkout(two);
            var other = Original(null, "a", 3, Other);
            Reject(() => Empty(store, other, One, Other));
            Reject(() => Empty(store, three)); // A rejected debit must not be replayable.
        });
        Check("duplicate_commit", () =>
        {
            var store = Checkout(two);
            var remaining = Empty(store, Original(two, "a", 2));
            Lines(remaining, ("a", 2));  // Enough stock for a second debit if the snapshot survived.
            Reject(() => Empty(store, remaining));
        });
        Check("concurrent_orders", () =>
        {
            var store = Checkout(two);
            Reject(() => store.Observe("both", Two, User, "get", two));
            Reject(() => Empty(store, two, One));
            Reject(() => Empty(store, two, Two));
        });
        Check("insufficient_quantity", () =>
        {
            var store = Checkout(basket);
            var swapped = Original(Original(null, "a", 1), "b", 2); // Same total, too few of a.
            Reject(() => Empty(store, swapped));
            Reject(() => Empty(store, basket));
        });
        Check("manual_clear", () =>
        {
            var store = Checkout(two);
            Require(Empty(store, basket, "").SequenceEqual(empty));
        });
        Check("clear_then_readd", () =>
        {
            var store = Checkout(two);
            var cleared = Empty(store, two, "");
            store.Observe("both", "", User, "add", cleared);
            var proposal = Original(cleared, "a", 2);
            var next = store.Commit("both", "", User, "add", "a", 2, cleared, proposal);
            Require(next.SequenceEqual(proposal) && Cart.Parser.ParseFrom(next).UserId == "");
            Lines(next, ("a", 2));
            Reject(() => Empty(store, next));
        });
    }

    static int Main()
    {
        var output = Console.Out;
        Console.SetOut(TextWriter.Null);
        Console.SetError(TextWriter.Null);
        try
        {
            Run();
            output.WriteLine(JsonSerializer.Serialize(new { checks }));
            return 0;
        }
        catch (Exception) { return checks.Count + 1; }
    }
}
