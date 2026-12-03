"""Toast Notification: integrasi server (tanpa browser).

Yang dijaga di sini:
  * semua layout/role memuat komponen toast tepat satu kali dan menampilkan flash Flask;
  * pesan flash hanya dikonsumsi satu kali per render (tidak ganda, tidak "bocor" ke halaman berikutnya);
  * pesan dari server ter-escape (XSS) dan kategori Flask tetap dipertahankan;
  * implementasi lama tidak kembali (tidak ada template lain yang membaca flash / merender alert sendiri);
  * berkas CSS/JS toast tersedia dan memenuhi aturan durasi, keamanan DOM, dan aksesibilitas.

Perilaku di browser (auto-dismiss, jeda saat hover, tombol close, tumpukan, mobile) ada di
tests/test_toast_browser.py.
"""
import re
from pathlib import Path

import pytest

from app import create_app
from app.extensions import db
from app.models import Category, Order, OrderItem, Service, ServicePackage, User

ROOT = Path(__file__).resolve().parent.parent
TEMPLATES = ROOT / "app" / "templates"
STATIC = ROOT / "app" / "static"

FLASHES = [("success", "Pesan sukses AAA"), ("error", "Pesan galat BBB"), ("warning", "Pesan peringatan CCC")]


# ------------------------------------------------------------------ fixtures
@pytest.fixture(scope="module")
def world():
    """Satu app + data contoh untuk seluruh modul (lebih cepat dari seed per tes)."""
    app = create_app({"TESTING": True, "SQLALCHEMY_DATABASE_URI": "sqlite://"})
    with app.app_context():
        db.create_all()

        def user(role, n):
            u = User(name=f"User {role}", email=f"{role}{n}@example.test", phone=f"0812000{n:04d}",
                     role=role, is_verified=True)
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
        ids = {"admin": admin.id, "seller": seller.id, "customer": customer.id, "service": svc.id, "order": order.id}
        yield app, ids
        db.session.remove()
        db.drop_all()


def client_as(world, role=None):
    app, ids = world
    c = app.test_client()
    if role:
        with c.session_transaction() as s:
            s["user_id"] = ids[role]
    return c


def put_flashes(client, flashes):
    """Meniru keadaan setelah flash() + redirect: pesan menunggu di session untuk render berikutnya."""
    with client.session_transaction() as s:
        s["_flashes"] = list(flashes)


def page_params():
    # path memakai placeholder ({service}, {order}, ...) yang diisi saat tes berjalan (id dibuat oleh fixture)
    paths = [
        (None, "/"), (None, "/about"), (None, "/contact"), (None, "/jasa"), (None, "/jasa/{service}"),
        (None, "/seller/{seller}"),
        (None, "/login"), (None, "/register"), (None, "/forgot-password"),
        ("customer", "/akun/"), ("customer", "/akun/profil"),
        ("customer", "/akun/keamanan"), ("customer", "/akun/wishlist"), ("customer", "/akun/pesanan"),
        ("customer", "/akun/pesanan/{order}"), ("customer", "/akun/ulasan"), ("customer", "/akun/seller/"),
        ("customer", "/keranjang"), ("customer", "/pesanan/{order}/pembayaran"),
        ("seller", "/seller/jasa"), ("seller", "/seller/jasa/baru"), ("seller", "/seller/jasa/{service}/edit"),
        ("seller", "/seller/pesanan"), ("seller", "/seller/keuangan"), ("seller", "/akun/seller/"),
        ("admin", "/admin/"), ("admin", "/admin/users"), ("admin", "/admin/seller-applications"),
        ("admin", "/admin/services"), ("admin", "/admin/services/new"), ("admin", "/admin/services/{service}/edit"),
        ("admin", "/admin/orders"), ("admin", "/admin/reports"), ("admin", "/admin/reviews"),
        ("admin", "/admin/categories"),
    ]
    return [pytest.param(role, path, id=f"{role or 'guest'}:{path}") for role, path in paths]


def resolve(world, path):
    _, ids = world
    return path.format(**ids)


def toast_items(html):
    """[(kategori, teks)] dari daftar sumber toast pada HTML hasil render."""
    return re.findall(r'<li data-toast-category="([^"]*)">(.*?)</li>', html, flags=re.S)


# ------------------------------------------------------------------ integrasi di semua halaman
@pytest.mark.parametrize("role,path", page_params())
def test_every_page_renders_each_flash_once_through_the_toast_component(world, role, path):
    c = client_as(world, role)
    put_flashes(c, FLASHES)
    res = c.get(resolve(world, path))
    assert res.status_code == 200, f"{path} -> {res.status_code}"
    html = res.get_data(as_text=True)

    # komponen terpasang tepat sekali (wadah, aset CSS dan JS)
    assert html.count("data-toast-region") == 1
    assert html.count("data-toast-source") == 1
    assert html.count("css/toast.css") == 1
    assert html.count("js/toast.js") == 1

    # tiap pesan muncul sekali dan kategorinya utuh
    assert [(c_, re.sub(r"\s+", " ", m).strip()) for c_, m in toast_items(html)] == [
        ("success", "Pesan sukses AAA"), ("error", "Pesan galat BBB"), ("warning", "Pesan peringatan CCC")]
    for _, text in FLASHES:
        assert html.count(text) == 1, f"'{text}' tampil {html.count(text)}x di {path}"


@pytest.mark.parametrize("role,path", page_params())
def test_flash_is_consumed_and_not_repeated_on_next_page(world, role, path):
    c = client_as(world, role)
    put_flashes(c, FLASHES[:1])
    c.get(resolve(world, path))
    again = c.get(resolve(world, path)).get_data(as_text=True)
    assert "data-toast-source" not in again          # daftar sumber tidak dirender bila tak ada pesan
    assert "Pesan sukses AAA" not in again
    assert again.count("data-toast-region") == 1       # wadah tetap ada untuk pemakaian lewat JS


# ------------------------------------------------------------------ alur nyata
def _csrf(client, path):
    return re.search(r'name="_csrf" value="([^"]+)"', client.get(path).get_data(as_text=True)).group(1)


def test_real_flash_then_redirect_shows_one_toast_after_redirect(world):
    _, ids = world
    c = client_as(world, "customer")
    token = _csrf(c, "/akun/wishlist")
    res = c.post(f"/akun/wishlist/{ids['service']}/tambah", data={"_csrf": token}, follow_redirects=True)
    assert res.status_code == 200
    html = res.get_data(as_text=True)
    assert toast_items(html) == [("success", "Jasa disimpan ke wishlist.")]
    assert html.count("Jasa disimpan ke wishlist.") == 1
    # dibuka ulang: tidak muncul lagi
    assert "Jasa disimpan ke wishlist." not in c.get("/akun/wishlist").get_data(as_text=True)


def test_pending_flash_survives_a_redirect_response_and_shows_on_the_final_page(world):
    """/akun/alamat hanya mengalihkan ke /akun/profil: respons 302 tidak boleh menghabiskan pesan."""
    c = client_as(world, "customer")
    put_flashes(c, [("warning", "Pesan lewat redirect")])
    first = c.get("/akun/alamat")
    assert first.status_code == 302
    final = c.get(first.headers["Location"]).get_data(as_text=True)
    assert toast_items(final) == [("warning", "Pesan lewat redirect")]


def test_flash_rendered_in_same_request_without_redirect_shows_once(world):
    c = client_as(world)
    token = _csrf(c, "/login")
    res = c.post("/login", data={"_csrf": token, "identifier": "tidak@ada.test", "password": "salah-salah"})
    assert res.status_code == 401
    html = res.get_data(as_text=True)
    assert toast_items(html) == [("error", "Email/nomor HP atau password salah.")]
    assert html.count("Email/nomor HP atau password salah.") == 1


def test_messages_on_pages_that_never_showed_flashes_before_are_not_lost(world):
    """Dulu halaman seller/keuangan/katalog tidak membaca flash, pesannya baru muncul di halaman lain."""
    for role, path in [("seller", "/seller/keuangan"), ("seller", "/seller/jasa"), (None, "/jasa"), (None, "/about")]:
        c = client_as(world, role)
        put_flashes(c, [("success", "Halo dari halaman lain")])
        assert toast_items(c.get(path).get_data(as_text=True)) == [("success", "Halo dari halaman lain")], path


# ------------------------------------------------------------------ keamanan & kategori
def test_server_messages_are_html_escaped(world):
    payload = '<img src=x onerror="window.__xss=1"><script>alert(1)</script> & "kutip"'
    c = client_as(world)
    put_flashes(c, [("error", payload)])
    html = c.get("/").get_data(as_text=True)
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html


def test_category_attribute_is_escaped_and_unknown_categories_pass_through(world):
    c = client_as(world)
    put_flashes(c, [('"><script>x</script>', "pesan"), ("message", "kategori bawaan Flask")])
    html = c.get("/").get_data(as_text=True)
    assert "<script>x</script>" not in html
    assert ("message", "kategori bawaan Flask") in toast_items(html)   # dipetakan ke "info" oleh toast.js


def test_toast_region_comes_before_page_content_for_keyboard_users(world):
    html = client_as(world).get("/").get_data(as_text=True)
    assert html.index("data-toast-region") < html.index("<main")


# ------------------------------------------------------------------ penjaga arsitektur
def _strip_jinja_comments(text):
    return re.sub(r"\{#.*?#\}", "", text, flags=re.S)


def test_only_the_flash_component_reads_flashed_messages():
    offenders = []
    for path in TEMPLATES.rglob("*.html"):
        if path.relative_to(TEMPLATES).as_posix() == "components/flash.html":
            continue
        if "get_flashed_messages" in _strip_jinja_comments(path.read_text(encoding="utf-8")):
            offenders.append(path.relative_to(TEMPLATES).as_posix())
    assert offenders == []


def test_python_code_does_not_read_flashes_either():
    offenders = [p.name for p in (ROOT / "app").rglob("*.py") if "get_flashed_messages" in p.read_text(encoding="utf-8")]
    assert offenders == []


def test_flash_component_is_included_only_by_the_two_root_layouts():
    users = sorted(
        p.relative_to(TEMPLATES).as_posix() for p in TEMPLATES.rglob("*.html")
        if "components/flash.html" in _strip_jinja_comments(p.read_text(encoding="utf-8"))
    )
    assert users == ["auth/_base.html", "base.html"]


def test_every_page_template_extends_a_layout_that_has_the_toast_component():
    """Template halaman wajib extends base.html / auth/_base.html (langsung atau lewat layout turunan)."""
    allowed_roots = {"base.html", "auth/_base.html"}
    layouts = {}   # nama -> template induk
    for p in TEMPLATES.rglob("*.html"):
        m = re.search(r'\{%\s*extends\s+"([^"]+)"', p.read_text(encoding="utf-8"))
        layouts[p.relative_to(TEMPLATES).as_posix()] = m.group(1) if m else None

    def root_of(name):
        seen = set()
        while layouts.get(name) and name not in seen:
            seen.add(name)
            name = layouts[name]
        return name

    standalone = {"components", "_macros.html", "_ui.html", "_confirm.html"}
    for name in layouts:
        if name in allowed_roots or any(part in name for part in standalone):
            continue
        assert root_of(name) in allowed_roots, f"{name} tidak berada di bawah layout yang memuat toast"


@pytest.mark.parametrize("legacy", [
    "border-emerald-200 bg-emerald-50", "border-green-200 bg-green-50", "bg-green-50 text-green-700",
])
def test_no_legacy_inline_flash_banners_remain(legacy):
    hits = []
    for p in TEMPLATES.rglob("*.html"):
        text = p.read_text(encoding="utf-8")
        # kelas hijau boleh dipakai untuk badge/status lain; yang dilarang adalah yang berdampingan dengan flash lama
        if legacy in text and re.search(r"\{\{\s*(msg|message)\s*\}\}", text):
            hits.append(p.relative_to(TEMPLATES).as_posix())
    assert hits == []


# ------------------------------------------------------------------ aset statis
def test_static_assets_are_served(world):
    c = client_as(world)
    css, js = c.get("/static/css/toast.css"), c.get("/static/js/toast.js")
    assert css.status_code == 200 and "text/css" in css.content_type
    assert js.status_code == 200 and "javascript" in js.content_type


def test_toast_js_durations_follow_the_spec():
    js = (STATIC / "js" / "toast.js").read_text(encoding="utf-8")
    for kind, ms in {"success": 4000, "info": 4000, "warning": 6000, "error": 6000}.items():
        assert re.search(rf"{kind}:\s*\{{[^}}]*duration:\s*{ms}\b", js), f"durasi {kind} harus {ms} ms"


def test_toast_js_never_uses_raw_html_apis():
    js = (STATIC / "js" / "toast.js").read_text(encoding="utf-8")
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "DOMParser"):
        assert forbidden not in js, f"toast.js tidak boleh memakai {forbidden}"


def test_toast_js_has_accessibility_and_motion_support():
    js = (STATIC / "js" / "toast.js").read_text(encoding="utf-8")
    css = (STATIC / "css" / "toast.css").read_text(encoding="utf-8")
    assert "'alert'" in js and "'status'" in js and "aria-atomic" in js
    assert "aria-label', 'Tutup notifikasi'" in js
    assert "Escape" in js
    assert "prefers-reduced-motion: reduce" in css and "prefers-reduced-motion" in js
    assert "safe-area-inset-top" in css and "safe-area-inset-right" in css


def test_toast_css_is_namespaced_and_sits_above_page_but_below_loader():
    css = (STATIC / "css" / "toast.css").read_text(encoding="utf-8")
    selectors = re.findall(r"(?m)^([^\s@/*{}][^{]*)\{", re.sub(r"/\*.*?\*/", "", css, flags=re.S))
    for sel in selectors:
        for part in sel.split(","):
            assert part.strip().startswith((".nt-", ":root")) or ".nt-" in part, f"selektor di luar namespace: {part.strip()}"
    z = int(re.search(r"--nt-z:\s*(\d+)", css).group(1))
    loader_z = int(re.search(r"z-index:\s*(\d+)", (STATIC / "css" / "site-loader.css").read_text(encoding="utf-8")).group(1))
    assert 50 < z < loader_z


def test_brand_palette_and_font_are_used():
    css = (STATIC / "css" / "toast.css").read_text(encoding="utf-8")
    for token in ("#2F7BF5", "#EAF3FF", "#1B2A4A", "Plus Jakarta Sans"):
        assert token in css


# ------------------------------------------------------------------ hal yang sengaja TIDAK jadi toast
def test_confirm_dialog_is_still_included_on_account_pages(world):
    html = client_as(world, "customer").get("/akun/").get_data(as_text=True)
    assert 'id="confirmDialog"' in html and "data-confirm" in html


def test_inline_status_and_field_validation_are_untouched(world):
    html = client_as(world, "customer").get("/akun/profil").get_data(as_text=True)
    assert "data-avatar-error" in html     # validasi foto profil tetap dekat input-nya
