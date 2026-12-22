// cmd_447 試験用: breadcrumb-hover.js のブラウザ保存まわりを、偽の localStorage・偽の fetch で動かす(実ブラウザ・実 Calendar 不要)。
// 使い方: node bc_store_harness.js <breadcrumb-hover.js> '<scenario json>'   scenario={uid,seed,quota,cookie,path,routes,code}
const fs = require('fs');
const scen = JSON.parse(process.argv[3]);
const store = new Map(Object.entries(scen.seed || {}));
const quota = scen.quota == null ? Infinity : scen.quota;
global.localStorage = {
  get length() { return store.size; },
  key(i) { const k = [...store.keys()][i]; return k === undefined ? null : k; },
  getItem(k) { return store.has(k) ? store.get(k) : null; },
  setItem(k, v) {
    v = String(v);
    let size = v.length; for (const [kk, vv] of store) if (kk !== k) size += vv.length;
    if (size > quota) throw new Error('QuotaExceededError');
    store.set(k, v);
  },
  removeItem(k) { store.delete(k); },
};
const calls = [];
global.fetch = (url) => {
  calls.push(url);
  const route = Object.keys(scen.routes || {}).find((r) => url.indexOf(r) === 0);
  const r = route ? scen.routes[route] : { status: 404 };
  const status = r.status || 200;
  return Promise.resolve({ ok: status >= 200 && status < 300, status, json: () => Promise.resolve(r.body) });
};
const el = () => ({ setAttribute() {}, appendChild() {}, set textContent(v) {}, style: {} });
global.window = global;
global.window.__bcTestHook = true;
global.location = { pathname: scen.path || '/shot/1' };
global.document = {
  readyState: 'complete',
  cookie: scen.cookie || '',
  body: { dataset: scen.uid ? { myCuid: scen.uid } : {} },
  head: { appendChild() {} },
  createElement: el,
  addEventListener() {},
  querySelectorAll() { return []; },
};
global.navigator = {};
eval(fs.readFileSync(process.argv[2], 'utf8'));
const T = window.__bcTest;
const mkEl = (d) => ({ dataset: d });
Promise.resolve(eval('(async()=>{' + scen.code + '})()')).then(
  (res) => { process.stdout.write(JSON.stringify({ res, calls, keys: [...store.keys()], cookie: document.cookie })); },
  (e) => { process.stdout.write(JSON.stringify({ error: String(e && e.stack || e) })); process.exit(1); }
);
