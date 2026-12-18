/* WorkNote 共通スクリプト：API呼び出し・画像処理・未送信ボックス（IndexedDB）・PWA */
(function () {
  const WN = window.WN = window.WN || {base: ''};

  WN.csrf = function () {
    const m = document.querySelector('meta[name="csrf-token"]');
    return m ? m.content : '';
  };
  // キャッシュ済みページ（オフライン）からの送信ではトークンが古い可能性があるので取り直す
  WN.freshCsrf = async function () {
    try {
      const r = await fetch(WN.base + '/api/csrf', {credentials: 'same-origin', cache: 'no-store'});
      if (r.ok) {
        const b = await r.json();
        if (WN.offlineKey && b.offlineKey === WN.offlineKey) return b.csrf;
      }
    } catch (e) {}
    return WN.csrf();
  };
  WN.api = async function (path, body, raw) {
    let token = WN.csrf();
    const send = (tok) => fetch(WN.base + path, {
      method: 'POST', credentials: 'same-origin',
      headers: {'Content-Type': 'application/json', 'X-CSRF-Token': tok},
      body: JSON.stringify(body || {}),
    });
    let res = await send(token);
    if (res.status === 403) { token = await WN.freshCsrf(); res = await send(token); }
    if (res.status === 401) throw new Error('ログインが切れています。再度ログインしてください。');
    return raw ? res : res.json();
  };

  // ------------------------------------------------------------ 表示テーマ・ログアウト・放置時の自動ログアウト
  WN.toggleTheme = function () {
    const cur = document.documentElement.getAttribute('data-bs-theme');
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-bs-theme', next);
    try { localStorage.setItem('wn-theme', next); } catch (e) {}
  };
  WN.beforeLogout = function () {
    try {
      if (navigator.serviceWorker && navigator.serviceWorker.controller) navigator.serviceWorker.controller.postMessage({type: 'logout'});
      localStorage.removeItem('wn-precache-at');
    } catch (e) {}
  };
  if (WN.user && WN.idle > 0) {
    let last = Date.now();
    ['click', 'keydown', 'touchstart', 'scroll'].forEach(ev => addEventListener(ev, () => { last = Date.now(); }, {passive: true}));
    setInterval(() => {
      if (Date.now() - last > WN.idle * 60000) { WN.beforeLogout(); location.href = WN.base + '/logout?idle=1'; }
    }, 30000);
  }

  // ------------------------------------------------------------ タイムライン（既読・リアクション）
  WN.markRead = async function (id, el) {
    try { await WN.api(`/api/reports/${id}/read`, {}); } catch (e) { return; }
    const card = document.getElementById('r' + id);
    if (card) card.classList.remove('unread');
    if (el) el.remove();
  };
  WN.react = async function (id, emoji, el) {
    try {
      const b = await WN.api(`/api/reports/${id}/react`, {reaction: emoji});
      if (!b.ok) return;
      el.classList.toggle('on', b.on);
      el.querySelector('span').textContent = b.count || '';
      const card = document.getElementById('r' + id);
      if (card) card.classList.remove('unread');
    } catch (e) {}
  };

  // ------------------------------------------------------------ 画像
  window.WNImage = {
    readAsDataURL(file) {
      return new Promise((ok, ng) => { const r = new FileReader(); r.onload = () => ok(r.result); r.onerror = ng; r.readAsDataURL(file); });
    },
    // 端末側で縮小。canvas に描き直すので Exif（位置情報など）は付かない
    async resize(file, max) {
      max = max || 1600;
      const url = URL.createObjectURL(file);
      try {
        const img = await new Promise((ok, ng) => { const i = new Image(); i.onload = () => ok(i); i.onerror = ng; i.src = url; });
        const r = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));
        const c = document.createElement('canvas');
        c.width = Math.round(img.naturalWidth * r); c.height = Math.round(img.naturalHeight * r);
        c.getContext('2d').drawImage(img, 0, 0, c.width, c.height);
        return c.toDataURL('image/jpeg', 0.82);
      } catch (e) {
        return this.readAsDataURL(file);   // HEIC などブラウザで描けない形式はそのまま（サーバ側で処理）
      } finally { URL.revokeObjectURL(url); }
    },
    // 指・ペン・マウスで線を描く（署名・写真への書き込み）
    bindDraw(canvas, styleFn, onEnd) {
      const ctx = canvas.getContext('2d');
      let drawing = false, last = null;
      const pos = e => {
        const r = canvas.getBoundingClientRect();
        return {x: (e.clientX - r.left) * canvas.width / r.width, y: (e.clientY - r.top) * canvas.height / r.height};
      };
      canvas.onpointerdown = e => { drawing = true; last = pos(e); canvas.setPointerCapture(e.pointerId); e.preventDefault(); };
      canvas.onpointermove = e => {
        if (!drawing) return;
        const p = pos(e), s = styleFn() || {};
        const scale = canvas.width / canvas.getBoundingClientRect().width;
        ctx.strokeStyle = s.color || '#e63946';
        ctx.lineWidth = (s.width || 4) * scale;
        ctx.lineCap = 'round'; ctx.lineJoin = 'round';
        ctx.beginPath(); ctx.moveTo(last.x, last.y); ctx.lineTo(p.x, p.y); ctx.stroke();
        last = p; e.preventDefault();
      };
      canvas.onpointerup = canvas.onpointercancel = () => { if (drawing) { drawing = false; onEnd && onEnd(); } };
    },
  };

  // ------------------------------------------------------------ 未送信ボックス（IndexedDB）
  const DB = 'worknote-' + WN.offlineKey, STORE = 'outbox';
  function idb() {
    return new Promise((ok, ng) => {
      const req = indexedDB.open(DB, 1);
      req.onupgradeneeded = () => req.result.createObjectStore(STORE, {keyPath: 'uuid'});
      req.onsuccess = () => ok(req.result);
      req.onerror = () => ng(req.error);
    });
  }
  async function tx(mode, fn) {
    const db = await idb();
    return new Promise((ok, ng) => {
      const t = db.transaction(STORE, mode);
      const r = fn(t.objectStore(STORE));
      t.oncomplete = () => ok(r && r.result);
      t.onerror = () => ng(t.error);
    });
  }
  window.WNOutbox = {
    add(item) {
      if (!WN.offlineKey) throw new Error('この端末ではオフライン保存できません');
      return tx('readwrite', s => s.put(JSON.parse(JSON.stringify(item))));
    },
    all() { return WN.offlineKey ? tx('readonly', s => s.getAll()) : Promise.resolve([]); },
    remove(uuid) { return tx('readwrite', s => s.delete(uuid)); },
    async count() { try { return (await this.all()).length; } catch (e) { return 0; } },
    async sendOne(item, forceDraft) {
      const p = item.payload;
      if (forceDraft) p.action = 'draft';
      // 写真を先に送って、仮IDを本IDに置き換える
      for (const [tmp, a] of Object.entries(item.attachments || {})) {
        const r = await WN.api('/api/attachments', {dataurl: a.dataurl, filename: a.name, kind: a.kind, field_key: a.field_key, caption: a.caption, customer_visible: a.customer_visible});
        if (!r.ok) throw new Error(r.error || '写真を送信できませんでした');
        for (const k in p.data) {
          const v = p.data[k];
          if (Array.isArray(v)) p.data[k] = v.map(x => x === tmp ? r.uuid : x);
          else if (v === tmp) p.data[k] = r.uuid;
        }
        delete item.attachments[tmp];
        await this.add(item);   // 途中で切れても二重送信しない
      }
      const res = await WN.api('/api/reports', p, true);
      const b = await res.json();
      if (res.status === 422) { item.error = b.error + '：' + Object.keys(b.errors || {}).join(', '); await this.add(item); return {ok: false, error: item.error}; }
      if (!b.ok) { item.error = b.error; await this.add(item); return {ok: false, error: b.error}; }
      await this.remove(item.uuid);
      return {ok: true, id: b.id, url: b.url};
    },
    async syncAll() {
      if (!WN.offlineKey || !navigator.onLine || this._busy) return;
      this._busy = true;
      let sent = 0;
      try {
        for (const it of await this.all()) {
          if (it.error) continue;
          try { const r = await this.sendOne(it); if (r.ok) sent++; } catch (e) { break; }
        }
      } finally { this._busy = false; }
      if (sent) WN.toast(`端末に保存していた報告を${sent}件送信しました`);
      WN.refreshOutbox();
    },
  };

  WN.refreshOutbox = async function () {
    const n = await WNOutbox.count();
    const link = document.getElementById('outbox-link'), cnt = document.getElementById('outbox-count');
    if (link) { link.style.display = n ? '' : 'none'; cnt.textContent = n; }
  };

  WN.toast = function (msg) {
    const el = document.createElement('div');
    el.className = 'alert alert-success position-fixed shadow';
    el.style.cssText = 'left:50%;transform:translateX(-50%);bottom:80px;z-index:3000;max-width:90%';
    el.textContent = msg;
    document.body.appendChild(el);
    setTimeout(() => el.remove(), 4000);
  };

  // ------------------------------------------------------------ オンライン状態・PWA
  function netState() { document.body.classList.toggle('is-offline', !navigator.onLine); }
  window.addEventListener('online', () => { netState(); WNOutbox.syncAll(); });
  window.addEventListener('offline', netState);

  document.addEventListener('DOMContentLoaded', () => {
    netState();
    WN.refreshOutbox();
    WNOutbox.syncAll();
    // 作業タイマーの経過表示
    document.querySelectorAll('[data-elapsed]').forEach(el => {
      const st = new Date(el.dataset.elapsed);
      const tick = () => { const m = Math.floor((Date.now() - st) / 60000); el.textContent = `${Math.floor(m / 60)}時間${String(m % 60).padStart(2, '0')}分`; };
      tick(); setInterval(tick, 30000);
    });
    // 確認ダイアログ
    document.querySelectorAll('form[data-confirm]').forEach(f => f.addEventListener('submit', e => { if (!confirm(f.dataset.confirm)) e.preventDefault(); }));
  });

  if ('serviceWorker' in navigator && (location.protocol === 'https:' || location.hostname === 'localhost' || location.hostname === '127.0.0.1')) {
    navigator.serviceWorker.register(WN.base + '/sw.js', {scope: WN.base + '/'}).then(async reg => {
      if (!WN.offlineKey) {
        if (navigator.onLine) WN.beforeLogout();
        return;
      }
      // ログイン中ならオフライン用ページを先読み
      try {
        const last = localStorage.getItem('wn-precache-at');
        if (last && last.startsWith(WN.offlineKey + ':') && Date.now() - Number(last.split(':')[1]) < 6 * 3600 * 1000) return;
        const r = await fetch(WN.base + '/api/offline-manifest', {credentials: 'same-origin'});
        if (!r.ok) return;
        const m = await r.json();
        if (m.offlineKey !== WN.offlineKey) return;
        const sw = (await navigator.serviceWorker.ready).active;
        if (sw) { sw.postMessage({type: 'precache', urls: m.urls}); localStorage.setItem('wn-precache-at', WN.offlineKey + ':' + Date.now()); }
      } catch (e) {}
    }).catch(() => {});
  }
})();
