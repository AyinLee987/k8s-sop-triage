'use strict';

// Load only hash-checked upstream handlers, with the same two in-memory rates for both benches.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {createRequire} = require('node:module');
const path = require('node:path');
const crypto = require('node:crypto');
const vm = require('node:vm');
const local = createRequire(path.resolve('package.json'));
const grpc = local('@grpc/grpc-js');
const protoLoader = local('@grpc/proto-loader');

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

module.exports = {Currency, service, grpc};
