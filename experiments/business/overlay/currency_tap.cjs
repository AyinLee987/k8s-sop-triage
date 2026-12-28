'use strict';

// Passive observation for the local, successful unary calls in the Currency fixture.
// Each parser retains just a frame header and lengths. Never decode HPACK or DATA.
const assert = require('node:assert/strict');
const {once} = require('node:events');
const net = require('node:net');
const {isMainThread, parentPort, workerData} = require('node:worker_threads');

const loopback = '127.0.0.1';
const edges = ['AX', 'AY', 'BX', 'BY'];
const preface = Buffer.from('PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n');
const clock = () => Math.round(Number(process.hrtime.bigint()) / 1e3) / 1e3;

function frames(request, consume) {
  let prefix = request ? 0 : preface.length;
  const header = Buffer.alloc(9);
  let used = 0, left = 0, first = true, continuation = null;
  function endFrame(at) {
    const type = header[3], flags = header[4];
    const stream = header.readUInt32BE(5) & 0x7fffffff;
    const length = header.readUIntBE(0, 3);
    const end = !!(flags & 1);
    if (first) {
      assert.ok(type === 4 && !end, 'expected initial SETTINGS');
      first = false;
    }
    if (continuation) {
      assert.ok(type === 9 && continuation.stream === stream, 'broken header block');
      if (flags & 4) {
        consume(1, stream, continuation.end, at);
        continuation = null;
      }
      return;
    }
    switch (type) {
      case 0: return consume(type, stream, end, at);
      case 1:
        if (flags & 4) return consume(type, stream, end, at);
        continuation = {stream, end};
        return;
      case 2: return assert.ok(stream && length === 5, 'bad PRIORITY');
      case 3: throw new Error('RST_STREAM');
      case 4: return assert.ok(!stream && (end ? !length : length % 6 === 0), 'bad SETTINGS');
      case 6: return assert.ok(!stream && length === 8, 'bad PING');
      case 7: throw new Error('GOAWAY');
      case 8: return assert.equal(length, 4, 'bad WINDOW_UPDATE');
      default: throw new Error('unexpected HTTP/2 frame type ' + type);
    }
  }
  return chunk => {
    const at = clock();
    let pos = 0;
    while (pos < chunk.length) {
      if (prefix < preface.length) {
        assert.equal(chunk[pos++], preface[prefix++], 'bad HTTP/2 preface');
        continue;
      }
      if (used < 9) {
        const n = Math.min(9 - used, chunk.length - pos);
        chunk.copy(header, used, pos, pos + n);
        pos += n;
        used += n;
        if (used < 9) return;
        left = header.readUIntBE(0, 3);
      }
      const n = Math.min(left, chunk.length - pos);
      left -= n;
      pos += n;
      if (!left) {
        endFrame(at);
        used = 0;
      }
    }
  };
}

function observe() {
  let stream = 0, phase = 'idle', sent, received;
  const request = frames(true, (type, id, end, at) => {
    if (type === 1) {
      assert.ok(phase === 'idle' && id > stream && id % 2 && !end, 'unexpected request stream');
      stream = id;
      phase = 'sending';
    } else {
      assert.ok(phase === 'sending' && id === stream, 'unexpected request DATA');
      if (end) {
        sent = at;
        phase = 'waiting';
      }
    }
  });
  const response = frames(false, (type, id, end, at) => {
    assert.equal(id, stream, 'response stream mismatch');
    if (type === 0) {
      assert.ok((phase === 'headers' || phase === 'data') && !end, 'expected gRPC trailers');
      phase = 'data';
    } else if (!end) {
      assert.equal(phase, 'waiting', 'unexpected response headers');
      phase = 'headers';
    } else {
      assert.equal(phase, 'data', 'unexpected trailers');
      received = at;
      phase = 'complete';
    }
  });
  return {
    request, response,
    read() {
      assert.equal(phase, 'complete', 'incomplete unary stream');
      phase = 'idle';
      return {stream, stamps: [sent, received]};
    }
  };
}

async function proxy(port, tap) {
  assert.ok(Number.isInteger(port) && port > 0 && port <= 65535);
  let connected = false;
  const server = net.createServer(client => {
    assert.ok(!connected, 'reconnect');
    connected = true;
    const service = net.connect(port, loopback);
    for (const socket of [client, service]) {
      socket.setNoDelay(true);
      socket.on('close', () => { throw new Error('unexpected connection close'); });
    }
    client.on('data', tap.request);
    service.on('data', tap.response);
    client.pipe(service).pipe(client);
  });
  server.listen(0, loopback);
  await once(server, 'listening');
  return server.address().port;
}

async function run() {
  const taps = edges.map(observe);
  const map = values => Object.fromEntries(edges.map((edge, i) => [edge, values[i]]));
  const ports = await Promise.all(edges.map((edge, i) => proxy(workerData.ports[edge], taps[i])));
  parentPort.on('message', command => {
    assert.equal(command, 'read');
    parentPort.postMessage(map(taps.map(tap => tap.read())));
  });
  parentPort.postMessage(map(ports));
}

if (isMainThread) module.exports = {observe};
else run().catch(error => { throw error; });
