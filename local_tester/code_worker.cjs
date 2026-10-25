// Pure code-node worker. Node 26+ permissions deny network, child processes,
// addons, workers, and file writes. Only this script may be read from disk.
const fs = require('node:fs');
const vm = require('node:vm');
try {
  const input = JSON.parse(fs.readFileSync(0, 'utf8'));
  const context = vm.createContext(Object.create(null), {
    codeGeneration: { strings: false, wasm: false },
    microtaskMode: 'afterEvaluate'
  });
  // Create values inside the context. Do not pass host objects or functions.
  const seed = JSON.stringify({dv: input.dv, metadata: input.metadata || {}, now: input.now});
  const prelude = `const __seed = JSON.parse(${JSON.stringify(seed)});
    const dv = __seed.dv; const metadata = __seed.metadata;
    const __Date = Date; const __now = __seed.now;
    Date = class extends __Date {
      constructor(...a) { super(...(a.length ? a : [__now])); }
      static now() { return __now; }
    };`;
  const script = new vm.Script(prelude + '\nconst __result = (function(){\n' + input.code + '\n})();\n' +
    'if (__result && typeof __result.then === "function") throw new Error("Async code is unsupported.");\nJSON.stringify(__result)');
  const output = script.runInContext(context, {timeout: 750});
  if (typeof output !== 'string') throw new Error('Code must return JSON.');
  const parsed = JSON.parse(output);
  if (!parsed || Array.isArray(parsed) || typeof parsed !== 'object') throw new Error('Code must return an object.');
  process.stdout.write(JSON.stringify({output: parsed}));
} catch (_) {
  process.stdout.write(JSON.stringify({error: 'Code node failed. Network, async code, and external effects are unavailable.'}));
  process.exitCode = 1;
}
