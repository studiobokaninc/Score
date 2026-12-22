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
 *  - 一覧は【その日の初回に、見られる範囲の兄弟一覧を全部まとめて取り、このブラウザへ保存】する(cmd_447・殿の御案)。
 *    取るのは頁の load の後・手すきの時(頁の初めの表示は遅らせぬ)。以後その日は保存から出し、ホバーで Calendar へ問い合わせぬ。
 *    保存は利用者 id と日付をキーに含め(別の人・翌日の物は使わぬ)、ログアウト(目印 cookie)・ログイン前の頁で全て消す。
 *    保存が無い・古い(今いる頁の項が保存に無い)・壊れている・枠が足りぬ時は、従来どおりホバー時に 1 段ぶんだけ取りに行く。
 *    保存から読んだ値は信用せず、id は整数へ直し、href は id から自分で組む(/ で始まる自サイトの URL のみ)。
 *    一覧の末尾に「保存した時刻」と「最新に更新」を出す(日中に増えた物を手で取り直せる)。
 *  - 一覧の幅は、その段(ホバー前のパンくずの一項)の幅に合わせる。長い名は省略記号(…)で収め、全文は title で見える。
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
    '.bc-panel{position:absolute;left:0;top:100%;z-index:80;width:100%;min-width:7.5rem;box-sizing:border-box;',
    '  padding-top:6px;/* 段と一覧の隙間を埋める橋渡し(透明) */}',
    '.bc-panel[hidden]{display:none}',
    '.bc-box{background:rgba(255,255,255,.97);border:1px solid rgba(148,163,184,.45);border-radius:.75rem;',
    '  box-shadow:0 10px 30px rgba(15,23,42,.18);padding:.25rem;max-height:18rem;overflow-y:auto;',
    '  font-size:.8125rem;line-height:1.25rem;font-weight:500;text-align:left;white-space:nowrap;box-sizing:border-box}',
    '.bc-item{display:block;padding:.3rem .5rem;border-radius:.5rem;color:#334155;text-decoration:none;',
    '  overflow:hidden;text-overflow:ellipsis;max-width:100%;box-sizing:border-box}',
    '.bc-item:hover,.bc-item:focus{background:#eff6ff;color:#2563eb;outline:none}',
    '.bc-item[aria-current="true"]{background:#dbeafe;color:#1d4ed8;font-weight:700}',
    '.bc-item[aria-current="true"]::before{content:"\\25B6\\00a0";font-size:.6rem;vertical-align:1px}',
    '.bc-foot{padding:.3rem .5rem .15rem;margin-top:.15rem;border-top:1px solid rgba(148,163,184,.35);color:#94a3b8;font-size:.6875rem;white-space:normal}',
    '.bc-refresh{background:none;border:0;padding:0;margin-left:.25rem;color:#2563eb;font-size:.6875rem;cursor:pointer;text-decoration:underline}',
    '.dark .bc-refresh{color:#93c5fd}',
    '.bc-note{padding:.35rem .65rem;color:#64748b;font-size:.75rem;white-space:normal}',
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

  // 通信の出口はここ 1 箇所(資格は同じ cookie・サーバ側の絞りを通る)
  function http(url) { return fetch(url, { credentials: 'include', headers: { Accept: 'application/json' } }); }

  function fetchLive(key) {
    if (!cache[key]) {
      cache[key] = http(ENDPOINT + '?' + key)
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
      // 失敗は覚えぬ(次のホバーで取り直す)
      cache[key].then(function (v) { if (v === null) delete cache[key]; });
    }
    return cache[key];
  }

  // ---- ブラウザ保存(cmd_447) ----
  var uid = (document.body && document.body.dataset && document.body.dataset.myCuid) || '';
  var PFX = 'bc:v1:';
  var BUNDLE = '/api/breadcrumb/bundle';
  var GAP = 150;   // ms: 案件ごとの取得の間の小休止
  var storeFull = false;

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function dayStr() { var d = new Date(); return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()); }
  var uidOk = /^[0-9A-Za-z_.@-]{1,64}$/.test(uid);
  var base = uidOk ? PFX + uid + ':' + dayStr() + ':' : '';   // 利用者 id と日付がキーに入る

  function lsKeys() {
    var out = [];
    try { for (var i = 0; i < localStorage.length; i++) { var k = localStorage.key(i); if (k && k.indexOf(PFX) === 0) out.push(k); } } catch (e) { /* 使えぬ */ }
    return out;
  }
  function purge(keepBase) {
    lsKeys().forEach(function (k) {
      if (!keepBase || k.indexOf(keepBase) !== 0) { try { localStorage.removeItem(k); } catch (e) {} }
    });
  }
  // ログアウトの目印 cookie(サーバが付ける)・ログイン前の頁(利用者 id 無し)・別の人/翌日の物 は全部消す
  (function () {
    var flagged = /(?:^|;\s*)bc_purge=1/.test(document.cookie || '');
    if (flagged) { try { document.cookie = 'bc_purge=; Max-Age=0; path=/'; } catch (e) {} }
    // 利用者 id の無い頁は何もせぬ(保存を使わぬだけ)。ログイン頁・ログアウト目印の時は全て消す。
    if (flagged || (!uidOk && /^\/login/.test(location.pathname))) purge('');
    else if (uidOk) purge(base);
  })();

  function sGet(sub) {
    if (!base) return null;
    try {
      var raw = localStorage.getItem(base + sub);
      if (!raw) return null;
      var o = JSON.parse(raw);
      return o && typeof o === 'object' ? o : null;
    } catch (e) { try { localStorage.removeItem(base + sub); } catch (e2) {} return null; }
  }
  function sSet(sub, obj) {
    if (!base || storeFull) return false;
    try { localStorage.setItem(base + sub, JSON.stringify(obj)); return true; }
    catch (e) { storeFull = true; return false; }   // 枠が足りぬ: 以後は保存せず、ホバー時に取る形へ落ちる
  }
  function sDel(sub) { try { localStorage.removeItem(base + sub); } catch (e) {} }

  function toInt(v) { var n = parseInt(v, 10); return isFinite(n) ? n : null; }
  function normSeq(v) {
    v = String(v == null ? '' : v).trim();
    var half = Math.floor(v.length / 2);
    if (half > 0 && v.slice(0, half) === v.slice(half)) v = v.slice(0, half);
    return v.toLowerCase();
  }
  function cleanList(arr, withHidden, lab) {
    var out = [];
    if (!Array.isArray(arr)) return out;
    for (var i = 0; i < arr.length; i++) {
      var x = arr[i]; if (!x || typeof x !== 'object') continue;
      if (Array.isArray(x)) x = { id: x[0], label: lab ? (typeof x[1] === 'number' ? lab[x[1]] : '') : x[1] };   // 保存の詰め形 [id, 名] / task は [id, 名の番号]
      var id = toInt(x.id); if (id === null) continue;
      var it = { id: id, label: String(x.label == null ? '' : x.label).slice(0, 300) };
      if (withHidden) it.hidden = x.hidden === true;
      out.push(it);
    }
    return out;
  }
  var MAXN = 300;
  function finish(items, total) {
    var truncated = total > MAXN;
    if (truncated) {
      var head = items.slice(0, MAXN);
      if (!head.some(function (i) { return i.current; })) {
        var cur = items.filter(function (i) { return i.current; })[0];
        if (cur) head[head.length - 1] = cur;
      }
      items = head;
    }
    return { items: items, total: total, truncated: truncated };
  }

  // 保存から 1 段ぶんの一覧を作る。作れぬ(保存が無い・今いる項が保存に無い=古い・壊れている)時は null。
  function fromStore(el) {
    if (!base) return null;
    var d = el.dataset, lv = d.bcLevel, curProj = toInt(d.bcProject), curShot = toInt(d.bcShot), curTask = toInt(d.bcTask);
    var items, found = false, savedAt;
    if (lv === 'project') {
      var P = sGet('projects'); if (!P) return null;
      savedAt = P.t;
      items = [];
      cleanList(P.items, true).forEach(function (p) {
        var cur = p.id === curProj;
        if (p.hidden && !cur) return;
        if (cur) found = true;
        items.push({ label: p.label || ('Project ' + p.id), href: '/project_detail/' + p.id, current: cur });
      });
      if (!found) return null;
      var r = finish(items, items.length); r.savedAt = savedAt; return r;
    }
    if (curProj === null) return null;
    var B = sGet('p:' + curProj);
    if (!B || B.denied || typeof B.t !== 'number') return null;
    savedAt = B.t;
    var shotSeq = B.shot_seq && typeof B.shot_seq === 'object' ? B.shot_seq : {};
    var curSeqKey;
    if (curShot !== null && shotSeq[String(curShot)] !== undefined) curSeqKey = String(shotSeq[String(curShot)]);
    else if (curShot !== null && (lv === 'shot' || lv === 'task')) return null;   // 今いるカットが保存に無い=古い
    else curSeqKey = normSeq(d.bcSeq);
    if (lv === 'seq') {
      var seqs = Array.isArray(B.seqs) ? B.seqs : [];
      var list = [];
      seqs.forEach(function (q) {
        if (!q || typeof q !== 'object') return;
        var lab = String(q.label == null ? '' : q.label).slice(0, 300), k = normSeq(lab);
        list.push({ label: lab, key: k });
      });
      if (curSeqKey && !list.some(function (q) { return q.key === curSeqKey; })) list.push({ label: String(d.bcSeq || '').trim(), key: curSeqKey });
      items = list.map(function (q) {
        return { label: q.label, href: '/project_detail/' + curProj + '?seq=' + encodeURIComponent(q.label), current: q.key === curSeqKey };
      });
      var r2 = finish(items, items.length); r2.savedAt = savedAt; return r2;
    }
    if (lv === 'shot') {
      var arr = B.shots && Array.isArray(B.shots[curSeqKey]) ? cleanList(B.shots[curSeqKey]) : null;
      if (!arr || curShot === null) return null;
      items = arr.map(function (x) {
        if (x.id === curShot) found = true;
        return { label: x.label || ('SHOT_' + x.id), href: '/shot/' + x.id + '?project_id=' + curProj, current: x.id === curShot };
      });
      if (!found) return null;
      var r3 = finish(items, items.length); r3.savedAt = savedAt; return r3;
    }
    if (lv === 'task') {
      var ta = B.tasks && Array.isArray(B.tasks[String(curShot)]) ? cleanList(B.tasks[String(curShot)], false, Array.isArray(B.tl) ? B.tl : null) : null;
      if (!ta || curTask === null) return null;
      items = ta.map(function (x) {
        if (x.id === curTask) found = true;
        return { label: x.label || ('Task ' + x.id), href: '/task/' + x.id, current: x.id === curTask };
      });
      if (!found) return null;
      var r4 = finish(items, items.length); r4.savedAt = savedAt; return r4;
    }
    return null;
  }

  function fetchBundle(params) {
    return http(BUNDLE + '?' + params)
      .then(function (r) { return r.ok ? r.json() : (r.status === 403 ? { denied: true } : null); })
      .catch(function () { return null; });
  }

  // 保存を小さくする詰め形: カットは [id,名]、task は [id,名の番号]+名の表(同じ名の繰り返しを 1 つにする)
  function pack(v) {
    var shots = {}, tasks = {}, tl = [], tix = {};
    Object.keys(v.shots || {}).forEach(function (k) { shots[k] = (v.shots[k] || []).map(function (x) { return [x.id, x.label]; }); });
    Object.keys(v.tasks || {}).forEach(function (k) {
      tasks[k] = (v.tasks[k] || []).map(function (x) {
        var n = String(x.label);
        if (tix[n] === undefined) { tix[n] = tl.length; tl.push(n); }
        return [x.id, tix[n]];
      });
    });
    return { t: Date.now(), seqs: (v.seqs || []).map(function (q) { return { label: q.label }; }), shots: shots, shot_seq: v.shot_seq, tasks: tasks, tl: tl };
  }

  // 1 案件ぶんを取って保存する(失敗は保存せぬ=次のホバーで 1 段ぶんだけ取り直す)
  function saveProject(pid) {
    return fetchBundle('scope=project&project_id=' + encodeURIComponent(pid)).then(function (v) {
      if (!v) return false;
      var rec = v.denied ? { denied: true, t: Date.now() } : pack(v);
      return sSet('p:' + pid, rec);
    });
  }
  function saveProjects() {
    return fetchBundle('scope=projects').then(function (v) {
      if (!v || !Array.isArray(v.items)) return null;
      var items = cleanList(v.items, true);
      sSet('projects', { t: Date.now(), items: items });
      return items;
    });
  }

  // その日の初回の一括取得: 案件の一覧 → 案件ごとに 1 件ずつ順に(今いる案件を先頭に)。
  // 別のタブと重ならぬよう短い錠を使う。途中で頁を離れても、次の頁が保存の無い案件から続ける。
  var syncing = false;
  function lockTaken() {
    var t = parseInt(localStorage.getItem(base + 'lock') || '0', 10);
    return t && Date.now() - t < 20000;
  }
  function syncAll(curProj) {
    if (!base || syncing || storeFull) return;
    try { if (lockTaken()) return; localStorage.setItem(base + 'lock', String(Date.now())); } catch (e) { return; }
    syncing = true;
    var P = sGet('projects');
    var step = P ? Promise.resolve(cleanList(P.items, true)) : saveProjects();
    step.then(function (items) {
      if (!items) return;
      var ids = items.filter(function (p) { return !p.hidden || p.id === curProj; }).map(function (p) { return p.id; });
      if (curProj !== null && ids.indexOf(curProj) < 0) ids.push(curProj);
      ids.sort(function (a, b) { return (a === curProj ? -1 : 0) - (b === curProj ? -1 : 0); });
      var i = 0;
      function next() {
        if (storeFull || i >= ids.length) { return; }
        var pid = ids[i++];
        try { localStorage.setItem(base + 'lock', String(Date.now())); } catch (e) {}
        if (sGet('p:' + pid)) return next();
        return saveProject(pid).then(function () { return new Promise(function (r) { setTimeout(r, GAP); }); }).then(next);
      }
      return next();
    }).then(function () { sDel('lock'); syncing = false; }, function () { sDel('lock'); syncing = false; });
  }

  // 手で取り直す: 保存を捨て、案件の一覧と今いる案件を取り直す(他の案件は次の頁から順に)
  function refreshStore(curProj) {
    if (!base) return Promise.resolve();
    storeFull = false;
    lsKeys().forEach(function (k) { if (k.indexOf(base) === 0) { try { localStorage.removeItem(k); } catch (e) {} } });
    return saveProjects().then(function () { return curProj !== null ? saveProject(curProj) : null; })
      .then(function () { setTimeout(function () { syncAll(curProj); }, GAP); });
  }

  var staleRefreshed = Object.create(null);
  function load(el) {
    var hit = fromStore(el);
    if (hit) return Promise.resolve(hit);
    // 保存が使えぬ(無い・古い・壊れている): 従来どおり 1 段ぶんだけ取りに行く
    var pid = toInt(el.dataset.bcProject);
    // 保存はあるが今いる頁の項が載っていない=日中に増えた物の恐れ: その段の元だけ取り直す(1 頁につき各 1 回まで)
    var lvl = el.dataset.bcLevel, sk = lvl === 'project' ? 'P' : pid;
    if (base && sk !== null && !staleRefreshed[sk] && (lvl === 'project' ? sGet('projects') : (pid !== null && sGet('p:' + pid)))) {
      staleRefreshed[sk] = true;
      if (lvl === 'project') saveProjects(); else saveProject(pid);
    }
    return fetchLive(qs(el));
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

    var openT = null, closeT = null, token = 0, refreshing = false;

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
      if (data.savedAt) {
        var f = document.createElement('div');
        f.className = 'bc-foot';
        var dt = new Date(data.savedAt);
        f.appendChild(document.createTextNode('保存 ' + pad(dt.getHours()) + ':' + pad(dt.getMinutes()) + ' '));
        var rb = document.createElement('button');
        rb.type = 'button';
        rb.className = 'bc-refresh';
        rb.textContent = '最新に更新';
        rb.addEventListener('click', function (ev) {
          ev.preventDefault(); ev.stopPropagation();
          if (refreshing) return;
          refreshing = true;   // 釦が置き換わって focus を失っても、一覧を閉じぬ
          rb.textContent = '更新中…';
          refreshStore(toInt(el.dataset.bcProject)).then(function () {
            return load(el);
          }).then(function (d2) { if (isOpen()) render(d2); }).then(function () { refreshing = false; }, function () { refreshing = false; });
        });
        f.appendChild(rb);
        box.appendChild(f);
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
      if (refreshing) return;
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
    var curProj = null;
    for (var i = 0; i < els.length; i++) {
      enhance(els[i]);
      if (curProj === null) curProj = toInt(els[i].dataset.bcProject);
    }
    if (!els.length || !base) return;
    // 頁の load の後・手すきの時に、その日の保存が無ければ一括で取る(頁の初めの表示は遅らせぬ)
    var go = function () {
      var conn = navigator.connection;
      if (conn && conn.saveData) return;   // 通信量を節約する設定の時は取らぬ(ホバー時に取る)
      var run = function () { syncAll(curProj); };
      if (typeof window.requestIdleCallback === 'function') window.requestIdleCallback(run, { timeout: 2500 });
      else setTimeout(run, 200);
    };
    if (document.readyState === 'complete') go();
    else window.addEventListener('load', go, { once: true });
  }
  if (window.__bcTestHook) window.__bcTest = { fromStore: fromStore, sGet: sGet, sSet: sSet, saveProject: saveProject, pack: pack, saveProjects: saveProjects, syncAll: syncAll, load: load, base: function () { return base; }, full: function () { return storeFull; } };   // 試験用(通常は無効)
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
