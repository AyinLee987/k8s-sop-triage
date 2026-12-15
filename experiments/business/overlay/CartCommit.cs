// One instance per disposable cache. The caller holds the cache lock from the
// current read through Commit and the write. No ordering or timing information is used.
using System;
using System.Collections.Generic;
using System.Linq;
using Google.Protobuf;
using Hipstershop;

namespace cartservice.cartstore
{
    internal sealed class CartCommit
    {
        private readonly HashSet<Guid> seen = new();
        private readonly Dictionary<Guid, (string Key, Cart Snapshot)> pending = new();
        private readonly Dictionary<string, Guid> active = new(StringComparer.Ordinal);

        private static void Validate(string mode, string order, string key)
        {
            if (mode is not ("baseline" or "add" or "subtract" or "both") ||
                order == null || string.IsNullOrWhiteSpace(key))
                throw new InvalidOperationException("Invalid cart operation context");
        }

        private static Guid OrderId(string order)
        {
            if (!Guid.TryParse(order, out var id) || id == Guid.Empty)
                throw new InvalidOperationException("Invalid checkout identifier");
            return id;
        }

        // Parsing creates a private copy. EmptyCart writes an empty protobuf with
        // no user field, whereas AddItem on a cache miss initializes the user.
        private static Cart Decode(string key, byte[] value, int additional = 0)
        {
            Cart cart;
            try
            {
                cart = value == null ? new Cart { UserId = key } : Cart.Parser.ParseFrom(value);
            }
            catch (InvalidProtocolBufferException)
            {
                throw new InvalidOperationException("Malformed cart payload");
            }
            if (cart.UserId != "" && cart.UserId != key)
                throw new InvalidOperationException("Cart owner mismatch");
            var products = new HashSet<string>(StringComparer.Ordinal);
            int total = additional;
            foreach (var item in cart.Items)
            {
                if (string.IsNullOrWhiteSpace(item.ProductId) || !products.Add(item.ProductId) || item.Quantity <= 0)
                    throw new InvalidOperationException("Invalid cart line");
                total = checked(total + item.Quantity);
            }
            return cart;
        }

        private bool Invalidate(string key)
        {
            if (!active.Remove(key, out var id)) return false;
            pending.Remove(id);
            return true;
        }

        public void Observe(string mode, string order, string key, string op, byte[] value)
        {
            Validate(mode, order, key);
            if (op is not ("get" or "add") || (op == "add" && order != ""))
                throw new InvalidOperationException("Unexpected cart read");
            if (order == "" || mode is "baseline" or "add") return;

            var id = OrderId(order);
            if (!seen.Add(id))
            {
                if (pending.TryGetValue(id, out var earlier)) Invalidate(earlier.Key);
                throw new InvalidOperationException("Repeated checkout identifier");
            }
            // Neither checkout can safely claim the shared items after overlapping reads.
            if (Invalidate(key)) throw new InvalidOperationException("Overlapping checkouts");
            pending.Add(id, (key, Decode(key, value)));
            active.Add(key, id);
        }

        public byte[] Commit(string mode, string order, string key, string op, string sku, int delta,
                             byte[] current, byte[] proposed)
        {
            Validate(mode, order, key);
            if (op == "add")
            {
                if (order != "") throw new InvalidOperationException("Unexpected checkout on add");
                if (mode is "baseline" or "subtract") return proposed;
                if (string.IsNullOrWhiteSpace(sku) || delta <= 0)
                    throw new InvalidOperationException("Invalid item increment");
                var cart = Decode(key, current, delta);
                var line = cart.Items.SingleOrDefault(item => item.ProductId == sku);
                if (line == null) cart.Items.Add(new CartItem { ProductId = sku, Quantity = delta });
                else line.Quantity = checked(line.Quantity + delta);
                return cart.ToByteArray();
            }

            if (op != "empty") throw new InvalidOperationException("Unexpected cart write");
            if (order == "" || mode is "baseline" or "add")
            {
                Invalidate(key);
                return proposed;
            }

            // Consume once, even on validation failure. A retry must not subtract
            // the old order from items subsequently placed in a different cart.
            var id = OrderId(order);
            if (!pending.Remove(id, out var saved))
            {
                seen.Add(id);
                throw new InvalidOperationException("No outstanding checkout");
            }
            active.Remove(saved.Key);
            if (key != saved.Key) throw new InvalidOperationException("Checkout owner mismatch");

            var latest = Decode(key, current);
            foreach (var purchased in saved.Snapshot.Items)
            {
                var line = latest.Items.SingleOrDefault(item => item.ProductId == purchased.ProductId);
                if (line == null || line.Quantity < purchased.Quantity)
                    throw new InvalidOperationException("Purchased quantity no longer present");
                line.Quantity -= purchased.Quantity;
                if (line.Quantity == 0) latest.Items.Remove(line);
            }
            return latest.Items.Count == 0 ? new Cart().ToByteArray() : latest.ToByteArray();
        }
    }
}
