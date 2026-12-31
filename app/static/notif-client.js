// 殿御命 2026-06-04 cmd_478: 全 page 共通 SSE 受信 + Push onboarding (D 案)
(function(){
  if (window._scoreNotifClientLoaded) return;
  window._scoreNotifClientLoaded = true;

  function _log(...a){ try{ console.log('[score-notif]', ...a);}catch(e){} }
  function _safeOrigin(){ return location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1'; }

  // ===== Toast 表示 (SSE 受信時) =====
  let _toastContainer = null;
  function _ensureToastContainer(){
    if (_toastContainer) return _toastContainer;
    _toastContainer = document.createElement('div');
    _toastContainer.id = 'score-toast-container';
    _toastContainer.style.cssText = 'position:fixed!important;bottom:20px!important;right:20px!important;z-index:2147483647!important;display:flex!important;flex-direction:column;gap:8px;max-width:380px;pointer-events:none;';
    document.body.appendChild(_toastContainer);
    return _toastContainer;
  }
  function _showToast(title, body, url){
    console.warn('[score-notif] _showToast called:', title, body);
    const c = _ensureToastContainer();
    const t = document.createElement('div');
    t.style.cssText = 'background:white!important;border-left:6px solid #6366f1!important;border-radius:12px;padding:14px 18px;box-shadow:0 8px 32px rgba(0,0,0,0.25)!important;cursor:pointer;font-family:system-ui,sans-serif;animation:scoreToastIn .25s ease;min-width:280px;pointer-events:auto;color:#1e293b!important;';
    t.innerHTML = `<div style="font-weight:900;font-size:13px;color:#1e293b;margin-bottom:4px;">${_esc(title||'通知')}</div><div style="font-size:11px;color:#64748b;white-space:pre-wrap;max-height:60px;overflow:hidden;">${_esc((body||'').slice(0,200))}</div>`;
    if (url) t.onclick = () => { window.location.href = url; };
    c.appendChild(t);
    setTimeout(() => { t.style.opacity = '0'; t.style.transition='opacity .3s'; setTimeout(()=>t.remove(), 350); }, 8000);
  }
  // 殿御命 2026-06-04: window 公開 (手動 console テスト用)
  window._showScoreToast = _showToast;
  function _esc(s){ return String(s).replace(/[&<>"']/g, c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }

  // ===== SSE 接続 =====
  let _es = null;
  // cmd_493: 繋ぎ直しは 5・10・20・40秒と空け、最長60秒。一斉に戻らぬよう最大2割ばらす。繋がれば5秒へ戻す。
  const _RETRY_MIN_MS = 5000, _RETRY_MAX_MS = 60000;
  let _retryMs = _RETRY_MIN_MS, _retryTimer = null;
  function _scheduleReconnect(){
    if (_retryTimer) return;
    const wait = Math.round(_retryMs * (0.8 + Math.random() * 0.2));
    _retryMs = Math.min(_retryMs * 2, _RETRY_MAX_MS);
    _retryTimer = setTimeout(() => { _retryTimer = null; _connectSSE(); }, wait);
  }
  async function _connectSSE(){
    if (_es) return;
    try {
      const prefs = await _loadPrefs();
      if (!(prefs.channels && prefs.channels.sse)) { _log('SSE disabled by user prefs'); return; }
      _es = new EventSource('/api/bff/notifications/stream');
      _es.addEventListener('hello', (e) => { _retryMs = _RETRY_MIN_MS; console.warn('[score-notif] SSE hello:', e.data); });
      _es.addEventListener('notif', (e) => {
        console.warn('[score-notif] SSE notif event received:', e.data);
        try {
          const d = JSON.parse(e.data);
          _showToast(d.title, d.body, d.url);
        } catch (err) { console.error('[score-notif] SSE parse err:', err, e.data); }
      });
      // generic message fallback (event 名が default の場合)
      _es.onmessage = (e) => console.warn('[score-notif] SSE generic message:', e.data);
      const es = _es;
      es.onerror = (ev) => {
        if (_es !== es) return;  // 閉じた後の知らせは無視
        _log('SSE error · readyState=' + es.readyState);
        // ブラウザ任せの繋ぎ直し(間隔一定)は使わず、閉じて自分で間隔を空ける
        _es.close();
        _es = null;
        _scheduleReconnect();
      };
    } catch (e) { _log('SSE connect exception:', e); _es = null; _scheduleReconnect(); }
  }

  async function _loadPrefs(){
    try {
      const r = await fetch('/api/bff/notif/prefs', {credentials:'include'});
      if (r.ok) return await r.json();
    } catch (e) {}
    return { channels: { push: true, sse: true, badge: true } };
  }

  // ===== Push onboarding banner =====
  function _showOnboardBanner(){
    if (localStorage.getItem('score_push_onboarded') === 'dismissed') return;
    if (!_safeOrigin()) return;
    if (Notification.permission !== 'default') return;
    const b = document.createElement('div');
    b.id = 'score-push-onboard';
    b.style.cssText = 'position:fixed;top:0;left:0;right:0;background:linear-gradient(90deg,#2563eb,#1d4ed8);color:white;padding:10px 16px;display:flex;align-items:center;justify-content:center;gap:16px;z-index:9998;font-family:\'Outfit\',\'Noto Sans JP\',system-ui,sans-serif;font-size:13px;font-weight:bold;box-shadow:0 2px 8px rgba(0,0,0,0.15);';
    b.innerHTML = '<span>🔔 重要通知を OS で受け取る</span><button id="score-push-yes" style="background:white;color:#2563eb;border:none;padding:6px 14px;border-radius:8px;font-weight:900;cursor:pointer;">有効化</button><button id="score-push-no" style="background:rgba(255,255,255,0.2);color:white;border:none;padding:6px 12px;border-radius:8px;cursor:pointer;">あとで</button>';
    document.body.appendChild(b);
    document.getElementById('score-push-yes').onclick = async () => {
      if (window.scorePushEnable) {
        const ok = await window.scorePushEnable();
        if (ok) { localStorage.setItem('score_push_onboarded', 'dismissed'); b.remove(); }
      } else { alert('push-register.js 未ロード'); }
    };
    document.getElementById('score-push-no').onclick = () => {
      localStorage.setItem('score_push_onboarded', 'dismissed'); b.remove();
    };
  }

  // ===== granted user は silent re-subscribe =====
  async function _silentResub(){
    if (!_safeOrigin()) return;
    if (!('serviceWorker' in navigator) || !('PushManager' in window)) return;
    if (Notification.permission !== 'granted') return;
    try {
      const prefs = await _loadPrefs();
      if (!(prefs.channels && prefs.channels.push)) return;
      const reg = await navigator.serviceWorker.register('/sw.js', { scope: '/' });
      await navigator.serviceWorker.ready;
      let sub = await reg.pushManager.getSubscription();
      if (!sub) {
        const m = await (await fetch('/api/bff/push/meta')).json();
        if (!m.vapid_public_key) return;
        const k = m.vapid_public_key;
        const padding = '='.repeat((4 - k.length % 4) % 4);
        const b64 = (k + padding).replace(/-/g,'+').replace(/_/g,'/');
        const raw = atob(b64);
        const arr = new Uint8Array(raw.length);
        for (let i=0;i<raw.length;i++) arr[i]=raw.charCodeAt(i);
        sub = await reg.pushManager.subscribe({ userVisibleOnly:true, applicationServerKey: arr });
        await fetch('/api/bff/push/subscribe', {method:'POST',credentials:'include',headers:{'Content-Type':'application/json'},body:JSON.stringify(sub)});
        _log('silent re-subscribed');
      }
    } catch (e) { _log('silent resub exception:', e); }
  }

  // ===== keyframes 注入 =====
  const sty = document.createElement('style');
  sty.textContent = '@keyframes scoreToastIn{from{transform:translateY(20px);opacity:0;}to{transform:translateY(0);opacity:1;}}@keyframes scoreDrawerIn{from{transform:translateX(100%);}to{transform:translateX(0);}}';
  document.head.appendChild(sty);

  // ===== 殿御命 2026-06-05: 共通 Thread Drawer (右からスライドイン) =====
  let _drawerEl = null;
  function _ensureDrawer() {
    if (_drawerEl) return _drawerEl;
    const wrap = document.createElement('div');
    wrap.id = 'score-thread-drawer';
    wrap.style.cssText = 'position:fixed;inset:0;z-index:9997;display:none;';
    wrap.innerHTML = `
      <div id="score-drawer-backdrop" style="position:absolute;inset:0;background:rgba(0,0,0,0.3);backdrop-filter:blur(4px);" onclick="window._closeThreadDrawer()"></div>
      <div id="score-drawer-panel" style="position:absolute;top:0;right:0;width:min(480px,90vw);height:100vh;background:linear-gradient(135deg,#E0F2FE 0%,#F3E8FF 50%,#FCE7F3 100%);box-shadow:-8px 0 32px rgba(0,0,0,0.15);display:flex;flex-direction:column;animation:scoreDrawerIn .25s ease;font-family:system-ui,sans-serif;">
        <div style="padding:16px 20px;border-bottom:1px solid rgba(255,255,255,0.6);background:rgba(255,255,255,0.4);backdrop-filter:blur(12px);display:flex;align-items:center;gap:12px;">
          <div id="score-drawer-icon" style="width:40px;height:40px;border-radius:50%;background:#a78bfa20;display:flex;align-items:center;justify-content:center;font-size:18px;">💬</div>
          <div style="flex:1;min-width:0;">
            <p id="score-drawer-title" style="font-weight:900;color:#1e293b;font-size:14px;margin:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">thread を読込中...</p>
            <p id="score-drawer-meta" style="font-size:11px;color:#64748b;margin:2px 0 0;"></p>
          </div>
          <a id="score-drawer-fullview" href="#" style="font-size:11px;color:#6366f1;text-decoration:underline;flex-shrink:0;">全画面で開く</a>
          <button onclick="window._closeThreadDrawer()" style="background:none;border:none;font-size:24px;color:#64748b;cursor:pointer;line-height:1;padding:0 4px;">×</button>
        </div>
        <div id="score-drawer-shared-banner" style="display:none;padding:6px 20px;font-size:11px;font-weight:bold;background-color:#fef3c7;color:#78350f;border-bottom:1px solid #fcd34d;"></div>
        <div id="score-drawer-messages" style="flex:1;overflow-y:auto;padding:16px 20px;display:flex;flex-direction:column;gap:12px;"></div>
        <div style="position:relative;padding:12px 20px;border-top:1px solid rgba(255,255,255,0.6);background:rgba(255,255,255,0.3);">
          <div id="score-drawer-mention-dropdown" style="display:none;position:absolute;left:20px;right:20px;bottom:100%;max-height:176px;overflow-y:auto;background-color:white;border:1px solid #e2e8f0;border-radius:12px;box-shadow:0 8px 24px rgba(0,0,0,0.2);z-index:10;"></div>
          <div style="display:flex;gap:8px;">
            <textarea id="score-drawer-input" rows="1" placeholder="メッセージを入力 (@ で mention・Enter で送信・Shift+Enter で改行)" style="flex:1;background:rgba(255,255,255,0.6);border:1px solid rgba(255,255,255,0.6);border-radius:12px;padding:10px 14px;font-size:13px;line-height:1.5;outline:none;color:#0f172a !important;resize:none;overflow-y:hidden;font-family:inherit;"></textarea>
            <button onclick="window._drawerSendMessage()" style="background:#6366f1;color:white;border:none;border-radius:12px;padding:10px 16px;font-weight:bold;font-size:13px;cursor:pointer;">送信</button>
          </div>
        </div>
      </div>
    `;
    document.body.appendChild(wrap);
    _drawerEl = wrap;
    // Enter で送信
    const inp = document.getElementById('score-drawer-input');
    if (inp) {
      // cmd_326c: /messages 画面と同じ @メンション候補をドロワーの入力欄にも付ける
      inp.addEventListener('input', _drawerMentionInput);
      inp.addEventListener('keydown', (e) => {
        const dd = document.getElementById('score-drawer-mention-dropdown');
        const open = dd && dd.style.display !== 'none';
        if (e.key === 'Escape' && open) { dd.style.display = 'none'; e.stopPropagation(); return; }
        // cmd_348: 日本語変換の確定 Enter(isComposing / keyCode 229)では何もしない(誤送信防止)
        if (e.isComposing || e.keyCode === 229) return;
        if (open && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
          e.preventDefault();
          _drawerMentionMove(dd, e.key === 'ArrowDown' ? 1 : -1);
          return;
        }
        if (e.key === 'Enter') {
          // cmd_348: Shift+Enter は改行(既定動作のまま)。候補が開いておれば Shift 無しの Enter は候補の確定。
          if (e.shiftKey) return;
          e.preventDefault();
          if (open) { const cur = dd.querySelector('[data-mention-idx][data-active="1"]') || dd.querySelector('[data-mention-idx]'); if (cur) { cur.click(); return; } }
          window._drawerSendMessage();
        }
      });
      inp.addEventListener('input', () => _drawerAutoResize(inp));
    }
    return wrap;
  }

  // ===== cmd_326c/cmd_348: ドロワー入力欄の @メンション候補 =====
  // cmd_348: task thread では『そのタスクの案件にアサインされた人全員』(/api/bff/dm/threads/{id}/mention_candidates)。
  // 案件が引けぬ thread(scoped=false)や取得失敗は従来どおり Calendar 全ユーザ(/api/bff/users)へ戻す。件数の上限は設けず、一覧は内側スクロール。
  let _drawerMentionUsers = null;
  let _drawerMentionThread = null;
  function _mapMentionUsers(users) {
    return users.map(u => ({ name: u.name || u.email || ('user_' + u.id), email: u.email || '' }));
  }
  async function _getDrawerMentionUsers() {
    const tid = window._drawerCurrentThread;
    if (_drawerMentionUsers && _drawerMentionThread === tid) return _drawerMentionUsers;
    try {
      if (tid) {
        const rs = await fetch('/api/bff/dm/threads/' + encodeURIComponent(tid) + '/mention_candidates', { credentials: 'include' });
        if (rs.ok) {
          const d = await rs.json();
          if (d && d.scoped && Array.isArray(d.users) && d.users.length) {
            _drawerMentionUsers = _mapMentionUsers(d.users);
            _drawerMentionThread = tid;
            return _drawerMentionUsers;
          }
        }
      }
      const r = await fetch('/api/bff/users', { credentials: 'include' });
      if (!r.ok) throw new Error('HTTP ' + r.status);
      const users = await r.json();
      _drawerMentionUsers = _mapMentionUsers(users);
      _drawerMentionThread = tid;
    } catch (e) {
      return [];  // 失敗は保持しない(次の入力で再取得)
    }
    return _drawerMentionUsers;
  }
  function _drawerAutoResize(inp) {
    inp.style.height = 'auto';
    const lh = parseFloat(getComputedStyle(inp).lineHeight) || 20;
    const maxH = lh * 5 + 20;
    inp.style.height = Math.min(inp.scrollHeight, maxH) + 'px';
    inp.style.overflowY = inp.scrollHeight > maxH ? 'auto' : 'hidden';
  }
  function _drawerMentionMove(dd, dir) {
    const items = Array.from(dd.querySelectorAll('[data-mention-idx]'));
    if (!items.length) return;
    let i = items.findIndex(n => n.getAttribute('data-active') === '1');
    i = i < 0 ? (dir > 0 ? 0 : items.length - 1) : (i + dir + items.length) % items.length;
    items.forEach((n, k) => {
      const on = k === i;
      n.setAttribute('data-active', on ? '1' : '0');
      n.style.backgroundColor = on ? '#e0e7ff' : 'white';
    });
    items[i].scrollIntoView({ block: 'nearest' });
  }
  async function _drawerMentionInput(ev) {
    const inp = ev.target;
    const dd = document.getElementById('score-drawer-mention-dropdown');
    if (!dd) return;
    const text = inp.value.substring(0, inp.selectionStart);
    const lastAt = text.lastIndexOf('@');
    if (lastAt < 0 || /\s/.test(text.substring(lastAt + 1))) { dd.style.display = 'none'; return; }
    const query = text.substring(lastAt + 1).toLowerCase();
    const users = await _getDrawerMentionUsers();
    const cands = users.filter(u => u.name.toLowerCase().includes(query) || u.email.toLowerCase().includes(query));
    if (cands.length === 0) { dd.style.display = 'none'; return; }
    // 候補の地は常に白、文字色は inline の濃色で固定(暗色テーマの上書きで白地白文字になるのを防ぐ)
    dd.innerHTML = cands.map((u, i) =>
      `<div data-mention-idx="${i}" style="padding:8px 12px;cursor:pointer;font-size:13px;background-color:white;"><span style="font-weight:bold;color:#0f172a;" translate="no">${_esc(u.name)}</span>${u.email ? ` <span style="font-size:10px;color:#64748b;" translate="no">${_esc(u.email)}</span>` : ''}</div>`
    ).join('');
    dd.querySelectorAll('[data-mention-idx]').forEach(el => {
      el.addEventListener('mousedown', e => e.preventDefault());  // 欄の focus を失わぬ
      el.addEventListener('click', () => {
        const name = cands[parseInt(el.dataset.mentionIdx, 10)].name;
        const cur = inp.selectionStart;
        const at = inp.value.lastIndexOf('@', cur - 1);
        if (at < 0) return;
        inp.value = inp.value.substring(0, at) + '@' + name + ' ' + inp.value.substring(cur);
        const pos = at + name.length + 2;
        inp.focus();
        inp.setSelectionRange(pos, pos);
        dd.style.display = 'none';
        _drawerAutoResize(inp);
      });
    });
    dd.style.display = 'block';
  }

  window._openThreadDrawer = async function(threadId) {
    _ensureDrawer();
    document.getElementById('score-thread-drawer').style.display = 'block';
    document.getElementById('score-drawer-title').textContent = 'thread ' + threadId + ' を読込中...';
    document.getElementById('score-drawer-meta').textContent = '';
    document.getElementById('score-drawer-messages').innerHTML = '<p style="text-align:center;color:#94a3b8;font-size:12px;margin-top:24px;">📥 読込中...</p>';
    document.getElementById('score-drawer-fullview').href = '/messages?thread=' + threadId;
    window._drawerCurrentThread = threadId;
    window._drawerThreadTitle = '';
    { const _dd = document.getElementById('score-drawer-mention-dropdown'); if (_dd) _dd.style.display = 'none'; }
    const sb = document.getElementById('score-drawer-shared-banner');
    sb.textContent = ''; sb.style.display = 'none';
    try {
      // thread meta (participants)
      const metaResp = await fetch('/api/bff/dm/threads_meta', { credentials: 'include' });
      let participants = [];
      let lastMsg = '';
      if (metaResp.ok) {
        const metaData = await metaResp.json();
        const t = (metaData.threads || []).find(x => String(x.thread_id) === String(threadId));
        // cmd_391: 表題が台帳にあれば『thread 番号』ではなくその表題をドロワーの見出しにする
        window._drawerThreadTitle = (t && t.title) ? String(t.title) : '';
        if (t) {
          // cmd_326e: 共用thread(複数taskが同じthreadを使う)なら注記。共用でなければ隠す。
          const sh = t.shared_task_ids || [];
          if (sh.length > 1) {
            sb.textContent = '⚠ このthreadは複数のタスク(' + sh.map(x => 'task' + x).join(', ') + ')で共用されています。他タスクの会話も含まれます。';
            sb.style.display = 'block';
          }
        }
      }
      // messages 全件
      const resp = await fetch('/api/bff/dm/threads/' + threadId + '/messages', { credentials: 'include' });
      if (resp.ok) {
        const messages = await resp.json() || [];
        const myCuid = parseInt(document.body.dataset.myCuid || '0', 10);
        const senders = new Set();
        messages.forEach(m => { if (m.sender_id != null) senders.add(parseInt(m.sender_id, 10)); });
        document.getElementById('score-drawer-title').textContent = window._drawerThreadTitle || ('thread ' + threadId);
        document.getElementById('score-drawer-meta').textContent = `${messages.length} 件 · 参加 ${senders.size} 名`;
        const area = document.getElementById('score-drawer-messages');
        area.innerHTML = messages.map(m => {
          const isMe = (m.sender_id != null) && (parseInt(m.sender_id, 10) === myCuid);
          const time = (m.created_at || '').slice(11, 16);
          const date = (m.created_at || '').slice(0, 10);
          return `
            <div style="display:flex;${isMe ? 'justify-content:flex-end' : 'justify-content:flex-start'};">
              <div style="max-width:85%;">
                <p style="font-size:10px;color:#94a3b8;margin:0 0 4px;${isMe ? 'text-align:right' : ''}">uid ${m.sender_id} · ${_esc(date)} ${_esc(time)}</p>
                <div style="background:${isMe ? '#eef2ff' : 'white'};border:1px solid ${isMe ? '#c7d2fe' : '#e2e8f0'};border-radius:12px;${isMe ? 'border-bottom-right-radius:4px' : 'border-bottom-left-radius:4px'};padding:10px 14px;font-size:13px;color:#334155;white-space:pre-wrap;">${_renderDrawerBody(m.body || '')}</div>
              </div>
            </div>`;
        }).join('') || '<p style="text-align:center;color:#94a3b8;">(まだメッセージなし)</p>';
        area.scrollTop = area.scrollHeight;
        // 既読 mark
        fetch('/api/bff/dm/threads/' + threadId + '/read', { method: 'POST', credentials: 'include' }).catch(() => {});
        try { window.dispatchEvent(new CustomEvent('score:dm-read-updated')); } catch(e) {}
      } else {
        // cmd_391: status だけでなく Score が返す detail(原因の理由)も表示する
        let _why = '';
        try { const _j = await resp.json(); if (_j && typeof _j.detail === 'string') _why = _j.detail; } catch (_e) {}
        document.getElementById('score-drawer-messages').innerHTML = '<p style="text-align:center;color:#dc2626;">取得失敗 HTTP ' + resp.status + (_why ? ': ' + _esc(_why) : '') + '</p>';
      }
    } catch (e) {
      document.getElementById('score-drawer-messages').innerHTML = '<p style="text-align:center;color:#dc2626;">例外: ' + _esc(e.message) + '</p>';
    }
  };

  window._closeThreadDrawer = function() {
    if (_drawerEl) _drawerEl.style.display = 'none';
  };

  window._drawerSendMessage = async function() {
    const inp = document.getElementById('score-drawer-input');
    if (!inp || !window._drawerCurrentThread) return;
    const text = inp.value.trim();
    if (!text) return;
    try {
      const resp = await fetch('/api/bff/dm', {
        method: 'POST', credentials: 'include',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ thread_id: window._drawerCurrentThread, body: text })
      });
      if (resp.ok) {
        inp.value = '';
        inp.style.height = 'auto';
        // 再 fetch でリスト更新
        window._openThreadDrawer(window._drawerCurrentThread);
      }
    } catch(e) {}
  };

  function _renderDrawerBody(text) {
    const esc = _esc(text);
    const lines = esc.split('\n');
    const urls = [];
    const remaining = [];
    for (const ln of lines) {
      const m = ln.match(/^(https?:\/\/[^\s<]+|\/[\w/?=&%.\-]+)$/);
      if (m) urls.push(m[1]); else remaining.push(ln);
    }
    let html = remaining.join('\n');
    if (urls.length) {
      html += '\n\n' + urls.map(u => `<a href="${u}" target="_blank" rel="noopener" style="display:inline-block;margin-top:8px;background:#10b981;color:white;font-weight:bold;padding:6px 14px;border-radius:10px;text-decoration:none;font-size:11px;">▶ 開く</a>`).join(' ');
    }
    return html;
  }

  // 殿御命 2026-06-05: /messages?thread=N link を event delegation で intercept
  // (現在 page が /messages でなければ drawer open)
  if (!location.pathname.startsWith('/messages')) {
    console.log('[score-notif] thread drawer event delegation 登録 (path=' + location.pathname + ')');
    document.addEventListener('click', (ev) => {
      // selector を緩く: thread= param 含む全 link 対象
      const a = ev.target.closest('a[href*="thread="]');
      if (!a) return;
      // cmd_090navfix_b: QC/Review 受信依頼カード(data-qc-direct)はドロワー横取り対象外
      // (qc_url抽出失敗時のfallbackは実際に /messages?thread= へ遷移させる必要があるため)
      if (a.hasAttribute('data-qc-direct')) {
        console.log('[score-notif] data-qc-direct link, skipping drawer intercept:', a.href);
        return;
      }
      console.log('[score-notif] thread link click detected:', a.href);
      let tid = null;
      try {
        const url = new URL(a.href, location.origin);
        tid = url.searchParams.get('thread');
      } catch(e) {
        // fallback: href 文字列 parse
        const m = (a.getAttribute('href') || '').match(/thread=([^&]+)/);
        if (m) tid = m[1];
      }
      if (tid && /^\d+$/.test(tid)) {
        ev.preventDefault();
        ev.stopPropagation();
        console.log('[score-notif] opening drawer for thread=' + tid);
        window._openThreadDrawer(tid);
      } else {
        console.log('[score-notif] thread id not numeric, fall through:', tid);
      }
    }, true);  // capture phase で interception
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') window._closeThreadDrawer(); });
  } else {
    console.log('[score-notif] thread drawer skipped (path=/messages)');
  }

  // ===== 起動 =====
  function _init(){
    _showOnboardBanner();
    _silentResub();
    _connectSSE();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _init);
  else _init();
  _log('notif-client loaded · origin=' + location.origin);
})();
