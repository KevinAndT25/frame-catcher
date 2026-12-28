(function () {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const links = $('links'), msg = $('msg'), list = $('list');
  const S = { sid: null, active: 1, cards: new Map(), timer: null, last: null, autoPreview: new Set(), saved: new Set(), zipSaved: false };

  // ---------------------------------------------------------------- util
  const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const sz = (n) => { for (const u of ['B', 'KB', 'MB', 'GB']) { if (n < 1024) return n.toFixed(u === 'B' ? 0 : 1) + ' ' + u; n /= 1024; } return n.toFixed(1) + ' TB'; };
  const setMsg = (t, k) => { msg.textContent = t || ''; msg.className = 'msg' + (k ? ' ' + k : ''); };
  async function api(path, opt) {
    let r;
    try { r = await fetch(path, opt); } catch (e) { throw new Error('Tidak bisa menghubungi server. Pastikan "python run.py" masih berjalan.'); }
    let j = {}; try { j = await r.json(); } catch (e) { /* kosong */ }
    if (!r.ok) throw new Error(j.error || 'Server membalas ' + r.status);
    return j;
  }
  const post = (p, body) => api(p, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) });
  function saveFile(url, name) { const a = document.createElement('a'); a.href = url; if (name) a.download = name; document.body.appendChild(a); a.click(); a.remove(); }

  // textarea tumbuh otomatis (maks 4 baris)
  function grow() { links.style.height = 'auto'; links.style.height = Math.min(links.scrollHeight, 132) + 'px'; }
  links.addEventListener('input', grow);
  links.addEventListener('keydown', (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) { e.preventDefault(); $('form').requestSubmit(); } });

  // ---------------------------------------------------------------- detect
  $('form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const text = links.value.trim();
    if (!text) { setMsg('Tempel minimal satu link terlebih dahulu.', 'err'); return; }
    $('btn-detect').disabled = true; setMsg('Mendeteksi…');
    try {
      const j = await post('/api/detect', { text, prev: S.sid });
      reset(); S.sid = j.sid; kick();
    } catch (err) { setMsg(err.message, 'err'); }
    finally { $('btn-detect').disabled = false; }
  });

  function reset() {
    list.replaceChildren(); $('tabs').replaceChildren(); S.active = 1; S.cards.clear(); S.autoPreview.clear(); S.saved.clear(); S.zipSaved = false;
    $('photos').hidden = true; $('gallery').replaceChildren(); $('ph-msg').textContent = ''; $('ph-progress').hidden = true;
  }

  // ---------------------------------------------------------------- polling
  function kick() { if (!S.timer) tick(); }
  async function tick() {
    S.timer = null;
    if (!S.sid) return;
    const sid = S.sid;
    let s;
    try { s = await api('/api/session/' + sid, { cache: 'no-store' }); }
    catch (e) { if (sid === S.sid) { setMsg(e.message, 'err'); S.timer = setTimeout(tick, 2500); } return; }
    if (sid !== S.sid) { if (!S.timer) kick(); return; }          // Detect baru sudah dimulai: buang hasil lama
    render(s);
    if (isActive(s)) S.timer = setTimeout(tick, 900);
  }
  function isActive(s) {
    return s.items.some((i) => ['queued', 'reading'].includes(i.state) || i.video.state === 'running' || i.preview.state === 'running') ||
      s.photos.state === 'running';
  }

  // ---------------------------------------------------------------- render
  function render(s) {
    S.last = s;
    const single = s.items.length === 1;
    const reading = s.items.filter((i) => ['queued', 'reading'].includes(i.state)).length;
    const ok = s.items.filter((i) => i.state === 'ready').length;
    if (reading) setMsg(`Membaca ${s.items.length - reading}/${s.items.length} link…`);
    else setMsg(ok ? `${ok} dari ${s.items.length} link siap.` : 'Tidak ada link yang bisa dibaca.', ok ? 'ok' : 'err');

    const busy = s.photos.state === 'running' || s.items.some((i) => i.video.state === 'running');
    for (const it of s.items) {
      let c = S.cards.get(it.idx);
      if (!c) { c = makeCard(it); S.cards.set(it.idx, c); list.appendChild(c.root); }
      updateCard(c, it, s, single, busy);
      c.root.hidden = it.idx !== S.active;          // hanya link terpilih yang tampil
    }
    renderTabs(s);
    $('photos').hidden = ok === 0;
    updatePhotos(s, busy);
  }

  function renderTabs(s) {
    const box = $('tabs');
    box.hidden = s.items.length < 2;
    if (box.hidden) return;
    if (box.childElementCount !== s.items.length) {
      box.replaceChildren();
      for (const it of s.items) {
        const b = el('button', 'tab', String(it.idx)); b.type = 'button'; b.dataset.idx = it.idx; b.setAttribute('role', 'tab');
        b.addEventListener('click', () => { S.active = it.idx; if (S.last) render(S.last); });
        box.appendChild(b);
      }
    }
    for (const it of s.items) {
      const b = box.children[it.idx - 1];
      const st = it.state === 'error' ? 'err' : (['queued', 'reading'].includes(it.state) || it.video.state === 'running' || it.preview.state === 'running') ? 'busy' : it.video.state === 'done' ? 'done' : '';
      b.className = 'tab' + (st ? ' ' + st : '');
      b.setAttribute('aria-selected', String(it.idx === S.active));
      b.title = it.info ? it.info.title : it.url;
    }
  }

  function makeCard(it) {
    const root = el('article', 'card glass');
    return { root, kind: null };
  }

  function updateCard(c, it, s, single, busy) {
    const kind = it.state === 'ready' ? 'ready' : it.state === 'error' ? 'fail' : 'wait';
    if (c.kind !== kind) { build[kind](c, it); c.kind = kind; }
    if (kind === 'ready') refreshReady(c, it, s, single, busy);
  }

  const build = {
    wait(c, it) {
      c.root.className = 'card glass';
      c.root.replaceChildren(el('div', 'thumb', ''), (() => {
        const b = el('div', 'body'); const r = el('div', 'reading'); r.append(el('i', 'spin'), el('span', '', `Link ${it.idx}: membaca informasi…`));
        b.append(r, el('p', 'by', it.url)); return b;
      })());
    },
    fail(c, it) {
      c.root.className = 'card glass fail';
      const b = el('div', 'body'); b.append(el('h3', 'title', `Link ${it.idx} tidak bisa dibaca`), el('p', 'url', it.url), el('p', 'err', it.error || 'Gagal.'));
      c.root.replaceChildren(b);
    },
    ready(c, it) {
      const i = it.info, r = c.root; r.className = 'card glass';
      const th = el('div', 'thumb');
      if (i.thumbnail) {
        const img = new Image(); img.referrerPolicy = 'no-referrer'; img.alt = ''; img.src = i.thumbnail;
        img.onerror = () => img.remove(); th.appendChild(img);
      }
      th.appendChild(el('span', 'num', 'Link ' + it.idx));
      const body = el('div', 'body');
      body.appendChild(el('h3', 'title', i.title));
      body.appendChild(el('p', 'by', [i.uploader, i.duration_text].filter(Boolean).join(' · ')));
      const chips = el('div', 'chips');
      if (i.max) chips.appendChild(el('span', 'chip', `Maks ${i.max.w || '?'}×${i.max.h}${i.vertical ? ' (vertikal)' : ''}`));
      if (i.max_h264) chips.appendChild(el('span', 'chip ok', `H.264 ${i.max_h264.w || '?'}×${i.max_h264.h}`));
      body.appendChild(chips);
      if (i.hidden_formats) body.appendChild(el('p', 'note', `Disembunyikan situs untuk akun ini: ${i.hidden_formats} (butuh login/premium).`));

      c.pv = el('div', 'pv'); body.appendChild(c.pv);

      const act = el('div', 'actions');
      c.sel = el('select'); c.sel.setAttribute('aria-label', 'Format video');
      [['h264', 'MP4 · H.264 + AAC (disarankan)'], ['any', 'MP4 · codec tertinggi (AV1/VP9)']]
        .forEach(([v, t]) => { const o = el('option', '', t); o.value = v; c.sel.appendChild(o); });
      c.btn = el('button', 'btn primary', 'Download video'); c.btn.type = 'button';
      c.btn.addEventListener('click', () => startDownload(it.idx, c));
      act.append(c.sel, c.btn); body.appendChild(act);

      c.bar = el('div', 'bar'); c.fill = el('i'); c.bar.appendChild(c.fill); c.bar.hidden = true;
      c.status = el('p', 'status'); c.save = el('a', 'btn soft', 'Simpan lagi'); c.save.hidden = true;
      body.append(c.bar, c.status, c.save);
      r.replaceChildren(th, body);
      c.pvState = null;
    },
  };

  function refreshReady(c, it, s, single, busy) {
    // --- preview
    const pv = it.preview, key = pv.state + (pv.error || '');
    if (c.pvState !== key) {
      c.pvState = key; c.pv.replaceChildren();
      if (pv.state === 'done') {
        const v = document.createElement('video'); v.controls = true; v.playsInline = true; v.preload = 'metadata';
        v.src = `/api/session/${s.id}/items/${it.idx}/preview.mp4`; c.pv.appendChild(v);
      } else if (pv.state === 'running') {
        const st = el('div', 'state'); st.append(el('i', 'spin'), el('span', '', 'Menyiapkan preview…')); c.pv.appendChild(st);
      } else if (pv.state === 'error') {
        c.pv.appendChild(el('div', 'state', pv.error || 'Preview tidak tersedia.'));
      } else if (single) {
        if (!S.autoPreview.has(it.idx)) { S.autoPreview.add(it.idx); requestPreview(it.idx); }
      } else {
        const b = el('button', 'btn soft', '▶ Lihat preview'); b.type = 'button';
        b.addEventListener('click', () => { b.disabled = true; requestPreview(it.idx); });
        c.pv.appendChild(b);
      }
    }
    // --- video
    const v = it.video;
    c.btn.disabled = busy; c.sel.disabled = busy;
    c.bar.hidden = v.state !== 'running'; c.fill.style.width = Math.round(Math.max(v.progress, .03) * 100) + '%';
    c.status.className = 'status';
    if (v.state === 'running') c.status.textContent = (v.log && v.log.length ? v.log[v.log.length - 1] : 'Mengunduh…');
    else if (v.state === 'error') { c.status.textContent = v.error; c.status.classList.add('err'); }
    else if (v.state === 'done') {
      const w = (v.warnings || []).join(' ');
      c.status.textContent = `Selesai · ${v.w}×${v.h} · ${String(v.codec).toUpperCase()} · ${sz(v.size)}${w ? ' — ' + w : ''}`;
      c.status.classList.add(w ? '' : 'ok');
      const url = `/api/session/${s.id}/items/${it.idx}/video?download=1`;
      c.save.href = url; c.save.hidden = false;
      const k = it.idx + ':' + v.size;
      if (c.wantSave && !S.saved.has(k)) { S.saved.add(k); c.wantSave = false; saveFile(url); }
    } else c.status.textContent = '';
  }

  async function requestPreview(idx) {
    try { await post(`/api/session/${S.sid}/items/${idx}/preview`); } catch (e) { setMsg(e.message, 'err'); }
    kick();
  }
  async function startDownload(idx, c) {
    c.wantSave = true; c.btn.disabled = true;
    try { await post(`/api/session/${S.sid}/items/${idx}/download`, { mode: c.sel.value }); }
    catch (e) { c.wantSave = false; c.status.textContent = e.message; c.status.className = 'status err'; c.btn.disabled = false; return; }
    kick();
  }

  // ---------------------------------------------------------------- foto
  $('opt-tol').addEventListener('input', (e) => { $('tol-val').textContent = e.target.value; });
  $('btn-photos').addEventListener('click', async () => {
    S.zipSaved = false; $('gallery').replaceChildren();
    try { await post(`/api/session/${S.sid}/photos`, { format: $('opt-fmt').value, tol: parseFloat($('opt-tol').value) }); }
    catch (e) { $('ph-msg').textContent = e.message; $('ph-msg').className = 'msg err'; return; }
    kick();
  });

  function updatePhotos(s, busy) {
    const p = s.photos, m = $('ph-msg');
    $('btn-photos').disabled = busy;
    $('ph-progress').hidden = p.state !== 'running'; $('ph-fill').style.width = Math.round(Math.max(p.progress, .03) * 100) + '%';
    m.className = 'msg';
    if (p.state === 'running') m.textContent = p.log.length ? p.log[p.log.length - 1] : 'Memproses…';
    else if (p.state === 'error') { m.textContent = p.error; m.classList.add('err'); }
    else if (p.state === 'done') {
      m.textContent = `${p.total} foto siap · ${p.zip.name} (${sz(p.zip.size)})`; m.classList.add('ok');
      if (!$('gallery').childElementCount) buildGallery(s);
      if (!S.zipSaved) { S.zipSaved = true; saveFile(`/api/session/${s.id}/photos.zip`, p.zip.name); }
    } else m.textContent = '';
  }

  function buildGallery(s) {
    const g = $('gallery');
    const dl = el('a', 'btn soft', 'Download ZIP lagi'); dl.href = `/api/session/${s.id}/photos.zip`; dl.style.marginTop = '14px'; dl.style.display = 'inline-flex';
    g.appendChild(dl);
    for (const it of s.items) {
      if (!it.photos.length) continue;
      const grp = el('div', 'group'); grp.appendChild(el('h3', '', `Link ${it.idx} — ${it.photos.length} foto (${it.photos[0].w}×${it.photos[0].h})`));
      const grid = el('div', 'grid');
      for (const p of it.photos) {
        const a = el('a', 'shot'); a.href = `/api/session/${s.id}/photo/${it.idx}/${encodeURIComponent(p.name)}`; a.target = '_blank'; a.rel = 'noopener';
        const im = new Image(); im.alt = p.name; im.loading = 'lazy'; im.src = a.href + '?thumb=1';
        a.append(im, el('span', '', `${p.w}×${p.h}`)); grid.appendChild(a);
      }
      grp.appendChild(grid); g.appendChild(grp);
    }
  }

  // ---------------------------------------------------------------- status server
  api('/api/health').then((h) => {
    const w = []; if (!h.yt_dlp) w.push('yt-dlp belum terpasang (pip install -r requirements.txt)'); if (!h.ffmpeg) w.push('ffmpeg tidak ditemukan');
    if (w.length) { const s = $('srv'); s.textContent = 'Perhatian: ' + w.join('; '); s.hidden = false; }
  }).catch(() => { const s = $('srv'); s.textContent = 'Server belum berjalan. Jalankan "python run.py".'; s.hidden = false; });
})();
