"""QSE v150 QC 179 SHARE SINYAL KE X (Twitter). Akun X hanya untuk memposting: tanpa baca timeline, balas, like, follow, atau DM.

Alur: kartu sinyal disiarkan ke Telegram -> kartu() mencatat sinyal di SQLite (cepat, tanpa jaringan) -> thread pekerja di proses
listener mengerjakan sisanya: tanya admin (mode tanya) atau langsung masuk antrean (mode otomatis) -> antrean posting dengan jeda,
batas harian, dan backoff -> X. Hasil (TP, SL, batas waktu) dibaca dari candle 1 menit Bybit sejak sinyal terisi, jadi sentuhan sesaat dan
masa robot mati tidak terlewat (QC 194). Hasil dikabarkan ke Telegram dan diposting sebagai tweet baru di tab Postingan (X_HASIL_BALASAN=1 =
sebagai balasan tweet sinyalnya, kalau ditolak X otomatis jadi tweet baru).
Kegagalan X tidak pernah membuat bot Telegram error: semua jaringan X di thread terpisah dan dibungkus try/except.

Mode (tombol menu 🐦 Share X, atau /x): tanya (bawaan), otomatis, mati. Simulasi (bawaan NYALA): tweet hanya dikirim ke Telegram sebagai
pratinjau, tidak diposting. Pause darurat menghentikan semua posting seketika. Hanya pemilik catatan (admin) yang bisa mengubah atau menyetujui.

Kunci X tidak pernah ditulis di kode, log, atau Telegram. Disimpan di ~/qse_state/.env_x (chmod 600), dibaca langsung dari file
(bukan environment systemd) karena refresh token X berputar: tiap refresh menghasilkan refresh token baru yang ditulis ulang
secara atomic (file sementara lalu rename) di bawah file lock. Kalau .env_x belum ada, nilai awal dibaca dari environment (.env).

Biaya X pay-per-use (docs.x.com, Des 2026): post 0.015 USD, post berisi URL 0.200 USD. Karena itu tweet tidak pernah memuat URL.
Pengaturan (ENV, semua opsional): X_AKTIF=0 mati total, X_DRY_RUN=true paksa simulasi, X_JEDA_DETIK (60), X_MAKS_HARI (20),
X_TUNDA_MENIT (0, jeda posting sesudah Telegram), X_TIER_MIN (3 = LAPIS 1, IMORTAL, LEGEND), X_TANYA_MENIT (60), X_HASHTAG (#Crypto),
X_COBA (4), X_LIMIT_JAM (24, limit tidak terisi = batal), X_BATAS_JAM (30, sama dengan batas waktu robot)."""
import fcntl
import html
import json
import os
import random
import re
import sqlite3
import threading
import time
import unicodedata

import requests

STATE_DIR = os.environ.get("QSE_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
API = "https://api.x.com/2"
TOKEN_URL = API + "/oauth2/token"
KUNCI_X = ("X_CLIENT_ID", "X_CLIENT_SECRET", "X_ACCESS_TOKEN", "X_REFRESH_TOKEN", "X_REDIRECT_URI")
DISCLAIMER = "Bukan saran keuangan. Risiko ditanggung sendiri."
LARANG = [r"TERBUKTI", r"PASTI\s*PROFIT", r"\bAMBIL\b", r"\bELIT", r"100\s*%", r"\blot\s*[\d.,]+\s*x", r"\b[\d.,]+\s*x\s*lot",
          r"https?://", r"\bPF\b", r"win\s*rate"]
_LOCK = threading.Lock()
_THREAD = {"t": None}


class XError(Exception):
    def __init__(self, kode, pesan, reset=None):
        super().__init__(f"{kode}: {pesan}")
        self.kode, self.pesan, self.reset = kode, pesan, reset


# ---------- pengaturan ----------
def _n(k, d, cast=float):
    try:
        return cast(os.environ.get(k, d))
    except (TypeError, ValueError):
        return cast(d)


def conf():
    return dict(jeda=_n("X_JEDA_DETIK", 60), maks_hari=_n("X_MAKS_HARI", 20, int), tunda=_n("X_TUNDA_MENIT", 0),
                tier_min=_n("X_TIER_MIN", 3, int), tanya=_n("X_TANYA_MENIT", 60), coba=_n("X_COBA", 4, int),
                limit_jam=_n("X_LIMIT_JAM", 24), batas_jam=_n("X_BATAS_JAM", 30),
                hashtag=" ".join(os.environ.get("X_HASHTAG", "#Crypto").split()[:1]))


def _p_setelan():
    return os.path.join(STATE_DIR, "x_setelan.json")


def setelan():
    d = dict(mode="tanya", simulasi=True, pause=False, alasan="", kabar={})
    try:
        with open(_p_setelan()) as f:
            d.update(json.load(f))
    except FileNotFoundError:
        return d
    except Exception as ex:
        __import__("config").diam("qse_x.py:setelan", ex)
    if os.environ.get("X_DRY_RUN", "").lower() in ("1", "true", "ya"):
        d["simulasi"] = True
    return d


def ubah_setelan(**kw):
    with _LOCK:
        d = setelan()
        d.update(kw)
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(_p_setelan() + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(_p_setelan() + ".tmp", _p_setelan())
    return d


def hidup():
    return os.environ.get("X_AKTIF", "1") != "0"


# ---------- kunci dan token ----------
def _p_env():
    return os.path.join(STATE_DIR, ".env_x")


def _baca_env():
    d = {}
    try:
        with open(_p_env()) as f:
            for ln in f:
                ln = ln.strip()
                if ln and not ln.startswith("#") and "=" in ln:
                    k, v = ln.split("=", 1)
                    d[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    for k in KUNCI_X:
        if not d.get(k) and os.environ.get(k):
            d[k] = os.environ[k]
    return d


def _tulis_env(baru):
    """Tulis ulang .env_x secara atomic. Pemanggil memegang _kunci()."""
    d = _baca_env()
    d.update({k: str(v) for k, v in baru.items() if v is not None})
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = _p_env() + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# QSE X API. Rahasia, jangan dibagikan. Token diperbarui otomatis oleh robot.\n")
        for k, v in d.items():
            f.write(f"{k}={v}\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, _p_env())
    os.chmod(_p_env(), 0o600)


class _kunci:
    """File lock antar proses dan antar thread untuk refresh token."""
    def __enter__(self):
        os.makedirs(STATE_DIR, exist_ok=True)
        self.f = open(_p_env() + ".lock", "a")
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def _aman(teks):
    """Samarkan token dan rahasia di teks log atau pesan."""
    t = str(teks or "")
    for k, v in _baca_env().items():
        if v and len(v) >= 8 and k in KUNCI_X[:4]:
            t = t.replace(v, "***")
    return re.sub(r"[A-Za-z0-9_\-]{40,}", "***", t)


def refresh_token(lama=None):
    """Tukar refresh token dengan access token baru. Refresh token baru langsung disimpan (berputar).
    lama = access token yang ditolak. Kalau proses lain sudah memperbarui, pakai token baru itu tanpa refresh lagi."""
    with _kunci():
        e = _baca_env()
        if lama and e.get("X_ACCESS_TOKEN") and e["X_ACCESS_TOKEN"] != lama:
            return e["X_ACCESS_TOKEN"]
        if not e.get("X_REFRESH_TOKEN") or not e.get("X_CLIENT_ID"):
            raise XError("TOKEN", "X_REFRESH_TOKEN atau X_CLIENT_ID kosong di .env_x")
        auth = (e["X_CLIENT_ID"], e["X_CLIENT_SECRET"]) if e.get("X_CLIENT_SECRET") else None
        try:
            r = requests.post(TOKEN_URL, data={"grant_type": "refresh_token", "refresh_token": e["X_REFRESH_TOKEN"],
                                               "client_id": e["X_CLIENT_ID"]}, auth=auth, timeout=20)
        except requests.RequestException as ex:
            raise XError("JARINGAN", _aman(ex))
        if r.status_code != 200:
            raise XError("REFRESH", f"HTTP {r.status_code}: {_aman(r.text)[:200]}")
        js = r.json()
        baru = {"X_ACCESS_TOKEN": js["access_token"], "X_ACCESS_EXP": int(time.time() + int(js.get("expires_in") or 7200)),
                "X_REFRESH_TOKEN": js.get("refresh_token"), "X_SCOPE": js.get("scope")}
        _tulis_env(baru)
        return js["access_token"]


def _token():
    e = _baca_env()
    tok = e.get("X_ACCESS_TOKEN")
    try:
        exp = float(e.get("X_ACCESS_EXP") or 0)
    except ValueError:
        exp = 0
    if not tok or (exp and time.time() > exp - 300):
        tok = refresh_token(tok)
    return tok


def _kelas(r):
    """Kode HTTP X -> jenis error. Bentuk pesan error X bisa berubah, jadi dicek dari kode dan kata kunci."""
    tx = (r.text or "").lower()
    if r.status_code == 402 or any(k in tx for k in ("credit", "payment", "billing", "spend cap", "usagecap", "usage cap")):
        return "KREDIT"
    if r.status_code == 403 and "duplicate" in tx:
        return "DUPLIKAT"
    if r.status_code in (401, 403):
        return "IZIN"
    if r.status_code == 429:
        return "LIMIT"
    if r.status_code >= 500:
        return "SERVER"
    return "DITOLAK"


def _panggil(metode, url, **kw):
    """Satu permintaan ke X dengan refresh saat 401, backoff + jitter untuk 429 dan 5xx. Return response sukses atau XError."""
    tok = _token()
    segar = False
    c = conf()
    for i in range(max(c["coba"], 1)):
        try:
            r = requests.request(metode, url, headers={"Authorization": f"Bearer {tok}"}, timeout=40, **kw)
        except requests.RequestException as ex:
            if i + 1 >= c["coba"]:
                raise XError("JARINGAN", _aman(ex))
            time.sleep(min(2 ** i * 5, 120) + random.uniform(0, 3))
            continue
        _catat_limit(r)
        if 200 <= r.status_code < 300:
            return r
        if r.status_code == 401 and not segar:
            tok, segar = refresh_token(tok), True
            continue
        k = _kelas(r)
        if k in ("LIMIT", "SERVER"):
            reset = r.headers.get("x-rate-limit-reset")
            tunggu = (float(reset) - time.time() + 1) if (k == "LIMIT" and reset) else min(2 ** i * 5, 120) + random.uniform(0, 3)
            if tunggu > 300 or i + 1 >= c["coba"]:
                raise XError(k, f"HTTP {r.status_code}", reset=time.time() + max(tunggu, 60))
            time.sleep(max(tunggu, 1))
            continue
        raise XError(k, f"HTTP {r.status_code}: {_aman(r.text)[:200]}")
    raise XError("GAGAL", "batas percobaan habis")


def _catat_limit(r):
    sisa, reset = r.headers.get("x-rate-limit-remaining"), r.headers.get("x-rate-limit-reset")
    if sisa is not None and reset:
        try:
            if int(sisa) <= 0:
                ubah_setelan(limit_reset=float(reset))
        except ValueError:
            pass


# ---------- hitung karakter dan teks ----------
def panjang_x(t):
    """Hitungan X (twitter-text v3): huruf Latin 1, emoji dan CJK 2, URL 23."""
    t = unicodedata.normalize("NFC", t)
    t = re.sub(r"https?://\S+", "x" * 23, t)
    n = 0
    for ch in t:
        o = ord(ch)
        n += 1 if (o <= 4351 or 8192 <= o <= 8205 or 8208 <= o <= 8223 or 8242 <= o <= 8247) else 2
    return n


def cek_kata(t):
    """Kata terlarang (menjanjikan, menyuruh, klaim performa, URL). Return daftar pola yang kena."""
    return [p for p in LARANG if re.search(p, t, re.I)]


def _fx(x):
    return f"{x:.6g}" if x else "-"


def _rakit(inti, opsional):
    """Pasang bagian opsional selama muat 280. Disclaimer ada di inti, tidak pernah dipangkas."""
    t = "\n".join(inti)
    for o in opsional:
        if panjang_x(t + "\n" + o) <= 280:
            t += "\n" + o
    if panjang_x(t) > 280:
        raise XError("PANJANG", f"tweet {panjang_x(t)} karakter")
    bad = cek_kata(t)
    if bad:
        raise XError("KATA", f"kata terlarang {bad}")
    return t


def teks_sinyal(s):
    kd = s["sym"].replace("USDT", "")
    inti = [f"{s['sym']} {s['arah']}", f"Entry {s.get('tipe') or 'Limit'}", f"Entry : {_fx(s['entry'])}", f"TP : {_fx(s['tp'])}",
            f"SL : {_fx(s['sl'])}", f"ID {s['id']} | {time.strftime('%H:%M', time.gmtime(s['t'] + 7 * 3600))} WIB", DISCLAIMER]
    tag = conf()["hashtag"]
    return _rakit(inti, [" ".join(x for x in (tag, "#" + re.sub(r"[^A-Za-z0-9]", "", kd)) if x)])


def teks_hasil(s, status, px):
    L = s["arah"] == "LONG"
    pct = (px / s["entry"] - 1) * 100 * (1 if L else -1) if s["entry"] else 0
    jam = time.strftime(" (%d/%m %H:%M WIB)", time.gmtime(s["t_hasil"] + 7 * 3600)) if s.get("t_hasil") else ""
    ket = {"TP": f"TP kena di {_fx(px)}", "SL": f"SL kena di {_fx(px)}",
           "WAKTU": f"Ditutup batas waktu {conf()['batas_jam']:g} jam di {_fx(px)}"}[status]
    return _rakit([f"{s['sym']} {s['arah']} | ID {s['id']}", f"Hasil: {ket}{jam}", f"{pct:+.2f}% dari entry", DISCLAIMER], [])


# ---------- gambar chart sederhana ----------
def gambar_x(sym, arah, entry, sl, tp, df=None):
    """PNG candle 4J dengan trendline, struktur (BOS atau CHOCH), order block, garis entry, TP, SL. Tanpa indikator QSE."""
    import numpy as np
    import qse_gambar as G
    try:
        if df is None:
            import bybit_fetch as B
            df = B._raw(sym, "240", 120)
            df = df[df.index <= int(time.time() * 1000)]
        if df is None or len(df) < 30:
            return None
        d = df.iloc[-80:]
        o, h, l, c = (d[k].values.astype(float) for k in ("open", "high", "low", "close"))
        n = len(c)
        W, H, KANAN, ATAS, BAWAH = 900, 520, 130, 34, 500
        lv = [x for x in (entry, sl, tp) if x]
        lo, hi = min(l.min(), *lv), max(h.max(), *lv)
        pad = (hi - lo) * 0.06 or hi * 0.01
        lo, hi = lo - pad, hi + pad
        y_ = lambda p: int(round((hi - p) / (hi - lo) * (BAWAH - ATAS))) + ATAS
        img = np.zeros((H, W, 3), np.uint8)
        img[:] = G.BG
        pw = W - KANAN
        for k in range(1, 6):
            img[ATAS + int((BAWAH - ATAS) * k / 6), :pw] = G.GRID
        lebar = pw / n
        xm = [int(i * lebar + lebar / 2) for i in range(n)]

        def kotak(i0, a, b, warna, alpha=0.22):
            ya, yb = sorted((y_(a), y_(b)))
            xa = int(i0 * lebar)
            if yb > ya and pw > xa:
                blk = img[ya:yb + 1, xa:pw].astype(float)
                img[ya:yb + 1, xa:pw] = (blk * (1 - alpha) + np.array(warna) * alpha).astype(np.uint8)

        L = arah == "LONG"
        sw_hi = [i for i in range(3, n - 3) if h[i] == h[i - 3:i + 4].max()]
        sw_lo = [i for i in range(3, n - 3) if l[i] == l[i - 3:i + 4].min()]
        # struktur: swing terakhir yang ditembus close searah sinyal
        piv, vals, bos = (sw_hi, h, None) if L else (sw_lo, l, None)
        for i in reversed(piv):
            j = next((k for k in range(i + 1, n) if (c[k] > h[i] if L else c[k] < l[i])), None)
            if j is not None:
                sbl = [p for p in piv if p < i]
                choch = bool(sbl) and ((vals[sbl[-1]] > vals[i]) if L else (vals[sbl[-1]] < vals[i]))
                bos = (i, j, "CHOCH" if choch else "BOS")
                break
        if bos:
            i, j, lab = bos
            k0 = next((k for k in range(j - 1, max(i - 8, 0) - 1, -1) if (c[k] < o[k] if L else c[k] > o[k])), None)
            if k0 is not None:          # order block: candle lawan terakhir sebelum dorongan yang menembus struktur
                kotak(k0, l[k0], h[k0], G.NAIK if L else G.TURUN, 0.25)
                G._teks(img, xm[k0] + 4, y_(h[k0]) - 14 if L else y_(l[k0]) + 4, "OB", G.NAIK if L else G.TURUN, 2)
            yb = y_(vals[i])
            for x in range(xm[i], xm[j], 8):
                img[yb, x:x + 4] = (230, 230, 230)
            G._teks(img, (xm[i] + xm[j]) // 2 - 12, yb - 14 if L else yb + 5, lab, (230, 230, 230), 2)
        for i in range(n):          # candle
            x0 = int(i * lebar + lebar * 0.15)
            x1 = max(x0 + 1, int((i + 1) * lebar - lebar * 0.15))
            w_ = G.NAIK if c[i] >= o[i] else G.TURUN
            img[min(y_(h[i]), y_(l[i])):max(y_(h[i]), y_(l[i])) + 1, xm[i]] = w_
            a, b = sorted((y_(o[i]), y_(c[i])))
            img[a:b + 1, x0:x1] = w_
        tl = None          # trendline: LONG = higher low (support naik), cadangan resistance turun. SHORT kebalikannya
        for pts, pv, naik in (((sw_lo, l, True), (sw_hi, h, False)) if L else ((sw_hi, h, False), (sw_lo, l, True))):
            for a2 in range(len(pts) - 1, 0, -1):
                i2 = pts[a2]
                i1 = next((p for p in reversed(pts[:a2]) if (pv[i2] > pv[p] if naik else pv[i2] < pv[p])), None)
                if i1 is not None and n - i1 <= 70:
                    tl = (i1, i2, pv)
                    break
            if tl:
                break
        if tl:
            i1, i2, pv = tl
            m = (pv[i2] - pv[i1]) / (i2 - i1)
            ks = [k for k in range(i1, n) if ATAS <= y_(pv[i1] + m * (k - i1)) <= BAWAH]
            if len(ks) >= 2:
                G._garis(img, [xm[k] for k in ks], [y_(pv[i1] + m * (k - i1)) for k in ks], (255, 214, 0), 2)
        for nm, p, col in (("ENTRY", entry, G.WARNA["entry"]), ("TP", tp, G.WARNA["tp"]), ("SL", sl, G.WARNA["sl"])):
            if not p:
                continue
            y = min(max(y_(p), ATAS), BAWAH - 3)
            img[y:y + 2, :pw] = col
            img[max(y - 7, 0):max(y - 7, 0) + 14, pw + 2:W - 2] = col
            G._teks(img, pw + 5, max(y - 5, 0), f"{nm} {G._angka(p)}", G.BG, 2)
        G._teks(img, 8, 8, f"{sym.replace('USDT', '')} {arah} 4J", G.WARNA["teks"], 3)
        G._teks(img, pw - 70, H - 16, "QSE", (90, 95, 110), 2)
        return G._png(img)
    except Exception as ex:
        print("[WARN] gambar x", sym, ex)
        return None


# ---------- API posting ----------
def upload_gambar(png):
    r = _panggil("POST", API + "/media/upload", files={"media": ("chart.png", png, "image/png")},
                 data={"media_category": "tweet_image"})
    mid = ((r.json() or {}).get("data") or {}).get("id")
    if not mid:
        raise XError("MEDIA", "id media kosong")
    return mid


def post_tweet(text, media_ids=None, reply_to=None):
    if panjang_x(text) > 280 or cek_kata(text):
        raise XError("KATA", "teks tidak lolos pemeriksaan panjang atau kata")
    body = {"text": text}
    if media_ids:
        body["media"] = {"media_ids": list(media_ids)}
    if reply_to:
        body["reply"] = {"in_reply_to_tweet_id": str(reply_to)}
    r = _panggil("POST", API + "/tweets", json=body)
    return str(((r.json() or {}).get("data") or {}).get("id") or "")


def post_tweet_with_image(text, image, reply_to=None):
    """image = bytes PNG atau path. Upload gagal = tweet teks saja. Return (id, bergambar, catatan_gagal)."""
    png = image
    if isinstance(image, str):
        with open(image, "rb") as f:
            png = f.read()
    catatan = ""
    mid = None
    if png:
        try:
            mid = upload_gambar(png)
        except XError as ex:
            if ex.kode == "KREDIT":
                raise
            catatan = f"{ex.kode}: {ex.pesan}"
    return post_tweet(text, [mid] if mid else None, reply_to), bool(mid), catatan


def post_thread(tweets, image=None):
    ids, prev = [], None
    for i, t in enumerate(tweets):
        if i == 0 and image:
            prev = post_tweet_with_image(t, image)[0]
        else:
            prev = post_tweet(t, reply_to=prev)
        ids.append(prev)
    return ids


def cek_koneksi():
    r = _panggil("GET", API + "/users/me")
    u = (r.json() or {}).get("data") or {}
    return u.get("username"), _baca_env().get("X_SCOPE", "")


# ---------- penyimpanan ----------
def _db():
    os.makedirs(STATE_DIR, exist_ok=True)
    c = sqlite3.connect(os.path.join(STATE_DIR, "x_antre.db"), timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("""CREATE TABLE IF NOT EXISTS sinyal(id TEXT PRIMARY KEY, kunci TEXT UNIQUE, sym TEXT, arah TEXT, tipe TEXT, entry REAL,
                 sl REAL, tp REAL, tier INT, t REAL, status TEXT, keputusan TEXT, msg_id TEXT, tweet_id TEXT, t_post REAL,
                 t_isi REAL, hasil TEXT, px_hasil REAL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS antre(no INTEGER PRIMARY KEY AUTOINCREMENT, sid TEXT, jenis TEXT, due REAL, coba INT DEFAULT 0,
                 status TEXT DEFAULT 'tunggu', alasan TEXT, t_selesai REAL, UNIQUE(sid, jenis))""")
    ada = {r["name"] for r in c.execute("PRAGMA table_info(sinyal)")}
    for k in ("t_hasil", "cek_t"):          # QC 194: jam hasil dan batas candle yang sudah diperiksa
        if k not in ada:
            try:
                c.execute(f"ALTER TABLE sinyal ADD COLUMN {k} REAL")
            except sqlite3.OperationalError as ex:
                if "duplicate" not in str(ex).lower():
                    raise
    return c


def _sql(q, a=(), satu=False, tulis=False):
    c = _db()
    try:
        cur = c.execute(q, a)
        if tulis:
            c.commit()
            return cur.rowcount
        r = cur.fetchone() if satu else cur.fetchall()
        return dict(r) if (satu and r) else ([dict(x) for x in r] if not satu else None)
    finally:
        c.close()


def _antre(sid, jenis, due=None):
    return _sql("INSERT OR IGNORE INTO antre(sid, jenis, due) VALUES(?,?,?)", (sid, jenis, due or time.time()), tulis=True)


def _tier(s):
    return 5 if s.get("legend") else 4 if s.get("imortal") else {1: 3, 2: 2, 3: 1}.get(s.get("lapis"), 0)


def kartu(teks, now=None):
    """Dipanggil sesudah kartu sinyal disiarkan ke Telegram. Tanpa jaringan: hanya catat. Return id sinyal atau None."""
    st = setelan()
    if not hidup() or st.get("mode") == "mati":
        return None
    try:
        import qse_auto as AU
        import qse_btcmap as BM
        s = AU.baca_kartu(teks)
        if not s or _tier(s) < conf()["tier_min"]:
            return None
        tp = BM.level_dari_kartu(teks).get("tp") or s.get("tps")
        if not tp:
            return None
        now = now or time.time()
        kd = s["sym"].replace("USDT", "")
        kunci = f"{s['sym']}|{s['arah']}|{s['entry']:.8g}|{s['sl']:.8g}|{time.strftime('%Y%m%d', time.gmtime(now + 7 * 3600))}"
        with _LOCK:
            if _sql("SELECT id FROM sinyal WHERE kunci=?", (kunci,), satu=True):
                return None          # idempotency: kartu yang sama tidak diposting dua kali
            tgl = time.strftime("%m%d", time.gmtime(now + 7 * 3600))
            nn = len(_sql("SELECT id FROM sinyal WHERE id LIKE ?", (f"{kd}-{tgl}-%",))) + 1
            sid = f"{kd}-{tgl}-{nn:02d}"
            _sql("INSERT INTO sinyal(id, kunci, sym, arah, entry, sl, tp, tier, t, status, keputusan) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                 (sid, kunci, s["sym"], s["arah"], s["entry"], s["sl"], tp, _tier(s), now, "BARU",
                  "ya" if st["mode"] == "otomatis" else "tanya"), tulis=True)
        if st["mode"] == "otomatis":
            _antre(sid, "sinyal", now + conf()["tunda"] * 60)
        _mulai()
        return sid
    except Exception as ex:
        __import__("config").diam("qse_x.py:kartu", ex)
        return None


# ---------- Telegram ----------
def _tg(metode, **data):
    try:
        import qse_menu as QM
        return QM._api(metode, **data) or {}
    except Exception as ex:
        print("[WARN] x telegram", _aman(ex))
        return {}


def _tg_foto(png, caption, markup=None):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat or not png:
        return {}
    try:
        data = {"chat_id": chat, "caption": caption[:1000], "parse_mode": "HTML"}
        if markup:
            data["reply_markup"] = json.dumps(markup)
        return requests.post(f"https://api.telegram.org/bot{token}/sendPhoto", data=data,
                             files={"photo": ("chart.png", png, "image/png")}, timeout=30).json()
    except Exception as ex:
        print("[WARN] x foto", _aman(ex))
        return {}


def _kabar(teks, kunci=None, jam=6):
    """Notifikasi admin ke grup. kunci = kabar yang sama tidak diulang dalam `jam` jam."""
    if kunci:
        kb = setelan().get("kabar", {})
        if time.time() - float(kb.get(kunci, 0)) < jam * 3600:
            return
        kb[kunci] = time.time()
        ubah_setelan(kabar=kb)
    _tg("sendMessage", text="🐦 <b>QSE v150 | SHARE X</b>\n" + teks, parse_mode="HTML")


def _pemilik():
    try:
        import qse_saya as SY
        return str(SY._peng().get("pemilik") or "")
    except Exception:
        return ""


def _admin(uid):
    p = _pemilik()
    return not p or str(uid) == p


def _harga(sym):
    try:
        import qse_auto as AU
        return AU.harga_bybit(sym)
    except Exception:
        return 0.0


def _isi_tipe(s):
    if s.get("tipe"):
        return s
    px = _harga(s["sym"])
    s["tipe"] = "Market" if px and abs(px - s["entry"]) / s["entry"] <= 0.002 else "Limit"
    _sql("UPDATE sinyal SET tipe=? WHERE id=?", (s["tipe"], s["id"]), tulis=True)
    return s


def _tanya(s):
    s = _isi_tipe(s)
    tw = teks_sinyal(s)
    mk = {"inline_keyboard": [[{"text": "✅ Share ke X", "callback_data": f"x:ya:{s['id']}"},
                               {"text": "❌ Jangan", "callback_data": f"x:no:{s['id']}"}]]}
    cap = (f"🐦 <b>SHARE KE X?</b> {html.escape(s['sym'])} {s['arah']}\n<pre>{html.escape(tw)}</pre>\n"
           f"Hanya admin yang bisa memilih. Kedaluwarsa {conf()['tanya']:g} menit.")
    png = gambar_x(s["sym"], s["arah"], s["entry"], s["sl"], s["tp"])
    js = _tg_foto(png, cap, mk) if png else {}
    if not js.get("ok"):
        js = _tg("sendMessage", text=cap, parse_mode="HTML", reply_markup=mk)
    mid = (js.get("result") or {}).get("message_id")
    _sql("UPDATE sinyal SET status='DITANYA', msg_id=? WHERE id=?", (f"{'f' if (js.get('result') or {}).get('photo') else 't'}{mid or ''}", s["id"]),
         tulis=True)


def _ganti_pesan(s, teks):
    mid = s.get("msg_id") or ""
    if len(mid) < 2:
        return
    if mid[0] == "f":
        _tg("editMessageCaption", message_id=int(mid[1:]), caption=teks, parse_mode="HTML")
    else:
        _tg("editMessageText", message_id=int(mid[1:]), text=teks, parse_mode="HTML")


def putuskan(sid, ya, uid=""):
    s = _sql("SELECT * FROM sinyal WHERE id=?", (sid,), satu=True)
    if not s or s["keputusan"] != "tanya":
        return "Sinyal ini sudah diputuskan atau kedaluwarsa."
    if not _admin(uid):
        return "Hanya admin yang bisa memilih."
    if time.time() - s["t"] > conf()["tanya"] * 60:
        _sql("UPDATE sinyal SET keputusan='kedaluwarsa', status='BATAL' WHERE id=?", (sid,), tulis=True)
        _ganti_pesan(s, f"⌛ {s['sym']} {s['arah']}: waktu memilih habis, tidak dishare.")
        return "Waktu memilih habis."
    if ya:
        _sql("UPDATE sinyal SET keputusan='ya' WHERE id=?", (sid,), tulis=True)
        _antre(sid, "sinyal", time.time() + conf()["tunda"] * 60)
        _ganti_pesan(s, f"✅ {s['sym']} {s['arah']} masuk antrean X (ID {sid})."
                     + (" Mode simulasi: hanya pratinjau." if setelan()["simulasi"] else ""))
        return "Masuk antrean X"
    _sql("UPDATE sinyal SET keputusan='tidak', status='BATAL' WHERE id=?", (sid,), tulis=True)
    _ganti_pesan(s, f"❌ {s['sym']} {s['arah']} tidak dishare ke X.")
    return "Tidak dishare"


def dari_update(cq, uid, nama=""):
    """Dipanggil listener sebelum menu. Return True kalau tombol ini milik Share X."""
    if not cq or not (cq.get("data") or "").startswith("x:"):
        return False
    _, pil, sid = (cq.get("data") + "::").split(":")[:3]
    try:
        jawab = putuskan(sid, pil == "ya", uid)
    except Exception as ex:
        __import__("config").diam("qse_x.py:putuskan", ex)
        jawab = "Gagal diproses"
    _tg("answerCallbackQuery", callback_query_id=cq.get("id"), chat_id=None, text=jawab[:190])
    return True


# ---------- pekerja ----------
def _mulai():
    if os.environ.get("X_TANPA_THREAD") == "1":
        return
    t = _THREAD["t"]
    if t and t.is_alive():
        return
    _THREAD["t"] = threading.Thread(target=_loop, daemon=True, name="qse-x")
    _THREAD["t"].start()


def _loop():
    while True:
        try:
            kerja()
        except Exception as ex:
            print("[WARN] x pekerja", _aman(ex), flush=True)
        time.sleep(5)


def _hari_ini():
    t0 = time.time() + 7 * 3600
    return t0 - t0 % 86400 - 7 * 3600


def kerja(now=None):
    """Satu putaran pekerja: kirim pertanyaan yang tertunda, lalu satu posting dari antrean. Return keterangan singkat."""
    now = now or time.time()
    st = setelan()
    if not hidup():
        return "mati"
    for s in _sql("SELECT * FROM sinyal WHERE status='BARU' AND keputusan='tanya'"):
        if now - s["t"] > conf()["tanya"] * 60 or st.get("mode") == "mati":
            _sql("UPDATE sinyal SET status='BATAL', keputusan='kedaluwarsa' WHERE id=?", (s["id"],), tulis=True)
        else:
            _tanya(s)
    for s in _sql("SELECT * FROM sinyal WHERE status='DITANYA' AND keputusan='tanya'"):
        if now - s["t"] > conf()["tanya"] * 60:
            _sql("UPDATE sinyal SET status='BATAL', keputusan='kedaluwarsa' WHERE id=?", (s["id"],), tulis=True)
            _ganti_pesan(s, f"⌛ {s['sym']} {s['arah']}: waktu memilih habis, tidak dishare.")
    if st.get("pause"):
        return "pause"
    if float(st.get("limit_reset") or 0) > now:
        return "limit"
    sim = st.get("simulasi")
    if not sim and now - float(st.get("akhir_post") or 0) < conf()["jeda"]:
        return "jeda"
    job = _sql("SELECT * FROM antre WHERE status='tunggu' AND due<=? ORDER BY due, no LIMIT 1", (now,), satu=True)
    if not job:
        return "kosong"
    if not sim:
        n_hari = _sql("SELECT COUNT(*) n FROM antre WHERE status='selesai' AND t_selesai>=? AND alasan NOT LIKE 'SIM%'",
                      (_hari_ini(),), satu=True)["n"]
        if n_hari >= conf()["maks_hari"]:
            _kabar(f"Batas harian {conf()['maks_hari']} posting tercapai. Sisa antrean dikirim besok.", "maks_hari", 12)
            _sql("UPDATE antre SET due=? WHERE no=?", (_hari_ini() + 86400 + 60, job["no"]), tulis=True)
            return "maks"
    s = _sql("SELECT * FROM sinyal WHERE id=?", (job["sid"],), satu=True)
    if not s:
        _sql("UPDATE antre SET status='lewat', alasan='sinyal hilang' WHERE no=?", (job["no"],), tulis=True)
        return "lewat"
    try:
        if job["jenis"] == "sinyal":
            s = _isi_tipe(s)
            tw = teks_sinyal(s)
            png = gambar_x(s["sym"], s["arah"], s["entry"], s["sl"], s["tp"])
            if sim:
                tid, ber, cat = f"SIM-{s['id']}", bool(png), ""
                cap = f"🧪 <b>SIMULASI X</b> (tidak diposting)\n<pre>{html.escape(tw)}</pre>"
                if not (png and _tg_foto(png, cap).get("ok")):
                    _tg("sendMessage", text=cap, parse_mode="HTML")
            else:
                tid, ber, cat = post_tweet_with_image(tw, png)
                if cat:
                    _kabar(f"Upload gambar gagal ({html.escape(cat)}), tweet dikirim teks saja. Kalau IZIN: token belum punya "
                           "scope media.write, jalankan ulang x_izin.py.", "media", 24)
            st_baru = "TERISI" if s["tipe"] == "Market" else "MENUNGGU"
            _sql("UPDATE sinyal SET tweet_id=?, t_post=?, status=?, t_isi=? WHERE id=?",
                 (tid, now, st_baru, now if st_baru == "TERISI" else None, s["id"]), tulis=True)
        else:
            tw = teks_hasil(s, s["hasil"], s["px_hasil"])
            if sim:
                tid = f"SIM-{s['id']}-H"
                _tg("sendMessage", text=f"🧪 <b>SIMULASI X</b> balasan hasil (tidak diposting)\n<pre>{html.escape(tw)}</pre>", parse_mode="HTML")
            else:
                rep = s["tweet_id"] if s.get("tweet_id") and os.environ.get("X_HASIL_BALASAN") == "1" else None
                try:
                    tid = post_tweet(tw, reply_to=rep)
                except XError as ex:
                    if not rep or ex.kode not in ("IZIN", "DITOLAK"):
                        raise
                    tid = post_tweet(tw)          # QC 194: balasan ditolak X, kirim sebagai tweet biasa
        _sql("UPDATE antre SET status='selesai', alasan=?, t_selesai=? WHERE no=?", ("SIM" if sim else f"ok {tid}", now, job["no"]),
             tulis=True)
        if not sim:
            ubah_setelan(akhir_post=now)
        print(f"[X] {'SIMULASI' if sim else 'POST'} {job['jenis']} {s['id']}", flush=True)
        return "ok"
    except XError as ex:
        return _gagal(job, s, ex, now)


def _gagal(job, s, ex, now):
    nama = f"{s['sym']} {s['arah']} ({job['jenis']})"
    if ex.kode == "DUPLIKAT":
        _sql("UPDATE antre SET status='lewat', alasan='duplikat' WHERE no=?", (job["no"],), tulis=True)
        return "duplikat"
    if ex.kode == "KREDIT":
        ubah_setelan(pause=True, alasan="kredit X habis atau batas belanja tercapai")
        _kabar(f"⛔ Posting X DIHENTIKAN: kredit habis atau spending limit tercapai ({html.escape(ex.pesan[:120])}). "
               "Isi kredit di console.x.com lalu tekan ▶️ Lanjut di menu 🐦 Share X.")
        return "kredit"
    if ex.kode in ("LIMIT", "SERVER", "JARINGAN") and job["coba"] + 1 < conf()["coba"]:
        _sql("UPDATE antre SET coba=coba+1, due=? WHERE no=?",
             (ex.reset or now + min(2 ** job["coba"] * 60, 1800) + random.uniform(0, 30), job["no"]), tulis=True)
        if ex.kode == "LIMIT" and ex.reset:
            ubah_setelan(limit_reset=ex.reset)
        return "ulang"
    if ex.kode in ("TOKEN", "REFRESH"):
        ubah_setelan(pause=True, alasan="token X tidak bisa diperbarui")
        _kabar(f"⛔ Token X tidak bisa diperbarui ({html.escape(ex.pesan[:120])}). Jalankan python3 x_izin.py di VPS, lalu ▶️ Lanjut.")
        return "token"
    _sql("UPDATE antre SET status='gagal', alasan=? WHERE no=?", (f"{ex.kode} {ex.pesan[:150]}", job["no"]), tulis=True)
    _kabar(f"Posting {html.escape(nama)} gagal: {html.escape(ex.kode)} {html.escape(ex.pesan[:150])}", f"gagal_{ex.kode}", 1)
    return "gagal"


def _lilin(sym, mulai, akhir):
    """Candle 1 menit Bybit [(detik, high, low, close)] urut waktu, maksimal 1000 mulai dari `mulai` (detik)."""
    import bybit_fetch as B
    akhir = min(akhir, mulai + 999 * 60)
    ls = B._get("/v5/market/kline", {"category": "linear", "symbol": sym, "interval": "1", "start": int(mulai * 1000),
                                     "end": int(akhir * 1000), "limit": 1000}, tries=2).get("list") or []
    return sorted((int(r[0]) / 1000, float(r[2]), float(r[3]), float(r[4])) for r in ls)


def _telusuri(s, now):
    """QC 194: baca candle 1 menit dari pemeriksaan terakhir. Return (hasil, harga, jam) atau None. Status terisi dan cek_t disimpan.
    TP dan SL di menit yang sama dihitung SL. Candle yang memuat jam isi dilewati karena memuat harga sebelum entry."""
    c, L = conf(), s["arah"] == "LONG"
    t0 = float(s["t_post"] or s["t"])
    isi = float(s["t_isi"] or t0) if s["status"] == "TERISI" else None
    cek = float(s.get("cek_t") or ((isi or t0) // 60 + 1) * 60)
    for _ in range(12):          # 12 x 1000 menit: cukup untuk mengejar robot yang mati beberapa hari
        if cek > now:
            break
        ls = [x for x in _lilin(s["sym"], cek, now) if x[0] >= cek]
        if not ls:
            break
        for t, h, l, cl in ls:
            if isi is None:
                if t - t0 > c["limit_jam"] * 3600:
                    return "TIDAK TERISI", None, t
                if not (l <= s["entry"] if L else h >= s["entry"]):
                    continue
                isi = t
                _sql("UPDATE sinyal SET status='TERISI', t_isi=? WHERE id=?", (t, s["id"]), tulis=True)
                if (l <= s["sl"]) if L else (h >= s["sl"]):
                    return "SL", s["sl"], t
                continue
            if t - isi > c["batas_jam"] * 3600:
                return "WAKTU", cl, t
            if (l <= s["sl"]) if L else (h >= s["sl"]):
                return "SL", s["sl"], t
            if (h >= s["tp"]) if L else (l <= s["tp"]):
                return "TP", s["tp"], t
        baru = ls[-1][0]          # candle terakhir masih berjalan, dibaca ulang di putaran berikutnya
        _sql("UPDATE sinyal SET cek_t=? WHERE id=?", (baru, s["id"]), tulis=True)
        if baru + 60 > now or baru <= cek:
            break
        cek = baru
    return None


def _dari_harga(s, px, now):
    """Cadangan saat candle tidak bisa dibaca: harga terakhir saja."""
    c, L = conf(), s["arah"] == "LONG"
    if s["status"] == "MENUNGGU":
        if (L and px <= s["entry"]) or (not L and px >= s["entry"]):
            _sql("UPDATE sinyal SET status='TERISI', t_isi=? WHERE id=?", (now, s["id"]), tulis=True)
        elif now - float(s["t_post"] or now) > c["limit_jam"] * 3600:
            return "TIDAK TERISI", None, now
        return None
    if px >= s["tp"] if L else px <= s["tp"]:
        return "TP", s["tp"], now
    if px <= s["sl"] if L else px >= s["sl"]:
        return "SL", s["sl"], now
    return ("WAKTU", px, now) if now - float(s["t_isi"] or now) > c["batas_jam"] * 3600 else None


def _ulang_gagal():
    """QC 194: sekali saja, hasil lama yang dulu gagal diposting (misalnya balasan ditolak X) masuk antrean lagi."""
    if setelan().get("qc194_ulang"):
        return
    ubah_setelan(qc194_ulang=1)
    _sql("UPDATE antre SET status='tunggu', coba=0, due=?, alasan=NULL WHERE jenis='hasil' AND status='gagal'", (time.time(),), tulis=True)


def tik(tickers=None, now=None):
    """Dipanggil tiap menit oleh listener: nyalakan pekerja dan pantau hasil sinyal yang sudah dishare."""
    if not hidup():
        return []
    _mulai()
    _ulang_gagal()
    now = now or time.time()
    out = []
    for s in _sql("SELECT * FROM sinyal WHERE status IN ('MENUNGGU','TERISI') AND tweet_id IS NOT NULL"):
        try:          # satu koin yang error tidak menghentikan koin lain
            if tickers is not None:
                px = (tickers.get(s["sym"]) or {}).get("last")
                r = _dari_harga(s, px, now) if px else None
            else:
                try:
                    r = _telusuri(s, now)
                except Exception as ex:
                    __import__("config").diam("qse_x.py:candle", ex)
                    continue          # dicoba lagi menit berikutnya, tidak ada yang hilang karena candle dibaca mundur
            if not r:
                continue
            hasil, pxh, t = r
            if hasil == "TIDAK TERISI":
                _sql("UPDATE sinyal SET status='BATAL', hasil=? WHERE id=?", (hasil, s["id"]), tulis=True)
                _kabar(f"⌛ {html.escape(s['sym'])} {s['arah']} (ID {html.escape(s['id'])}): limit tidak terisi, tidak ada hasil.")
                continue
            _sql("UPDATE sinyal SET status='SELESAI', hasil=?, px_hasil=?, t_hasil=? WHERE id=?", (hasil, pxh, t, s["id"]), tulis=True)
            _antre(s["id"], "hasil")
            out.append((s["id"], hasil))
            s.update(t_hasil=t)
            st = setelan()
            ke = "pratinjau simulasi" if st["simulasi"] else "Share X sedang PAUSE, tweet menunggu" if st.get("pause") else "tweet hasil masuk antrean X"
            _kabar({"TP": "✅", "SL": "❌"}.get(hasil, "⏱") + f" <b>HASIL</b>\n<pre>{html.escape(teks_hasil(s, hasil, pxh))}</pre>\n{ke}.")
        except Exception as ex:
            __import__("config").diam("qse_x.py:tik", ex)
    return out


def rekap():
    """/x hasil: catatan jujur semua sinyal yang sudah dishare (TP, SL, waktu, masih jalan)."""
    rs = _sql("SELECT s.*, a.status st_x, a.alasan al_x FROM sinyal s LEFT JOIN antre a ON a.sid=s.id AND a.jenis='hasil' "
              "WHERE s.tweet_id IS NOT NULL AND s.tweet_id NOT LIKE 'SIM%' ORDER BY s.t DESC")
    if not rs:
        return "🐦 <b>HASIL SINYAL DI X</b>\nBelum ada sinyal yang diposting."
    n = lambda h: sum(r["hasil"] == h for r in rs)
    jalan = sum(r["status"] in ("MENUNGGU", "TERISI") for r in rs)
    rows = ["🐦 <b>HASIL SINYAL DI X</b>", f"TP {n('TP')} · SL {n('SL')} · batas waktu {n('WAKTU')} · masih jalan {jalan}"]
    ikon = {"TP": "✅", "SL": "❌", "WAKTU": "⏱"}
    for r in rs[:15]:
        x = {"selesai": "sudah di X", "tunggu": "antre", "gagal": "GAGAL ke X: " + html.escape((r["al_x"] or "")[:60])}.get(r["st_x"], "")
        ket = f"{r['hasil']} {_fx(r['px_hasil'])}" if r["status"] == "SELESAI" else r["hasil"] or ("limit belum terisi" if r["status"] == "MENUNGGU" else "masih jalan")
        rows.append(f"{ikon.get(r['hasil'], '•')} {html.escape(r['id'])} {r['arah']}: {ket}" + (f" ({x})" if x else ""))
    return "\n".join(rows)


# ---------- perintah /x ----------
def status():
    st, c, e = setelan(), conf(), _baca_env()
    tunggu = _sql("SELECT COUNT(*) n FROM antre WHERE status='tunggu'", satu=True)["n"]
    hari = _sql("SELECT COUNT(*) n FROM antre WHERE status='selesai' AND t_selesai>=? AND alasan NOT LIKE 'SIM%'", (_hari_ini(),),
                satu=True)["n"]
    gagal = _sql("SELECT sid, alasan FROM antre WHERE status='gagal' ORDER BY no DESC LIMIT 1", satu=True)
    mode = {"tanya": "❓ TANYA dulu tiap sinyal", "otomatis": "⚡ OTOMATIS tanpa tanya", "mati": "⏹ MATI"}.get(st["mode"], st["mode"])
    rows = ["🐦 <b>SHARE SINYAL KE X</b>",
            f"Mode: <b>{mode}</b>" + ("" if hidup() else " (X_AKTIF=0, mati total)"),
            f"Posting: {'🧪 SIMULASI (pratinjau di Telegram saja)' if st['simulasi'] else '🟢 LIVE (posting asli, berbayar)'}",
            f"Darurat: {'⏸ PAUSE ' + html.escape(st.get('alasan') or '') if st.get('pause') else 'jalan'}",
            f"Hari ini: {hari}/{c['maks_hari']} posting · jeda {c['jeda']:g} detik · tunda {c['tunda']:g} menit sesudah Telegram",
            f"Yang dishare: kelas {({3: 'LAPIS 1, IMORTAL, LEGEND', 4: 'IMORTAL, LEGEND', 5: 'LEGEND'}).get(c['tier_min'], 'tier ' + str(c['tier_min']) + '+')}",
            f"Antrean: {tunggu} menunggu",
            f"Kunci X: {'✅ ada' if e.get('X_REFRESH_TOKEN') and e.get('X_CLIENT_ID') else '❌ belum ada (isi ~/qse_state/.env_x atau jalankan x_izin.py)'}"
            + (f" · scope gambar {'✅' if 'media.write' in (e.get('X_SCOPE') or '') else '❓ belum terlihat media.write'}" if e.get("X_SCOPE") else "")]
    if gagal:
        rows.append(f"Gagal terakhir: {html.escape(gagal['sid'])} {html.escape((gagal['alasan'] or '')[:80])}")
    rows.append("Hasil TP atau SL dikabarkan ke Telegram dan diposting otomatis ke X. Rekap: /x hasil")
    return "\n".join(rows)


def perintah(uid, args):
    a = [x.lower() for x in (args or [])]
    sub = a[0] if a else ""
    if sub and sub not in ("antre", "hasil") and not _admin(uid):
        return "Pengaturan Share X hanya untuk admin.\n\n" + status()
    if sub in ("tanya", "otomatis", "mati"):
        ubah_setelan(mode=sub)
    elif sub in ("simulasi", "coba"):
        ubah_setelan(simulasi=True)
    elif sub == "live":
        if os.environ.get("X_DRY_RUN", "").lower() in ("1", "true", "ya"):
            return "X_DRY_RUN=true di .env memaksa simulasi. Hapus baris itu lalu restart.\n\n" + status()
        ubah_setelan(simulasi=False)
    elif sub == "pause":
        ubah_setelan(pause=True, alasan="dihentikan admin")
    elif sub in ("lanjut", "resume"):
        ubah_setelan(pause=False, alasan="", limit_reset=0)
    elif sub == "cek":
        try:
            u, sc = cek_koneksi()
            return f"✅ Terhubung ke X sebagai @{html.escape(u or '?')}. Scope: {html.escape(sc or 'tidak tercatat')}\n\n" + status()
        except XError as ex:
            return f"❌ Gagal terhubung: {html.escape(ex.kode)} {html.escape(ex.pesan[:150])}\n\n" + status()
    elif sub == "hasil":
        return rekap()
    elif sub == "antre":
        rs = _sql("SELECT a.sid, a.jenis, a.status, a.alasan, s.hasil FROM antre a LEFT JOIN sinyal s ON s.id=a.sid "
                  "ORDER BY a.no DESC LIMIT 10")
        return "📜 <b>10 ANTREAN X TERAKHIR</b>\n" + ("\n".join(
            f"• {html.escape(r['sid'])} {r['jenis']} {r['status']} {html.escape((r['alasan'] or '')[:40])}" for r in rs) or "Kosong.")
    return status()
