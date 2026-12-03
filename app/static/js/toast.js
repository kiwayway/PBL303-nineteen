/*
 * Nineteen Studios — Toast Notification (satu-satunya implementasi notifikasi pop-up).
 *
 * Alur:
 *   1. components/flash.html merender pesan Flask sebagai <ul data-toast-source> (di-escape Jinja)
 *      dan wadah kosong <div data-toast-region>.
 *   2. Skrip ini membaca daftar itu (hanya textContent), menghapusnya, lalu menampilkan toast.
 *   3. Kode lain juga bisa memanggil API publik:
 *        NineteenToast.success("Tersimpan");  NineteenToast.error("Gagal", { duration: 8000 });
 *        NineteenToast.show({ type: "warning", message: "…", title: "…" });
 *
 * Keamanan: seluruh teks dimasukkan lewat textContent dan ikon dibuat dengan createElementNS.
 * Sengaja tidak memakai API penyisip HTML mentah, sehingga pesan tidak bisa menyisipkan HTML/skrip.
 */
(() => {
  'use strict';

  if (window.NineteenToast) return; // aman bila skrip termuat dua kali

  // ---------------------------------------------------------------- konfigurasi
  const TYPES = {
    success: { title: 'Berhasil',          duration: 4000, role: 'status' },
    info:    { title: 'Informasi',         duration: 4000, role: 'status' },
    warning: { title: 'Perhatian',         duration: 6000, role: 'status' },
    error:   { title: 'Terjadi kesalahan', duration: 6000, role: 'alert'  },
  };
  // Kategori lain (mis. kategori bawaan Flask "message") dipetakan ke jenis yang dikenal.
  const ALIASES = { message: 'info', notice: 'info', danger: 'error', err: 'error', warn: 'warning', ok: 'success' };

  const EXIT_MS = 260;          // harus >= durasi animasi keluar di toast.css
  const MIN_RESUME_MS = 1500;   // sisa waktu minimal setelah dijeda, agar pengguna sempat membaca
  const LOADER_TIMEOUT_MS = 6000;
  const MAX_VISIBLE = 5;        // selebihnya antre, lalu tampil saat ada yang tertutup (tidak ada yang dibuang)
  const MAX_VISIBLE_COMPACT = 3;

  const SVG_NS = 'http://www.w3.org/2000/svg';
  const ICONS = {
    success: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M8.5 12.5l2.5 2.5 4.5-5' }]],
    error:   [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M9.5 9.5l5 5M14.5 9.5l-5 5' }]],
    warning: [['path', { d: 'M12 4.5l9 15.5H3L12 4.5z' }], ['path', { d: 'M12 10.5v4' }], ['path', { d: 'M12 17.3v.01' }]],
    info:    [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M12 11v5' }], ['path', { d: 'M12 8v.01' }]],
    close:   [['path', { d: 'M6 6l12 12M18 6L6 18' }]],
  };

  // ---------------------------------------------------------------- util
  const now = () => (window.performance && performance.now ? performance.now() : Date.now());
  const reducedMotion = () => !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  const maxVisible = () =>
    window.matchMedia && matchMedia('(max-width: 639px), (max-height: 520px)').matches ? MAX_VISIBLE_COMPACT : MAX_VISIBLE;

  const el = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };

  const icon = (name) => {
    const svg = document.createElementNS(SVG_NS, 'svg');
    svg.setAttribute('viewBox', '0 0 24 24');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('stroke', 'currentColor');
    svg.setAttribute('stroke-width', '2');
    svg.setAttribute('stroke-linecap', 'round');
    svg.setAttribute('stroke-linejoin', 'round');
    svg.setAttribute('aria-hidden', 'true');
    svg.setAttribute('focusable', 'false');
    (ICONS[name] || []).forEach(([tag, attrs]) => {
      const shape = document.createElementNS(SVG_NS, tag);
      Object.keys(attrs).forEach((k) => shape.setAttribute(k, String(attrs[k])));
      svg.appendChild(shape);
    });
    return svg;
  };

  const normalizeType = (raw) => {
    const key = String(raw == null ? '' : raw).trim().toLowerCase();
    if (TYPES[key]) return key;
    return ALIASES[key] || 'info';
  };

  // ---------------------------------------------------------------- state
  const visible = [];   // toast yang sedang tampil, terbaru di indeks 0
  const queue = [];     // toast yang menunggu giliran
  const byItem = new WeakMap();
  let region = null;

  const ensureRegion = () => {
    if (region && region.isConnected) return region;
    region = document.querySelector('[data-toast-region]');
    if (!region) {
      region = el('div', 'nt-region');
      region.setAttribute('data-toast-region', '');
      document.body.appendChild(region);
    }
    region.addEventListener('keydown', onKeydown);
    return region;
  };

  // ---------------------------------------------------------------- timer (dipakai bersama bar progres)
  const shouldHold = (t) => t.hover || t.focus || document.hidden;

  const run = (t) => {
    if (t.running || t.closing) return;
    t.running = true;
    t.startedAt = now();
    t.timer = window.setTimeout(() => close(t), t.remaining);
    const bar = t.bar;
    bar.style.transition = 'none';
    bar.style.transform = 'scaleX(' + Math.max(0, Math.min(1, t.remaining / t.duration)) + ')';
    void bar.offsetWidth; // paksa reflow agar transisi mulai dari skala di atas
    bar.style.transition = 'transform ' + t.remaining + 'ms linear';
    bar.style.transform = 'scaleX(0)';
  };

  const hold = (t) => {
    if (!t.running) return;
    t.running = false;
    window.clearTimeout(t.timer);
    t.timer = null;
    t.remaining = Math.max(MIN_RESUME_MS, t.remaining - (now() - t.startedAt));
    t.bar.style.transition = 'none';
    t.bar.style.transform = 'scaleX(' + Math.max(0, Math.min(1, t.remaining / t.duration)) + ')';
  };

  const sync = (t) => (shouldHold(t) ? hold(t) : run(t));

  // ---------------------------------------------------------------- siklus hidup toast
  const mount = (t) => {
    const host = ensureRegion();
    const spec = TYPES[t.type];

    const item = el('div', 'nt-item');
    const toast = el('div', 'nt-toast nt-toast--' + t.type);
    toast.setAttribute('role', spec.role);          // error = alert (diumumkan segera), lainnya = status (sopan)
    toast.setAttribute('aria-atomic', 'true');

    const iconBox = el('div', 'nt-icon');
    iconBox.appendChild(icon(t.type));

    const body = el('div', 'nt-body');
    body.appendChild(el('p', 'nt-title', t.title));
    body.appendChild(el('p', 'nt-message', t.message));

    const closeBtn = el('button', 'nt-close');
    closeBtn.type = 'button';
    closeBtn.setAttribute('aria-label', 'Tutup notifikasi');
    closeBtn.appendChild(icon('close'));
    closeBtn.addEventListener('click', () => close(t));

    const progress = el('div', 'nt-progress');
    progress.setAttribute('aria-hidden', 'true');
    const bar = el('span', 'nt-progress__bar');
    progress.appendChild(bar);

    toast.append(iconBox, body, closeBtn, progress);
    item.appendChild(toast);

    Object.assign(t, { item, toast, closeBtn, bar, running: false, closing: false, hover: false, focus: false, remaining: t.duration, returnFocus: null });
    byItem.set(item, t);

    // Jeda hanya untuk mouse/pena. Di layar sentuh, hover "menempel" setelah tap sehingga toast bisa terjeda selamanya.
    toast.addEventListener('pointerenter', (e) => { if (e.pointerType !== 'touch') { t.hover = true; sync(t); } });
    toast.addEventListener('pointerleave', (e) => { if (e.pointerType !== 'touch') { t.hover = false; sync(t); } });
    toast.addEventListener('focusin', (e) => {
      t.focus = true;
      if (e.relatedTarget && !host.contains(e.relatedTarget)) t.returnFocus = e.relatedTarget;
      sync(t);
    });
    toast.addEventListener('focusout', (e) => {
      if (toast.contains(e.relatedTarget)) return;
      t.focus = false;
      sync(t);
    });

    visible.unshift(t);          // terbaru di paling atas
    host.insertBefore(item, host.firstChild);
    sync(t);
  };

  const pump = () => {
    while (queue.length && visible.length < maxVisible()) mount(queue.shift());
  };

  const finalize = (t) => {
    if (t.item && t.item.parentNode) t.item.parentNode.removeChild(t.item);
  };

  const close = (t, { immediate = false } = {}) => {
    if (!t || t.closing) return;
    t.closing = true;
    t.running = false;
    window.clearTimeout(t.timer);

    const idx = visible.indexOf(t);
    if (idx !== -1) visible.splice(idx, 1);

    // Pengguna keyboard: jangan biarkan fokus "hilang" ke <body> ketika toast yang difokus ditutup.
    // Klik mouse tidak memicu :focus-visible, jadi toast lain tidak ikut terjeda tanpa sengaja.
    const active = document.activeElement;
    if (t.toast && t.toast.contains(active) && active.matches && active.matches(':focus-visible')) {
      const target = visible.find((v) => !v.closing);
      const back = t.returnFocus && t.returnFocus.isConnected ? t.returnFocus : null;
      const next = back || (target && target.closeBtn);
      if (next && next.focus) next.focus({ preventScroll: true });
    }

    if (immediate || reducedMotion()) {
      finalize(t);
    } else {
      t.item.classList.add('is-leaving');
      window.setTimeout(() => finalize(t), EXIT_MS + 40);
    }
    pump();
  };

  // ---------------------------------------------------------------- API
  const show = (input) => {
    const opts = typeof input === 'string' ? { message: input } : (input || {});
    const type = normalizeType(opts.type);
    const message = String(opts.message == null ? '' : opts.message).trim();
    if (!message) return null;

    const spec = TYPES[type];
    const duration = Number(opts.duration) > 0 ? Number(opts.duration) : spec.duration;
    const key = type + '\u0000' + message;

    // Pesan identik yang sedang tampil/antre tidak digandakan; yang tampil cukup diulang hitung mundurnya.
    const same = visible.find((v) => v.key === key && !v.closing);
    if (same) {
      hold(same);
      same.remaining = same.duration;
      sync(same);
      return same.handle;
    }
    const queued = queue.find((q) => q.key === key);
    if (queued) return queued.handle;

    const t = { type, message, key, duration, title: opts.title ? String(opts.title) : spec.title };
    t.handle = { close: () => close(t), get element() { return t.toast || null; } };

    if (visible.length >= maxVisible()) queue.push(t);
    else mount(t);
    return t.handle;
  };

  const clear = ({ immediate = true } = {}) => {
    queue.length = 0;
    visible.slice().forEach((t) => close(t, { immediate }));
  };

  const api = { show, clear };
  Object.keys(TYPES).forEach((type) => {
    api[type] = (message, opts) => show(Object.assign({}, opts, { type, message }));
  });
  api.durations = Object.freeze(Object.keys(TYPES).reduce((o, k) => ((o[k] = TYPES[k].duration), o), {}));
  Object.freeze(api);
  window.NineteenToast = api;

  // ---------------------------------------------------------------- keyboard
  function onKeydown(e) {
    if (e.key !== 'Escape' || !e.target.closest) return;
    const item = e.target.closest('.nt-item');
    const t = item && byItem.get(item);
    if (t) { e.preventDefault(); close(t); }
  }

  // ---------------------------------------------------------------- start
  const readServerMessages = () => {
    const found = [];
    document.querySelectorAll('[data-toast-source]').forEach((list) => {
      list.querySelectorAll('[data-toast-category]').forEach((li) => {
        found.push({ type: li.getAttribute('data-toast-category'), message: li.textContent });
      });
      list.remove(); // satu pesan hanya diproses sekali
    });
    return found;
  };

  // Loader layar penuh (z-index 99999) menutupi halaman saat kunjungan pertama/refresh;
  // toast menunggu loader selesai supaya hitung mundurnya tidak habis di baliknya.
  const afterLoader = (cb) => {
    const root = document.documentElement;
    if (!root.classList.contains('site-loader-active')) { cb(); return; }
    let done = false;
    const go = () => { if (!done) { done = true; observer.disconnect(); cb(); } };
    const observer = new MutationObserver(() => { if (!root.classList.contains('site-loader-active')) go(); });
    observer.observe(root, { attributes: true, attributeFilter: ['class'] });
    window.setTimeout(go, LOADER_TIMEOUT_MS);
  };

  const start = () => {
    ensureRegion();
    const messages = readServerMessages();
    if (messages.length) afterLoader(() => messages.forEach(show));

    document.addEventListener('visibilitychange', () => visible.forEach(sync));
    // Halaman dipulihkan dari cache back/forward: jangan munculkan lagi toast lama.
    window.addEventListener('pageshow', (e) => { if (e.persisted) { clear({ immediate: true }); } });
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
