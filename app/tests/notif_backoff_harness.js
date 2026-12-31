// cmd_493: notif-client.js を偽の window/EventSource/setTimeout で動かし、繋ぎ直しの間隔を取り出す。
const fs = require('fs');
const vm = require('vm');
const code = fs.readFileSync(process.argv[2], 'utf8');
const tick = () => new Promise(r => setImmediate(r));

async function run(random) {
  const timers = [], sources = [];
  class ES {
    static CLOSED = 2;
    constructor() { this.readyState = 0; this.listeners = {}; this.closed = false; sources.push(this); }
    addEventListener(n, f) { this.listeners[n] = f; }
    close() { this.closed = true; this.readyState = 2; }
  }
  const noop = () => {};
  const el = () => ({ style: {}, appendChild: noop, setAttribute: noop, addEventListener: noop });
  const ctx = {
    window: {}, EventSource: ES, console: { log: noop, warn: noop, error: noop },
    document: { readyState: 'complete', createElement: el, head: el(), body: el(), addEventListener: noop, getElementById: () => null },
    location: { protocol: 'http:', hostname: 'score.invalid', pathname: '/dashboard', origin: 'http://score.invalid' },
    localStorage: { getItem: () => 'dismissed', setItem: noop }, navigator: {},
    fetch: async () => ({ ok: false }),
    setTimeout: (f, ms) => { timers.push({ f, ms }); },
    Math: Object.assign(Object.create(Math), { random: () => random }),
  };
  vm.createContext(ctx);
  vm.runInContext(code, ctx);
  const delays = [];
  const fail = async (state) => {
    await tick();
    const es = sources[sources.length - 1];
    es.readyState = state;
    es.onerror({});
    es.onerror({});              // 二度鳴っても予約は1つ
  };
  const fire = async () => { const t = timers.shift(); delays.push(t.ms); t.f(); await tick(); };
  for (let i = 0; i < 6; i++) { await fail(i % 2 ? 2 : 0); await fire(); }
  sources[sources.length - 1].listeners.hello({ data: '{}' });
  await fail(0);
  const pending = timers.length;
  await fire();
  return { delays: delays.slice(0, 6), after: delays[6], pending, closedAll: sources.slice(0, -1).every(s => s.closed) };
}

(async () => {
  const hi = await run(1), lo = await run(0);
  if (!hi.closedAll) throw new Error('old EventSource left open');
  console.log(JSON.stringify({ max: hi.delays, min: lo.delays, after_hello: hi.after, pending_timers: hi.pending }));
})().catch(e => { console.error(e); process.exit(1); });
