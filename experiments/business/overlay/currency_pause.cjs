'use strict';

// Only the Python launcher supplies a checked temporary copy. No service import,
// gRPC transport, wall clock, real pause or Node scheduling measurement.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const vm = require('node:vm');

assert.equal(process.permission.has('net'), false);
const source = fs.readFileSync('server.js');
assert.equal(crypto.createHash('sha256').update(source).digest('hex'), process.argv[2]);

// In the pinned revision only top-level functions close at column zero.
// Keep both helpers, including the original synchronous data callback.
const functions = [...source.toString('utf8').matchAll(
  /^function (_getCurrencyData|_carry|getSupportedCurrencies|convert) \([^)\n]*\) \{\n[\s\S]*?^\}/gm
)];
assert.deepEqual(functions.map(m => m[1]), ['_getCurrencyData', '_carry', 'getSupportedCurrencies', 'convert']);
const handlers = new vm.Script(
  functions.map(m => m[0]).join('\n') + '\n;({getSupportedCurrencies, convert})'
);

const delay = 210;
const lookup = 1;
const rates = Object.freeze({EUR: 1, USD: 2});
const pair = [
  {client: 'frontend', method: 'getSupportedCurrencies', sent: 0},
  {client: 'checkoutservice', method: 'convert', sent: 0},
];
const extra = {client: 'independent', method: 'getSupportedCurrencies', sent: delay / 2};

function replay(deliveryMs, readyMs, addQuery, probeDelayMs = 0) {
  // One FIFO worker. Equal arrivals retain send order. In the extended
  // controls, the independent request can itself be delivered late.
  const jobs = addQuery ? [...pair, extra] : pair;
  const queue = jobs.map(job => ({
    ...job,
    arrival: job.sent + (job === extra ? probeDelayMs : deliveryMs),
  })).sort((a, b) => a.arrival - b.arrival);

  let now = readyMs;
  let events;
  let log;
  const service = handlers.runInNewContext({
    require(name) {
      assert.equal(name, './data/currency_conversion.json');
      events.push('lookup');
      now += lookup;
      return rates;
    },
    logger: {
      info(message) {
        events.push('log');
        log = {at_ms: now, message};
      },
      error() { assert.fail('unexpected handler error'); },
    },
  }, {contextCodeGeneration: {strings: false, wasm: false}});

  return queue.map(job => {
    const start = now = Math.max(now, job.arrival);
    events = [];
    const convert = job.method === 'convert';
    const request = convert ? {
      from: {currency_code: 'USD', units: '3', nanos: 750000000},
      to_code: 'EUR',
    } : {};
    let reply;
    service[job.method]({request}, (err, value) => {
      assert.equal(err, null);
      events.push('callback');
      reply = JSON.parse(JSON.stringify(value)); // copy across the VM boundary
    });
    assert.deepEqual(events, convert ? ['lookup', 'log', 'callback'] : ['log', 'lookup', 'callback']);
    assert.deepEqual(reply, convert
      ? {currency_code: 'EUR', units: 1, nanos: 875000000}
      : {currency_codes: ['EUR', 'USD']});
    assert.equal(log.message, convert ? 'conversion request successful' : 'Getting supported currencies...');
    return {client: job.client, sent: job.sent, arrival: job.arrival, start, log, elapsed: now - job.sent};
  });
}

function trial(delayedDelivery) {
  const schedule = delayedDelivery ? [delay, 0] : [0, delay];
  const rows = replay(...schedule, false);
  const augmented = replay(...schedule, true);
  // Client labels come from the fixture. The application messages do not
  // identify their callers. Report the additional query in a separate replay.
  assert.deepEqual(augmented.filter(r => r.client !== extra.client), rows);
  const probe = augmented.find(r => r.client === extra.client);
  const values = key => Object.fromEntries(rows.map(r => [r.client, r[key]]));
  return {
    case: delayedDelivery ? 'delivery_delay' : 'worker_pause',
    client_elapsed_ms: values('elapsed'),
    application_logs: rows.map(r => r.log),
    queue_arrival_ms: values('arrival'),
    handler_start_ms: values('start'),
    independent_replay: {sent_ms: probe.sent, logged_ms: probe.log.at_ms, elapsed_ms: probe.elapsed},
  };
}

const delivery = trial(true);
const pause = trial(false);
assert.deepEqual(delivery.client_elapsed_ms, pause.client_elapsed_ms);
assert.deepEqual(delivery.application_logs, pause.application_logs);
assert.deepEqual(delivery.handler_start_ms, pause.handler_start_ms);
assert.notDeepEqual(delivery.queue_arrival_ms, pause.queue_arrival_ms);
assert.ok(delivery.independent_replay.logged_ms < delay);
assert.ok(pause.independent_replay.logged_ms >= delay);
function sweep() {
  // Enumerate both edges of max(delivery, ready) = delay once. Only the
  // fixture knows the hidden delivery and worker clocks. Never infer the
  // original calls were unaffected by inserting a third one.
  const schedules = [];
  for (let d = 0; d <= delay; d++) {
    for (let w = 0; w <= delay; w++) {
      if (Math.max(d, w) !== delay) continue;
      const rows = replay(d, w, false);
      assert.deepEqual(rows.map(r => r.elapsed), Object.values(delivery.client_elapsed_ms));
      assert.deepEqual(rows.map(r => r.log), delivery.application_logs);
      assert.deepEqual(rows.map(r => r.start), Object.values(delivery.handler_start_ms));
      const probes = [0, delay / 2].map(lag => {
        const augmented = replay(d, w, true, lag);
        const probe = augmented.find(r => r.client === extra.client);
        const clients = pair.map(j => augmented.find(r => r.client === j.client));
        return {
          elapsed_ms: probe.elapsed,
          client_elapsed_ms: clients.map(r => r.elapsed),
        };
      });
      schedules.push({
        delivery_ms: d, worker_ready_ms: w, enqueue_ms: rows.map(r => r.arrival), probes,
      });
    }
  }
  return schedules;
}

const result = {clock: 'virtual_ms', delay_ms: delay, lookup_ms: lookup, cases: [delivery, pause]};
if (process.argv[3] === '--sweep') result.schedules = sweep();
console.log(JSON.stringify(result));
