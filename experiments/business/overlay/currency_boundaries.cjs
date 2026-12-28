'use strict';

// Plaintext fixture, one unary call on each dedicated warmed connection.
// A/B -> local relay -> N -> central relay -> F -> X/Y. No request parsing here.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {setTimeout: sleep} = require('node:timers/promises');
const {worker, ask, bridge, now, ms, edges} = require('./currency_cross.cjs');
const indexed = fn => Object.fromEntries(edges.map(k => [k, fn(k)]));

async function collect(plan) {
  const workers = [];
  const relays = [];
  const rows = [];
  let failure = null;
  function launch(data, filename) {
    const w = worker(data, filename);
    workers.push(w);
    return w;
  }
  async function layer(ports) {
    const nodes = {};
    for (const k of edges) {
      nodes[k] = await bridge(ports[k]);
      relays.push(nodes[k]);
    }
    return {nodes, ports:indexed(k => nodes[k].port)};
  }
  async function tap(ports) {
    if (!plan.observe) return {ports};
    const w = launch({ports}, require.resolve('./currency_tap.cjs'));
    return {ports:await ask(w), w};
  }
  try {
    const servers = ['X','Y'].map(side => launch({side}));
    const [X,Y] = await Promise.all(servers.map(w => ask(w)));
    const far = await tap(indexed(k => k[1] === 'X' ? X : Y));
    const middle = await layer(far.ports);
    const near = await tap(middle.ports);
    const local = await layer(near.ports);
    const clients = ['A','B'].map(side => launch({side, ports:local.ports}));
    await Promise.all(clients.map(w => ask(w)));
    const origin = Math.floor(now());
    const relative = values => values.map(t => ms(t-origin));
    for (const step of plan.schedule) {
      const {id, method, mode, phase, launch:order} = step;
      const location = mode === 'double' ? 'late' : mode;
      const service = ['block','late','early','core'].includes(location) ? location : 'ok';
      const between = (['double','long','up'].includes(mode) ? 'x_up' :
        mode === 'down' ? 'x_down' : 'ok');
      const outside = mode === 'near_up' ? 'x_up' : mode === 'near_down' ? 'x_down' : 'ok';
      await Promise.all(servers.map(w => ask(w,{id,method,mode:service})));
      await sleep(15);
      for (const k of edges) {
        local.nodes[k].set(outside,k);
        middle.nodes[k].set(between,k,mode === 'long' ? 320 : 160);
      }
      const start = now() + 30;
      const calls = Object.assign({}, ...await Promise.all(clients.map(w =>
        ask(w,{id,method,launch:order,start}))));
      const handlers = Object.assign({}, ...await Promise.all(servers.map(w => ask(w,'read'))));
      const markers = await Promise.all(relays.map(x => x.drain()));
      const obs = plan.observe ? await Promise.all([near,far].map(t => ask(t.w,'read'))) : [];
      const measurements = indexed(k => {
        const c = calls[k], h = handlers[k];
        assert.equal(c.id, h.id);
        assert.equal(c.id, id+k);
        const pair = {};
        for (const [j,side] of ['middle','local'].entries()) {
          const span = markers[j * edges.length + edges.indexOf(k)];
          pair[side] = {up:span.up.map(relative),down:span.down.map(relative)};
        }
        const taps = obs.map(t => ({stream:t[k].stream, stamps:relative(t[k].stamps)}));
        return {
          id:c.id, client:relative(c.stamps), server:relative(h.stamps), taps,
          blocked:h.blocked ? relative(h.blocked) : [],
          released:h.released === undefined ? null : relative([h.released])[0], ...pair
        };
      });
      rows.push({...step,measurements});
      if (phase === 'calibration' && edges.some(k => {
        const [a,b] = measurements[k].client;
        return b-a>40;
      })) {
        failure = id;
        break;
      }
    }
  } catch (e) {
    failure = plan.schedule[rows.length]?.id ?? 'unknown';
    console.error('Incomplete batch',failure,e);
  } finally {
    await Promise.all(workers.map(w => w.task.terminate()));
    for (const l of relays) l.close();
  }
  return {node:process.version,observe:plan.observe,failure,rows};
}

collect(JSON.parse(fs.readFileSync(0, 'utf8'))).then(x => console.log(JSON.stringify(x)))
  .catch(e => {console.error(e);process.exitCode=1;});
