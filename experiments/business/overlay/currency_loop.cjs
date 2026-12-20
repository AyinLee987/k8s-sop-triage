'use strict';

// Isolated loopback exercise. One server worker and an independent client/relay event loop.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const net = require('node:net');
const {once} = require('node:events');
const {monitorEventLoopDelay} = require('node:perf_hooks');
const {setTimeout: sleep} = require('node:timers/promises');
const {Worker, isMainThread, parentPort} = require('node:worker_threads');
const {createRequire} = require('node:module');
const path = require('node:path');
const crypto = require('node:crypto');
const vm = require('node:vm');
const local = createRequire(path.resolve('package.json'));
const grpc = local('@grpc/grpc-js');
const protoLoader = local('@grpc/proto-loader');
const ip = '127.0.0.1';
const now = () => Number(process.hrtime.bigint()) / 1e6;
const ms = x => Math.round(x * 1000) / 1000;
const HOLD = 210;
const SIDE = 380;
const unrelatedPause = 300;

assert.equal(local('@grpc/grpc-js/package.json').version, '1.13.1');
assert.equal(local('@grpc/proto-loader/package.json').version, '0.7.13');
function checked(file, hash) {
  const data = fs.readFileSync(file);
  assert.equal(crypto.createHash('sha256').update(data).digest('hex'), hash);
  return data.toString('utf8');
}
checked('demo.proto', 'b1f2fa42c0a9305211bf51fba7d8b5832cd3defd7b8855c327ebd5b1f0f86884');
const source = checked('server.js', '43a6830c99adcf890fa1343c11ba35f2cb129026ec834c626ceec7ea646e3875');
const functions = [...source.matchAll(
  /^function (_loadProto|_getCurrencyData|_carry|getSupportedCurrencies|convert) \([^)\n]*\) \{\n[\s\S]*?^\}/gm
)];
assert.deepEqual(functions.map(m => m[1]), ['_loadProto','_getCurrencyData','_carry','getSupportedCurrencies','convert']);
const service = new vm.Script(functions.map(m => m[0]).join('\n') +
  '\n;({_loadProto,getSupportedCurrencies,convert})').runInNewContext({
    require(name) {
      assert.equal(name, './data/currency_conversion.json');
      return Object.freeze({EUR: 1, USD: 2});
    },
    logger: {
      info(msg) {
        assert.ok(['Getting supported currencies...', 'conversion request successful'].includes(msg));
      },
      error() { assert.fail('unexpected application error'); }
    },
    grpc, protoLoader, String
  }, {contextCodeGeneration: {strings: false, wasm: false}});
const Currency = service._loadProto(path.resolve('demo.proto')).hipstershop.CurrencyService;

async function serve() {
  const lag = monitorEventLoopDelay({resolution: 5});
  lag.enable();
  const early = monitorEventLoopDelay({resolution: 5});
  early.enable();
  let baseline, timer, adjacent;
  const callbacks = [];
  function pause() {
    const a = now();
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,unrelatedPause);
    adjacent = [a,now()];
  }
  let mode = 'ok', start = 0, seen = {};
  const connections = new Map();
  function wrap(method) {
    return (call, done) => {
      const [key] = call.metadata.get('x-lab-id');
      const dispatch = now();
      const peer = call.getPeer();
      if (!connections.has(key)) connections.set(key,peer);
      assert.equal(peer, connections.get(key));
      assert.equal(seen[key],undefined);
      const row = seen[key] = {dispatch:ms(dispatch-start)};
      function invoke() {
        row.entry = ms(now()-start);
        service[method](call, (err, reply) => {
          row.reply = ms(now()-start);
          done(err, reply);
        });
      }
      const remaining = start + HOLD - now();
      if (mode === 'queue' && remaining > 0) setTimeout(invoke, remaining);
      else invoke();
    };
  }
  const server = new grpc.Server();
  server.addService(Currency.service, {
    getSupportedCurrencies: wrap('getSupportedCurrencies'),
    convert: wrap('convert')
  });
  server.bindAsync(ip + ':0', grpc.ServerCredentials.createInsecure(), (err, port) => {
    assert.ifError(err);
    parentPort.postMessage({port});
  });
  parentPort.on('message', async msg => {
    if (msg === 'after') {
      pause();
    } else if (msg === 'end') {
      const timing = {};
      if (timer) {
        clearInterval(timer);
        timer = undefined;
        const relative = x => ms(x-start);
        timing.recorded = callbacks.length;
        timing.callbacks = callbacks.map(relative);
        timing.adjacent = adjacent && adjacent.map(relative);
      }
      assert.equal(new Set(connections.values()).size,4);
      parentPort.postMessage({seen, lag:ms(lag.max/1e6), samples:lag.count,
        early:ms(early.max/1e6), ticks:early.count, baseline, ...timing});
    } else if (msg === 'quit') {
      lag.disable();
      early.disable();
      server.forceShutdown();
      parentPort.close();
    } else {
      seen = {};
      mode = typeof msg === 'string' ? msg : msg.mode;
      const zone = msg.zone;
      if (zone) {
        adjacent = null;
        callbacks.length = 0;
        timer = setInterval(() => callbacks.push(now()),5);
      }
      early.reset();
      for (let i=0; i<16 && !early.count; i++) await sleep(10);
      assert.ok(early.count > 0);
      if (zone) {
        assert.ok(callbacks.length > 0);
        const anchor = now();
        if (zone === 'before') pause();
        await sleep(Math.max(0,anchor+SIDE-now()));
      }
      baseline = {ticks:early.count, max:ms(early.max/1e6)};
      // Deliberately reproduce a collection blind spot alongside the warmed histogram.
      lag.reset();
      start = now();
      parentPort.postMessage({start});
      if (mode === 'block') Atomics.wait(new Int32Array(new SharedArrayBuffer(4)),0,0,HOLD);
    }
  });
}

async function run() {
  const order = JSON.parse(fs.readFileSync(0,'utf8'));
  const worker = new Worker(__filename);
  const receive = async () => (await once(worker,'message'))[0];
  const {port} = await receive();
  const sockets = new Set();
  let release = 0, origin = 0, chunks = [];
  const relay = net.createServer(client => {
    const target = net.connect(port,ip);
    client.setNoDelay(true);
    target.setNoDelay(true);
    sockets.add(client);
    sockets.add(target);
    client.on('close', () => target.destroy());
    target.on('close', () => client.destroy());
    target.pipe(client);
    // Hold upstream bytes only, preserving order across the release boundary.
    let pending = [];
    function flush() {
      for (const {buf, event} of pending) {
        event.sent = ms(now()-origin);
        target.write(buf);
      }
      pending = [];
    }
    client.on('data', buf => {
      const at = now();
      const event = {in:ms(at-origin)};
      chunks.push(event);
      pending.push({buf, event});
      if (release <= at) flush();
      else if (pending.length === 1) setTimeout(flush, release-at);
    });
  });
  relay.listen(0,ip);
  await once(relay,'listening');
  function client(p) {
    return new Currency(ip+':'+p, grpc.credentials.createInsecure(),
      {'grpc.use_local_subchannel_pool':1,'grpc.enable_retries':0});
  }
  const clients = {a:client(relay.address().port), b:client(relay.address().port),
    shared:client(relay.address().port), direct:client(port)};
  function call(key) {
    const meta = new grpc.Metadata();
    meta.set('x-lab-id',key);
    const convert = key === 'b';
    const request = convert ? {from:{currency_code:'USD',units:'3',nanos:750000000},to_code:'EUR'} : {};
    const start = now();
    return new Promise((resolve,reject) => {
      clients[key][convert ? 'convert' : 'getSupportedCurrencies'](request,meta,{deadline:Date.now()+2500},
        (err,reply) => {
          const finish = now();
          if (err) return reject(err);
          assert.deepEqual(reply,convert ? {currency_code:'EUR',units:'1',nanos:875000000} :
            {currency_codes:['EUR','USD']});
          resolve({key,send:ms(start-origin),done:ms(finish-origin),elapsed:ms(finish-start)});
        });
    });
  }
  try {
    await Promise.all(Object.keys(clients).map(call));
    assert.equal(sockets.size,6);
    const rows=[];
    for (const [mode,probe,zone] of order) {
      await sleep(32);
      worker.postMessage(zone ? {mode,zone} : mode);
      origin = (await receive()).start;
      chunks=[];
      release = mode === 'relay' ? origin + HOLD : 0;
      const first = Promise.all([call('a'),call('b')]);
      const extra = probe === 'none' ? null :
        sleep(Math.max(0,origin+HOLD/2-now())).then(()=>call(probe));
      const [pair,check] = await Promise.all([first,extra]);
      // Read after a full common observation window and multiple recovered ticks.
      await sleep(Math.max(0,origin+HOLD+42-now()));
      if (zone) {
        if (zone === 'after') worker.postMessage('after');
        await sleep(Math.max(0,origin+HOLD+42+SIDE-now()));
      }
      worker.postMessage('end');
      const result = await receive();
      assert.equal(sockets.size,6);
      rows.push({mode,probe,zone,pair,check,...result,chunks});
    }
    console.log(JSON.stringify({node:process.version,rows}));
  } finally {
    Object.values(clients).forEach(c=>c.close());
    sockets.forEach(s=>s.destroy());
    relay.close();
    worker.postMessage('quit');
    await worker.terminate();
  }
}

(isMainThread ? run() : serve()).catch(err=>{console.error(err);process.exit(1);});
