/* cmd_439: パンくずの各段へホバーすると、同じ階層の兄弟の一覧が縦に出て、押すとその頁へ飛ぶ。
 *
 * 使い方(各画面のパンくず): 段の <a>/<span> へ data 属性を足すだけ。段そのものの href・見た目・動きは変えぬ。
 *   data-bc-level="project|seq|shot|task"
 *   data-bc-project="<案件 id>"            (project 以外は必須)
 *   data-bc-seq="<シーケンス名>"            (seq/shot。無ければサーバがカットから引く)
 *   data-bc-shot="<カット id>"              (shot/task)
 *   data-bc-task="<タスク id>"              (task)
 *
 * 作り:
 *  - 一覧は【ホバー(またはキーボードの focus)した時に遅延取得】。頁の読み込みでは何も取りに行かぬ。
 *    取得結果は同じ頁の間だけ覚える(同じ段へ戻っても再取得せぬ)。
 *  - 段と一覧の間に隙間を作らぬ(一覧の上に透明の橋渡しの余白)+ 閉じるまで短い猶予。一覧へ移る間に消えぬ。
 *  - タッチ・押下: 段そのものは今までどおりそのまま遷移(一覧はホバー/キーボード用。タッチでは開かぬ=壊れぬ)。
 *  - キーボード: 段へ focus で開く / ↓で一覧へ / ↑↓で移動 / Esc で閉じて段へ戻る / 外へ出れば閉じる。
 *  - 一覧の文字は textContent で入れる(HTML として解釈させぬ)。href は自分の URL のみ許す。
 */
(function () {
  'use strict';
  if (window.__bcHoverInit) return;
  window.__bcHoverInit = true;

  var OPEN_DELAY = 120;   // ms: 通り過ぎただけでは開かぬ
  var CLOSE_DELAY = 220;  // ms: 段→一覧へ移る間の猶予
  var ENDPOINT = '/api/breadcrumb/siblings';
  var cache = Object.create(null);   // key -> Promise<{items,total,truncated}|null>

  // ---- 見た目(外部 CSS を足さず自己完結。dark.css の .dark にも合わせる) ----
  var css = [
    '.bc-wrap{position:relative;display:inline-block}',
    '.bc-panel{position:absolute;left:0;top:100%;z-index:80;min-width:12rem;max-width:22rem;',
    '  padding-top:6px;/* 段と一覧の隙間を埋める橋渡し(透明) */}',
    '.bc-panel[hidden]{display:none}',
    '.bc-box{background:rgba(255,255,255,.97);border:1px solid rgba(148,163,184,.45);border-radius:.75rem;',
    '  box-shadow:0 10px 30px rgba(15,23,42,.18);padding:.25rem;max-height:18rem;overflow-y:auto;',
    '  font-size:.8125rem;line-height:1.25rem;font-weight:500;text-align:left;white-space:nowrap}',
    '.bc-item{display:block;padding:.3rem .65rem;border-radius:.5rem;color:#334155;text-decoration:none;',
    '  overflow:hidden;text-overflow:ellipsis;max-width:21rem}',
    '.bc-item:hover,.bc-item:focus{background:#eff6ff;color:#2563eb;outline:none}',
    '.bc-item[aria-current="true"]{background:#dbeafe;color:#1d4ed8;font-weight:700}',
    '.bc-item[aria-current="true"]::before{content:"\\25B6\\00a0";font-size:.6rem;vertical-align:1px}',
    '.bc-note{padding:.35rem .65rem;color:#64748b;font-size:.75rem}',
    '.dark .bc-box{background:rgba(30,41,59,.97);border-color:rgba(100,116,139,.6)}',
    '.dark .bc-item{color:#e2e8f0}',
    '.dark .bc-item:hover,.dark .bc-item:focus{background:rgba(51,65,85,.9);color:#93c5fd}',
    '.dark .bc-item[aria-current="true"]{background:rgba(30,64,175,.55);color:#bfdbfe}',
    '.dark .bc-note{color:#94a3b8}'
  ].join('\n');
  var st = document.createElement('style');
  st.setAttribute('data-bc-hover', '1');
  st.textContent = css;
  document.head.appendChild(st);

  // タッチ操作の直後(約 0.8 秒)は、ブラウザが合成する mouseenter / focus で一覧を開かぬ(タップは今までどおり遷移するだけ)
  var lastTouch = 0;
  document.addEventListener('touchstart', function () { lastTouch = Date.now(); }, { passive: true, capture: true });
  function touchedRecently() { return Date.now() - lastTouch < 800; }

  function qs(el) {
    var d = el.dataset;
    var p = new URLSearchParams();
    p.set('level', d.bcLevel);
    if (d.bcProject) p.set('project_id', d.bcProject);
    if (d.bcSeq) p.set('seq', d.bcSeq);
    if (d.bcShot) p.set('shot_id', d.bcShot);
    if (d.bcTask) p.set('task_id', d.bcTask);
    return p.toString();
  }

  function load(el) {
    var key = qs(el);
    if (!cache[key]) {
      cache[key] = fetch(ENDPOINT + '?' + key, { credentials: 'include', headers: { Accept: 'application/json' } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
      // 失敗は覚えぬ(次のホバーで取り直す)
      cache[key].then(function (v) { if (v === null) delete cache[key]; });
    }
    return cache[key];
  }

  function safeHref(h) {
    // 自分のサイト内の相対 URL(/ で始まり // ではない)だけを許す
    return typeof h === 'string' && h.charAt(0) === '/' && h.charAt(1) !== '/' ? h : null;
  }

  function enhance(el) {
    if (el.__bc) return;
    if (!el.dataset.bcLevel) return;
    el.__bc = true;

    var wrap = document.createElement('span');
    wrap.className = 'bc-wrap';
    el.parentNode.insertBefore(wrap, el);
    wrap.appendChild(el);

    var panel = document.createElement('div');
    panel.className = 'bc-panel';
    panel.hidden = true;
    var box = document.createElement('div');
    box.className = 'bc-box';
    box.setAttribute('role', 'menu');
    panel.appendChild(box);
    wrap.appendChild(panel);

    el.setAttribute('aria-haspopup', 'true');
    el.setAttribute('aria-expanded', 'false');

    var openT = null, closeT = null, token = 0;

    function isOpen() { return !panel.hidden; }

    function render(data) {
      box.textContent = '';
      var items = data && data.items;
      if (!items || !items.length) {
        var n = document.createElement('div');
        n.className = 'bc-note';
        n.textContent = data ? '他にありません' : '一覧を取得できませんでした';
        box.appendChild(n);
        return;
      }
      var curEl = null;
      items.forEach(function (it) {
        var href = safeHref(it.href);
        if (!href) return;
        var a = document.createElement('a');
        a.className = 'bc-item';
        a.setAttribute('role', 'menuitem');
        a.href = href;
        a.textContent = it.label;
        a.title = it.label;
        if (it.current) { a.setAttribute('aria-current', 'true'); curEl = a; }
        box.appendChild(a);
      });
      if (data.truncated) {
        var t = document.createElement('div');
        t.className = 'bc-note';
        t.textContent = '先頭 ' + items.length + ' 件を表示(全 ' + data.total + ' 件)';
        box.appendChild(t);
      }
      if (curEl) {
        // 今いる行が一覧の中で見えるように(件数の多い一覧)
        box.scrollTop = Math.max(0, curEl.offsetTop - box.clientHeight / 2 + curEl.offsetHeight / 2);
      }
    }

    function open() {
      clearTimeout(closeT);
      if (isOpen()) return;
      var my = ++token;
      panel.hidden = false;
      el.setAttribute('aria-expanded', 'true');
      box.textContent = '';
      var loading = document.createElement('div');
      loading.className = 'bc-note';
      loading.textContent = '読み込み中…';
      box.appendChild(loading);
      load(el).then(function (data) {
        if (my !== token || !isOpen()) return;   // 閉じた/開き直した後の古い応答は捨てる
        render(data);
      });
    }

    function close() {
      clearTimeout(openT);
      token++;
      panel.hidden = true;
      el.setAttribute('aria-expanded', 'false');
    }

    function scheduleOpen() {
      clearTimeout(closeT);
      clearTimeout(openT);
      openT = setTimeout(open, OPEN_DELAY);
    }
    function scheduleClose() {
      clearTimeout(openT);
      clearTimeout(closeT);
      closeT = setTimeout(close, CLOSE_DELAY);
    }

    // マウス: 段+一覧(wrap 全体)への出入りで開閉。タッチ由来の疑似 mouse/focus イベントでは開かぬ。
    wrap.addEventListener('mouseenter', function () {
      if (touchedRecently()) return;
      scheduleOpen();
    });
    wrap.addEventListener('mouseleave', scheduleClose);

    // キーボード: 段へ focus で開く。外へ focus が出れば閉じる。
    wrap.addEventListener('focusin', function (e) {
      if (touchedRecently()) return;
      if (e.target === el) scheduleOpen();
      else clearTimeout(closeT);
    });
    wrap.addEventListener('focusout', function (e) {
      if (!wrap.contains(e.relatedTarget)) scheduleClose();
    });
    wrap.addEventListener('keydown', function (e) {
      var items = Array.prototype.slice.call(box.querySelectorAll('.bc-item'));
      if (e.key === 'Escape') {
        if (isOpen()) { close(); el.focus(); e.stopPropagation(); }
      } else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!isOpen()) { open(); return; }
        if (!items.length) return;
        var i = items.indexOf(document.activeElement);
        var next = e.key === 'ArrowDown' ? (i + 1) % items.length : (i <= 0 ? items.length - 1 : i - 1);
        // 段(el)にいて ↓ なら今いる行(無ければ先頭)へ
        if (document.activeElement === el) {
          var cur = items.filter(function (x) { return x.getAttribute('aria-current') === 'true'; })[0];
          next = e.key === 'ArrowDown' ? items.indexOf(cur || items[0]) : items.length - 1;
        }
        items[next].focus();
        e.preventDefault();
      }
    });
  }

  function init() {
    var els = document.querySelectorAll('[data-bc-level]');
    for (var i = 0; i < els.length; i++) enhance(els[i]);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
