'use strict';

// Four prewarmed channels. All binds and connections stay on IPv4 loopback.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const {once} = require('node:events');
const {setTimeout: sleep} = require('node:timers/promises');
const {Worker, isMainThread, parentPort, workerData} = require('node:worker_threads');
const {Currency, grpc, service} = require('./currency_fixture.cjs');

const IP = '127.0.0.1';
const address = port => IP + ':' + port;
const now = () => Number(process.hrtime.bigint()) / 1e6;
const ms = n => Math.round(n * 1000) / 1000;
const edges = ['AX', 'AY', 'BX', 'BY'];
const hold = 160;

async function serve(side) {
  const server = new grpc.Server();
  let active, seen, blocked;
  const peers = new Map();
  function handle(method) {
    async function invoke(call, done) {
      const dispatch = now();
      const ids = call.metadata.get('x-lab-id');
      assert.equal(ids.length, 1);
      const edge = ids[0].slice(-2);
      assert.ok(edges.includes(edge) && edge[1] === side);
      assert.equal(ids[0], active.id + edge);
      assert.equal(active.method, method);
      assert.ok(!Object.hasOwn(seen, edge));
      const record = seen[edge] = {id: ids[0]};
      if (blocked) record.blocked = blocked;
      if (!peers.has(edge)) peers.set(edge, call.getPeer());
      assert.equal(peers.get(edge), call.getPeer());
      const mode = side === 'X' ? active.mode : 'ok';
      if (mode === 'early') await sleep(hold);
      const outer = now();
      if (mode === 'queue') await sleep(hold);
      const core = now();
      if (mode === 'core') await sleep(hold);
      service[method](call, (err, reply) => {
        const end = now();
        assert.ifError(err);
        record.stamps = [dispatch, outer, core, end].map(ms);
        if (mode === 'late') {
          setTimeout(() => {
            record.released = ms(now());
            done(err, reply);
          }, hold);
        } else {
          done(err, reply);
        }
      });
    }
    return (call, done) => void invoke(call, done).catch(fail);
  }
  server.addService(Currency.service, {
    getSupportedCurrencies: handle('getSupportedCurrencies'),
    convert: handle('convert')
  });
  server.bindAsync(address(0), grpc.ServerCredentials.createInsecure(), (err, port) => {
    assert.ifError(err);
    parentPort.postMessage(port);
  });
  parentPort.on('message', msg => {
    if (msg === 'read') {
      assert.equal(Object.keys(seen).length, 2);
      assert.equal(new Set(peers.values()).size, 2);
      parentPort.postMessage(seen);
    } else {
      active = msg;
      seen = {};
      blocked = null;
      parentPort.postMessage('ready');
      if (side === 'X' && msg.mode === 'block') {
        // Pause only the test service worker. The coordinator normally leaves
        // 45 ms from setup to launch. Check observed overlap after the fact.
        const begin = ms(now());
        Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, hold + 45);
        blocked = [begin, ms(now())];
      }
    }
  });
}

async function caller({side, ports}) {
  const clients = {};
  for (const key of edges.filter(k => k[0] === side)) {
    clients[key] = new Currency(address(ports[key]), grpc.credentials.createInsecure(),
      {'grpc.use_local_subchannel_pool': 1, 'grpc.enable_retries': 0});
  }
  async function run({id, method, start, launch}) {
    const convert = method === 'convert';
    const req = convert ? {from:{currency_code:'USD',units:'3',nanos:750000000},to_code:'EUR'} : {};
    const expected = convert ? {currency_code:'EUR',units:'1',nanos:875000000} :
      {currency_codes:['EUR','USD']};
    const keys = launch.filter(k => k[0] === side);
    await sleep(Math.max(0, start - now()));
    const result = await Promise.all(keys.map(key => new Promise((resolve,reject) => {
      const metadata = new grpc.Metadata();
      metadata.set('x-lab-id', id + key);
      const sent = now();
      clients[key][method](req, metadata, {deadline: Date.now() + 3000}, (err, reply) => {
        const finish = now();
        if (err) return reject(err);
        assert.deepEqual(reply, expected);
        resolve([key, {id:id + key, stamps:[ms(sent), ms(finish)]}]);
      });
    })));
    parentPort.postMessage(Object.fromEntries(result));
  }
  parentPort.on('message', msg => void run(msg).catch(fail));
  parentPort.postMessage('ready');
}

async function bridge(port) {
  const peers = new Set();
  let state = null;
  let failure = null;
  function remember(err) {
    failure ??= err;
    for (const s of peers) s.destroy();
  }
  const listener = net.createServer(input => {
    if (peers.size) {
      input.destroy();
      remember(new Error('reconnect'));
      return;
    }
    const output = net.connect(port, IP);
    for (const socket of [input, output]) {
      socket.setNoDelay(true);
      socket.on('error', remember);
      peers.add(socket);
    }
    function forward(src, dst, direction) {
      let pending = [];
      function flush() {
        if (failure) return;
        while (pending.length) {
          const {chunk, due, marker} = pending[0];
          const left = due - now();
          if (left > 0) {
            setTimeout(flush, Math.max(1, Math.ceil(left)));
            return;
          }
          marker[1] = ms(now());
          dst.write(chunk);
          pending.shift();
          state.pending--;
        }
      }
      src.on('data', chunk => {
        if (!state || !state[direction]) {
          assert.equal(pending.length, 0);
          dst.write(chunk);
          return;
        }
        const at = now();
        const marker = [ms(at), null];
        state.events[direction].push(marker);
        pending.push({chunk, due: at + state.hold, marker});
        state.pending++;
        if (pending.length === 1) flush();
      });
    }
    forward(input, output, 'up');
    forward(output, input, 'down');
  });
  listener.listen(0, IP);
  await once(listener, 'listening');
  listener.on('error', remember);
  return {
    port:listener.address().port,
    set(mode, key, duration = hold) {
      if (failure) throw failure;
      assert.equal(state, null);
      state = {
        hold: duration,
        up: (mode === 'a_up' && key[0] === 'A') ||
          (['x_up','both'].includes(mode) && key[1] === 'X') ||
          (mode === 'pair' && key === 'AX') || mode === 'global',
        down: (['a_down','both'].includes(mode) && key[0] === 'A') ||
          (mode === 'x_down' && key[1] === 'X'),
        pending:0, events:{up:[], down:[]}
      };
    },
    async drain() {
      const stop = now() + 1500;
      while (state.pending) {
        if (failure) throw failure;
        assert.ok(now() < stop, 'backlog');
        await sleep(5);
      }
      if (failure) throw failure;
      assert.equal(peers.size, 2);
      assert.ok([...peers].every(s => !s.destroyed));
      const events = state.events;
      state = null;
      return events;
    },
    close() {
      for (const s of peers) s.destroy();
      listener.close();
    }
  };
}

function worker(data, filename = __filename) {
  const task = new Worker(filename, {workerData:data});
  // A worker can exit without emitting 'error'. Remember a failure between two reads as well.
  const state = {task, failure:null};
  const reject = err => {
    state.failure = err;
    state.pending?.(err);
  };
  task.on('error', reject);
  task.once('exit', code => reject(new Error(data.side + ' worker exited with code ' + code)));
  return state;
}
async function ask(state, request) {
  if (state.failure) throw state.failure;
  assert.ok(!state.pending);
  let receive;
  try {
    return await new Promise((resolve, reject) => {
      state.pending = reject;
      receive = resolve;
      state.task.once('message', receive);
      if (request !== undefined) state.task.postMessage(request);
    });
  } finally {
    state.task.off('message', receive);
    state.pending = null;
  }
}
async function run() {
  const schedule = JSON.parse(fs.readFileSync(0,'utf8'));
  const servers = ['X','Y'].map(side => worker({side}));
  const [X,Y] = await Promise.all(servers.map(w => ask(w)));
  const ports = {X,Y};
  const links = {};
  for (const key of edges) links[key] = await bridge(ports[key[1]]);
  const listen = Object.fromEntries(edges.map(k => [k,links[k].port]));
  const callers = ['A','B'].map(side => worker({side,ports:listen}));
  await Promise.all(callers.map(w => ask(w)));
  const rows = [];
  let failure = null;
  const origin = Math.floor(now());
  const relative = stamps => stamps.map(t => ms(t-origin));
  try {
    for (const entry of schedule) {
      const {id, method, launch, mode, phase} = entry;
      await Promise.all(servers.map(w => ask(w,{id,method,mode})));
      await sleep(15);
      for (const key of edges) links[key].set(mode,key);
      const start = now() + 30;
      const result = Object.assign({},...await Promise.all(callers.map(w =>
        ask(w, {id,method,launch,start}))));
      const serviceRows = Object.assign({}, ...await Promise.all(servers.map(w => ask(w,'read'))));
      const delayed = await Promise.all(edges.map(k => links[k].drain()));
      const measurements = {};
      for (const [i,key] of edges.entries()) {
        const client = result[key];
        const server = serviceRows[key];
        assert.equal(server.id,client.id);
        const {up,down} = delayed[i];
        measurements[key] = {id:client.id,client:relative(client.stamps),server:relative(server.stamps),
          up:up.map(relative),down:down.map(relative)};
      }
      rows.push({...entry,measurements});
      if (phase === 'calibration' && edges.some(k => {
        const [begin, end] = measurements[k].client;
        return end - begin > 40;
      })) {
        failure = id;
        break;
      }
    }
  } catch (error) {
    failure = schedule[rows.length]?.id ?? 'unknown';
    console.error('Incomplete batch',failure,error.message);
  } finally {
    await Promise.all([...servers,...callers].map(w => w.task.terminate()));
    Object.values(links).forEach(x => x.close());
  }
  // Persist completed measurements on failure. Python rejects archives with a failed ID.
  console.log(JSON.stringify({node:process.version,failure,rows}));
}

function fail(e) {
  console.error(e);
  process.exit(1);
}
module.exports = {worker, ask, bridge, now, ms, edges};
if (isMainThread) {
  if (require.main === module) run().catch(fail);
}
else if (workerData.ports) caller(workerData).catch(fail);
else serve(workerData.side).catch(fail);
