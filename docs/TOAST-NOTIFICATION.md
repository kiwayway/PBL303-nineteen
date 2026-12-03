# Toast Notification (notifikasi pop-up)

Semua notifikasi hasil tindakan pengguna (`flash()` Flask) tampil sebagai toast di **kanan atas**,
mengambang di atas konten, hilang otomatis, dan bisa ditutup manual.

## Arsitektur

| Berkas | Peran |
|---|---|
| `app/templates/components/flash.html` | **Satu-satunya** tempat `get_flashed_messages()` dipanggil. Merender wadah `data-toast-region`, aset CSS/JS, dan daftar pesan `data-toast-source` (di-escape Jinja). |
| `app/templates/base.html`, `auth/_base.html` | Dua layout induk; masing-masing meng-include `flash.html` **sekali** di awal `<body>`. Semua halaman (publik, customer, seller, admin, auth) mewarisi salah satunya. |
| `app/static/js/toast.js` | Membaca daftar sumber, membangun toast dengan `createElement`/`textContent` (tanpa HTML mentah), timer, jeda, antrean, API publik. |
| `app/static/css/toast.css` | Tampilan, animasi, responsif, safe-area, `prefers-reduced-motion`. Semua kelas berawalan `nt-`. |

## Memakai di kode Python
Tidak ada yang berubah: panggil `flash("pesan", "success" | "error" | "warning" | "info")` lalu render/redirect.
Kategori lain (mis. `message` bawaan Flask) tampil sebagai *info*.

**Jangan** memanggil `get_flashed_messages()` atau meng-include `components/flash.html` di template lain:
pesan hanya diserahkan sekali per render, sehingga include ganda menghasilkan toast ganda.
(Dijaga oleh `tests/test_toast.py`.)

## Memakai dari JavaScript
```js
NineteenToast.success("Tersimpan");
NineteenToast.error("Gagal menyimpan", { duration: 8000, title: "Oops" });
NineteenToast.show({ type: "warning", message: "Sesi hampir habis" });
NineteenToast.clear();
```
Teks selalu dimasukkan lewat `textContent`; jangan menambahkan HTML ke dalam toast.

## Perilaku
| Jenis | Durasi |
|---|---|
| success | 4 detik |
| info | 4 detik |
| warning | 6 detik |
| error | 6 detik |

- Terbaru di paling atas; jarak antar toast rapi, tidak saling menutupi.
- Hitung mundur **berhenti** saat pointer (mouse) di atas toast, saat toast difokus keyboard, dan saat tab
  tidak terlihat. Setelah dilanjutkan, sisa waktu minimal 1,5 detik.
- Maksimal 5 toast tampil sekaligus (3 di layar kecil); sisanya antre dan tampil saat ada yang tertutup.
- Pesan identik yang sedang tampil tidak digandakan.
- Menunggu loader layar penuh selesai sebelum mulai menghitung.
- Aksesibilitas: `role="alert"` untuk error, `role="status"` untuk lainnya, `aria-atomic`, tombol tutup berlabel,
  `Escape` menutup toast yang difokus, kontras tinggi didukung, `prefers-reduced-motion` mematikan animasi.
- Tanpa JavaScript, pesan tetap tampil sebagai daftar sederhana (tidak hilang diam-diam).

## Yang sengaja BUKAN toast
Dialog konfirmasi (`profile/_confirm.html`), validasi inline pada kolom, pesan status permanen di halaman
(mis. "Belum ada alamat utama" di `profile/info.html`), error foto profil (`data-avatar-error`), loader, dan badge status.

## Pengujian
```bash
python -m pytest tests/test_toast.py                 # server: semua layout, flash sekali, XSS, penjaga arsitektur
pip install playwright && playwright install chromium
python -m pytest tests/test_toast_browser.py          # browser: durasi, jeda, close, tumpukan, mobile, a11y, XSS
```
`test_toast_browser.py` otomatis di-skip bila Playwright/Chromium tidak terpasang.
