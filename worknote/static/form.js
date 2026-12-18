/* 報告入力フォーム（Alpine.js コンポーネント）
 * - 入力途中は端末に自動保存（誤って閉じても復元）
 * - 写真は端末側で縮小し（Exifも消える）、オンラインなら即アップロード
 * - 通信できないときは端末内の「未送信ボックス」に入れて、通信回復時に自動送信
 */
function reportForm(cfg) {
  if (!cfg.uuid) cfg.uuid = (crypto.randomUUID ? crypto.randomUUID().replace(/-/g, '') : Date.now().toString(36) + Math.random().toString(36).slice(2));
  const fieldsByKey = {};
  const uploads = new Map();
  const sigEls = {};   // 署名キャンバス（DOMはリアクティブにしない）
  cfg.fields.forEach(f => fieldsByKey[f.key] = f);
  return {
    d: cfg.data || {},
    atts: cfg.attachments || {},
    errors: {},
    saving: false,
    msg: '', msgKind: 'info',
    handover: cfg.handover || [],
    reason: '',
    patternName: '',
    restore: null,
    reportDate: cfg.reportDate,
    periodEnd: cfg.periodEnd || '',
    sig: {},
    anno: null,
    listening: null,
    autosaveKey: WN.offlineKey + (cfg.reportId ? `wn-edit-${cfg.reportId}` : `wn-new-${cfg.templateId}`),

    init() {
      for (const f of cfg.fields) {
        const k = f.key, v = this.d[k];
        if (f.type === 'duration' && (typeof v !== 'object' || v === null)) this.d[k] = {start: '', end: '', break: 0};
        if (f.type === 'checklist') {
          const cur = (typeof v === 'object' && v) ? v : {};
          const o = {};
          (f.items || []).forEach(it => o[it] = cur[it] && typeof cur[it] === 'object' ? cur[it] : {v: cur[it] || '', note: ''});
          this.d[k] = o;
        }
        if (['table', 'multiselect', 'photo', 'file'].includes(f.type) && !Array.isArray(v)) this.d[k] = v ? [v] : [];
        if (f.type === 'number' && v === null) this.d[k] = '';
        if (f.type === 'master' && v === null) this.d[k] = '';
      }
      for (const id in this.atts) {
        if (!this.atts[id].src) this.atts[id].src = WN.base + '/files/' + id;
      }
      if (!cfg.preview && WN.offlineKey) {
        try {
          const saved = JSON.parse(localStorage.getItem(this.autosaveKey) || 'null');
          if (saved && saved.at && (!cfg.updatedAt || saved.at > cfg.updatedAt) && JSON.stringify(saved.d) !== JSON.stringify(this.d)) {
            this.restore = saved;
          }
        } catch (e) {}
        let t = null;
        this.$watch('d', () => {
          clearTimeout(t);
          t = setTimeout(() => this.autosave(), 800);
        });
      }
      const pk = cfg.fields.find(f => f.type === 'master' && f.primary) || cfg.fields.find(f => f.type === 'master');
      this.primaryKey = pk ? pk.key : null;
    },

    autosave() {
      try {
        // 端末保存は写真を除く（容量対策）。未アップロード写真は未送信ボックス側で保持。
        localStorage.setItem(this.autosaveKey, JSON.stringify({at: new Date().toISOString(), d: this.d}));
      } catch (e) {}
    },
    doRestore() { Object.assign(this.d, this.restore.d); this.restore = null; },
    dropRestore() { localStorage.removeItem(this.autosaveKey); this.restore = null; },

    // ---------- 表示条件
    visible(key) {
      const f = fieldsByKey[key];
      const c = f && f.show_if;
      if (!c || !c.field) return true;
      if (!this.visible(c.field)) return false;
      const v = this.d[c.field];
      const op = c.op || 'eq';
      const empty = v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);
      if (op === 'filled') return !empty;
      if (op === 'empty') return empty;
      if (op === 'gt' || op === 'lt') {
        if (empty) return false;
        const a = parseFloat(v), b = parseFloat(c.value);
        if (isNaN(a) || isNaN(b)) return false;
        return op === 'gt' ? a > b : a < b;
      }
      let hit;
      if (Array.isArray(v)) hit = Array.isArray(c.value) ? v.some(x => c.value.includes(x)) : v.includes(c.value);
      else if (op === 'in' && Array.isArray(c.value)) hit = c.value.map(String).includes(String(v));
      else hit = String(v ?? '') === String(c.value ?? '');
      return op === 'ne' ? !hit : hit;
    },

    // ---------- 時間
    calc(v) {
      if (!v || !v.start || !v.end) return 0;
      const [sh, sm] = v.start.split(':').map(Number), [eh, em] = v.end.split(':').map(Number);
      let m = (eh * 60 + em) - (sh * 60 + sm);
      if (m < 0) m += 1440;
      return Math.max(0, m - (parseInt(v.break) || 0));
    },
    hm(m) { return m >= 60 ? `${Math.floor(m / 60)}時間${String(m % 60).padStart(2, '0')}分` : `${m}分`; },
    totalMinutes() {
      let t = 0;
      for (const f of cfg.fields) if (f.type === 'duration' && f.count_work !== false && this.visible(f.key)) t += this.calc(this.d[f.key]);
      return t;
    },
    nowHM() { const n = new Date(); return `${String(n.getHours()).padStart(2, '0')}:${String(n.getMinutes()).padStart(2, '0')}`; },
    setNow(key, part) { this.d[key][part] = this.nowHM(); },

    // ---------- 選択・チェック・表
    toggleMulti(key, opt) {
      const a = this.d[key];
      const i = a.indexOf(opt);
      i >= 0 ? a.splice(i, 1) : a.push(opt);
    },
    check(key, item, v) { this.d[key][item].v = this.d[key][item].v === v ? '' : v; },
    checkAll(key) { for (const it in this.d[key]) if (!this.d[key][it].v) this.d[key][it].v = 'ok'; },
    addRow(key) {
      const f = fieldsByKey[key], r = {};
      (f.columns || []).forEach(c => r[c.key] = '');
      this.d[key].push(r);
    },
    copyRow(key, i) { this.d[key].splice(i + 1, 0, Object.assign({}, this.d[key][i])); },
    delRow(key, i) { this.d[key].splice(i, 1); },
    addPhrase(key, text) {
      const cur = this.d[key] || '';
      if (fieldsByKey[key].type === 'text') this.d[key] = text;
      else this.d[key] = cur ? (cur.endsWith('\n') ? cur : cur + '\n') + text : text;
    },

    // ---------- 音声入力（ブラウザが対応していれば。未対応なら端末キーボードのマイクを案内）
    voiceSupported() { return !!(window.SpeechRecognition || window.webkitSpeechRecognition); },
    voice(key) {
      const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (!SR) { alert('この端末では、キーボードのマイクボタンから音声入力してください。'); return; }
      if (this.listening) { this.listening.stop(); return; }
      const rec = new SR();
      rec.lang = 'ja-JP'; rec.interimResults = false; rec.continuous = false;
      rec.onresult = e => { const t = Array.from(e.results).map(r => r[0].transcript).join(''); this.addPhrase(key, t); };
      rec.onend = () => { this.listening = null; };
      rec.onerror = () => { this.listening = null; };
      this.listening = rec; this.listeningKey = key;
      rec.start();
    },

    // ---------- 写真・添付
    async onPhotos(key, ev) {
      const files = Array.from(ev.target.files || []);
      ev.target.value = '';
      for (const file of files) {
        const dataurl = await WNImage.resize(file, cfg.photoMax);
        await this.addAtt(key, dataurl, file.name.replace(/\.\w+$/, '') + '.jpg', 'photo');
      }
    },
    async onFiles(key, ev) {
      const files = Array.from(ev.target.files || []);
      ev.target.value = '';
      for (const file of files) {
        if (file.size > cfg.uploadMax * 1024 * 1024) { alert(`${file.name} は大きすぎます（${cfg.uploadMax}MBまで）`); continue; }
        const dataurl = await WNImage.readAsDataURL(file);
        await this.addAtt(key, dataurl, file.name, 'file');
      }
    },
    async addAtt(key, dataurl, name, kind) {
      const tmp = 'p_' + Math.random().toString(36).slice(2, 10);
      this.atts[tmp] = {uuid: tmp, src: dataurl, dataurl, pending: true, kind, name, caption: '', customer_visible: true, field_key: key};
      if (kind === 'signature') this.d[key] = tmp; else this.d[key].push(tmp);
      if (navigator.onLine && !cfg.preview) {
        try { await this.uploadOne(tmp); } catch (e) { /* 送信時に再試行 */ }
      }
    },
    async uploadOne(tmp) {
      if (!uploads.has(tmp)) {
        uploads.set(tmp, this.sendAttachment(tmp).finally(() => uploads.delete(tmp)));
      }
      return uploads.get(tmp);
    },
    async sendAttachment(tmp) {
      const a = this.atts[tmp];
      const res = await WN.api('/api/attachments', {dataurl: a.dataurl, filename: a.name, kind: a.kind, field_key: a.field_key, caption: a.caption, customer_visible: a.customer_visible});
      if (!res.ok) throw new Error(res.error || 'upload failed');
      const real = res.uuid;
      this.atts[real] = Object.assign({}, a, {uuid: real, pending: false, dataurl: null, src: a.kind === 'file' ? '' : a.dataurl});
      delete this.atts[tmp];
      for (const f of cfg.fields) {
        const v = this.d[f.key];
        if (Array.isArray(v)) { const i = v.indexOf(tmp); if (i >= 0) v.splice(i, 1, real); }
        else if (v === tmp) this.d[f.key] = real;
      }
      if (a.caption || a.customer_visible === false) this.saveMeta(real);
      return real;
    },
    async uploadPending() {
      for (const id of Object.keys(this.atts)) if (this.atts[id]?.pending) await this.uploadOne(id);
    },
    removeAtt(key, id) {
      if (!confirm('削除しますか？')) return;
      if (Array.isArray(this.d[key])) this.d[key] = this.d[key].filter(x => x !== id);
      else this.d[key] = '';
    },
    saveMeta(id) {
      const a = this.atts[id];
      if (!a || a.pending || cfg.preview) return;
      WN.api(`/api/attachments/${id}/meta`, {caption: a.caption, customer_visible: a.customer_visible}).catch(() => {});
    },

    // ---------- 写真への書き込み（注釈）
    annotate(key, id) {
      const a = this.atts[id];
      const img = new Image();
      img.crossOrigin = 'anonymous';
      img.onload = () => {
        this.anno = {key, id, color: '#e63946', width: 6, history: []};
        this.$nextTick(() => {
          const c = this.$refs.annoCanvas;
          c.width = img.naturalWidth; c.height = img.naturalHeight;
          const ctx = c.getContext('2d');
          ctx.drawImage(img, 0, 0);
          this.anno.history.push(ctx.getImageData(0, 0, c.width, c.height));
          WNImage.bindDraw(c, () => this.anno, () => this.anno.history.push(ctx.getImageData(0, 0, c.width, c.height)));
        });
      };
      img.src = a.src;
    },
    annoUndo() {
      const c = this.$refs.annoCanvas, h = this.anno.history;
      if (h.length > 1) { h.pop(); c.getContext('2d').putImageData(h[h.length - 1], 0, 0); }
    },
    async annoSave() {
      const c = this.$refs.annoCanvas;
      const dataurl = c.toDataURL('image/jpeg', 0.88);
      const {key, id} = this.anno;
      const old = this.atts[id];
      const tmp = 'p_' + Math.random().toString(36).slice(2, 10);
      this.atts[tmp] = {uuid: tmp, src: dataurl, dataurl, pending: true, kind: 'photo', name: (old.name || 'photo') + '_注釈.jpg',
        caption: old.caption, customer_visible: old.customer_visible, field_key: key};
      const arr = this.d[key];
      arr.splice(arr.indexOf(id), 1, tmp);
      this.anno = null;
      if (navigator.onLine && !cfg.preview) { try { await this.uploadOne(tmp); } catch (e) {} }
    },

    // ---------- 署名
    sigInit(key, el) {
      sigEls[key] = el;
      const fit = () => { const r = el.getBoundingClientRect(); if (r.width) { el.width = r.width; el.height = r.height; } };
      fit();
      WNImage.bindDraw(el, () => ({color: '#111', width: 2.5}), () => { this.sig[key + '_dirty'] = true; });
    },
    sigClear(key) {
      const el = sigEls[key];
      if (el) el.getContext('2d').clearRect(0, 0, el.width, el.height);
      this.sig[key + '_dirty'] = false;
    },
    async sigDone(key) {
      if (!this.sig[key + '_dirty']) { alert('署名を書いてください'); return; }
      const el = sigEls[key];
      // 透明背景→白背景のPNG
      const c = document.createElement('canvas');
      c.width = el.width; c.height = el.height;
      const ctx = c.getContext('2d');
      ctx.fillStyle = '#fff'; ctx.fillRect(0, 0, c.width, c.height); ctx.drawImage(el, 0, 0);
      await this.addAtt(key, c.toDataURL('image/png'), 'signature.png', 'signature');
      this.sig[key + '_dirty'] = false;
    },
    sigRedo(key) { this.d[key] = ''; this.$nextTick(() => { const el = document.getElementById('sig-' + key); if (el) this.sigInit(key, el); }); },

    // ---------- 位置情報
    locate(key) {
      if (!navigator.geolocation) { alert('この端末では位置情報を取得できません'); return; }
      this.d[key] = {loading: true};
      navigator.geolocation.getCurrentPosition(
        p => { this.d[key] = {lat: p.coords.latitude, lng: p.coords.longitude, acc: Math.round(p.coords.accuracy)}; },
        e => { this.d[key] = null; alert('位置情報を取得できませんでした：' + e.message); },
        {enableHighAccuracy: true, timeout: 15000});
    },

    // ---------- マスタ選択 → 申し送り表示
    async masterChanged(key) {
      if (key !== this.primaryKey || !this.d[key] || !navigator.onLine) return;
      try {
        const r = await fetch(`${WN.base}/api/handover?master=${this.d[key]}`, {credentials: 'same-origin'});
        if (r.ok) this.handover = await r.json();
      } catch (e) {}
    },

    // ---------- 保存
    clientValidate(final) {
      const err = {};
      if (!final) return err;
      for (const f of cfg.fields) {
        if (!f.required || f.type === 'heading' || !this.visible(f.key)) continue;
        const v = this.d[f.key];
        let empty = v === undefined || v === null || v === '' || (Array.isArray(v) && !v.length);
        if (f.type === 'duration') empty = !v || !v.start;
        if (f.type === 'checklist') empty = !Object.values(v || {}).some(x => x.v);
        if (empty) err[f.key] = '必須項目です';
        if (f.type === 'duration' && v && v.start && !v.end) err[f.key] = '終了時刻を入力してください';
      }
      return err;
    },
    payload(action) {
      return {
        template_id: cfg.templateId, report_id: cfg.reportId || null, uuid: cfg.uuid, action,
        data: this.d, report_date: this.reportDate, period_end: this.periodEnd, reason: this.reason,
        save_pattern: this.patternName || null,
      };
    },
    async save(action) {
      if (cfg.preview) { alert('プレビューのため保存されません'); return; }
      const final = action === 'submit' || ['submitted', 'approved'].includes(cfg.status);
      this.errors = this.clientValidate(final);
      if (Object.keys(this.errors).length) { this.showErr('未入力の必須項目があります'); return; }
      if (cfg.needReason && !this.reason.trim()) { this.showErr('修正理由を入力してください'); return; }
      this.saving = true; this.msg = '';
      try {
        if (!navigator.onLine) throw new TypeError('offline');
        await this.uploadPending();
        const res = await WN.api('/api/reports', this.payload(action), true);
        if (res.status === 422) {
          const b = await res.json();
          this.errors = b.errors || {};
          this.showErr(b.error || '入力内容を確認してください');
          return;
        }
        const b = await res.json();
        if (res.status === 409 && b.url) {
          if (confirm(b.error + '\n既存の報告を開きますか？')) location.href = WN.base + b.url + '/edit';
          else this.showErr(b.error);
          return;
        }
        if (!b.ok) { this.showErr(b.error || '保存できませんでした'); return; }
        localStorage.removeItem(this.autosaveKey);
        location.href = WN.base + b.url + (action === 'submit' ? '?submitted=1' : '');
      } catch (e) {
        if (e instanceof TypeError || String(e).includes('Failed to fetch') || String(e).includes('offline')) {
          await this.queue(action);
        } else {
          this.showErr('保存できませんでした：' + e.message);
        }
      } finally { this.saving = false; }
    },
    async queue(action) {
      if (!WN.offlineKey) {
        this.showErr('共有端末には保存できません。この画面を閉じず、通信が戻ってからもう一度送信してください。');
        return;
      }
      const pending = {};
      for (const id in this.atts) if (this.atts[id].pending) pending[id] = {dataurl: this.atts[id].dataurl, name: this.atts[id].name,
        kind: this.atts[id].kind, field_key: this.atts[id].field_key, caption: this.atts[id].caption, customer_visible: this.atts[id].customer_visible};
      await WNOutbox.add({uuid: cfg.uuid, title: cfg.templateName + ' ' + this.reportDate, action,
        payload: JSON.parse(JSON.stringify(this.payload(action))), attachments: pending, created: new Date().toISOString()});
      localStorage.removeItem(this.autosaveKey);
      this.msgKind = 'warning';
      this.msg = '通信できないため端末に保存しました。通信が戻ると自動で送信します（「未送信」から確認できます）。';
      window.scrollTo({top: 0, behavior: 'smooth'});
      WN.refreshOutbox();
    },
    showErr(m) {
      this.msgKind = 'danger'; this.msg = m;
      this.$nextTick(() => {
        const el = document.querySelector('.field.has-error') || document.getElementById('form-msg');
        if (el) el.scrollIntoView({behavior: 'smooth', block: 'center'});
      });
    },

    // ---------- 週報・月報
    async aiSummary(key) {
      this.msg = '日報を集約しています…'; this.msgKind = 'info';
      try {
        const b = await WN.api('/api/ai/period-summary', {kind: cfg.kind, start: this.reportDate});
        if (b.ok) { this.d[key] = b.text; this.msg = b.ai ? 'AIで要約しました。内容を確認・修正してください。' : (b.warning ? 'AIに接続できないため機械的に集約しました：' + b.warning : '日報から集約しました'); }
      } catch (e) { this.showErr('集約できませんでした'); }
    },
  };
}
