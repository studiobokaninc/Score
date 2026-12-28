// cmd_473: 動画プレイヤーの ←/→ は 1 コマ戻し / 送り(ブラウザ標準の数秒飛ばしは止める)。
//
// 1 コマの長さは動画そのものから測る(画面側に fps の値は無い)。requestVideoFrameCallback の
// mediaTime は各コマの表示時刻ゆえ、23.976 等の小数 fps もそのまま出る。測れぬ時は 24fps。
// 動画は別オリジン(Calendar)から来る事があるため、ファイルを fetch して読む方式は採らぬ。
(function () {
  'use strict';
  var DEFAULT_DUR = 1 / 24;
  var SAMPLES = 3;                // 測定に使うコマ間隔の数
  var PROBE_STEP = 1 / 130;       // 120fps でも 1 コマを飛び越さぬ刻み
  var PROBE_MAX_SEEKS = 90;
  var PROBE_TIMEOUT_MS = 5000;
  var PROBE_FRAME_WAIT_MS = 150;  // シーク後にコマの知らせを待つ長さ。短いと 59.94fps でコマを取りこぼす
  var PROBE_END_WAIT_MS = 10000;  // 末尾のコマの知らせを待つ長さ(打鍵は待たせぬ)
  var clock = new Map();      // src -> Promise<{dur, offset}>
  var shown = new WeakMap();  // video -> 今映っているコマの mediaTime
  var waiting = new WeakMap();// video -> 測定中に押された分
  var watched = new WeakSet();
  var hasRVFC = 'requestVideoFrameCallback' in HTMLVideoElement.prototype;

  function watch(v) {
    if (!hasRVFC || watched.has(v)) return;
    watched.add(v);
    var tick = function (_now, meta) {
      shown.set(v, meta.mediaTime);
      v.requestVideoFrameCallback(tick);
    };
    v.requestVideoFrameCallback(tick);
  }
  // media イベントは泡立たぬため capture で拾う(後から差し込まれた <video> にも掛かる)
  ['loadstart', 'loadedmetadata', 'play'].forEach(function (type) {
    document.addEventListener(type, function (e) {
      if (e.target instanceof HTMLVideoElement && !e.target.hasAttribute('data-frame-probe')) watch(e.target);
    }, true);
  });
  // 画面に出ているプレイヤーは読めた時点で測っておく(初めの 1 打を待たせぬ)
  function prewarm(v) {
    if (isPlayer(v) && onScreen(v)) clockFor(v);
  }
  document.addEventListener('loadeddata', function (e) {
    if (e.target instanceof HTMLVideoElement) prewarm(e.target);
  }, true);
  document.addEventListener('emptied', function (e) { shown.delete(e.target); }, true);

  // 見えぬ複製を細かくシークし、映ったコマの表示時刻の差から 1 コマの長さを求める
  // (本体の再生位置・イベントには触れぬ。再生して測るとコマの間引きで倍の長さになる)
  function measure(src) {
    return new Promise(function (resolve) {
      var fallback = { dur: DEFAULT_DUR, offset: 0, measured: false };
      if (!hasRVFC || !src) return resolve(fallback);
      var p = document.createElement('video');
      p.setAttribute('data-frame-probe', '');
      p.setAttribute('aria-hidden', 'true');
      p.tabIndex = -1;
      p.muted = true;
      p.playsInline = true;
      p.preload = 'auto';
      p.style.cssText = 'position:fixed;left:0;bottom:0;width:2px;height:2px;opacity:0.01;pointer-events:none;';
      var times = [], finished = false, k = 0, wait = null, clockValue = null, seekingEnd = false;
      var timer = setTimeout(finish, PROBE_TIMEOUT_MS);
      function finish() {
        if (finished) return;
        finished = true;
        clearTimeout(timer);
        clearTimeout(wait);
        p.removeAttribute('src');
        p.load();
        p.remove();
        deliver();
      }
      // 1 コマの長さは末尾の測定を待たずに返す。末尾は分かり次第 clockValue.end へ足す
      function deliver() {
        if (clockValue) return;
        clearTimeout(timer);
        if (times.length < 2) return resolve(clockValue = fallback);
        var min = Infinity;
        for (var i = 1; i < times.length; i++) min = Math.min(min, times[i] - times[i - 1]);
        // 端から端までをコマ数で割り、丸め誤差を均す
        var span = times[times.length - 1] - times[0];
        var dur = span / Math.round(span / min);
        var offset = times[0] - Math.floor(times[0] / dur + 1e-3) * dur;
        resolve(clockValue = { dur: dur, offset: Math.max(0, offset), measured: true });
      }
      function next() {
        var t = ++k * PROBE_STEP;
        if (finished) return;
        if (times.length > SAMPLES || k > PROBE_MAX_SEEKS || (p.duration > 0 && t >= p.duration)) return seekEnd();
        var done = false;
        function advance() {
          if (done) return;
          done = true;
          clearTimeout(wait);
          next();
        }
        p.requestVideoFrameCallback(function (_now, meta) {
          if (!times.length || meta.mediaTime > times[times.length - 1] + 0.001) times.push(meta.mediaTime);
          advance();
        });
        // 同じコマに留まるシークは知らせが来ぬ事がある
        p.addEventListener('seeked', function () { if (!done) wait = setTimeout(advance, PROBE_FRAME_WAIT_MS); }, { once: true });
        p.currentTime = t;
      }
      // 映像の最後のコマの表示時刻。音声が映像より長い動画では duration が映像の終わりではない
      function seekEnd() {
        if (seekingEnd) return;
        seekingEnd = true;
        if (times.length < 2 || !(p.duration > 0) || !isFinite(p.duration)) return finish();
        var seen = times[times.length - 1];
        deliver();
        p.requestVideoFrameCallback(function onEnd(_now, meta) {
          if (finished) return;
          // 刻みの途中の遅れた知らせは末尾とせぬ
          if (meta.mediaTime <= seen + 0.001 || p.seeking) return void p.requestVideoFrameCallback(onEnd);
          clockValue.end = meta.mediaTime;
          finish();
        });
        wait = setTimeout(finish, PROBE_END_WAIT_MS);
        p.currentTime = p.duration - 0.001;
      }
      p.addEventListener('loadeddata', next, { once: true });
      p.addEventListener('error', finish);
      p.src = src;
      document.body.appendChild(p);
    });
  }

  function clockFor(v) {
    var src = v.currentSrc || v.src;
    if (!clock.has(src)) {
      // 測れなんだ時も既定値を覚える(遅い回線で押す度に測り直して数秒待たせぬ)
      clock.set(src, measure(src));
    }
    return clock.get(src);
  }

  // 最後のコマの番号(0 始まり)。末尾を測れていればそれを、まだなら長さから出す
  function lastFrame(v, c) {
    return Math.max(0, c.end !== undefined
      ? Math.round((c.end - c.offset) / c.dur)
      : Math.round((v.duration - c.offset) / c.dur) - 1);
  }
  // 今映っているコマの番号
  function frameAt(v, c) {
    var t = v.currentTime;
    var m = shown.get(v);
    // 映っているコマが現在位置と合う時はそれを基準に(再生を止めた直後のずれを避ける)
    var n = (m !== undefined && t - m > -0.001 && t - m < c.dur * 1.4)
      ? Math.round((m - c.offset) / c.dur)
      : Math.floor((t - c.offset) / c.dur + 1e-3);
    // 映像の終わりより後ろ(音声だけの区間)は最後のコマ
    return Math.max(0, Math.min(n, lastFrame(v, c)));
  }
  function seekToFrame(v, c, n) {
    shown.delete(v);
    // コマの中央へ合わせる(境目ちょうどは丸めで隣のコマが出る)
    v.currentTime = Math.min(c.offset + (n + 0.5) * c.dur, v.duration - 0.0005);
  }

  function seekFrames(v, c, delta) {
    if (!delta || !(v.duration > 0) || !isFinite(v.duration)) return;
    var now = frameAt(v, c);
    var next = Math.min(lastFrame(v, c), Math.max(0, now + delta));
    if (next === now) return;  // 両端で止まる
    seekToFrame(v, c, next);
  }

  function step(v, delta, repeat) {
    watch(v);
    if (!v.paused) v.pause();
    if (repeat && (v.seeking || waiting.has(v))) return;  // 押しっぱなしは描けた分だけ進める
    if (waiting.has(v)) { waiting.set(v, waiting.get(v) + delta); return; }
    waiting.set(v, delta);
    var src = v.currentSrc || v.src;
    clockFor(v).then(function (c) {
      var n = waiting.get(v);
      waiting.delete(v);
      // 測定の間に描き始められた時は動かさぬ
      if ((v.currentSrc || v.src) === src && !v.dataset.unsavedPaint) seekFrames(v, c, n);
    });
  }

  function onScreen(v) {
    if (!v.getClientRects().length) return false;
    var r = v.getBoundingClientRect();
    return r.width > 0 && r.bottom > 0 && r.top < window.innerHeight;
  }
  function isPlayer(v) {  // サムネイル用(操作部なし)は対象外。#qc-video はリテイク入力の本体
    return !v.hasAttribute('data-frame-probe') && (v.controls || v.id === 'qc-video') && v.readyState >= 1;
  }
  function targets() {
    var a = document.activeElement;
    if (a instanceof HTMLVideoElement && isPlayer(a)) return [a];
    var vs = Array.prototype.filter.call(document.querySelectorAll('video'), function (v) {
      return isPlayer(v) && onScreen(v);
    });
    if (!vs.length) return [];
    // QC の比較表示は、同期の再生バーと同じく左右を一緒に送る
    var pair = vs.filter(function (v) { return v.closest('#compare-mode'); });
    return pair.length ? pair : [vs[0]];
  }

  // 左右キーを自分で使う欄。#sync-timeline は QC 比較の再生バーゆえ 1 コマ送りに含める
  function ownsArrows(el) {
    if (!el || el === document.body) return false;
    if (el.isContentEditable) return true;
    if (el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.tagName === 'AUDIO') return true;
    if (el.tagName === 'INPUT') {
      if (el.id === 'sync-timeline') return false;
      return ['checkbox', 'button', 'submit', 'reset', 'file', 'color'].indexOf(el.type) < 0;
    }
    return !!(el.closest && el.closest('[role="textbox"],[role="listbox"],[role="slider"],[role="tablist"],[role="menu"]'));
  }

  window.addEventListener('keydown', function (e) {
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    if (e.ctrlKey || e.altKey || e.shiftKey || e.metaKey) return;
    if (e.isComposing || e.keyCode === 229 || e.defaultPrevented) return;
    if (ownsArrows(document.activeElement)) return;
    var vs = targets();
    if (!vs.length) return;
    // 未保存の描き込みが在る動画は動かさぬ(位置が動くと描き込みが消える)
    if (vs.some(function (v) { return v.dataset.unsavedPaint; })) return;
    e.preventDefault();
    e.stopPropagation();  // 操作部に焦点がある時の標準の数秒飛ばしと二重にしない
    var delta = e.key === 'ArrowRight' ? 1 : -1;
    vs.forEach(function (v) { step(v, delta, e.repeat); });
  }, true);

  // cmd_480: リテイク発行画面のタイムラインが同じ数え方を使う
  window.ScoreFrame = {
    clockFor: function (v) { watch(v); return clockFor(v); },
    frameAt: frameAt,
    lastFrame: lastFrame,
    seekTo: seekToFrame
  };

  Array.prototype.forEach.call(document.querySelectorAll('video'), function (v) {
    watch(v);
    if (v.readyState >= 2) prewarm(v);
  });
})();
