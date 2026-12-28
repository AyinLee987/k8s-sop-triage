'use strict';

const assert = require('node:assert/strict');
const {once} = require('node:events');
const net = require('node:net');
const test = require('node:test');
const {Worker} = require('node:worker_threads');
const file = require.resolve('../experiments/business/overlay/currency_tap.cjs');
const {observe} = require(file);

function frame(type, flags, stream, size = 0) {
  const data = Buffer.alloc(9 + size, 0xff);
  data.writeUIntBE(size, 0, 3);
  data[3] = type;
  data[4] = flags;
  data.writeUInt32BE(stream, 5);
  return data;
}
const hello = frame(4, 0, 0);
const open = Buffer.concat([Buffer.from('PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n'), hello]);
const request = id => Buffer.concat([
  frame(1, 4, id, 9), frame(0, 0, id, 35), frame(8, 0, 0, 4), frame(0, 1, id)
]);
const response = id => Buffer.concat([
  frame(1, 4, id, 5), frame(0, 0, id, 13), frame(6, 1, 0, 8),
  frame(1, 1, id, 8), frame(9, 4, id, 3)
]);

test('byte splits, coalesced frames and two sequential streams', () => {
  const tap = observe();
  for (const byte of Buffer.concat([open, request(1)])) tap.request(Buffer.of(byte));
  tap.response(Buffer.concat([hello, response(1)]));
  const first = tap.read();
  assert.equal(first.stream, 1);
  assert.ok(first.stamps[1] >= first.stamps[0]);
  tap.request(request(3));
  for (const byte of response(3)) tap.response(Buffer.of(byte));
  assert.equal(tap.read().stream, 3);
  assert.throws(tap.read, /incomplete/);
  assert.throws(() => tap.request(request(3)), /unexpected request/);
});

test('reject incomplete, reset, concurrent and mismatched streams', () => {
  function started() {
    const tap = observe();
    tap.request(Buffer.concat([open, request(1)]));
    tap.response(hello);
    return tap;
  }
  const partial = started();
  partial.response(response(1).subarray(0, -1));
  assert.throws(partial.read, /incomplete/);
  assert.throws(() => started().response(frame(3, 0, 1, 4)), /RST_STREAM/);
  assert.throws(() => started().response(frame(7, 0, 0, 8)), /GOAWAY/);
  assert.throws(() => started().request(request(3)), /unexpected request/);
  assert.throws(() => started().response(response(3)), /mismatch/);
  assert.throws(() => started().response(frame(0, 1, 1)), /trailers/);
  assert.throws(() => started().response(frame(1, 5, 1)), /unexpected trailers/);
  assert.throws(() => observe().request(hello), /preface/);
});

test('four loopback proxies pass bytes unchanged and surface an extra read as error',
  {timeout: 5000}, async t => {
    const edges = ['AX', 'AY', 'BX', 'BY'];
    const sockets = [];
    const first = Buffer.concat([open, request(1)]);
    const last = Buffer.concat([hello, response(1)]);
    function receive(s, expected) {
      return new Promise(resolve => {
        let size = 0;
        s.on('data', buf => {
          assert.deepEqual(buf, expected.subarray(size, size + buf.length));
          size += buf.length;
          if (size === expected.length) resolve();
        });
      });
    }
    const server = net.createServer(s => {
      sockets.push(s);
      receive(s, first).then(() => s.write(last));
    });
    server.listen(0, '127.0.0.1');
    await once(server, 'listening');
    const ports = Object.fromEntries(edges.map(key => [key, server.address().port]));
    const worker = new Worker(file, {workerData: {ports}});
    t.after(async () => {
      await worker.terminate();
      for (const s of sockets) s.destroy();
      server.close();
    });
    const [listeners] = await once(worker, 'message');
    assert.deepEqual(Object.keys(listeners), edges);
    assert.equal(new Set(Object.values(listeners)).size, 4);
    await Promise.all(edges.map(key => {
      const s = net.connect(listeners[key], '127.0.0.1');
      sockets.push(s);
      s.write(first);
      return receive(s, last);
    }));
    worker.postMessage('read');
    const [rows] = await once(worker, 'message');
    assert.deepEqual(Object.keys(rows), edges);
    for (const row of Object.values(rows)) {
      assert.equal(row.stream, 1);
      assert.ok(row.stamps[0] <= row.stamps[1]);
    }
    worker.postMessage('read');
    const [error] = await once(worker, 'error');
    assert.match(error.message, /incomplete/);
  });
