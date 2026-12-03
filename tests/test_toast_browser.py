"""Toast Notification: perilaku di browser sungguhan (Chromium via Playwright).

Test ini OPSIONAL: otomatis di-skip bila Playwright/Chromium belum terpasang, sehingga CI yang hanya
memasang requirements-dev.txt tidak terganggu. Untuk menjalankannya secara lokal:

    pip install playwright && playwright install chromium
    python -m pytest tests/test_toast_browser.py -v

Server: aplikasi Flask asli (template dan aset sungguhan) dijalankan di thread dengan SQLite berkas sementara.
Rute bantu "/_t/..." hanya didaftarkan pada app milik test ini (bukan kode produksi) untuk memicu flash()
lalu redirect, persis seperti alur aplikasi.

Waktu dikendalikan dengan fake clock Playwright agar uji durasi cepat dan deterministik. Permintaan ke luar
(Tailwind CDN, Google Fonts) dicegat supaya test hermetik; toast memakai CSS sendiri sehingga tidak bergantung
pada Tailwind.
"""
import threading
from urllib.parse import urlencode

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="Playwright belum terpasang")

from flask import flash, redirect, render_template_string, request, session  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Category, Order, OrderItem, Service, ServicePackage, User  # noqa: E402

PAGE = """{% extends "base.html" %}{% block body %}
<main id="content" style="padding:40px 24px;min-height:1500px"><h1>Halaman uji</h1><p>Isi halaman.</p></main>{% endblock %}"""

SPY = """(() => { const real = window.setTimeout; window.__timers = [];
  window.setTimeout = function (fn, ms, ...rest) { window.__timers.push(ms); return real.call(this, fn, ms, ...rest); }; })();"""

SEEN_LOADER = "try { sessionStorage.setItem('nineteen.initial-load-seen', '1'); } catch (e) {}"


# ------------------------------------------------------------------ server & browser
@pytest.fixture(scope="module")
def live(tmp_path_factory):
    db_file = tmp_path_factory.mktemp("toast-e2e") / "e2e.db"
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}", "SECRET_KEY": "e2e-secret-key-e2e-secret-key-1234"})

    @app.get("/_t/flash")
    def _t_flash():
        for raw in request.args.getlist("m"):
            category, _, message = raw.partition("|")
            flash(message, category)
        return redirect(request.args.get("next", "/_t/page"))

    @app.get("/_t/page")
    def _t_page():
        return render_template_string(PAGE)

    @app.get("/_t/login/<role>")
    def _t_login(role):
        session["user_id"] = ids[role]
        return redirect("/_t/page")

    with app.app_context():
        def user(role, n):
            u = User(name=f"User {role}", email=f"{role}@example.test", phone=f"0812000{n:04d}", role=role, is_verified=True)
            u.set_password("password123")
            db.session.add(u)
            return u
        admin, seller, customer = user("admin", 1), user("seller", 2), user("customer", 3)
        cat = Category(name="Desain")
        db.session.add(cat)
        db.session.flush()
        svc = Service(seller_id=seller.id, category_id=cat.id, title="Desain logo", description="Desain logo profesional.")
        svc.packages.append(ServicePackage(name="Basic", price=150000, duration_days=3))
        db.session.add(svc)
        db.session.flush()
        order = Order(customer_id=customer.id, status="pending", total=150000)
        db.session.add(order)
        db.session.flush()
        db.session.add(OrderItem(order_id=order.id, package_id=svc.packages[0].id, seller_id=seller.id, price=150000,
                                 service_title=svc.title, package_name="Basic", duration_days=3))
        db.session.commit()
        ids = {"admin": admin.id, "seller": seller.id, "customer": customer.id, "order": order.id, "service": svc.id}

    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {"base": f"http://127.0.0.1:{server.server_port}", "ids": ids}
    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as p:
        try:
            b = p.chromium.launch()
        except Exception as exc:  # noqa: BLE001 - Chromium belum di-install
            pytest.skip(f"Chromium tidak tersedia: {exc}")
        yield b
        b.close()


@pytest.fixture
def new_page(browser, live):
    """Pabrik halaman: konteks baru + fake clock + mata-mata setTimeout + cegat jaringan luar + catat error JS."""
    made = []

    def make(viewport=(1280, 800), skip_loader=True, **ctx):
        context = browser.new_context(viewport={"width": viewport[0], "height": viewport[1]}, **ctx)

        def route(r):
            url = r.request.url
            if url.startswith(live["base"]):
                return r.continue_()
            if "tailwindcss" in url:
                return r.fulfill(status=200, content_type="application/javascript", body="window.tailwind = {};")
            return r.fulfill(status=200, content_type="text/css", body="")
        context.route("**/*", route)

        context.clock.install()                     # waktu mengalir normal sampai dibekukan oleh tes
        if skip_loader:
            context.add_init_script(SEEN_LOADER)    # loader layar penuh diuji terpisah
        context.add_init_script(SPY)
        page = context.new_page()
        page.errors = []
        page.on("pageerror", lambda e: page.errors.append(f"pageerror: {e}"))
        page.on("console", lambda m: m.type == "error" and page.errors.append(f"console: {m.text}"))
        page.base = live["base"]
        made.append(context)
        return page
    yield make
    for c in made:
        c.close()


def show(page, *items, next_="/_t/page"):
    """Picu flash() di server lalu redirect (persis alur aplikasi). items = (kategori, pesan)."""
    query = urlencode([("m", f"{c}|{m}") for c, m in items] + [("next", next_)])
    page.goto(f"{page.base}/_t/flash?{query}")


def login_as(page, role):
    page.goto(f"{page.base}/_t/login/{role}")


def freeze(page):
    """Bekukan waktu tepat setelah toast tampil; setelah ini hanya clock.run_for() yang menggerakkan timer."""
    page.wait_for_selector(".nt-toast")
    now_ms = page.evaluate("Date.now()")
    page.clock.pause_at((now_ms + 20) / 1000)           # API Python menerima DETIK (bukan milidetik)


def toasts(page):
    return page.locator(".nt-toast")


def rect(locator):
    return locator.bounding_box()


# ------------------------------------------------------------------ tampilan & posisi
def test_toast_floats_top_right_and_does_not_push_page_content(new_page):
    page = new_page()
    show(page, ("success", "Perubahan profil berhasil disimpan."))
    page.wait_for_selector(".nt-toast")
    page.wait_for_timeout(450)                       # tunggu animasi masuk selesai

    t = toasts(page)
    assert t.count() == 1
    box = rect(t)
    assert 1280 - (box["x"] + box["width"]) == pytest.approx(16, abs=2)     # menempel kanan, margin 16px
    assert box["y"] == pytest.approx(16, abs=2)                              # menempel atas
    assert box["width"] <= 380 and box["height"] < 120                       # ringkas, tidak menutupi konten
    assert page.evaluate("getComputedStyle(document.querySelector('[data-toast-region]')).position") == "fixed"

    with_toast = rect(page.locator("#content"))["y"]
    page.evaluate("NineteenToast.clear()")
    assert rect(page.locator("#content"))["y"] == with_toast                  # tidak mengambil ruang di layout


def test_toast_content_icon_title_message_close_and_progress(new_page):
    page = new_page()
    show(page, ("success", "Jasa disimpan ke wishlist."))
    t = toasts(page)
    t.wait_for()
    assert t.locator(".nt-title").inner_text() == "Berhasil"
    assert t.locator(".nt-message").inner_text() == "Jasa disimpan ke wishlist."
    assert t.locator(".nt-icon svg").count() == 1
    assert t.locator(".nt-progress .nt-progress__bar").count() == 1
    assert t.locator("button.nt-close").get_attribute("aria-label") == "Tutup notifikasi"


@pytest.mark.parametrize("category,cls,title,role", [
    ("success", "nt-toast--success", "Berhasil", "status"),
    ("error", "nt-toast--error", "Terjadi kesalahan", "alert"),
    ("warning", "nt-toast--warning", "Perhatian", "status"),
    ("info", "nt-toast--info", "Informasi", "status"),
    ("message", "nt-toast--info", "Informasi", "status"),       # kategori bawaan Flask -> info
])
def test_each_category_has_its_style_title_and_aria_role(new_page, category, cls, title, role):
    page = new_page()
    show(page, (category, "Pesan uji"))
    t = toasts(page)
    t.wait_for()
    assert cls in t.get_attribute("class")
    assert t.locator(".nt-title").inner_text() == title
    assert t.get_attribute("role") == role and t.get_attribute("aria-atomic") == "true"
    accent = page.evaluate("getComputedStyle(document.querySelector('.nt-progress__bar')).backgroundColor")
    expected = {"success": "rgb(22, 163, 74)", "error": "rgb(220, 38, 38)", "warning": "rgb(245, 158, 11)",
                "info": "rgb(47, 123, 245)", "message": "rgb(47, 123, 245)"}[category]
    assert accent == expected


# ------------------------------------------------------------------ durasi & auto-dismiss
@pytest.mark.parametrize("category,ms", [("success", 4000), ("info", 4000), ("warning", 6000), ("error", 6000)])
def test_auto_dismiss_uses_the_specified_duration(new_page, category, ms):
    page = new_page()
    show(page, (category, "Pesan uji"))
    freeze(page)
    assert ms in page.evaluate("window.__timers")                 # timer penutup memakai durasi persis sesuai aturan

    page.clock.run_for(ms - 1500)                                  # masih ada (walau sebagian waktu nyata sudah lewat)
    assert toasts(page).count() == 1
    page.clock.run_for(2500)                                       # sudah melewati durasi -> animasi keluar
    page.clock.run_for(500)                                        # selesai animasi keluar
    assert toasts(page).count() == 0


def test_error_outlasts_success(new_page):
    page = new_page()
    show(page, ("success", "cepat hilang"), ("error", "lebih lama"))
    freeze(page)
    page.clock.run_for(4600)
    page.clock.run_for(500)
    texts = page.locator(".nt-message").all_inner_texts()
    assert texts == ["lebih lama"]                                 # success (4 dtk) sudah hilang, error (6 dtk) belum
    page.clock.run_for(2000)
    page.clock.run_for(500)
    assert toasts(page).count() == 0


def test_progress_bar_shrinks_over_the_duration(new_page):
    page = new_page()
    show(page, ("success", "Pesan uji"))
    page.wait_for_selector(".nt-toast")
    bar = page.locator(".nt-progress__bar")
    assert bar.evaluate("e => e.style.transform") == "scaleX(0)"                       # menuju 0 ...
    assert "4000ms" in bar.evaluate("e => e.style.transition")                          # ... selama durasi sukses


# ------------------------------------------------------------------ interaksi
def test_pointer_over_toast_pauses_the_countdown(new_page):
    page = new_page()
    show(page, ("success", "Jeda saat disorot"))
    freeze(page)
    toasts(page).hover()
    page.clock.run_for(30000)                                      # jauh melewati 4 dtk
    assert toasts(page).count() == 1                               # tetap ada selama pointer di atasnya

    page.mouse.move(5, 700)                                        # pointer pergi: hitung mundur berlanjut
    page.clock.run_for(1400)
    assert toasts(page).count() == 1                               # pengguna diberi waktu baca minimal 1,5 dtk
    page.clock.run_for(4500)
    assert toasts(page).count() == 0


def test_close_button_dismisses_immediately_with_mouse(new_page):
    page = new_page()
    show(page, ("error", "Tutup saya"))
    page.locator(".nt-close").click()
    page.wait_for_selector(".nt-toast", state="detached", timeout=2000)   # tanpa menunggu 6 detik


def test_keyboard_focus_pauses_the_toast_and_escape_closes_it(new_page):
    page = new_page()
    show(page, ("success", "Satu"))
    freeze(page)
    page.keyboard.press("Tab")                                      # wadah toast ada paling awal di DOM -> fokus pertama
    assert "nt-close" in page.evaluate("document.activeElement.className")
    page.clock.run_for(30000)                                       # jauh melewati 4 dtk
    assert toasts(page).count() == 1                                # fokus keyboard menjeda hitung mundur

    page.keyboard.press("Escape")                                   # Escape menutup toast yang difokus
    page.clock.run_for(500)
    assert toasts(page).count() == 0


def test_closing_a_focused_toast_moves_focus_to_the_next_one_and_enter_activates_close(new_page):
    page = new_page()
    show(page, ("error", "Satu"), ("error", "Dua"))                 # error = 6 dtk, cukup lama untuk diuji
    freeze(page)
    page.keyboard.press("Tab")                                      # toast terbaru ("Dua") ada paling atas
    page.keyboard.press("Escape")
    page.clock.run_for(500)
    assert page.locator(".nt-message").all_inner_texts() == ["Satu"]
    assert page.locator(".nt-close:focus").count() == 1             # fokus pindah ke toast lain, tidak hilang ke <body>

    page.keyboard.press("Enter")                                    # Enter pada tombol close
    page.clock.run_for(500)
    assert toasts(page).count() == 0


def test_timers_pause_while_tab_is_hidden(new_page):
    page = new_page()
    show(page, ("success", "Tab tersembunyi"))
    freeze(page)
    page.evaluate("""() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
                              document.dispatchEvent(new Event('visibilitychange')); }""")
    page.clock.run_for(30000)
    assert toasts(page).count() == 1
    page.evaluate("""() => { Object.defineProperty(document, 'hidden', { configurable: true, get: () => false });
                              document.dispatchEvent(new Event('visibilitychange')); }""")
    page.clock.run_for(6000)
    page.clock.run_for(500)
    assert toasts(page).count() == 0


# ------------------------------------------------------------------ tumpukan
def test_multiple_toasts_stack_newest_on_top_without_overlap(new_page):
    page = new_page()
    show(page, ("success", "Pertama"), ("error", "Kedua"), ("warning", "Ketiga"))
    page.wait_for_selector(".nt-toast >> nth=2")
    page.wait_for_timeout(500)

    assert page.locator(".nt-message").all_inner_texts() == ["Ketiga", "Kedua", "Pertama"]   # terbaru paling atas
    boxes = [rect(toasts(page).nth(i)) for i in range(3)]
    for upper, lower in zip(boxes, boxes[1:]):
        assert upper["y"] + upper["height"] + 6 <= lower["y"]                                  # ada jarak, tidak saling menutupi
    assert all(b["y"] >= 0 and b["y"] + b["height"] <= 800 and b["x"] + b["width"] <= 1280 for b in boxes)
    for i, text in enumerate(["Ketiga", "Kedua", "Pertama"]):                                  # semuanya terbaca
        assert toasts(page).nth(i).locator(".nt-message").is_visible() and text in toasts(page).nth(i).inner_text()


def test_extra_toasts_queue_instead_of_covering_the_page_or_being_dropped(new_page):
    page = new_page()
    show(page, *[("info", f"Pesan {i}") for i in range(1, 8)])
    page.wait_for_selector(".nt-toast >> nth=4")
    assert toasts(page).count() == 5                                                           # batas tampil di desktop
    assert page.locator(".nt-message").all_inner_texts()[0] == "Pesan 5"

    seen = set(page.locator(".nt-message").all_inner_texts())
    for _ in range(2):                                                                         # tutup yang terlama -> antrean maju
        page.locator(".nt-close").last.click()
        page.wait_for_timeout(400)
        seen |= set(page.locator(".nt-message").all_inner_texts())
    assert seen == {f"Pesan {i}" for i in range(1, 8)}                                         # tidak ada yang hilang
    assert toasts(page).count() == 5
    assert page.locator(".nt-message").all_inner_texts()[0] == "Pesan 7"


def test_identical_messages_are_not_duplicated(new_page):
    page = new_page()
    show(page, ("success", "Sama"), ("success", "Sama"))
    page.wait_for_selector(".nt-toast")
    page.wait_for_timeout(300)
    assert toasts(page).count() == 1
    page.evaluate("NineteenToast.success('Sama'); NineteenToast.success('Sama');")
    assert toasts(page).count() == 1
    page.evaluate("NineteenToast.error('Sama')")                                               # kategori berbeda = pesan berbeda
    assert toasts(page).count() == 2


def test_reload_does_not_show_the_toast_again(new_page):
    page = new_page()
    show(page, ("success", "Hanya sekali"))
    toasts(page).wait_for()
    page.reload()
    page.wait_for_timeout(400)
    assert toasts(page).count() == 0
    assert page.locator("[data-toast-source]").count() == 0


# ------------------------------------------------------------------ responsif
def test_mobile_toast_spans_the_screen_with_margins_and_limits_the_stack(new_page):
    page = new_page(viewport=(375, 667), is_mobile=True, has_touch=True)
    show(page, ("success", "A"), ("error", "B"), ("warning", "C"), ("info", "D"))
    page.wait_for_selector(".nt-toast >> nth=2")
    page.wait_for_timeout(500)
    assert toasts(page).count() == 3                                                           # batas tampil di layar kecil
    box = rect(toasts(page).first)
    assert box["x"] == pytest.approx(12, abs=2) and 375 - (box["x"] + box["width"]) == pytest.approx(12, abs=2)
    assert box["y"] == pytest.approx(12, abs=2)
    assert page.evaluate("document.documentElement.scrollWidth") <= 375                         # tidak memicu scroll horizontal


def test_tablet_toast_keeps_fixed_width_aligned_right(new_page):
    page = new_page(viewport=(768, 1024))
    show(page, ("info", "Tablet"))
    toasts(page).wait_for()
    page.wait_for_timeout(450)
    box = rect(toasts(page))
    assert box["width"] == pytest.approx(380, abs=2)
    assert 768 - (box["x"] + box["width"]) == pytest.approx(16, abs=2)


def test_touch_tap_does_not_leave_the_toast_paused_forever(new_page):
    page = new_page(viewport=(375, 667), is_mobile=True, has_touch=True)
    show(page, ("success", "Sentuh"))
    freeze(page)
    page.evaluate("""() => { const t = document.querySelector('.nt-toast');
      t.dispatchEvent(new PointerEvent('pointerenter', { pointerType: 'touch' })); }""")      # hover "menempel" milik sentuhan
    page.clock.run_for(4600)
    page.clock.run_for(500)
    assert toasts(page).count() == 0


# ------------------------------------------------------------------ aksesibilitas & gerak
def test_reduced_motion_removes_entrance_and_exit_animation(new_page):
    page = new_page(reduced_motion="reduce")
    show(page, ("success", "Tanpa animasi"))
    t = toasts(page)
    t.wait_for()
    assert t.evaluate("e => getComputedStyle(e).animationName") == "none"
    assert page.evaluate("getComputedStyle(document.querySelector('.nt-item')).animationName") == "none"
    page.locator(".nt-close").click()
    page.wait_for_selector(".nt-toast", state="detached", timeout=500)                         # dihapus langsung, tanpa menunggu animasi


def test_animations_are_enabled_when_motion_is_allowed(new_page):
    page = new_page(reduced_motion="no-preference")
    show(page, ("success", "Dengan animasi"))
    t = toasts(page)
    t.wait_for()
    assert t.evaluate("e => getComputedStyle(e).animationName") == "nt-in-x"


# ------------------------------------------------------------------ keamanan
def test_html_in_messages_is_shown_as_text_and_never_executed(new_page):
    page = new_page()
    payload = '<img src=x onerror="window.__xss=1"><script>window.__xss=2</script><b>tebal</b>'
    show(page, ("error", payload))
    toasts(page).wait_for()
    assert page.locator(".nt-message").inner_text() == payload
    assert page.locator(".nt-message img, .nt-message script, .nt-message b").count() == 0
    page.evaluate("""NineteenToast.warning('<img src=x onerror="window.__xss=3">', { title: '<i>judul</i>' })""")
    assert page.locator(".nt-toast >> nth=0").locator(".nt-title").inner_text() == "<i>judul</i>"
    page.wait_for_timeout(300)
    assert page.evaluate("window.__xss") is None


# ------------------------------------------------------------------ loader
def test_toast_waits_for_the_fullscreen_loader_before_starting(new_page):
    page = new_page(skip_loader=False)                                                          # kunjungan pertama -> loader tampil
    show(page, ("success", "Setelah loader"))
    assert page.evaluate("document.documentElement.classList.contains('site-loader-active')")
    assert toasts(page).count() == 0                                                            # belum ditampilkan di balik loader
    toasts(page).wait_for(timeout=5000)
    assert not page.evaluate("document.documentElement.classList.contains('site-loader-active')")


# ------------------------------------------------------------------ semua layout & role
LAYOUTS = [
    (None, "/"), (None, "/about"), (None, "/contact"), (None, "/jasa"), (None, "/jasa/{service}"), (None, "/seller/{seller}"),
    (None, "/login"), (None, "/register"), (None, "/forgot-password"),
    ("customer", "/akun/"), ("customer", "/akun/profil"), ("customer", "/akun/keamanan"), ("customer", "/akun/wishlist"),
    ("customer", "/akun/pesanan"), ("customer", "/akun/pesanan/{order}"), ("customer", "/akun/ulasan"),
    ("customer", "/akun/seller/"), ("customer", "/keranjang"), ("customer", "/pesanan/{order}/pembayaran"),
    ("seller", "/seller/jasa"), ("seller", "/seller/pesanan"), ("seller", "/seller/keuangan"), ("seller", "/seller/jasa/baru"),
    ("admin", "/admin/"), ("admin", "/admin/users"), ("admin", "/admin/seller-applications"), ("admin", "/admin/services"),
    ("admin", "/admin/orders"), ("admin", "/admin/reports"), ("admin", "/admin/reviews"), ("admin", "/admin/categories"),
]


@pytest.mark.parametrize("role,path", [pytest.param(r, p, id=f"{r or 'guest'}:{p}") for r, p in LAYOUTS])
def test_toast_works_on_every_layout_without_js_errors(new_page, live, role, path):
    page = new_page()
    ids = dict(live["ids"], seller=live["ids"]["seller"])
    if role:
        login_as(page, role)
    show(page, ("success", "Halo toast"), ("error", "Gagal toast"), next_=path.format(**ids))

    page.wait_for_selector(".nt-toast >> nth=1")
    page.wait_for_timeout(450)
    assert page.locator("[data-toast-region]").count() == 1
    assert page.locator("[data-toast-source]").count() == 0                                     # sumber sudah dikonsumsi
    assert page.locator(".nt-message").all_inner_texts() == ["Gagal toast", "Halo toast"]       # tiap pesan sekali, tanpa ganda

    # toast berada di atas elemen halaman mana pun (mis. header admin yang sticky, navbar)
    on_top = page.evaluate("""() => { const r = document.querySelector('.nt-toast').getBoundingClientRect();
        const el = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return !!(el && el.closest('.nt-toast')); }""")
    assert on_top
    assert page.errors == [], page.errors


# ------------------------------------------------------------------ alur nyata & hal yang tidak boleh berubah
def test_real_failed_login_on_auth_layout_shows_an_error_toast(new_page):
    page = new_page()
    page.goto(f"{page.base}/login")
    page.fill("input[name=identifier]", "tidak.ada@example.test")
    page.fill("input[name=password]", "password-salah")
    page.locator("form button[type=submit], form button:not([type])").first.click()
    t = toasts(page)
    t.wait_for()
    assert t.get_attribute("role") == "alert"
    assert t.locator(".nt-message").inner_text() == "Email/nomor HP atau password salah."
    assert toasts(page).count() == 1
    js_errors = [e for e in page.errors if "status of 401" not in e]     # 401 = respons gagal-login aplikasi, bukan error JS
    assert js_errors == [], js_errors


def test_confirm_dialog_still_works_alongside_toasts(new_page):
    page = new_page()
    login_as(page, "customer")
    show(page, ("success", "Toast tampil"), next_="/akun/")
    toasts(page).wait_for()
    url = page.url

    logout = page.locator("aside [data-confirm='Keluar dari akun?']")
    logout.click()
    dialog = page.locator("#confirmDialog")
    assert dialog.evaluate("d => d.open")                                                       # dialog konfirmasi terbuka
    assert page.locator("#confirmTitle").inner_text() == "Keluar dari akun?"
    page.locator("#confirmCancel").click()
    assert not dialog.evaluate("d => d.open")
    assert page.url == url                                                                       # batal: tidak keluar akun
    assert page.errors == [], page.errors


def test_inline_form_validation_is_not_turned_into_a_toast(new_page):
    page = new_page()
    page.goto(f"{page.base}/contact")
    page.locator("main form button[type=submit]").click()                                        # kolom wajib kosong
    page.wait_for_timeout(300)
    assert toasts(page).count() == 0
    assert page.evaluate("document.querySelector('#name').validity.valueMissing")               # validasi bawaan form tetap di kolom
    assert page.url.endswith("/contact")
