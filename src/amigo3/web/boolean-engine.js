/* Boolean network dynamics for module pages: rule compilation, stepping, attractors.
   Pure functions, no DOM; tests/test_boolean.py runs them under node. */
const AmigoBooleanEngine = (() => {
  const EXACT_LIMIT = 18;

  // Compile a BoolNet expression (identifiers, 0/1, !, &, |, parentheses) to f(state) -> 0|1.
  // Over a state where 0.5 marks steps that may be either, it gives 0.5 unless the others decide it.
  // An identifier may start with a digit (14_3_3_binding); a bare 0 or 1 is always the constant.
  function compile(expr, index) {
    const tokens = String(expr).match(/\w[\w.:-]*|[!&|()]/g) || [];
    let i = 0;
    const peek = () => tokens[i], take = () => tokens[i++];
    function atom() {
      const t = take();
      if (t === '!') { const f = atom(); return s => 1 - f(s); }
      if (t === '(') { const f = disj(); if (take() !== ')') throw new Error('Unbalanced parentheses in ' + expr); return f; }
      if (t === '0' || t === '1') { const v = Number(t); return () => v; }
      if (t === undefined || !(t in index)) throw new Error(`Unknown symbol ${t} in ${expr}`);
      const k = index[t]; return s => s[k];
    }
    function conj() { let f = atom(); while (peek() === '&') { take(); const a = f, b = atom(); f = s => Math.min(a(s), b(s)); } return f; }
    function disj() { let f = conj(); while (peek() === '|') { take(); const a = f, b = conj(); f = s => Math.max(a(s), b(s)); } return f; }
    const f = disj();
    if (i !== tokens.length) throw new Error('Trailing tokens in ' + expr);
    return f;
  }

  // network: {variables:[{id, rule, input}]}. fixed: {id: 0|1} for inputs and perturbations.
  function model(network, fixed = {}) {
    const ids = network.variables.map(v => v.id), index = Object.fromEntries(ids.map((id, k) => [id, k]));
    const rules = network.variables.map(v => v.rule ? compile(v.rule, index) : (s => s[index[v.id]]));
    const clamp = new Int8Array(ids.length).fill(-1);
    for (const [id, value] of Object.entries(fixed)) if (id in index) clamp[index[id]] = value ? 1 : 0;
    const target = (s, k) => clamp[k] >= 0 ? clamp[k] : rules[k](s);
    return {ids, index, clamp, target};
  }

  // Resting start: every regulated variable off, inputs and perturbations at their clamps.
  function initial(m) { return Uint8Array.from(m.ids, (_, k) => Math.max(m.clamp[k], 0)); }

  function unstable(m, s) { const out = []; for (let k = 0; k < s.length; k++) if (m.target(s, k) !== s[k]) out.push(k); return out; }

  // One update. Asynchronous: one randomly chosen unstable variable flips. Synchronous: all at once.
  function step(m, s, mode = 'async', random = Math.random) {
    const changing = unstable(m, s);
    if (!changing.length) return {state: s, changed: []};
    const next = Uint8Array.from(s);
    const changed = mode === 'sync' ? changing : [changing[Math.floor(random() * changing.length)]];
    for (const k of changed) next[k] = 1 - s[k];
    return {state: next, changed};
  }

  function rng(seed) { let a = seed >>> 0; return () => { a = (a + 0x6D2B79F5) >>> 0; let t = a; t = Math.imul(t ^ (t >>> 15), t | 1); t ^= t + Math.imul(t ^ (t >>> 7), t | 61); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }

  // Exact attractors of the asynchronous state graph over the unclamped variables
  // (terminal strongly connected components), and which are reachable from the resting start.
  function exact(m) {
    const free = [...m.ids.keys()].filter(k => m.clamp[k] < 0), n = free.length, size = 1 << n;
    const buffer = initial(m);
    const load = code => { for (let j = 0; j < n; j++) buffer[free[j]] = (code >> j) & 1; return buffer; };
    const succ = (code, j) => { const s = load(code); return m.target(s, free[j]) !== s[free[j]] ? code ^ (1 << j) : -1; };
    const order = new Int32Array(size).fill(-1), low = new Int32Array(size), comp = new Int32Array(size).fill(-1);
    const onStack = new Uint8Array(size), stack = new Int32Array(size), frames = new Int32Array(size * 2);
    let counter = 0, top = 0, components = 0;
    const terminal = [];
    for (let root = 0; root < size; root++) {
      if (order[root] >= 0) continue;
      let depth = 0; frames[0] = root; frames[1] = 0;
      order[root] = low[root] = counter++; stack[top++] = root; onStack[root] = 1;
      while (depth >= 0) {
        const v = frames[depth * 2]; let j = frames[depth * 2 + 1], descended = false;
        for (; j < n; j++) {
          const w = succ(v, j);
          if (w < 0) continue;
          if (order[w] < 0) {
            frames[depth * 2 + 1] = j + 1; depth++; frames[depth * 2] = w; frames[depth * 2 + 1] = 0;
            order[w] = low[w] = counter++; stack[top++] = w; onStack[w] = 1; descended = true; break;
          }
          if (onStack[w]) low[v] = Math.min(low[v], order[w]);
        }
        if (descended) continue;
        if (low[v] === order[v]) {
          const members = [];
          let w;
          do { w = stack[--top]; onStack[w] = 0; comp[w] = components; members.push(w); } while (w !== v);
          // Successors outside an SCC were emitted earlier, so a terminal SCC has none.
          let closed = true;
          for (const x of members) { for (let k = 0; k < n && closed; k++) { const y = succ(x, k); if (y >= 0 && comp[y] !== components) closed = false; } if (!closed) break; }
          if (closed) terminal.push({id: components, members});
          components++;
        }
        depth--;
        if (depth >= 0) { const parent = frames[depth * 2]; low[parent] = Math.min(low[parent], low[v]); }
      }
    }
    // Reachability from the resting start.
    let startCode = 0; const start = initial(m);
    for (let j = 0; j < n; j++) if (start[free[j]]) startCode |= 1 << j;
    const seen = new Uint8Array(size), queue = new Int32Array(size); let head = 0, tail = 0;
    seen[startCode] = 1; queue[tail++] = startCode;
    while (head < tail) { const v = queue[head++]; for (let j = 0; j < n; j++) { const w = succ(v, j); if (w >= 0 && !seen[w]) { seen[w] = 1; queue[tail++] = w; } } }
    const attractors = terminal.map(({members}) => {
      const activity = Array.from(m.ids, (_, k) => m.clamp[k] >= 0 ? m.clamp[k] : 0);
      for (let j = 0; j < n; j++) activity[free[j]] = members.reduce((sum, x) => sum + ((x >> j) & 1), 0) / members.length;
      return {states: members.length, activity, reachable: members.some(x => seen[x])};
    });
    return {method: 'exact', free: n, attractors};
  }

  // The part of the state space a run can no longer leave, as far as the rules tell: each step is
  // 0, 1, or 0.5 where it can still change. It is the same from every state of one attractor.
  function confinement(m, s) {
    const space = Float64Array.from(s);
    for (let grown = true; grown;) {
      grown = false;
      for (let k = 0; k < space.length; k++) if (space[k] !== 0.5 && m.target(space, k) !== space[k]) { space[k] = 0.5; grown = true; }
    }
    return space;
  }

  // Large networks: long asynchronous runs from the resting start. Runs that end in the same steady
  // state, or confined to the same part of the state space, count as one attractor, whose activity
  // is averaged over their tails; runs that end elsewhere are other attractors.
  function sampled(m, runs = 64, seed = 1) {
    const n = m.ids.length, random = rng(seed), warm = 60 * n, tail = 30 * n, ends = new Map();
    for (let r = 0; r < runs; r++) {
      let s = initial(m), steady = false;
      const on = new Float64Array(n);
      for (let t = 0; t < warm + tail && !steady; t++) {
        const next = step(m, s, 'async', random);
        s = next.state; steady = !next.changed.length;
        if (t >= warm) for (let k = 0; k < n; k++) on[k] += s[k];
      }
      const key = (steady ? s : confinement(m, s)).join();
      if (!ends.has(key)) ends.set(key, {steady, runs: 0, activity: new Float64Array(n)});
      const end = ends.get(key); end.runs++;
      for (let k = 0; k < n; k++) end.activity[k] += steady ? s[k] : on[k] / tail;
    }
    return {method: 'sampled', free: m.clamp.filter(c => c < 0).length, attractors: [...ends.values()].map(end => (
      {states: end.steady ? 1 : null, activity: Array.from(end.activity, x => x / end.runs), reachable: true}))};
  }

  function attractors(network, fixed) {
    const m = model(network, fixed), free = m.ids.filter((_, k) => m.clamp[k] < 0).length;
    return free <= EXACT_LIMIT ? exact(m) : sampled(m);
  }

  // Long-run behaviour of each variable over the attractors reachable from the resting start.
  function summarize(result, ids) {
    const reached = result.attractors.filter(a => a.reachable);
    return ids.map((id, k) => {
      const values = reached.map(a => a.activity[k]);
      const mean = values.reduce((x, y) => x + y, 0) / (values.length || 1);
      // Sampled activities are noisy: average a step over the attractors in which it alternates, so that noise alone cannot make them differ.
      const moving = result.method === 'sampled' ? values.filter(v => v > 0 && v < 1) : [];
      const pooled = moving.reduce((x, y) => x + y, 0) / moving.length;
      const kinds = new Set(values.map(v => moving.length && v > 0 && v < 1 ? pooled : v).map(v => v >= 0.95 ? 'on' : v <= 0.05 ? 'off' : 'cycles'));
      return {id, mean, behaviour: kinds.size === 1 ? [...kinds][0] : 'depends'};
    });
  }

  function effect(before, after) {
    const delta = after.mean - before.mean;
    if (after.behaviour === before.behaviour && Math.abs(delta) < 0.05) return 'same';
    if (after.behaviour === 'cycles' || after.behaviour === 'depends') return 'changed';
    return delta > 0 ? 'up' : delta < 0 ? 'down' : 'changed';
  }

  // A scenario may remove connections, which changes some rules.
  function withRules(network, rules) {
    if (!rules) return network;
    return {...network, variables: network.variables.map(v => ({...v, rule: v.id in rules ? rules[v.id] : v.rule}))};
  }

  // Check a curated scenario's expectations against every attractor (as ai-gene-review's validator does).
  function check(result, ids, scenario) {
    const out = [], all = result.attractors, kinds = all.map(a => a.states === 1 ? 'FIXED_POINT' : 'CYCLIC');
    const name = id => id;
    if (result.method !== 'exact') return [{ok: null, text: 'Too large to check exactly'}];
    if (scenario.expected_attractor_kind) {
      const want = scenario.expected_attractor_kind;
      out.push({ok: kinds.every(k => k === want), text: `every attractor is ${want === 'CYCLIC' ? 'a cycle' : 'a steady state'}`});
    }
    if (scenario.expected_attractor_count != null) {
      out.push({ok: all.length === Number(scenario.expected_attractor_count), text: `${scenario.expected_attractor_count} attractor(s) (found ${all.length})`});
    }
    const test = (key, label, pred) => {
      for (const id of scenario[key] || []) {
        const k = ids.indexOf(id);
        out.push({ok: k >= 0 && all.length > 0 && all.every(a => pred(a.activity[k])), text: `${name(id)} ${label}`, element: id});
      }
    };
    test('expected_active', 'stays on', v => v === 1);
    test('expected_inactive', 'stays off', v => v === 0);
    test('expected_oscillating', 'oscillates', v => v > 0 && v < 1);
    return out;
  }

  return {withRules, check, compile, model, initial, step, unstable, rng, attractors, summarize, effect, EXACT_LIMIT};
})();
if (typeof module !== 'undefined') module.exports = AmigoBooleanEngine;
