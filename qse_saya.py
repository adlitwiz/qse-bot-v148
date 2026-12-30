"""QSE v150 - TRADE KAMU: catatan entry pribadi dari perintah /entry, pemantauan per menit,
peringatan kasus besar, konsultasi entry, dan statistik WR harian, mingguan, bulanan."""
import fcntl
import html
import json
import math
import os
import time
import requests
from config import STATE_DIR, BYBIT_URL, P
import qse_skill as SK

SAYA = os.path.join(STATE_DIR, "saya.json")
HASIL = os.path.join(STATE_DIR, "screening_terbaru.json")
WIB_MS = 7 * 3600 * 1000
JAM = 3600 * 1000
FEE = 0.055


# ---------------- penyimpanan, terpisah per orang di grup ----------------
# Tiap orang punya catatan trade sendiri. Pemilik (yang mengetik /milikku) memakai saya.json lama,
# orang lain saya_<id telegram>.json. Perintah dari Telegram memakai catatan pengirimnya.
# Tugas otomatis (pantau, notif profit) dijalankan untuk tiap orang dan pesannya diberi nama.
import functools
import glob
import threading
_CTX = threading.local()
PENGGUNA = os.path.join(STATE_DIR, "pengguna.json")


def _peng():
    try:
        with open(PENGGUNA) as f:
            p = json.load(f)
    except Exception:
        p = {}
    p.setdefault("pemilik", None)
    p.setdefault("nama", {})
    return p


def _simpan_peng(p):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(PENGGUNA + ".tmp", "w") as f:
        json.dump(p, f)
    os.replace(PENGGUNA + ".tmp", PENGGUNA)


def pakai(uid, nama=None):
    """Pilih catatan trade milik uid untuk thread ini. uid None = lepas (tampilan gabungan semua orang)."""
    if uid is None:
        if hasattr(_CTX, "uid"):
            del _CTX.uid
        return
    uid = str(uid)
    _CTX.uid = uid
    if nama:
        p = _peng()
        ubah_p = p["nama"].get(uid) != nama
        p["nama"][uid] = nama
        adli = "adli" in nama.lower()
        sem = os.path.join(STATE_DIR, "saya_adli.json")
        if adli and uid != "adli" and os.path.exists(sem) and not os.path.exists(os.path.join(STATE_DIR, f"saya_{uid}.json")):
            os.replace(sem, os.path.join(STATE_DIR, f"saya_{uid}.json"))     # catatan awal Adli jadi milik akunnya
            p["nama"].pop("adli", None)
            ubah_p = True
        if not adli and not p.get("pemilik"):
            p["pemilik"] = uid            # pengirim pertama selain Adli = pemilik catatan lama (Rifqi)
            ubah_p = True
        if ubah_p:
            _simpan_peng(p)


def uid_aktif():
    return getattr(_CTX, "uid", None)


def _path_uid(uid):
    p = _peng()
    if not uid or uid == str(p.get("pemilik")):
        return SAYA
    return os.path.join(STATE_DIR, f"saya_{uid}.json")


_KEMBAR = {"t": 0.0}


def gabung_kembar():
    """10 Nov 2026: dua catatan dengan nama sama beda huruf besar/kecil (Adli dan adli) digabung ke catatan yang paling banyak
    trade-nya. Posisi jalan dan riwayat dipindah, file lama disimpan sebagai .digabung. Return list (dari, ke)."""
    p = _peng()
    uids = [str(p["pemilik"]) if p.get("pemilik") else ""]
    for f in sorted(glob.glob(os.path.join(STATE_DIR, "saya_*.json"))):
        u = os.path.basename(f)[5:-5]
        if u and u not in uids:
            uids.append(u)
    grup = {}
    for u in uids:
        grup.setdefault(str(nama_pengguna(u)).strip().lower(), []).append(u)
    hasil = []
    for nm, us in grup.items():
        if len(us) < 2 or nm in ("", "pemilik"):
            continue
        isi = {u: _baca(_path_uid(u)) for u in us}
        utama = max(us, key=lambda u: (len(isi[u].get("open", {})) + len(isi[u].get("closed", [])),
                                       str(nama_pengguna(u))[:1].isupper()))
        d0 = isi[utama]
        for u in us:
            if u == utama:
                continue
            d1 = isi[u]
            for k, it in d1.get("open", {}).items():
                kk = k if k not in d0["open"] else f"{k}_g{u}"
                d0["open"][kk] = it
            d0["closed"] = sorted(d0.get("closed", []) + d1.get("closed", []), key=lambda c: c.get("closed_ts") or 0)
            src = _path_uid(u)
            try:
                os.replace(src, src + ".digabung")
            except Exception as ex:
                print("[WARN] gabung kembar", ex)
            hasil.append((u, utama))
        if hasil:
            path = _path_uid(utama)
            with open(path + ".tmp", "w") as f:
                json.dump(d0, f)
            os.replace(path + ".tmp", path)
    return hasil


def daftar_pengguna():
    """Semua pemilik catatan: pemilik saya.json ('' kalau belum ada yang /milikku) lalu tiap saya_<id>.json.
    Nama kembar beda huruf besar/kecil digabung dulu (gabung_kembar)."""
    if time.time() - _KEMBAR["t"] > 600:
        _KEMBAR["t"] = time.time()
        try:
            gabung_kembar()
        except Exception as ex:
            print("[WARN] gabung kembar", ex)
    p = _peng()
    out = [str(p["pemilik"]) if p.get("pemilik") else ""]
    for f in sorted(glob.glob(os.path.join(STATE_DIR, "saya_*.json"))):
        u = os.path.basename(f)[5:-5]
        if u and u not in out:
            out.append(u)
    return out


def nama_pengguna(uid):
    p = _peng()
    return p["nama"].get(str(uid or "")) or ("pemilik" if not uid or str(uid) == str(p.get("pemilik")) else str(uid))


def milikku(uid, nama=""):
    """Catatan trade lama (saya.json) jadi milik pengirim. Hanya sekali, kecuali pengirimnya pemilik itu sendiri."""
    p = _peng()
    uid = str(uid)
    if p.get("pemilik") and str(p["pemilik"]) != uid:
        return f"Catatan lama sudah milik {nama_pengguna(p['pemilik'])}. Catatan kamu terpisah sejak awal."
    lain = os.path.join(STATE_DIR, f"saya_{uid}.json")
    p["pemilik"] = uid
    if nama:
        p["nama"][uid] = nama
    _simpan_peng(p)
    pindah = 0
    if os.path.exists(lain):          # trade yang sempat masuk file pribadi sebelum /milikku digabung ke catatan lama
        try:
            with open(lain) as f:
                x = json.load(f)
            def g(d):
                for k, v in x.get("open", {}).items():
                    d["seq"] += 1
                    d["open"][str(d["seq"])] = v
                d["closed"] += x.get("closed", [])
                return len(x.get("open", {}))
            _CTX.uid = uid
            pindah = ubah(g)
            os.replace(lain, lain + ".digabung")
        except Exception as ex:
            print("[WARN] milikku", ex)
    n = len(_baca(SAYA)["open"])
    return (f"✅ Catatan trade lama sekarang milik {nama or uid}: {n} trade terbuka"
            + (f", {pindah} trade baru ikut digabung" if pindah else "")
            + ". Trade orang lain di grup tercatat terpisah. Kalau ada trade orang lain di catatan ini, pindahkan dengan "
              "/pindah KOIN (orangnya kirim /status sekali dulu supaya dikenali).")


def pindah(args):
    """/pindah KOIN [nama]: trade terbuka koin ini bukan milik pengirim, pindahkan ke catatan orang lain di grup."""
    if not args:
        return "Format: /pindah BCH atau /pindah BCH ADLI"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    saya = uid_aktif()
    p = _peng()
    lain = [u for u in set(list(p["nama"]) + daftar_pengguna()) if u and u != saya]
    if len(args) > 1:
        lain = [u for u in lain if nama_pengguna(u).upper().startswith(args[1])]
    if len(lain) != 1:
        return ("Tujuan belum jelas. Minta orangnya kirim /status sekali di grup supaya dikenali robot, "
                "lalu ulangi, atau tulis namanya: /pindah BCH ADLI")
    tuju = lain[0]
    ambil = ubah(lambda d: [d["open"].pop(k) for k in [k for k, v in d["open"].items() if v["sym"] == sym]])
    if not ambil:
        return f"Tidak ada trade terbuka {sym} di catatan kamu."
    _CTX.uid = tuju
    try:
        def g(d):
            for v in ambil:
                d["seq"] += 1
                d["open"][str(d["seq"])] = v
        ubah(g)
    finally:
        _CTX.uid = saya
    return f"✅ {len(ambil)} trade {sym} dipindah ke catatan {nama_pengguna(tuju)}."


# Posisi terbuka per 23 Okt 2026 07:20 WIB dari screenshot Bybit. Rifqi (akun gelap) dan Adli (akun terang). Semua SHORT.
SEED_2310 = {
    "": [("LINKUSDT", "12.253", "12.796", None), ("ENAUSDT", "0.19994", "0.21514", None),
         ("CHIPUSDT", "0.04391", "0.04816", "0.02966"), ("RUNEUSDT", "0.6417", "0.6683", "0.5179"),
         ("SANDUSDT", "0.05445", "0.05992", "0.04276")],
    "adli": [("BCHUSDT", "274.84", None, None), ("MNTUSDT", "0.52800", None, None),
             ("ZAMAUSDT", "0.07320", "0.07685", "0.0721"), ("ETHFIUSDT", "0.6430", None, None),
             ("SOLUSDT", "104.290", "107.98", "102.72")],
}


def seed_awal():
    """Sekali jalan: catatan trade terbuka diganti posisi asli tiap orang (SEED_2310). Catatan TP LINK yang salah dihapus."""
    p = _peng()
    if p.get("seed_2310"):
        return
    p["seed_2310"] = int(time.time())
    p["nama"].setdefault("adli", "Adli")
    _simpan_peng(p)
    batas = 1792688400000       # 23 Okt 2026 00:00 WIB
    for kunci, daftar in SEED_2310.items():
        _CTX.uid = kunci
        try:
            def bersih(d):
                d["open"] = {}
                d["closed"] = [c for c in d["closed"] if not (c.get("sym") == "LINKUSDT" and c.get("closed_ts", 0) >= batas)]
            ubah(bersih)
            for sym, e, sl, tp in daftar:
                args = ["SHORT", sym, e] + (["SL", sl] if sl else []) + (["TP1", tp, "TP2", tp] if tp else []) + ["TERISI"]
                try:
                    print("[INFO] seed", kunci or "pemilik", sym, str(entry(args))[:80].replace("\n", " "), flush=True)
                    def pas(d, sym=sym, tp=tp):
                        for v in d["open"].values():
                            if v["sym"] != sym or v.get("ikut"):
                                continue
                            if tp:
                                v["tp1"] = v["tp2"] = float(tp)
                            else:
                                v["tp1"] = v["tp2"] = v["entry"] * 0.01      # tanpa TP di Bybit
                                v["tanpa_tp"] = True
                    ubah(pas)
                except Exception as ex:
                    print("[WARN] seed", sym, ex, flush=True)
        finally:
            del _CTX.uid


def _baca(path):
    try:
        with open(path) as f:
            d = json.load(f)
        d.setdefault("open", {})
        d.setdefault("closed", [])
        d.setdefault("seq", 0)
        return d
    except Exception:
        return {"open": {}, "closed": [], "seq": 0}


def _gabung():
    """Tampilan baca saja untuk tugas otomatis tanpa pengirim: trade semua orang, tiap trade diberi nama pemiliknya."""
    out = {"open": {}, "closed": [], "seq": 0}
    for u in daftar_pengguna():
        d = _baca(_path_uid(u))
        nm = nama_pengguna(u)
        for k, v in d["open"].items():
            out["open"][f"{u}|{k}"] = dict(v, oleh=nm)
        out["closed"] += [dict(c, oleh=nm) for c in d["closed"]]
    return out


def _load():
    if uid_aktif() is None and len(daftar_pengguna()) > 1:
        return _gabung()
    return _baca(_path_uid(uid_aktif()))


def ubah(fn):
    """Baca, ubah, simpan catatan trade orang yang aktif dengan kunci file. fn(data) -> hasil."""
    os.makedirs(STATE_DIR, exist_ok=True)
    path = _path_uid(uid_aktif())
    with open(path + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = _baca(path)
        hasil = fn(d)
        d["closed"] = d["closed"][-3000:]
        with open(path + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(path + ".tmp", path)
        return hasil


TAG_ORANG = {"cek_darurat", "kawal", "cek_patah", "peringatan_dini", "siaga_berita", "posisi_serentak", "_isi_himbauan", "_isi_arah", "_isi_otopsi"}


def sebut(uid, nama=None):
    """QC 104: tag orang di Telegram (text mention, bunyi notifikasi walau tanpa username). Saklar QSE_TAG=0 mati."""
    nm = html.escape(str(nama or nama_pengguna(uid)))
    u = str(uid or _peng().get("pemilik") or "")
    if os.environ.get("QSE_TAG", "1") != "0" and u.lstrip("-").isdigit():
        return f'<a href="tg://user?id={u}">{nm}</a>'
    return f"<b>{nm}</b>"


def per_orang(fn):
    """Jalankan fn untuk tiap orang (kalau belum ada pengirim aktif). Hasil list pesan digabung, diberi nama kalau
    lebih dari satu orang."""
    @functools.wraps(fn)
    def w(*a, **k):
        if uid_aktif() is not None:
            return fn(*a, **k)
        us = daftar_pengguna()
        out = []
        for u in us:
            _CTX.uid = u
            try:
                res = fn(*a, **k) or []
            except Exception as ex:
                print("[WARN] per_orang", fn.__name__, ex)
                res = []
            finally:
                del _CTX.uid
            if res and fn.__name__ in TAG_ORANG:          # QC 104: peringatan posisi men-tag pemiliknya
                res = [f"👤 {sebut(u)}  ·  {m}" if isinstance(m, str) else m for m in res]
            elif res and len(us) > 1:
                res = [f"👤 <b>{nama_pengguna(u)}</b>  ·  {m}" if isinstance(m, str) else m for m in res]
            out += list(res)
        return out
    return w


def hapus_manual_sekali():
    """Sekali jalan: hapus riwayat trade manual lama (sebelum user selalu ikut saran). Ditandai agar tidak terulang."""
    def f(d):
        if d.get("manual_dihapus"):
            return 0
        lama = len(d["closed"])
        d["closed"] = [c for c in d["closed"] if c.get("jalur", "manual") != "manual"]
        d["manual_dihapus"] = int(time.time())
        return lama - len(d["closed"])
    try:
        n = ubah(f)
        if n:
            print(f"[INFO] riwayat manual dihapus {n} trade", flush=True)
        return n
    except Exception as ex:
        print("[WARN] hapus manual", ex)
        return 0


def bersihkan_spot():
    """v173 QC 71: buang posisi dan antrean semua orang di koin tanpa kontrak Futures Bybit (ACM, PSG, ALPINE, BAR dan sejenisnya).
    Item dipindah ke riwayat dengan status BATAL (hasil 0R, tidak dihitung). Return pesan atau ''."""
    try:
        import bybit_fetch as _BF
        fut = _BF.futures()
    except Exception as ex:
        print("[WARN] saya futures", ex)
        return ""
    if not fut:
        return ""
    now = int(time.time() * 1000)
    out = []
    for u in daftar_pengguna() or [None]:
        _CTX.uid = u
        try:
            def f(d):
                buang = [k for k, v in d["open"].items() if v.get("sym") not in fut]
                nm = []
                for k in buang:
                    it = d["open"].pop(k)
                    it.update(status="BATAL", why="bukan koin Futures Bybit", result_r=0.0, closed_ts=now)
                    d["closed"].append(it)
                    nm.append(f"{it['sym'].replace('USDT', '')} {it.get('arah', '')}".strip())
                return nm
            nm = ubah(f)
            if nm:
                out.append(f"👤 {nama_pengguna(u)}: {', '.join(nm)}")
        except Exception as ex:
            print("[WARN] bersih spot", u, ex)
        finally:
            if hasattr(_CTX, "uid"):
                del _CTX.uid
    if not out:
        return ""
    return ("🧹 <b>POSISI NON-FUTURES DIBERSIHKAN</b>\n" + "\n".join(out) + "\nKoin ini tidak punya kontrak USDT Perpetual di Bybit. "
            "Catatannya dihapus dari posisi aktif (0R, tidak dihitung). Kalau order masih terpasang di Spot, batalkan atau kelola sendiri.")


def lihat():
    return _load()


def _jam_wib(ms):
    return time.strftime("%d/%m %H:%M WIB", time.gmtime(ms / 1000 + 7 * 3600))


# ---------------- data pasar ringan ----------------
def harga_live(sym):
    try:
        r = requests.get(BYBIT_URL + "/v5/market/tickers", params={"category": "linear", "symbol": sym}, timeout=15)
        lst = r.json().get("result", {}).get("list", [])
        if lst:
            return float(lst[0]["lastPrice"])
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:420", _ex)
    try:          # v170: koin tanpa Perpetual (token klub) atau gangguan jaringan -> rantai Bybit Spot / Binance dengan retry
        import bybit_fetch as _BF
        return _BF.harga(sym)
    except Exception:
        return 0.0


def harga_semua():
    try:
        r = requests.get(BYBIT_URL + "/v5/market/tickers", params={"category": "linear"}, timeout=15)
        return {x["symbol"]: float(x["lastPrice"]) for x in r.json().get("result", {}).get("list", [])
                if x.get("lastPrice")}
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:434", _ex)
        return {}


def _kline(sym, iv, limit=1000):
    try:
        r = requests.get(BYBIT_URL + "/v5/market/kline",
                         params={"category": "linear", "symbol": sym, "interval": iv, "limit": limit}, timeout=15)
        rows = r.json().get("result", {}).get("list", [])
    except Exception:
        rows = []
    if not rows:          # v170: gagal atau koin tanpa Perpetual -> bybit_fetch (retry, host cadangan, Spot, Binance, salinan terakhir)
        try:
            import bybit_fetch as _BF
            df = _BF._raw(sym, str(iv), int(limit))
            return sorted((int(t), float(x.high), float(x.low), float(x.close)) for t, x in df.iterrows())
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:450", _ex)
            return []
    out = [(int(x[0]), float(x[2]), float(x[3]), float(x[4])) for x in rows]
    return sorted(out)


def atr_4j(sym):
    k = _kline(sym, "240", 60)
    if len(k) < 20:
        return 0.0
    tr = [k[0][1] - k[0][2]] + [max(h - l, abs(h - k[i - 1][3]), abs(l - k[i - 1][3]))
                                for i, (_, h, l, _) in enumerate(k) if i > 0]
    a = sum(tr[:14]) / 14
    for x in tr[14:]:
        a = (a * 13 + x) / 14
    return a


def hasil_robot(sym):
    """Hasil scan 4 jam terakhir untuk koin ini (dari screening_terbaru.json)."""
    try:
        with open(HASIL) as f:
            for r in json.load(f):
                if r["symbol"] == sym and r.get("tf", "240") == "240":
                    return r
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:475", _ex)
    return None


def tick_of(r, harga):
    if r and r.get("tick"):
        return r["tick"]
    s = f"{harga:.10f}".rstrip("0")
    d = len(s.split(".")[1]) if "." in s else 0
    return 10 ** -max(2, min(8, d))


def fp(x, t):
    import math
    d = max(0, int(round(-math.log10(t)))) if t > 0 else 4
    return f"{round(x / t) * t:.{d}f}" if t > 0 else f"{x:.6g}"


# ---------------- posisi terbuka ----------------
def jalur_saran(sym, arah, harga, r=None, dengan_pola=False):
    """Dari mana entry ini: saran utama, cadangan, siklus, atau manual (plus nama polanya)."""
    r = r or hasil_robot(sym)
    a = (r or {}).get("atr") or 0
    hasil = ("manual", "manual")
    if r and a:
        for s in r["saran"]:
            if s["arah"] == arah and s["eksekusi"] and abs(s["entry"] - harga) <= 0.5 * a:
                hasil = ("saran utama", s["pola"])
                break
    if hasil[0] == "manual":
        try:
            import qse_fixprofit as FX
            for it in FX.load()["open"].values():
                if it["sym"] == sym and it["arah"] == arah and (not a or abs(it["entry"] - harga) <= a):
                    j = ("saran cadangan" if it.get("cadangan") else "saran siklus" if it.get("siklus")
                         else "saran cadangan 2" if it.get("cad2") else "saran fib" if it.get("fib")
                         else "saran 1J" if it.get("tf") == "60" else "saran utama")
                    hasil = (j, it["pola"])
                    break
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:515", _ex)
    return hasil if dengan_pola else hasil[0]


def _skor_ket(ket):
    """Ambil angka skor dari keterangan catatan jalur, contoh 'skor 72, 15 menit'."""
    import re
    m = re.search(r"skor (\d+)", ket or "")
    return int(m.group(1)) if m else None


def asal_saran(sym, arah, harga, r=None):
    """Dari saran mana entry ini dan berapa skor setup saran itu.
    Urutan cek: saran utama di scan terakhir, catatan saran robot (utama, 1J, cadangan, fib, siklus),
    jalur momentum dan news, Ichimoku, lalu Golden Zone Hunter. Return dict(jalur, pola, skor)."""
    r = r or hasil_robot(sym)
    a = (r or {}).get("atr") or 0
    rb = ramal_btc4()
    pu = rb["p_up"] if rb else None
    dekat = lambda e, k: e is not None and (not a or abs(e - harga) <= k * a)
    try:
        import qse_fixprofit as FX
        for it in sorted(FX.load()["open"].values(), key=lambda v: -(v.get("sent_ts") or 0)):
            if it["sym"] == sym and it["arah"] == arah and dekat(it["entry"], 1.0):
                j = ("saran trendline" if it.get("tt") else "saran cadangan" if it.get("cadangan") else "saran siklus" if it.get("siklus")
                     else "saran cadangan 2" if it.get("cad2") else "saran fib" if it.get("fib")
                     else "saran 1J" if it.get("tf") == "60" else "saran utama")
                sk = it.get("skor")
                if sk is None and r:
                    s = next((x for x in r["saran"] if x["pola"] == it["pola"] and x["arah"] == arah), None)
                    sk = skor_setup(r, s, pu) if s else None
                return dict(jalur=j, pola=it["pola"], skor=sk)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:548", _ex)
    if r and a:
        for s in r["saran"]:
            if s["arah"] == arah and s["eksekusi"] and dekat(s["entry"], 0.5):
                return dict(jalur="saran utama", pola=s["pola"], skor=skor_setup(r, s, pu))
    try:
        import qse_catat as CT
        for it in sorted(CT._baca()["open"], key=lambda v: -v.get("t", 0)):
            if it["sym"] == sym and it["arah"] == arah and dekat(it["entry"], 1.0):
                j = "saran momentum" if it["jalur"] == "momentum" else "saran news" if it["jalur"].startswith("news") \
                    else "saran " + it["jalur"]
                return dict(jalur=j, pola=CT.NAMA.get(it["jalur"], it["jalur"]), skor=_skor_ket(it.get("ket")))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:561", _ex)
    try:
        import qse_ichimoku as IC
        for it in IC.lihat()["open"].values():
            if it["sym"] == sym and it["arah"] == arah:
                return dict(jalur="saran ichimoku", pola="Ichimoku TK Awan Trail", skor=None)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:568", _ex)
    try:
        import qse_ob as OB
        for it in OB.lihat()["open"].values():
            if it["sym"] == sym and arah == "LONG":
                return dict(jalur="saran orderblock", pola="Order Block + Volume", skor=None)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:575", _ex)
    try:
        import qse_strat as ST
        for k, cfg in ST.STRAT.items():
            for it in ST.lihat(k)["open"].values():
                if it["sym"] == sym and it["arah"] == arah:
                    return dict(jalur="saran " + k, pola=cfg["nama"], skor=None)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:583", _ex)
    try:
        with open(os.path.join(STATE_DIR, "sentuh_fib.json")) as f:
            g = json.load(f).get("sinyal", {}).get(sym)
        if g and g["arah"] == arah and time.time() - g["t"] <= 2 * 86400 and dekat(g["entry"], 1.0):
            return dict(jalur="saran GZH", pola="Golden Zone Hunter", skor=g.get("skor"))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:590", _ex)
    try:          # v173 QC 71: setup yang pernah disiarkan robot 12 jam terakhir (kandidat conditional, GZH, Whip, lalat, sniper, dst)
        import telegram_notify as _TG
        x = _TG.siaran_cocok(sym, arah, harga)
        if x:
            return dict(jalur=("saran " + x["kunci"]) if x.get("kunci") else "saran siaran", pola=x.get("nama") or x.get("judul") or "siaran robot",
                        skor=None)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:598", _ex)
    return dict(jalur="manual", pola="manual", skor=None)


def posisi_koin(sym):
    """Posisi atau order kamu (/entry) di koin ini."""
    return [dict(asal="trade kamu", arah=it["arah"], status=it["status"], entry=it["entry"], sl=it["sl"],
                 tp1=it["tp1"], tp2=it["tp2"]) for it in _load()["open"].values() if it["sym"] == sym]


NM_ST = {"MENUNGGU": "order belum terisi", "TERISI": "posisi jalan", "TP1": "sudah TP1, SL di entry"}


# ---------------- skor setup dan ramalan BTC 4 jam (satu sumber untuk robot, /entry, dan /status) ----------------
def skor_setup(r, s, p_up=None):
    """Skor setup 0-100, rumus yang sama dengan urutan sinyal robot: WR pola (batas bawah Wilson), rapor, mutu,
    peluang terisi, ramalan BTC 4 jam, ramalan arah koin, dan golden moment."""
    n = s.get("win", 0) + s.get("loss", 0)
    p = s["win"] / n if n else 0.0
    wil = ((p + 1.9208 / n - 1.96 * ((p * (1 - p) + 0.9604 / n) / n) ** 0.5) / (1 + 3.8416 / n)) if n else 0.0
    sk = max(0.0, wil) * 35
    sk += 15 if r.get("rapor") == "A" else 9
    sk += 12 if s.get("mutu") == "A" else 6
    sk += 10 * min(100.0, s.get("p_isi") or 0) / 100
    if p_up is not None:
        up = p_up if s["arah"] == "LONG" else 100 - p_up
        sk += 10 if up >= 55 else 5 if up > 45 else 0
    sk += max(0.0, min(10.0, (s.get("p_arah", 50) - 50) * 0.5))
    sk += 8 if s.get("golden") else 0
    return int(round(min(100.0, sk)))


RB_BARS = 3200          # 3000 candle sejarah + 200 candle pemanasan EMA
_RB4 = {}


def _ramal(df):
    import numpy as np
    import qse_ta as T
    df = df.iloc[-RB_BARS:]
    c = df["close"].values.astype(float)
    h, l = df["high"].values.astype(float), df["low"].values.astype(float)
    if len(c) < 300:
        return None
    e20, e50 = T.ema(c, 20), T.ema(c, 50)
    st = np.where((c > e20) & (e20 > e50), 1, np.where((c < e20) & (e20 < e50), -1, 0))
    mom = np.r_[False, c[1:] > c[:-1]]
    L = len(c) - 1
    up = c[1:] > c[:-1]
    lo = max(0, L - 3000)
    sel = (st[lo:L] == st[L]) & (mom[lo:L] == mom[L])
    if sel.sum() < 60:
        sel = st[lo:L] == st[L]
    p = float(up[lo:L][sel].mean() * 100) if sel.sum() else 50.0
    a = float(T.atr(h, l, c, 14)[L])
    return dict(p_up=p, n=int(sel.sum()), atr=a, atr_pct=a / c[L] * 100)


def ramal_btc4(df=None):
    """Peluang candle BTC 4J berikutnya naik (%) dari sejarah kondisi tren dan momentum yang sama.
    df = candle BTC 4J yang sudah tutup (dari scan). Tanpa df: ambil sendiri, hasil disimpan 10 menit."""
    if df is None:
        if time.time() - _RB4.get("t", 0) < 600:
            return _RB4.get("v")
        _RB4["t"] = time.time()          # gagal pun ditunggu 10 menit, supaya loop tidak mengulang ambil data
        try:
            import bybit_fetch as B
            df = B.get_klines("BTCUSDT", "240", RB_BARS, closed_only=True, cache=False)
        except Exception as ex:
            print("[WARN] ramalan BTC 4J:", ex)
            return _RB4.get("v")
    try:
        v = _ramal(df)
    except Exception as ex:
        print("[WARN] ramalan BTC 4J:", ex)
        return _RB4.get("v")
    _RB4.update(t=time.time(), v=v)
    return v


def btc_melawan(arah):
    """Alasan BTC 1 jam melawan arah ini. Dipakai gerbang sinyal, /entry, GZH, dan /status.
    Ramalan BTC 4 jam TIDAK dipakai sebagai penghalang: diuji di 112 koin 2022-2026 (36 kombinasi teknik),
    menahan sinyal saat ramalan melawan selalu menurunkan PF (rata -0.07). BTC 1 jam searah menaikkan PF di 70% kombinasi.
    Return list teks pendek. Kosong = tidak melawan."""
    naik, ch3 = btc_1j()
    if naik is not None and naik != (arah == "LONG"):
        return [f"BTC 1 jam {'naik' if naik else 'turun'} ({ch3:+.1f}% 3 jam)"]
    return []


def kelas_setup(arah, skor=None, wr=None, rr2=None, rapor=None, golden=False, longgar=False, tambahan=None, jalur=None):
    """Satu label untuk tiap saran sebelum entry: WAJIB ENTRY, AMAN BANGET, HIGH RISK HIGH RETURN, atau BERISIKO.
    Return (label, ikon, alasan, lot)."""
    risiko = []
    if longgar:
        risiko.append("sinyal longgar")
    risiko += btc_melawan(arah)
    bd = berita_depan(3)
    if bd:
        risiko.append(f"berita besar {bd['judul']} dalam 3 jam")
    if rapor and rapor not in ("A", "B", "A+"):
        risiko.append(f"rapor robot {rapor}")
    if skor is not None and skor < 55 and jalur != "saran utama":
        risiko.append("setup lemah")          # saran 4J: uji 5 tahun, skor 55 ke bawah justru lebih baik
    risiko += tambahan or []
    if risiko:
        return "BERISIKO", "🟠", "; ".join(risiko), "0.2x sampai 0.5x lot, atau lewati"
    if wr is not None and wr < 45 and (rr2 or 0) >= 2:
        return ("HIGH RISK HIGH RETURN", "🎲", f"WR sekitar {wr:.0f}%, target sampai {rr2:.1f}R, sering rugi kecil dan sesekali untung besar",
                "1x lot, siap rugi beruntun" if jalur and tingkat_bukti(jalur, arah, skor)[0].startswith("TERBUKTI")
                else "0.5x lot, siap rugi beruntun")
    if jalur and tingkat_bukti(jalur, arah, skor)[0] != "TERBUKTI" and (skor or 0) >= 60:
        # uji 5 tahun 108 koin: label AMAN BANGET lama di saran 4J WR 22%, skor tinggi tidak menjamin menang
        return ("BERISIKO", "🟠", "jalur ini belum terbukti di backtest",
                tingkat_bukti(jalur, arah, skor)[2])
    if (skor or 0) >= 70 and (rapor in ("A", "A+") or golden) and (wr or 0) >= 55:
        return ("WAJIB ENTRY", "🔥", f"skor {skor}, rapor {rapor}{', golden moment' if golden else ''}, WR pola {wr:.0f}%, "
                f"BTC dan berita aman", "1x lot normal, tetap pasang SL")
    if (skor or 0) >= 60 and (wr or 0) >= 50:
        return ("AMAN BANGET", "🛡️", f"skor {skor}, WR pola {wr:.0f}%, BTC dan berita aman", "1x lot normal")
    return "BERISIKO", "🟠", "skor atau WR pola belum cukup tinggi", "0.5x lot"


_KTX = {}
_SIK = {}
HALVING = [(2012, 11, 28), (2016, 7, 9), (2020, 5, 11), (2024, 4, 20)]


def siklus_btc():
    """Posisi BTC di siklus 4 tahunan halving. Patokan 3 siklus lalu: puncak 370 sampai 550 hari setelah halving,
    dasar bear 770 sampai 915 hari setelah halving. Info saja, sampelnya hanya 3 siklus. Disimpan 6 jam."""
    if time.time() - _SIK.get("t", 0) < 6 * 3600 and _SIK.get("v"):
        return _SIK["v"]
    import calendar
    h = calendar.timegm(HALVING[-1] + (0, 0, 0))
    hari = int((time.time() - h) // 86400)
    if hari < 180:
        fase = "awal bull setelah halving"
    elif hari < 550:
        fase = "bull utama (puncak siklus lalu 370 sampai 550 hari setelah halving)"
    elif hari < 770:
        fase = "bear setelah puncak"
    elif hari < 950:
        fase = "zona dasar bear (dasar siklus lalu 770 sampai 915 hari setelah halving)"
    else:
        fase = "akumulasi menjelang halving berikutnya (perkiraan 2028)"
    teks = f"Siklus BTC: hari ke-{hari} setelah halving April 2024, fase historis {fase}"
    try:
        w = _kline("BTCUSDT", "W", 400)
        cl = [x[3] for x in w]
        if len(cl) >= 200:
            ma = sum(cl[-200:]) / 200
            ath = max(x[1] for x in w)
            teks += (f" | harga {(cl[-1] / ath - 1) * 100:+.0f}% dari puncak | "
                     f"{'di atas' if cl[-1] > ma else 'di bawah'} rata-rata 200 minggu")
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:755", _ex)
    _SIK.update(t=time.time(), v=teks)
    return teks


def _tren4j(sym):
    k = _kline(sym, "240", 80)
    cls = [x[3] for x in k[:-1]]
    if len(cls) < 55:
        return "-"
    e20, e50 = _ema(cls[-60:], 20), _ema(cls[-60:], 50)
    return "naik" if cls[-1] > e20 > e50 else "turun" if cls[-1] < e20 < e50 else "campur"


def baris_konteks():
    """Satu baris kondisi pasar sebelum tiap saran: arah BTC (1 jam dan 4 jam), arah altcoin dibanding BTC 24 jam,
    dan arah berita (berita penting 6 jam terakhir dan berita besar USD 3 jam ke depan). Disimpan 5 menit."""
    if time.time() - _KTX.get("t", 0) < 300:
        return _KTX["v"]
    naik, ch3 = btc_1j()
    try:
        b4 = _tren4j("BTCUSDT")
    except Exception:
        b4 = "-"
    btc = f"BTC 1J {'-' if naik is None else 'naik' if naik else 'turun'} ({ch3:+.1f}% 3 jam), 4J {b4}"
    alt = "Altcoin -"
    try:
        r = requests.get(BYBIT_URL + "/v5/market/tickers", params={"category": "linear"}, timeout=15).json()
        lst = [x for x in r["result"]["list"] if x["symbol"].endswith("USDT")]
        bt = next(float(x["price24hPcnt"]) * 100 for x in lst if x["symbol"] == "BTCUSDT")
        top = sorted((x for x in lst if x["symbol"] not in ("BTCUSDT", "USDCUSDT")),
                     key=lambda x: -float(x.get("turnover24h") or 0))[:50]
        ch = sorted(float(x["price24hPcnt"]) * 100 for x in top)
        med = ch[len(ch) // 2]
        naik_n = sum(1 for v in ch if v > 0)
        sifat = "lebih kuat dari BTC" if med > bt + 1 else "lebih lemah dari BTC" if med < bt - 1 else "searah BTC"
        alt = f"Altcoin {sifat} (50 alt teratas median {med:+.1f}% 24 jam, {naik_n}/50 naik, BTC {bt:+.1f}%)"
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:793", _ex)
    news = "Berita: tidak ada berita penting 6 jam terakhir"
    try:
        with open(os.path.join(STATE_DIR, "news.json")) as f:
            tr = [x for x in json.load(f).get("terakhir", []) if time.time() - x["t"] < 6 * 3600]
        if tr:
            p = sum(1 for x in tr if x["arah"] == "LONG")
            news = (f"Berita 6 jam terakhir: {p} positif, {len(tr) - p} negatif, condong "
                    + ("LONG" if p > len(tr) - p else "SHORT" if p < len(tr) - p else "campur"))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:803", _ex)
    bd = berita_depan(3)
    if bd:
        news += f" | berita besar USD {bd['judul']} dalam 3 jam"
    import html
    v = "🌐 " + html.escape(f"{btc} | {alt} | {news}") + "\n🔄 " + html.escape(siklus_btc())
    _KTX.update(t=time.time(), v=v)
    return v


def baris_range(rentang, t):
    """Baris rentang entry valid di blok salin (uji: dalam 0.5R dari entry robot semua bagian rentang untung)."""
    return f"Range  {fp(min(rentang[:2]), t)} sampai {fp(max(rentang[:2]), t)}" if rentang else ""


def blok_salin(entry, sl, tp1=None, tp2=None, order="", tick=None, catatan_tp="", sym=None, arah=None, rentang=None,
               sebagian=False):
    """Blok level yang sama untuk semua sinyal. Tekan lama untuk salin, lalu tempel setelah /entry untuk dicatat.
    v150: tanpa satuan R, semua dalam persen gerak harga dari entry. Baris 'TPawal' = ambil untung 20% posisi (TP sebagian di +0.5R).
    Kata TPawal, rugi, untung, tutup diabaikan /entry, jadi blok yang ditempel tetap tercatat ikut aturan jalur."""
    t = tick or tick_of(None, entry)
    risk = abs(entry - sl) or 1e-12
    pc = lambda x: abs(x - entry) / entry * 100
    if rentang is None and order == "MARKET":
        rentang = (entry - 0.5 * risk, entry + 0.5 * risk)
    rows = ([f"{sym} {arah}".strip()] if sym else []) + [f"Entry  {fp(entry, t)}" + (f" {order}" if order else "")] \
        + ([baris_range(rentang, t)] if rentang else []) + [f"SL     {fp(sl, t)}  rugi {pc(sl):.1f}%"]
    if sebagian and risk > 1e-12:
        d_ = 1 if sl < entry else -1
        v = entry + d_ * 0.5 * risk
        rows.append(f"TPawal {fp(v, t)}  untung {pc(v):.1f}% tutup 20%")
    for nm, v in ((("TP", tp1),) if tp1 and tp1 == tp2 else (("TP1", tp1), ("TP2", tp2))):
        if v:
            rows.append(f"{nm:<6} {fp(v, t)}  untung {pc(v):.1f}%" + (" tutup sisa 80%" if sebagian else ""))
    if catatan_tp:
        rows.append(f"TP     {catatan_tp}")
    return "<pre>" + "\n".join(rows) + "</pre>"


def cara_pasang(sym, arah, entry, sl, tick=None, tp=None, trail=None, ringkas=False, be=None):
    """v150: langkah pasang di Bybit, berurutan, dalam harga dan persen (tanpa R). trail = jarak Trailing Stop (harga)."""
    import qse_strat as ST
    t = tick or tick_of(None, entry)
    L = arah == "LONG"
    pc = lambda x: abs(x - entry) / entry * 100
    tps = ST.tp_sebagian(entry, sl, arah)
    kd = sym.replace("USDT", "")
    if be and not tp:          # QC 61: EMA Cross tanpa TP sebagian, SL ke entry di +0.4R, lalu trailing
        lv = entry + be * abs(entry - sl) * (1 if L else -1)
        if ringkas:
            return (f"📲 SL {fp(sl, t)}  ·  untung sampai {fp(lv, t)} (+{be:g}R): SL ke entry {fp(entry, t)}  ·  tanpa TP sebagian"
                    + (f"  ·  Trailing Stop {fp(trail, t)}" if trail else "") + "  ·  tanpa batas 30 jam")
        return "\n".join([
            "📲 <b>Cara pasang di Bybit, urut</b>",
            f"1. Buka {sym} Perpetual. Pilih <b>Market</b>, tekan <b>{'Buy / Long' if L else 'Sell / Short'}</b>. Besar posisi lihat baris 💼.",
            f"2. Tekan <b>TP/SL</b>, <b>Entire Position</b>, isi <b>SL Trigger Price {fp(sl, t)}</b>, Confirm. Tanpa TP sebagian.",
            f"3. Saat harga sampai <b>{fp(lv, t)}</b> (+{be:g}R) robot kirim SL KE ENTRY: ubah SL ke <b>{fp(entry, t)}</b>.",
            (f"4. Tekan <b>Trailing Stop</b>, isi <b>Retracement {fp(trail, t)}</b>, aktivasi kosongkan." if trail else
             "4. Sisanya ikut pesan GESER SL."),
            "5. Ketik <b>/entry</b> lalu tempel blok di atas. Tanpa aturan jam ke-12 dan batas 30 jam."])
    if ringkas:
        akhir = (f"sisa 80%: TP {fp(tp, t)}" if tp else f"sisa 80%: Trailing Stop {fp(trail, t)}" if trail else "sisa 80%: tahan, ikut pesan robot")
        return (f"📲 SL {fp(sl, t)}  ·  ambil untung 20% di {fp(tps, t)}  ·  lalu SL ke entry {fp(entry, t)}  ·  {akhir}")
    rows = ["📲 <b>Cara pasang di Bybit, urut</b>",
            f"1. Buka {sym} Perpetual. Pilih <b>Market</b>, tekan <b>{'Buy / Long' if L else 'Sell / Short'}</b>. Besar posisi lihat baris 💼.",
            f"2. Setelah posisi terbuka, tekan <b>TP/SL</b> di posisi itu, pilih <b>Entire Position</b>. Isi <b>SL Trigger Price {fp(sl, t)}</b>, "
            f"Confirm. Kalau harga {'turun' if L else 'naik'} ke sini posisi tutup otomatis, rugi {pc(sl):.1f}% dari harga.",
            f"3. Tekan <b>TP/SL</b> lagi, pilih <b>Partial Position</b>. Isi Proportion <b>20</b> dan <b>TP Trigger Price {fp(tps, t)}</b>, Confirm. "
            f"Artinya 20% posisi ambil untung di +{pc(tps):.1f}%.",
            f"4. Begitu 20% itu kena, ubah SL (Entire Position) ke <b>harga entry {fp(entry, t)}</b>. Sisa posisi tidak bisa rugi lagi. "
            "Robot mengabari saat ini terjadi."]
    if tp:
        rows.append(f"5. Sisa 80%: isi <b>TP Trigger Price {fp(tp, t)}</b> di Entire Position (untung {pc(tp):.1f}%).")
    elif trail:
        rows.append(f"5. Sisa 80%: tekan <b>Trailing Stop</b> di posisi, isi <b>Retracement {fp(trail, t)}</b> ({trail / entry * 100:.1f}% harga), "
                    f"aktivasi kosongkan. Artinya SL ikut {'naik' if L else 'turun'} mengikuti harga terbaik, selalu berjarak {fp(trail, t)}. "
                    "Untung terkunci makin besar selama harga terus searah.")
    else:
        rows.append("5. Sisa 80%: tanpa TP, tahan sampai robot mengirim pesan GESER SL atau TUTUP.")
    rows.append(f"6. Ketik <b>/entry</b> lalu tempel blok di atas. Robot memantau tiap menit: jam ke-12 kalau harga melawan SL dinaikkan "
                f"ke separuh jarak SL, 30 jam belum kena untung 20% ditutup.")
    return "\n".join(rows)


def isi_trailing(jarak, sl, t):
    """Blok siap isi menu Trailing Stop Bybit. Jarak = trail ATR jalur. SL awal tetap terpasang sampai trailing lebih rapat."""
    return ("🔧 <b>Isi Trailing Stop Bybit</b>\n<pre>"
            f"Retracement  {fp(jarak, t)}\n"
            "Mode         Berdasarkan Jarak\n"
            "Aktivasi     kosongkan\n"
            f"SL tetap     {fp(sl, t)}</pre>")


def jarak_trailing(it, jp=None):
    """Jarak trailing jalur dari data sinyal: trail_atr dibagi sl_atr dikali risiko awal.
    MSB setelah untung berjalan 2R: trailing 5% harga (sama dengan aturan jalur). Dipakai /status dan kartu SL TERBARU."""
    src = jp or it
    risk = src.get("risk") or it.get("risk0") or abs(it["entry"] - (src.get("sl0") or it["sl"]))
    ta, sa = src.get("trail_atr"), src.get("sl_atr")
    if not (ta and sa):
        j = str((jp or {}).get("jalur") or it.get("jalur") or "")
        ta, sa = {"saran ichimoku": (4.0, 1.5), "saran ema_short": (4.0, 1.5), "saran msb_hpz": (4.0, 1.5),
                  "saran rsi_vol": (3.0, 2.0), "saran GZH": (3.0, 2.0)}.get(j, (3.0, 2.0))
    jarak = ta / sa * risk
    if jp and jp.get("trail_pct_2r") and jp.get("best") and abs(jp["best"] - jp["entry"]) >= 2 * risk:
        jarak = jp["trail_pct_2r"] * jp["entry"]
    return jarak


def baris_kelas(arah, konteks=True, **kw):
    lb, ik, why, lot = kelas_setup(arah, **kw)
    import html
    out = (f"{baris_konteks()}\n" if konteks else "") + f"{ik} <b>PENILAIAN: {lb}</b> | {html.escape(why)} | {__import__('qse_modal').teks_kelas(lot)}"
    if kw.get("jalur"):
        out += "\n" + baris_bukti(kw["jalur"], arah, kw.get("skor"))
    return out


# ---------------- tanda bukti tiap jalur (hasil backtest dengan aturan robot) ----------------
# Ichimoku: aturan qse_ichimoku persis, 30 koin perp + funding, Jul 2021 - Sep 2026, batas 8 posisi.
# Saran 4J: mesin dijalankan ulang tiap candle 4J + saringan fix profit + gerbang robot, 108 koin perp, Jul 2021 - Okt 2026.
BUKTI = {
    "saran ichimoku": ("TERBUKTI", "✅", "1x", "backtest 5 tahun 111 koin perp, 20 koin paling likuid: 3084 trade, PF 1.29, "
                       "untung tiap tahun, positif 18 dari 22 kuartal. Sejak 19 Okt 2026 SL 1.5 ATR, trailing 4 ATR: rasio untung/drawdown 5.0 ke 5.9"),
    "saran utama": ("BELUM TERBUKTI", "⚠️", "0.25x", "backtest 5 tahun 108 koin dengan semua syarat robot: 83 trade, PF 0.70; "
                    "2 tahun terakhir 30 koin termasuk sinyal longgar: 30 trade, PF 1.88, 29 di antaranya SHORT"),
    "saran GZH": ("TERBUKTI", "✅", "0.5x", "uji 6 tahun 111 koin, maks 8 posisi: 1825 trade, WR 40%, PF 1.24, aturan dipilih "
                  "dari 2020-2023 (PF 1.24), uji ulang 2024-2026 PF 1.23, turun terdalam 14%. Syarat: searah EMA 200 dan BTC 4J, "
                  "keluar dengan SL berjalan 3 ATR. GZH tanpa syarat PF 0.95, TP tetap 3R gagal di 2024-2026 (PF 0.96). "
                  "Kelas utama dengan ukuran setengah karena paling lemah di antara jalur terbukti"),
    "saran 1J": ("BELUM TERBUKTI", "⚠️", "0.25x", "uji 2 tahun 30 koin aturan robot (rapor 4J dan 1J A/B, searah bias 4J): "
                 "17 trade, WR 41%, -6.8R. Angka uji mundur 6 bulan di laporan memakai koin yang rapornya sedang bagus, jadi terlalu optimis"),
    "saran cadangan": ("BELUM TERBUKTI", "⚠️", "0.25x", "uji 2 tahun 30 koin aturan robot: 8 trade, WR 38%, PF 0.52, -2.4R"),
    "saran fib": ("BELUM TERBUKTI", "⚠️", "0.25x", "uji 2 tahun 30 koin aturan robot: 6 trade, WR 33%, PF 0.77, -0.9R"),
    "saran siklus": ("JARANG", "❔", "0.25x", "uji 2 tahun 30 koin: tidak ada sinyal yang lolos semua syarat"),
    "saran cadangan 2": ("JARANG", "❔", "0.25x", "uji 2 tahun 30 koin: tidak ada sinyal yang lolos semua syarat"),
    "saran trendline": ("TERBUKTI", "✅", "0.5x", "uji 5 tahun 108 koin: 691 trade, WR 80%, PF 1.47. Uji ulang 3 Nov 2026 mesin "
                        "sama dengan bot, 30 koin 2023-2026: 107 trade, WR 83%, PF 2.62, 2026 PF 1.68. Searah BTC PF 3.11, "
                        "lawan BTC PF 1.63. Sampel kecil, jadi lot tetap 0.5x"),
    "saran ema_short": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin, maks 8 posisi: 1812 trade, WR 42%, PF 1.42, aturan dipilih "
                        "dari 2020-2023 (PF 1.37), uji ulang 2024-2026 PF 1.47, untung tiap tahun, turun terdalam 16%"),
    "saran snr_vol": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin, 30 paling likuid, maks 8 posisi: 692 trade, WR 39%, PF 1.33, "
                      "2020-2023 PF 1.26, uji ulang 2024-2026 PF 1.43, turun terdalam 12.5%. SnR tanpa syarat PF 1.09"),
    "saran msb_hpz": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin, 30 paling likuid, maks 8 posisi: 2783 trade, WR 37%, PF 1.27, "
                      "2020-2023 PF 1.32, uji ulang 2024-2026 PF 1.21, turun terdalam 18%. MSB tanpa syarat PF 1.0"),
    "saran smc_choch": ("TERBUKTI", "✅", "1x", "uji 111 koin 2020-2026, 30 paling likuid, maks 8 posisi: 2929 trade, WR 38%, PF 1.25 "
                        "(2020-2023 PF 1.30, 2024-2026 PF 1.19), lalu diuji di data lama yang belum pernah dipakai, Binance spot "
                        "40 koin 2017-2020: 962 trade, PF 1.40, untung tiap tahun. SMC tanpa syarat PF 1.06"),
    "saran mcginley": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin, maks 8 posisi: 3328 trade, WR 40%, PF 1.24, "
                       "2020-2023 PF 1.26, uji ulang 2024-2026 PF 1.23, data lama 2017-2020 PF 1.10, TP tetap 3R"),
    "saran rsi_vol": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin, 30 paling likuid, maks 8 posisi: 2380 trade, WR 40%, PF 1.34, "
                      "2020-2023 PF 1.26, uji ulang 2024-2026 PF 1.45, positif 21 dari 26 kuartal"),
    "saran orderblock": ("TERBUKTI", "✅", "1x", "uji 6 tahun 111 koin perp, LONG, maks 8 posisi: 969 trade, PF 1.45, "
                         "uji ulang 2024-2026 dengan aturan yang dipilih dari 2020-2023: PF 1.26"),
}
BELUM_UJI = ("BELUM DIUJI", "❔", "0.25x", "belum diuji ulang dengan data perp 5 tahun dan aturan robot lengkap")
CT_KEY = {"saran snr_vol": "snr_vol", "saran msb_hpz": "msb_hpz", "saran smc_choch": "smc_choch", "saran mcginley": "mcginley", "saran ema_short": "ema_short", "saran rsi_vol": "rsi_vol", "saran ichimoku": "ichimoku", "saran orderblock": "orderblock", "saran GZH": "GZH", "saran momentum": "momentum", "saran news": "news_searah"}
NAIK_N, NAIK_PF = 30, 1.2          # syarat naik jadi TERBUKTI dari hasil live


def _jalur_led(it):
    return ("saran trendline" if it.get("tt") else "saran cadangan 2" if it.get("cad2") else "saran cadangan" if it.get("cadangan") else "saran fib" if it.get("fib")
            else "saran siklus" if it.get("siklus") else "saran 1J" if it.get("tf") == "60" else "saran utama")


_LR = {}


def _live_robot(jalur):
    """Hasil catatan sinyal robot (ledger fix profit): semua sinyal yang dikirim atau disembunyikan tetap dicatat."""
    if time.time() - _LR.get("t", 0) > 300:
        try:
            import qse_fixprofit as FX
            cl = [c for c in FX.load()["closed"] if c.get("why") in ("SL", "BE", "TP2")]
        except Exception:
            cl = []
        _LR.update(t=time.time(), cl=cl)
    return [c["result_r"] for c in _LR["cl"] if _jalur_led(c) == jalur]


def _live_jalur(jalur):
    """Hasil live jalur ini: trade kamu (/entry), lalu catatan sinyal robot, lalu catatan jalur tambahan.
    Return (n, wr, pf, net) atau None."""
    rs = [c["result_r"] for c in _selesai(3650) if c.get("jalur", "manual") == jalur]
    if len(rs) < NAIK_N:
        rr = _live_robot(jalur)
        if len(rr) > len(rs):
            rs = rr
    if not rs and jalur in CT_KEY:
        try:
            import qse_catat as CT
            s = CT.statistik(CT_KEY[jalur])
            return (s["n"], s["wr"], s["pf"], s["net"]) if s["n"] else None
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:997", _ex)
            return None
    if not rs:
        return None
    pos, neg = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    return len(rs), sum(1 for r in rs if r > 0) / len(rs) * 100, (pos / neg if neg else 9.9), sum(rs)


def tingkat_bukti(jalur, arah=None, skor=None):
    """Return (tingkat, ikon, lot, alasan). Jalur yang belum terbukti naik jadi TERBUKTI kalau live >= 30 trade dan PF >= 1.2."""
    tk, ik, lot, why = BUKTI.get(jalur, BELUM_UJI)
    if jalur == "saran utama" and arah:
        if arah == "LONG":
            why += ". LONG paling jelek: PF 0.43 dari 35 trade"
        elif skor is not None and skor <= 55:
            tk, ik, lot = "SEDANG DIUJI", "🧪", "0.5x"
            why += (". SHORT skor 55 ke bawah kelompok paling kuat: PF 1.31 dari 39 trade di uji 5 tahun, "
                    "dan di uji 2 tahun skor 53 ke bawah WR 86% dari 22 trade")
        else:
            why += ". SHORT skor di atas 55: PF 0.46 dari 9 trade"
    lv = _live_jalur(jalur)
    if lv and tk != "TERBUKTI" and lv[0] >= NAIK_N and lv[2] >= NAIK_PF:
        tk, ik, lot = "TERBUKTI LIVE", "✅", "1x"
    elif lv and tk == "TERBUKTI" and lv[0] >= 40 and lv[2] < 1.0:
        tk, ik, lot = "MELEMAH DI LIVE", "⚠️", "0.5x"
    return tk, ik, lot, why, lv


IKUT = ("TERBUKTI", "TERBUKTI LIVE", "SEDANG DIUJI")
TAMPIL_SEMUA = os.environ.get("QSE_TAMPIL_SEMUA", "0") == "1"      # 1 = sinyal yang belum terbukti tetap ditampilkan lengkap
GARIS = "━━━━━━━━━━━━"


def layak(jalur, arah=None, skor=None):
    """Satu baris jawaban 'layak entry?' dari label bukti dan hasil live."""
    tk, ik, lot, _, lv = tingkat_bukti(jalur, arah, skor)
    live = f" (live {lv[0]} trade, PF {lv[2]:.2f})" if lv and lv[0] >= 3 else ""
    if tk in ("TERBUKTI", "TERBUKTI LIVE"):
        return f"✅ Layak entry: <b>YA</b>  ·  {__import__('qse_modal').teks_kelas(lot)}{live}"
    if tk == "SEDANG DIUJI":
        return f"🧪 Layak entry: <b>BOLEH</b>  ·  {__import__('qse_modal').teks_kelas(lot)}, masih diuji{live}"
    if tk == "MELEMAH DI LIVE":
        return f"⚠️ Layak entry: <b>HATI-HATI</b>  ·  {__import__('qse_modal').teks_kelas(lot)}, hasil live melemah{live}"
    return f"⚠️ Layak entry: <b>BOLEH COBA, RISIKO TINGGI</b>  ·  {__import__('qse_modal').teks_kelas(lot)}, belum terbukti{live}"


def baris_jadwal(tf_ms=4 * 3600000, tutup_ms=None, telat_menit=5):
    """Dua baris jam: sinyal ini dari candle jam berapa dan kapan sinyal berikutnya. Jam WIB.
    Contoh: '🕐 Sinyal candle 4J tutup 15/10 07:00 WIB  ·  dikirim 07:04 WIB' dan '⏭ Berikutnya: 11:00 WIB (masuk sekitar 11:05)'."""
    now = time.time()
    if not tutup_ms:
        tutup_ms = int(now * 1000) // tf_ms * tf_ms
    wib = lambda ms, f: time.strftime(f, time.gmtime(ms / 1000 + 7 * 3600))
    nxt = tutup_ms + tf_ms
    while nxt <= now * 1000:
        nxt += tf_ms
    nama = "4J" if tf_ms == 4 * 3600000 else "1J" if tf_ms == 3600000 else ""
    return (f"🕐 Sinyal candle {nama} tutup {wib(tutup_ms, '%d/%m %H:%M')} WIB  ·  dikirim {wib(now * 1000, '%H:%M')} WIB\n"
            f"⏭ Berikutnya: candle {wib(nxt, '%H:%M')} WIB (masuk sekitar {wib(nxt + telat_menit * 60000, '%H:%M')})")
NAMA_JALUR = {"saran utama": "Sinyal 4J", "saran 1J": "Sinyal 1J", "saran cadangan": "Saran cadangan",
              "saran cadangan 2": "Pola A/B pilihan robot", "saran fib": "Golden zone 0.618", "saran siklus": "Siklus", "saran GZH": "GZH", "saran momentum": "Momentum",
              "saran news": "News", "saran ichimoku": "Ichimoku",
              "saran orderblock": "Order Block + Volume", "saran trendline": "Tembus Trendline searah tren",
              "saran ema_short": "EMA Cross 20/50 SHORT", "saran rsi_vol": "RSI 50 + Volume",
              "saran mcginley": "McGinley 34 + Volume", "saran snr_vol": "SnR Pantul + Volume",
              "saran msb_hpz": "MSB LuxAlgo HPZ", "saran smc_choch": "SMC CHoCH searah tren",
              "saran ict": "ICT sweep + MSS + FVG"}


def boleh_ikut(jalur, arah=None, skor=None):
    """Return (boleh, tingkat, ikon, lot). Boleh diikuti = TERBUKTI, TERBUKTI LIVE, atau SEDANG DIUJI."""
    tk, ik, lot, _, _ = tingkat_bukti(jalur, arah, skor)
    try:
        import qse_overmind as OM          # QC 57: jalur yang 20 trade terakhirnya minus -> kelas ringan
        if OM.kelas_jalur(jalur)[0]:
            lot = "0.2x"
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1073", _ex)
    return tk in IKUT, tk, ik, lot


def bukti_pendek(jalur, arah=None, skor=None):
    tk, ik, lot, why, lv = tingkat_bukti(jalur, arah, skor)
    if tk == "TERBUKTI LIVE" and lv:
        return f"live {lv[0]} trade, WR {lv[1]:.0f}%, PF {lv[2]:.2f}"
    if jalur == "saran ichimoku":
        return "uji 5 tahun 111 koin: 3084 trade, PF 1.29, untung tiap tahun"
    if jalur == "saran trendline":
        return "uji 5 tahun 108 koin: 691 trade, WR 80%, PF 1.47, uji ulang 2024-2026 PF 1.38"
    if jalur == "saran ema_short":
        return "uji 6 tahun 111 koin: 1812 trade, PF 1.42, uji ulang 2024-2026 PF 1.47"
    if jalur == "saran snr_vol":
        return "uji 6 tahun, 30 koin likuid: 692 trade, PF 1.33, uji ulang 2024-2026 PF 1.43"
    if jalur == "saran msb_hpz":
        return "uji 6 tahun, 30 koin likuid: 2783 trade, PF 1.27, uji ulang 2024-2026 PF 1.21"
    if jalur == "saran smc_choch":
        return "uji 2017-2026: PF 1.40 (2017-2020), 1.30 (2020-2023), 1.19 (2024-2026)"
    if jalur == "saran mcginley":
        return "uji 6 tahun 111 koin: 3328 trade, PF 1.24, uji ulang 2024-2026 PF 1.23"
    if jalur == "saran rsi_vol":
        return "uji 6 tahun, 30 koin likuid: 2380 trade, PF 1.34, uji ulang 2024-2026 PF 1.45"
    if jalur == "saran orderblock":
        return "uji 6 tahun 111 koin: 969 trade, PF 1.45, uji ulang 2024-2026 PF 1.26"
    if tk == "SEDANG DIUJI":
        return "SHORT kelompok terbaik: PF 1.31 di uji 5 tahun, WR 86% di uji 2 tahun"
    if jalur == "saran utama" and arah == "LONG":
        return "LONG di uji 5 tahun PF 0.43 (35 trade), lebih sering rugi"
    if jalur == "saran utama" and arah == "SHORT":
        return "SHORT kelompok ini di uji 5 tahun PF 0.46, lebih sering SL"
    return why.split(";")[0].split(". ")[0]


def risiko_sekarang(arah, longgar=False):
    """Alasan kondisi pasar saat ini membuat setup lebih berisiko (BTC 1 jam, berita besar, sinyal longgar)."""
    rs = []
    if longgar:
        rs.append("sinyal longgar: syarat sedikit diringankan karena hari ini sepi")
    rs += btc_melawan(arah)
    bd = berita_depan(3)
    if bd:
        rs.append(f"berita besar {bd['judul']} dalam 3 jam")
    return rs


def lot_angka(lot):
    try:
        return float(str(lot).split("x")[0].replace(",", "."))
    except Exception:
        return 0.2


def baris_bukti(jalur, arah=None, skor=None):
    import html
    tk, ik, lot, why, lv = tingkat_bukti(jalur, arah, skor)
    live = (f" | live {lv[0]} trade, WR {lv[1]:.0f}%, PF {lv[2]:.2f}, {lv[3]:+.1f}R" if lv else " | live belum ada trade")
    syarat = "" if tk.startswith("TERBUKTI") else f" | naik jadi TERBUKTI kalau live {NAIK_N} trade dengan PF {NAIK_PF}"
    return f"{ik} <b>BUKTI {html.escape(jalur.upper())}: {tk}</b> | {html.escape(why)}{live}{syarat} | {__import__('qse_modal').teks_kelas(lot)}"


# ---------------- konsultasi ----------------
def nilai(sym, arah, entry=None):
    """Penilaian robot untuk rencana entry. Return (label, alasan[], hasil_robot, harga_live)."""
    r = hasil_robot(sym)
    px = harga_live(sym)
    if r is None:
        return "TANPA DATA", ["koin ini belum ada di scan 4 jam terakhir"], None, px
    L = arah == "LONG"
    merah, kuning, hijau = [], [], []
    for p in posisi_koin(sym):
        if p["arah"] != arah:
            merah.append(f"kamu masih punya {p['arah']} terbuka ({p['asal']}, {NM_ST.get(p['status'], p['status'])}). "
                         f"Membuka {arah} sekarang berarti dua arah")
        else:
            kuning.append(f"sudah ada {p['arah']} terbuka di koin ini ({p['asal']}), entry ini menambah ukuran posisi")
    izin = r.get("izin", "LONG dan SHORT")
    if izin != "LONG dan SHORT" and not izin.startswith(arah):
        merah.append(f"BTC 4J melawan, yang diizinkan {izin}")
    merah += [x + f", melawan {arah}" for x in btc_melawan(arah)]
    bd = berita_depan(3)
    if bd:
        merah.append(f"berita besar {bd['judul']} dalam 3 jam, pasar bisa berbalik tajam")
    try:
        import qse_modal as MD
        st = MD.status()
        if st["rem"]:
            merah.append(st["alasan"])
        elif MD.cek_arah(st, arah):
            merah.append(MD.cek_arah(st, arah))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1165", _ex)
    # Rapor koin (A/B/C/D) tidak dipakai lagi: uji 30 ribu trade jalur terbukti 2021-2026, rapor D PF 1.27, A 1.17, B 1.26, C 1.20.
    ps = r.get("pasar", {})
    if ps.get("arah") and ps["arah"] != arah:
        kuning.append(f"bias robot {ps['arah']}, berlawanan")
    elif ps.get("arah"):
        hijau.append(f"searah bias robot {arah}")
    lawan = [s for s in r["saran"] if s["eksekusi"] and s["arah"] != arah and not s["sudah_masuk"]]
    if lawan:
        merah.append(f"robot EKSEKUSI arah sebaliknya ({lawan[0]['pola']})")
    sama = [s for s in r["saran"] if s["arah"] == arah]
    if any(s["eksekusi"] for s in sama):
        hijau.append("ada saran robot EKSEKUSI searah")
    if ps.get("zona_searah"):
        hijau.append("harga di zona emas searah")
    if entry and px and r.get("atr"):
        jauh = ((px - entry) if L else (entry - px)) / r["atr"]
        if jauh > 2.5:
            kuning.append(f"entry {jauh:.1f} ATR dari harga, sulit terisi hari ini")
        elif jauh < -0.3:
            kuning.append("harga sudah melewati entry")
    label = "BERISIKO" if merah else "HATI-HATI" if kuning else "SEJALAN" if hijau else "NETRAL"
    return label, merah + kuning + hijau, r, px


RAPOR_ARTI = {"A": "robot sering untung di koin ini", "B": "hasil robot cukup bagus di koin ini",
              "C": "hasil robot biasa saja di koin ini", "D buruk": "robot sering rugi di koin ini",
              "SAMPEL KURANG": "data robot di koin ini belum cukup"}


# Trade kamu dari sinyal jalur terbukti dikelola dengan aturan jalur itu, bukan TP1 0.8R / TP2 1.8R umum.
# Uji 2021-2026 (35 ribu trade): aturan jalur +4568R PF 1.26, TP1/TP2 umum dengan SL ke entry +2371R PF 1.16.
TEKS_IKUT = ("Posisi ini ikut aturan jalur terbukti: SL {sl}, {tp}. Aturan keluar hanya ini: TP 20% kena lalu SL ke -0.25R, untung +1R SL ke entry, "
             "jam ke-12 belum kena TP 20% dan harga melawan SL naik ke -0.5R, batas 30 jam, dan SL atau TP jalur. Robot mengabari tiap langkah. "
             "Di luar itu jangan keluar lebih awal. Uji 2021-2026: keluar atau kunci lebih awal sesuka hati menurunkan profit 18 sampai 78%.")


def jalur_posisi(sym, arah):
    """Posisi robot jalur terbukti yang searah di koin ini. Return dict (nama, jalur, sl, tp, t) atau None."""
    for x in jalur_aktif(sym):
        if x["arah"] == arah:
            return x
    return None


def _tp_teks(tp, t):
    return f"TP {fp(tp, t)} penuh" if tp else "tanpa TP, pakai SL berjalan"


def jalur_aktif(sym):
    """Sinyal jalur terbukti yang masih berjalan di koin ini (Ichimoku, Order Block, strategi, GZH). List dict."""
    out = []
    try:
        import qse_ichimoku as IC
        out += [dict(nama="Ichimoku", jalur="saran ichimoku", **v) for v in IC.lihat()["open"].values() if v["sym"] == sym]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1221", _ex)
    try:
        import qse_ob as OB
        out += [dict(nama="Order Block + Volume", jalur="saran orderblock", **dict(v, arah="LONG")) for v in OB.lihat()["open"].values()
                if v["sym"] == sym]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1227", _ex)
    try:
        import qse_strat as ST
        for k, cfg in ST.STRAT.items():
            out += [dict(nama=cfg["nama"], jalur="saran " + k, **v) for v in ST.lihat(k)["open"].values() if v["sym"] == sym]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1233", _ex)
    try:          # QC 129: jalur ICT terpisah, supaya /entry dipantau (TP 20%, SL napas, PETA SL, GESER SL)
        import qse_ict as ICT
        out += [dict(nama="ICT sweep + MSS + FVG", jalur="saran ict", **v) for v in ICT.lihat()["open"].values() if v["sym"] == sym]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1238", _ex)
    return out


def konsultasi(sym, arah=None, entry=None):
    import qse_fundamental as FD
    r = hasil_robot(sym)
    px = harga_live(sym)
    t = tick_of(r, px or 1)
    if r is None:
        return f"<b>CEK {sym}</b>\nKoin ini belum ada di scan 4 jam terakhir. Cek nama koinnya, contoh /cek DOT"
    ps = r.get("pasar", {})
    pos = posisi_koin(sym)
    arah = arah or (pos[0]["arah"] if pos else ps.get("arah", "LONG"))
    label, alasan, _, _ = nilai(sym, arah, entry)
    fund, catat_f = FD.teks_fundamental(sym)
    deriv, catat_d = FD.teks_derivatif(sym)

    # ---- kesimpulan yang mudah dipahami ----
    eks = [x for x in r["saran"] if x["eksekusi"] and not x["sudah_masuk"]]
    kal = [(tren_teks(sym) or f"{sym} 4J") + "."]
    if eks:
        x = eks[0]
        kal.append(f"Ada saran {x['pola']} {x['arah']} yang sedang EKSEKUSI di {fp(x['entry'], t)}.")
    elif r["saran"]:
        x = r["saran"][0]
        kal.append(f"Saran terbaiknya {x['pola']} {x['arah']} masih TAHAN karena {x['alasan']}.")
    else:
        kal.append("Belum ada saran entry dari robot.")
    kal.append(f"BTC 4 jam {r['btc'].replace('BTC 4J ', '').lower()}, yang aman sekarang {r.get('izin', '-')}.")
    if ps.get("zona_searah"):
        kal.append("Harga sedang di zona emas searah bias, area entry yang bagus kalau ada candle konfirmasi.")
    kecil = [x for x in (catat_f, catat_d) if x]
    if kecil:
        kal.append("Catatan pasar: " + ", ".join(kecil) + ".")
    try:
        import qse_berita as BR
        hari = BR.hari_ini()
        jd = BR.jeda()
        if jd:
            kal.append(f"Sedang jeda berita {jd['judul']}, sebaiknya tunggu sampai satu jam setelah rilis.")
        elif hari:
            kal.append(f"Hari ini ada berita besar {hari[0]['judul']} jam {BR.jam_wib(hari[0]['ts'])[6:]}, "
                       f"hindari entry baru 2 jam sebelumnya.")
    except Exception:
        BR = None
    aksi = {"SEJALAN": "Boleh entry, ikuti SL dan TP robot atau pasang LIMIT di zona emas.",
            "HATI-HATI": "Kalau tetap masuk, pakai setengah lot dan SL wajib terpasang.",
            "BERISIKO": "Sebaiknya tunggu. Kondisi utama sedang melawan arah ini.",
            "NETRAL": "Robot belum punya pendapat kuat. Tunggu saran atau zona emas."}[label]
    p24 = ""
    try:
        d24 = FD.derivatif(sym).get("p24")
        p24 = f" | 24 jam {d24:+.1f}%" if d24 is not None else ""
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1293", _ex)
    ja = jalur_aktif(sym)
    if ja:
        rows = ["🎯 <b>SINYAL JALUR TERBUKTI DI KOIN INI</b>"]
        for j_ in ja:
            tk_, ik_, lot_, _, _ = tingkat_bukti(j_["jalur"], j_["arah"])
            rows.append(f"{ik_} {j_['nama']} {j_['arah']}  ·  {tk_}  ·  {__import__('qse_modal').teks_kelas(lot_)}\n"
                        f"Entry {fp(j_['entry'], t)}  ·  SL sekarang {fp(j_['sl'], t)}"
                        + (f"  ·  TP {fp(j_['tp'], t)}" if j_.get("tp") else "  ·  tanpa TP, SL berjalan"))
        rows.append("Untuk posisi dari jalur ini, ikuti aturan jalur: SL, TP, dan pesan GESER SL. Penilaian umum di bawah "
                    "tidak dipakai, karena di uji 2021-2026 sinyal jalur terbukti yang dinilai BERISIKO oleh /cek tetap untung "
                    "(PF 1.1 sampai 1.5). Jangan keluar lebih awal hanya karena penilaian ini.")
        label_txt = f"Penilaian umum {arah}: {label} (info saja, bukan aturan jalur terbukti)."
    else:
        label_txt = f"Penilaian {arah}: <b>{label}</b>. {aksi}"
    blok = [f"Harga {fp(px, t) if px else '-'}{p24}"] + (["\n".join(rows)] if ja else []) + [
            "<b>Kesimpulan</b>\n" + " ".join(kal) + f"\n\n{label_txt}"]

    # ---- saran robot ----
    rows = ["<b>Saran robot</b>"]
    for x in r["saran"][:3]:
        v = "EKSEKUSI" if x["eksekusi"] else "TAHAN, " + x["alasan"]
        rows.append(f"{x['slot']}. {x['arah']} {x['pola']} | mutu {x['mutu']} | {v}\n"
                    f"Entry {fp(x['entry'], t)} | SL {fp(x['sl'], t)} | TP1 {fp(x['tp1'], t)} | TP2 {fp(x['tp2'], t)}")
    if not r["saran"]:
        rows.append("Belum ada saran.")
    blok.append("\n".join(rows))

    # ---- posisi kamu ----
    if pos:
        rows = ["<b>Posisi kamu di koin ini</b>"]
        for p in pos:
            risk = max(abs(p["entry"] - p["sl"]), 1e-12)
            gerak = ((px - p["entry"]) if p["arah"] == "LONG" else (p["entry"] - px)) / risk if px else 0.0
            rows.append(f"{p['arah']} {p['asal']} | {NM_ST.get(p['status'], p['status'])} | entry {fp(p['entry'], t)}"
                        + (f" | sekarang {gerak:+.2f}R" if p["status"] != "MENUNGGU" and px else ""))
        for it in [v for v in _load()["open"].values() if v["sym"] == sym and v["status"] in ("TERISI", "TP1")]:
            vonis, alasan_v, aksi, _ = analisa_posisi(it, r, px)
            rows.append(f"Analisa: {vonis}\nKenapa: {'; '.join(alasan_v[:6])}\nSaran: {aksi}")
        blok.append("\n".join(rows))

    # ---- teknikal ----
    rows = ["<b>Teknikal</b>",
            tren_teks("BTCUSDT") or "-",
            f"{r['btc']} | yang diizinkan: {r.get('izin', '-')}"]
    zi = info_zona(r, px)
    if zi and zi.get("teks"):
        rows.append("Zona emas: " + zi["teks"])
    ft = fib_teks(r)
    if ft:
        rows.append(ft)
    try:
        import qse_pola as PL
        rows += PL.teks(r.get("pola_chart"))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1348", _ex)
    hk = hari_ini_koin(r, arah)
    if hk:
        rows.append(hk)
    blok.append("\n".join(rows))
    pt = pola_top_teks(r)
    if pt:
        blok.append("\n".join(["<b>Pola terbaik koin ini sepanjang sejarah (sama dengan tabel POLA TERBAIK)</b>"] + pt))

    # ---- siklus ----
    sk = r.get("siklus") or {}
    if sk and not sk.get("error"):
        rows = ["<b>Siklus pasar</b>"]
        if sk.get("c4P") is not None:
            rows.append(f"Peluang naik: 4 jam {sk['c4P']:.0f}% | harian {(sk.get('cDP') or 50):.0f}% | BTC {r.get('bProb', 50):.0f}%")
        fl = sk.get("aliran") or {}
        if fl:
            dana = "dana masuk" if fl["skor"] >= 2 else "dana keluar" if fl["skor"] <= -2 else "netral"
            rows.append(f"Aliran dana {dana} (skor {fl['skor']:+d}) | CMF {fl['cmf']:.2f} | MFI {fl['mfi']:.0f} | "
                        f"CVD {'naik' if fl['cvd_up'] else 'turun'}")
        pk = sk.get("pola")
        if pk and pk["n"]:
            rows.append(f"Pola kembar: {pk['n']} pola mirip di masa lalu, sesudahnya naik {pk['up'] * 100:.0f}% "
                        f"(teruji {pk['hitN']}/{pk['hitT']} tepat)")
        mu = sk.get("musim") or {}
        if mu.get("hari"):
            b_, w_ = mu["hari"]["terbaik"], mu["hari"]["terburuk"]
            rows.append(f"Hari terbaik {b_[0]} ({b_[1]:+.2f}%), terburuk {w_[0]} ({w_[1]:+.2f}%)")
        if mu.get("jam"):
            b_, w_ = mu["jam"]["terbaik"], mu["jam"]["terburuk"]
            rows.append(f"Jam terbaik {b_[0]} WIB ({b_[1]:+.2f}%), terburuk {w_[0]} WIB ({w_[1]:+.2f}%)")
        pv = sk.get("pivot")
        if pv:
            import qse_siklus as SIK
            tx = f"Siklus besar: terakhir {pv['jenis'].lower()} {SIK.tgl(pv['t'])} di {fp(pv['p'], t)}"
            if pv.get("berikut"):
                tx += (f". Perkiraan {pv['berikut'].lower()} berikutnya sekitar {SIK.tgl(pv['t1'])} "
                       f"(±{pv['sd'] / 86400000:.0f} hari) di {fp(pv['lo'], t)}-{fp(pv['hi'], t)}")
            rows.append(tx)
        if sk.get("saran"):
            x = sk["saran"]
            rows.append(f"Saran siklus: {x['arah']} {x['order']} di {fp(x['entry'], t)} | SL {fp(x['sl'], t)} | "
                        f"TP1 {fp(x['tp1'], t)} | TP2 {fp(x['tp2'], t)}")
        blok.append("\n".join(rows))

    # ---- skill ----
    if r.get("skill"):
        blok.append("\n".join(["<b>Skill tambahan</b>"] + SK.detail(r["skill"], arah, lambda x: fp(x, t))))

    # ---- fundamental, derivatif, kalender ----
    blok.append(backtest_teks(r))
    blok.append("\n".join(["<b>Fundamental</b>"] + fund))
    blok.append("\n".join(["<b>Pasar derivatif Bybit</b>"] + deriv))
    rows = ["<b>Kalender, makro, dan berita</b>"]
    try:
        import qse_makro as MK
        mb = MK.baris()
        if mb:
            rows.append(__import__("html").escape(mb))
        rows += ["Berita: " + __import__("html").escape(b) for b in MK.berita(3)]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1409", _ex)
    try:
        import qse_berita as BR
        hari = BR.hari_ini()
        rows += [f"{e['judul']} jam {BR.jam_wib(e['ts'])[6:]}" for e in hari[:5]] or ["Tidak ada berita besar USD hari ini."]
        if sym in BR.delisting():
            rows.append("Bybit mengumumkan delisting koin ini. Jangan buka posisi baru.")
    except Exception:
        rows.append("Kalender tidak bisa diambil.")
    blok.append("\n".join(rows))

    # ---- alasan penilaian ----
    blok.append("\n".join([f"<b>Alasan penilaian {arah}</b>"] + ["➡️ " + x for x in alasan]))
    return f"<b>CEK {sym} {arah}</b>\n" + "\n\n".join(blok)


def saran_aktif(tf="240"):
    """Daftar saran robot yang masih aktif di TF tertentu, dengan harga sekarang dan jaraknya ke entry."""
    import qse_fixprofit as FX
    led = FX.load()
    now = int(time.time() * 1000)
    umur = 4 * JAM if tf == "240" else JAM
    items = [v for v in led["open"].values() if v.get("tf", "240") == tf and
             (v["status"] == "MENUNGGU" or now - v.get("created_ts", v.get("start_ts", 0)) <= umur)]
    nama = "4 JAM" if tf == "240" else "1 JAM"
    if not items:
        return f"Tidak ada saran TF {nama} yang aktif sekarang. Ketik /scan untuk scan dengan harga terkini."
    harga = harga_semua()
    rows = [f"<b>Saran TF {nama} aktif ({len(items)})</b>"]
    for i, v in enumerate(items, 1):
        rr = hasil_robot(v["sym"])
        t = v.get("tick") or (rr or {}).get("tick") or 10 ** -max(2, 5 - len(str(int(v["entry"]))))
        px = harga.get(v["sym"], 0)
        jalur = "CADANGAN" if v.get("cadangan") else "SIKLUS" if v.get("siklus") else "UTAMA"
        ik = "🟡" if v.get("cadangan") else "🔵" if v.get("siklus") else ("🟢" if v["arah"] == "LONG" else "🔴")
        jarak = abs(px - v["entry"]) / v["entry"] * 100 if px else 0
        st = "menunggu terisi" if v["status"] == "MENUNGGU" else "MARKET baru dikirim"
        rows.append(f"{ik} <b>{i}. {v['sym']} {v['arah']} {v.get('order', '')}</b> | {jalur} | {v['pola']}\n"
                    f"Entry {fp(v['entry'], t)} | SL {fp(v['sl'], t)} | TP1 {fp(v['tp1'], t)} | TP2 {fp(v['tp2'], t)}\n"
                    f"Harga sekarang {fp(px, t) if px else '-'} | jarak ke entry {jarak:.2f}% | {st}")
    return "\n\n".join(rows)


def _angka(x):
    try:
        return float(x.replace(",", "."))
    except ValueError:
        return None


def _waktu(tok_tgl, tok_jam, now_ms):
    """Ubah '02:00' atau '29/09' + '23:10' (WIB) jadi milidetik UTC. Jam di masa depan dianggap kemarin."""
    import datetime as dt
    wib = dt.timezone(dt.timedelta(hours=7))
    now = dt.datetime.fromtimestamp(now_ms / 1000, wib)
    try:
        hh, mm = (int(x) for x in tok_jam.split(":")) if tok_jam else (now.hour, now.minute)
        if tok_tgl:
            d, m = (int(x) for x in tok_tgl.split("/")[:2])
            t = dt.datetime(now.year, m, d, hh, mm, tzinfo=wib)
            if t > now:
                t = t.replace(year=now.year - 1)
        else:
            t = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if t > now:
                t -= dt.timedelta(days=1)
        return int(t.timestamp() * 1000)
    except (ValueError, TypeError):
        return None


KATA_ABAI = {"ENTRY", "HARGA", "LONG", "SHORT", "BUY", "SELL", "SL", "TP", "TP1", "TP2", "SKOR", "SETUP", "LAYAK", "DIIKUTI",
             "BANGET", "MARKET", "LIMIT", "STOP", "PENILAIAN", "WAJIB", "AMAN", "BERISIKO", "HIGH", "RISK", "RETURN", "LOT",
             "BARU", "GZH", "TERKONFIRMASI", "ICHIMOKU", "SARAN", "MOMENTUM", "NEWS", "GOLDEN", "MOMENT", "TF", "CANDLE",
             "MKT", "TERISI", "FILLED", "SUDAH", "ISI", "JAM", "PADA", "DI", "LEV", "LEVERAGE", "QSE", "V148", "R", "TAJAM",
             "SEBAGIAN", "SISA", "POSISI", "TANPA", "TIDAK", "PAKAI", "BERJALAN", "V149", "TPAWAL", "RUGI", "UNTUNG", "TUTUP",
             "TRAILING", "STOP", "SAMPAI", "RANGE"}


def _sinyal_dari_harga(entry, sl=None):
    """Cari koin dan arah dari harga entry sinyal yang ditempel (semua jalur, 3 hari terakhir). Return (sym, arah) atau None."""
    cocok = lambda e: e and abs(e - entry) / entry <= 0.0005
    calon = []
    try:
        import qse_fixprofit as FX
        led = FX.load()
        for v in list(led["open"].values()) + led["closed"][-300:]:
            if cocok(v.get("entry")) and (time.time() * 1000 - (v.get("sent_ts") or 0)) <= 3 * 86400000:
                calon.append((v["sym"], v["arah"], v.get("sl")))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1499", _ex)
    try:
        import qse_catat as CT
        d = CT._baca()
        calon += [(v["sym"], v["arah"], v.get("sl")) for v in d["open"] + d["closed"][-200:] if cocok(v.get("entry"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1505", _ex)
    try:
        with open(os.path.join(STATE_DIR, "sentuh_fib.json")) as f:
            calon += [(k, g["arah"], g.get("sl")) for k, g in json.load(f).get("sinyal", {}).items() if cocok(g.get("entry"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1510", _ex)
    try:
        import qse_alarm as AL
        calon += [(a["sym"], "LONG" if a["L"] else "SHORT", a.get("sl")) for a in AL._lihat()["list"]
                  if a.get("jenis") == "gzh" and cocok(a.get("harga"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1516", _ex)
    try:
        import qse_ichimoku as IC
        calon += [(v["sym"], v["arah"], v.get("sl0")) for v in IC.lihat()["open"].values() if cocok(v.get("entry"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1521", _ex)
    try:
        import qse_ob as OB
        calon += [(v["sym"], "LONG", v.get("sl")) for v in OB.lihat()["open"].values() if cocok(v.get("entry"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1526", _ex)
    try:
        import qse_strat as ST
        for k in ST.STRAT:
            calon += [(v["sym"], v["arah"], v.get("sl0")) for v in ST.lihat(k)["open"].values() if cocok(v.get("entry"))]
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1532", _ex)
    for r in _peta_robot().values():
        calon += [(r["symbol"], x["arah"], x.get("sl")) for x in r.get("saran", []) if cocok(x.get("entry"))]
    if sl:
        tepat = [c for c in calon if c[2] and abs(c[2] - sl) / sl <= 0.002]
        calon = tepat or calon
    return (calon[0][0], calon[0][1]) if calon else None


def parse_entry(args):
    """/entry long limit AUSDT 1.022 [sl 0.99] [tp1 1.05] [tp2 1.08] [terisi [29/09] [02:00]]
    Bisa juga tempel langsung blok sinyal: Entry 0.12842 SL 0.11815 TP1 0.14362 TP2 0.14942.
    Koin dan arah dicari dari sinyal robot kalau tidak ditulis."""
    import re
    arah = order = sym = None
    nums, kv, i = [], {}, 0
    terisi, tgl, jam = False, None, None
    kandidat = []
    while i < len(args):
        a = args[i]
        nxt = _angka(args[i + 1]) if i + 1 < len(args) else None
        if a in ("LONG", "BUY", "L"):
            arah = arah or "LONG"
        elif a in ("SHORT", "SELL", "S"):
            arah = arah or "SHORT"
        elif a in ("LIMIT", "MARKET", "MKT"):
            order = "MARKET" if a != "LIMIT" else "LIMIT"
        elif a == "STOP" and i > 0 and args[i - 1] in ("TRAILING", "TRAIL"):
            pass                     # "Trailing Stop" dari blok kartu, bukan jenis order
        elif a in ("JARAK", "TRAILING", "TRAIL") and nxt is not None:
            i += 1                   # angka jarak trailing bukan harga
        elif a in ("STOP", "CONDITIONAL", "TRIGGER", "KONDISIONAL"):
            order = "STOP"           # conditional stop: terisi saat harga MENEMBUS entry, bukan saat retest
        elif a in ("TERISI", "FILLED", "SUDAH", "ISI"):
            terisi = True
        elif re.fullmatch(r"\d{1,2}:\d{2}", a):
            jam = a
        elif re.fullmatch(r"\d{1,2}/\d{1,2}(/\d{2,4})?", a):
            tgl = a
        elif a in ("USDT", "UANG", "MARGIN", "$") and nxt is not None:
            kv["USDT"] = nxt          # ukuran posisi (entry USDT di Bybit), 9 Nov malam
            i += 1
        elif re.fullmatch(r"\$[\d.,]+|[\d.,]+\$|[\d.,]+USDT", a) and _angka(a.replace("$", "").replace("USDT", "")) is not None:
            kv["USDT"] = _angka(a.replace("$", "").replace("USDT", ""))
        elif a in ("UTAMA", "RINGAN"):
            kv["KELAS"] = a
        elif a in ("LEV", "LEVERAGE") and i + 1 < len(args) and _angka(args[i + 1].rstrip("X")) is not None:
            kv["LEV"] = _angka(args[i + 1].rstrip("X"))
            i += 1
        elif re.fullmatch(r"\d+(\.\d+)?X", a):
            kv["LEV"] = _angka(a[:-1])
        elif a in ("RANGE", "RENTANG"):
            while i + 1 < len(args) and (_angka(args[i + 1]) is not None or args[i + 1] in ("SAMPAI", "-", "S/D")):
                i += 1                   # baris Range dari blok salin, bukan harga entry
        elif a in ("SL", "TP", "TP1", "TP2") and nxt is not None:
            kv["TP1" if a == "TP" else a] = nxt
            i += 1
        elif a in ("ENTRY", "HARGA", "LIMIT") and nxt is not None:
            kv["ENTRY"] = nxt
            i += 1
        elif re.fullmatch(r"[\d.,]+R|[\d.,]+%|\d+/\d+", a):
            pass                                            # kolom R, persen, dan skor dari blok sinyal
        elif _angka(a) is not None:
            nums.append(_angka(a))
        elif a.endswith("USDT") and len(a) > 4:
            sym = sym or a
        elif re.fullmatch(r"[A-Z0-9]{2,15}", a) and a not in KATA_ABAI:
            kandidat.append(a)
        i += 1
    if not sym and kandidat:
        ada = harga_semua() if len(kandidat) > 1 else {}
        sym = next((k + "USDT" for k in kandidat if not ada or k + "USDT" in ada), None)
    tempel = "ENTRY" in kv
    harga = kv.pop("ENTRY", None) or (nums[0] if nums else None)
    if tempel and order is None:
        terisi = True          # blok sinyal ditempel: dianggap sudah masuk di harga entry itu
    if harga and kv.get("SL"):
        tebak = None if (sym and arah) else _sinyal_dari_harga(harga, kv.get("SL"))
        if tebak:
            sym = sym or tebak[0]
            arah = arah or tebak[1]
        arah = arah or ("LONG" if kv["SL"] < harga else "SHORT")
    kv.update(terisi=terisi or bool(jam or tgl), tgl=tgl, jam=jam)
    return arah, order or ("LIMIT" if harga else "MARKET"), sym, harga, kv


def _jalur_led(it):
    return ("saran trendline" if it.get("tt") else "saran cadangan" if it.get("cadangan") else "saran siklus" if it.get("siklus")
            else "saran cadangan 2" if it.get("cad2") else "saran fib" if it.get("fib")
            else "saran 1J" if it.get("tf") == "60" else "saran utama")


def sinyal_terakhir(sym, arah, harga, hari=3):
    """Sinyal robot paling baru untuk koin dan arah ini (semua jalur, maks `hari` hari lalu)
    yang SL-nya masih di sisi benar dari harga entry kamu dan TP1-nya masih di depan.
    Return dict(pola, entry, sl, tp1, tp2, jalur, skor) atau None."""
    L = arah == "LONG"
    batas = time.time() - hari * 86400
    calon = []
    r = hasil_robot(sym)
    try:
        import qse_fixprofit as FX
        led = FX.load()
        for it in list(led["open"].values()) + led["closed"][-500:]:
            ts = (it.get("sent_ts") or it.get("start_ts") or 0) / 1000
            if it.get("sym") == sym and it.get("arah") == arah and ts >= batas:
                calon.append((ts, dict(it, jalur=_jalur_led(it))))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1640", _ex)
    try:
        import qse_catat as CT
        d = CT._baca()
        for it in d["open"] + d["closed"][-300:]:
            if it.get("sym") == sym and it.get("arah") == arah and it.get("t", 0) >= batas and it.get("jalur") != "ichimoku":
                j = "saran momentum" if it["jalur"] == "momentum" else "saran news" if it["jalur"].startswith("news") \
                    else "saran " + it["jalur"]
                calon.append((it["t"], dict(it, pola=CT.NAMA.get(it["jalur"], it["jalur"]), jalur=j,
                                            skor=_skor_ket(it.get("ket")))))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1651", _ex)
    rb = None
    for s in (r["saran"] if r else []):
        if s["arah"] == arah:
            rb = rb or ramal_btc4()
            calon.append((0.5 if s["eksekusi"] else 0,           # saran EKSEKUSI scan terakhir didahulukan dari TAHAN
                          dict(s, jalur="saran utama" if s["eksekusi"] else "manual",
                               skor=skor_setup(r, s, rb["p_up"] if rb else None))))
    calon.sort(key=lambda z: z[0], reverse=True)
    for _, s in calon:
        if not all((s.get(k) or 0) > 0 for k in ("sl", "tp1", "tp2")):
            continue
        if (L and s["sl"] < harga < s["tp1"] <= s["tp2"]) or ((not L) and s["tp2"] <= s["tp1"] < harga < s["sl"]):
            sk = s.get("skor")
            if sk is None and r:
                x = next((y for y in r["saran"] if y["pola"] == s.get("pola") and y["arah"] == arah), None)
                rb = rb or ramal_btc4()
                sk = skor_setup(r, x, rb["p_up"] if rb else None) if x else None
            return dict(pola=s.get("pola", "-"), entry=s.get("entry", harga), sl=s["sl"], tp1=s["tp1"], tp2=s["tp2"],
                        jalur=s.get("jalur", "saran utama"), skor=sk)
    return None


def posisi_lawan(sym, arah):
    """QC 101: posisi jalan koin yang sama dengan arah berlawanan (milik pengirim). None kalau tidak ada."""
    if not sym or not arah:
        return None
    return next((v for v in _load()["open"].values() if v["sym"] == sym and v["status"] in ("TERISI", "TP1") and v["arah"] != arah), None)


def entry(args):
    paksa = "PAKSA" in args          # QC 101: catat arah berlawanan dengan sengaja (hedge)
    args = [a for a in args if a != "PAKSA"]
    arah, order, sym, harga, kv = parse_entry(args)
    lw = None if paksa else posisi_lawan(sym, arah)
    if lw:
        kd = sym.replace("USDT", "")
        return (f"⚠️ <b>ARAH BERLAWANAN, belum dicatat</b>\nKamu punya <b>{sym} {lw['arah']}</b> yang masih jalan. "
                f"Di Bybit mode one-way, order {arah} di koin yang sama MENUTUP posisi {lw['arah']} kamu, bukan menambah.\n"
                f"Kalau maksudnya serok atau tambah posisi {lw['arah']}, tekan <b>➕ Tambah {lw['arah']}</b> lalu ketik jumlah USDT tambahan, "
                f"contoh /tambah {kd} {lw['arah']} 100.\n"
                f"Kalau memang sengaja buka {arah} (mode hedge), tekan tombol catat {arah} atau ketik /entry {kd} {arah} PAKSA.")
    if not arah or not sym:
        if harga and kv.get("SL"):
            return ("Koin tidak ketemu dari harga entry itu. Tambahkan nama koinnya di depan, contoh:\n"
                    "/entry AVNT\nEntry 0.12842\nSL 0.11815 ...")
        return ("Format: /entry long limit AUSDT 1.022\n"
                "Tambahan opsional: sl 0.99 tp1 1.05 tp2 1.08. Tanpa SL dan TP, robot pakai sinyal terakhir koin ini. "
                "Tanpa harga dianggap MARKET di harga sekarang.")
    px = harga_live(sym)
    if px <= 0:
        return f"{sym} tidak ditemukan di perpetual Bybit."
    if harga is None:
        harga = px
        order = "MARKET"
    L = arah == "LONG"
    now = int(time.time() * 1000)
    try:
        import qse_modal as MD
        st0 = MD.status()            # sebelum trade ini dicatat: batas posisi, risiko, rem, jeda
    except Exception as ex:
        print("[WARN] status sebelum entry", ex)
        st0 = None
    isi_ts = None
    if kv.get("terisi"):
        isi_ts = _waktu(kv.get("tgl"), kv.get("jam"), now) if (kv.get("jam") or kv.get("tgl")) else now
        if isi_ts is None:
            return "Format waktu salah. Contoh: terisi 02:00 atau terisi 29/09 23:10 (jam WIB)"
    elif order == "MARKET":
        isi_ts = now
    elif order == "STOP" and ((L and px >= harga) or ((not L) and px <= harga)):
        isi_ts = now          # STOP yang harganya sudah ditembus langsung terisi
    elif order != "STOP" and ((L and px <= harga) or ((not L) and px >= harga)):
        isi_ts = now          # LIMIT yang harganya sudah dilewati pasti langsung terisi
    catatan_isi = ""
    if isi_ts is not None and order == "LIMIT" and not kv.get("terisi"):
        catatan_isi = "Harga sekarang sudah melewati entry, jadi LIMIT ini dicatat langsung terisi."
    r = hasil_robot(sym)
    t = min(tick_of(r, px), tick_of(r, harga))
    sumber = "kamu"
    dari_sinyal = None
    sl, tp1, tp2 = kv.get("SL"), kv.get("TP1"), kv.get("TP2")
    jp = jalur_posisi(sym, arah)
    # blok salin kartu jalur ikut ditempel: TP yang sama dengan TP jalur tetap dianggap ikut aturan jalur
    _tpj = (jp or {}).get("tp")
    _sama = lambda v: v is None or bool(_tpj and abs(v - _tpj) <= abs(_tpj) * 0.003)
    ikut_ok = bool(jp and _sama(kv.get("TP1")) and _sama(kv.get("TP2")))
    if ikut_ok:
        kv.pop("TP1", None); kv.pop("TP2", None)
    tp_user = None          # TP cepat atau TP sendiri pada posisi jalur: SL tetap ikut jalur, tutup penuh di TP ini
    if jp and not ikut_ok and kv.get("TP1") is not None and (
            kv.get("TP2") is None or abs(kv["TP2"] - kv["TP1"]) <= abs(kv["TP1"]) * 0.003):
        tp_user = kv.pop("TP1")
        kv.pop("TP2", None)
    if jp and kv.get("TP1") is None and kv.get("TP2") is None:
        sl = sl if sl is not None else jp["sl"]
        far = harga * (100 if L else 0.01)            # TP1/TP2 tidak dipakai: keluar dari SL berjalan atau TP jalur
        tp1 = tp2 = tp_user or jp.get("tp") or far
        sumber = f"jalur {jp['nama']} (aturan jalur terbukti)" + (", TP pilihan kamu" if tp_user else "")
    a_ref = (r or {}).get("atr") or 0.0
    cocok = [s for s in (r["saran"] if r else []) if s["arah"] == arah
             and a_ref > 0 and abs(s["entry"] - harga) <= 0.5 * a_ref
             and ((s["sl"] < harga) if L else (s["sl"] > harga))]
    if sl is None and not cocok:
        # tidak ada saran yang entry-nya dekat: pakai sinyal terakhir koin dan arah ini yang SL-nya masih di sisi benar
        s = sinyal_terakhir(sym, arah, harga)
        if s:
            sl, tp1, tp2 = s["sl"], tp1 or s["tp1"], tp2 or s["tp2"]
            sumber = f"sinyal terakhir robot ({s['pola']}, entry sinyal {fp(s['entry'], t)})"
            dari_sinyal = s
    if sl is None:
        if cocok:
            s = next((x for x in cocok if x["eksekusi"]), cocok[0])
            sl, tp1, tp2 = s["sl"], tp1 or s["tp1"], tp2 or s["tp2"]
            sumber = f"robot ({s['pola']}, entry robot {fp(s['entry'], t)})"
        else:
            a = (r or {}).get("atr") or atr_4j(sym)
            if a <= 0:
                return "Data ATR belum ada. Tulis SL sendiri, contoh /entry long limit AUSDT 1.022 sl 0.99"
            ps = (r or {}).get("pasar", {})
            jarak = abs(harga - ps["batal"]) + a * P["slBuf"] if ps.get("batal") and ps.get("arah") == arah else a * 1.5
            jarak = min(max(jarak, a * P["slMinA"]), a * P["slMaxA"])
            sl = harga - jarak if L else harga + jarak
            sumber = "otomatis (swing dan ATR, gaya robot)"
    risk = abs(harga - sl)
    if risk <= 0 or (L and sl >= harga) or ((not L) and sl <= harga):
        return "SL harus di bawah entry untuk LONG dan di atas entry untuk SHORT."
    if risk < harga * 0.001:
        return "SL terlalu dekat dengan entry (kurang dari 0.1%). Hasil R jadi tidak masuk akal, pakai SL yang lebih jauh."
    tp1 = tp1 or (harga + risk * 0.8 if L else harga - risk * 0.8)
    tp2 = tp2 or (harga + risk * 1.8 if L else harga - risk * 1.8)
    a_now = (r or {}).get("atr") or atr_4j(sym) or risk
    label, alasan, _, _ = nilai(sym, arah, harga)
    asal = asal_saran(sym, arah, harga, r)
    if jp:
        asal = dict(jalur=jp["jalur"], pola=jp["nama"], skor=None)
    if asal["jalur"] == "manual" and dari_sinyal:          # SL dan TP diambil dari sinyal robot: asal ikut sinyal itu
        asal = dict(jalur=dari_sinyal["jalur"], pola=dari_sinyal["pola"], skor=dari_sinyal["skor"])
    if asal["jalur"] == "manual" and not jp:
        hw = hewan_asal(sym, arah, harga)                    # v150: order dari kartu lalat, gurita, atau Sniper S/R
        if hw:
            asal = hw
    jalur, pola_asal = asal["jalur"], asal["pola"]
    skor_lb, label_lb = None, []          # nilai sinyal (skor label) saat entry, ditampilkan di /status
    if jp:
        try:
            import qse_strat as ST
            skor_lb = ST.prioritas(ST.kunci_jalur(jp["jalur"]), jp)[0]
            label_lb = ST.label_nama(jp)
        except Exception as ex:
            print("[WARN] nilai entry", ex)
    lv_user = {k: kv[k] for k in ("SL", "TP1", "TP2") if kv.get(k) is not None}
    baru_isi = isi_ts is not None and now - isi_ts <= 5 * 60000      # terisi lampau: riwayat candle dicek dulu

    uk = ukuran_entry(kv, uid_aktif())

    def simpan(d):
        d["seq"] += 1
        tid = f"{sym}#{d['seq']}"
        d["open"][tid] = dict(id=tid, no=d["seq"], sym=sym, arah=arah, order=order, entry=harga, sl=sl, tp1=tp1,
                              tp2=tp2, atr=a_now, tick=t, sumber=sumber, nilai=label,
                              created_ts=isi_ts or now, last_ts=isi_ts or now,
                              status="TERISI" if isi_ts is not None else "MENUNGGU",
                              fill_ts=isi_ts or 0, alert=[], lev=uk["lev"], usdt=uk["usdt"], kelas=uk["kelas"], risk0=abs(harga - sl),
                              sisa=1.0, real=0.0, jalur=jalur, pola=pola_asal, skor=asal["skor"],
                              **(dict(skor_label=skor_lb, label_sinyal=label_lb) if jp else {}),
                              **(dict(ikut=jp["jalur"], tp_jalur=tp_user or jp.get("tp"), tp_cepat=bool(tp_user))
                                 if jp and kv.get("TP1") is None else {}))
        lama_tp1 = any(v["sym"] == sym and v["arah"] == arah and v["status"] == "TP1" for v in d["open"].values())
        ada_jalan = any(v["sym"] == sym and v["arah"] == arah and v["status"] == "TERISI" and v.get("id") != tid
                        for v in d["open"].values())
        gab = _gabung_semua(d, sym, arah, lv_user) if baru_isi else []
        return gab, lama_tp1, ada_jalan
    gab, lama_tp1, ada_jalan = ubah(simpan)
    fee_r = 2 * FEE / 100 * harga / risk
    n_open = len(_load()["open"])
    kd = sym.replace("USDT", "")
    sk_txt = f" | skor setup {asal['skor']}/100" if asal["skor"] is not None else ""
    ikut = bool(jp and kv.get("TP1") is None)
    tp_j = (tp_user or jp.get("tp")) if ikut else None
    rows = [f"<b>TRADE KAMU TERCATAT</b> (posisi terbuka {n_open})",
            f"{sym} {arah} {order}" + (f" (sudah terisi, sejak {_jam_wib(isi_ts)})" if isi_ts is not None
                                       else " (menunggu terisi)"),
            (f"<pre>Entry {fp(harga, t)}\nSL    {fp(sl, t)}  rugi {abs(sl - harga) / harga * 100:.2f}%\n"
             + (f"TP    {fp(tp_j, t)}  untung {abs(tp_j - harga) / harga * 100:.2f}%</pre>" if tp_j
                else "TP    tanpa, pakai SL berjalan jalur</pre>")) if ikut else
            f"<pre>Entry {fp(harga, t)}\nSL    {fp(sl, t)}  rugi {abs(sl - harga) / harga * 100:.2f}%\n"
            f"TP1   {fp(tp1, t)}  untung {abs(tp1 - harga) / harga * 100:.2f}%\n"
            f"TP2   {fp(tp2, t)}  untung {abs(tp2 - harga) / harga * 100:.2f}%</pre>",
            f"Asal entry: {jalur}" + (f" ({pola_asal})" if pola_asal != "manual" else "") + sk_txt
            + (f" | Nilai: {teks_nilai(skor_lb)}" if jp else "") +
            f" | {__import__('qse_modal').teks_kelas(lot_jalur(jalur))}",
            f"SL dan TP dari {sumber}. Fee pulang pergi sekitar {2 * FEE:.2f}% harga.",
            (f"✅ <b>JALUR TERBUKTI {jp['nama'].upper()}</b>\n" + TEKS_IKUT.format(sl=fp(sl, t), tp=_tp_teks(tp_j, t))
             + f"\nRobot menyamakan SL kamu dengan SL berjalan jalur tiap menit, dan mengabari saat jalur keluar.") if ikut else
            (f"✅ <b>JALUR TERBUKTI</b>: {bukti_pendek(jalur)}. Ikuti SL dan TP dari sinyal, jangan keluar lebih awal."
             if jalur in JALUR_TERBUKTI() else
             "⚠️ <b>BUKAN DARI JALUR TERBUKTI</b>. Di uji 2021-2026 hanya sinyal jalur terbukti yang untung. "
             "Kalau tetap masuk, pakai lot kecil dan pasang SL.")]
    try:
        import qse_modal as MD
        bl = "" if uk.get("usdt") else MD.baris_lot(harga, sl, lot_jalur(jalur), int(kv["LEV"]) if kv.get("LEV") else None)
        if bl:
            rows.insert(4, bl)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:1856", _ex)
    rows.insert(4, teks_ukuran(uk, harga, sl, sym))
    if jp and not kv.get("terisi"):
        try:
            import qse_strat as ST
            kj = jp["jalur"].replace("saran ", "")
            bm = ST.batas_masuk(jp, kj)
            if bm and (not (bm[0] <= harga <= bm[1]) or time.time() > bm[2]):
                rj = abs(jp["entry"] - jp.get("sl0", jp["sl"])) or 1e-12
                lari = (harga - jp["entry"]) * (1 if L else -1) / rj
                rows.append(f"⚠️ <b>ENTRY TELAT</b>: {fp(harga, t)} sudah {(harga - jp['entry']) / jp['entry'] * 100 * (1 if L else -1):+.2f}% dari entry robot"
                            + (", lewat batas waktu" if time.time() > bm[2] else "")
                            + f". Valid {fp(bm[0], t)} sampai {fp(bm[1], t)}.\n"
                            f"Belum masuk, lewati. Sudah masuk, pasang SL dan ikuti jalur.")
        except Exception as ex:
            print("[WARN] batas masuk", ex)
    if order == "STOP" and isi_ts is None:
        rows.append(f"Order STOP: terisi saat harga {'naik menembus' if L else 'turun menembus'} {fp(harga, t)}. "
                    "Robot mengabari saat terisi.")
    for g in gab:
        rows.append("\n" + teks_gabung(g) + "\nSL dan TP mengikuti posisi lama, kecuali yang kamu tulis di /entry ini.")
    if lama_tp1 and not gab:
        rows.append(f"Posisi {sym} {arah} lama sudah TP1 (SL di entry), jadi entry ini dicatat terpisah.")
    if isi_ts is None and ada_jalan:
        rows.append(f"Order ini digabung ke posisi {sym} {arah} yang sudah jalan begitu terisi.")
    if r and r.get("skill"):
        rows.append(SK.ringkas(r["skill"], arah, lambda x: fp(x, t)))
    if catatan_isi:
        rows.append(catatan_isi)
    try:
        # cara pasang di Bybit, sekali setelah entry, supaya TP 20% jalan otomatis di server Bybit
        import qse_strat as ST
        be_e = ST.be_r(jp["jalur"]) if (ikut and jp) else None
        if be_e:
            lv_ = harga + be_e * abs(harga - sl) * (1 if L else -1)
            rows.append(f"📲 <b>Pasang di Bybit sekarang</b> (posisi {kd}, tombol TP/SL):\n"
                        f"1. Entire Position: SL Trigger Price {fp(sl, t)}, TP kosongkan (ikut SL berjalan), Confirm.\n"
                        f"2. Tanpa TP sebagian. Saat harga sampai {fp(lv_, t)} (+{be_e:g}R) robot kirim SL KE ENTRY: "
                        f"SL Trigger Price ganti ke entry {fp(harga, t)}.\n"
                        "3. Tanpa jam ke-12 dan batas 30 jam. Sisanya ikut pesan GESER SL.")
        elif ikut:
            tps_px = ST.tp_sebagian(harga, sl, arah)
            rows.append(f"📲 <b>Pasang di Bybit sekarang</b> (posisi {kd}, tombol TP/SL):\n"
                        f"1. Entire Position: SL Trigger Price {fp(sl, t)}"
                        + (f", TP Trigger Price {fp(tp_j, t)}" if tp_j else ", TP kosongkan (ikut SL berjalan)") + ", Confirm.\n"
                        f"2. Partial Position: Proportion 20, TP Trigger Price {fp(tps_px, t)}, Confirm. "
                        f"Bybit menutup 20% posisi otomatis saat harga untung {abs(tps_px - harga) / harga * 100:.2f}%.\n"
                        f"3. Saat robot kirim TP SEBAGIAN KENA: Entire Position, SL Trigger Price ganti ke entry {fp(harga, t)}.")
        else:
            rows.append(f"📲 <b>Pasang di Bybit sekarang</b> (posisi {kd}, tombol TP/SL):\n"
                        f"1. Entire Position: SL Trigger Price {fp(sl, t)}, TP Trigger Price {fp(tp2, t)}, Confirm.\n"
                        f"2. Partial Position: Proportion 50, TP Trigger Price {fp(tp1, t)}, Confirm.\n"
                        f"3. Saat robot kirim KENA TP1: Entire Position, SL Trigger Price ganti ke entry {fp(harga, t)}.")
    except Exception as ex:
        print("[WARN] cara bybit", ex)
    try:
        import qse_strat as ST
        be_x = bool(ikut and jp and ST.be_r(jp["jalur"]))          # QC 61: jalur SL ke entry +0.4R tanpa jam ke-12 dan batas waktu
        jw = 0 if be_x else _waktu_jam()
        tp_nm = "TP 20%" if ikut else "TP1"
        sl8 = harga - JAM8_R * risk if L else harga + JAM8_R * risk
        if be_x:
            pass
        elif isi_ts is not None:
            rows.append(f"🛡 <b>Jam ke-{JAM8}: {_jam_wib(isi_ts + JAM8 * JAM)}</b>. Kalau belum kena {tp_nm} dan harga melawan, SL naik ke "
                        f"{fp(sl8, t)} (rugi {abs(sl8 - harga) / harga * 100:.2f}%). Sudah rugi lebih dari itu, tutup market. Harga searah: SL tetap.")
        else:
            rows.append(f"🛡 <b>Jam ke-{JAM8} sejak terisi</b>: kalau belum kena {tp_nm} dan harga melawan, SL naik ke {fp(sl8, t)} (rugi {abs(sl8 - harga) / harga * 100:.2f}%). "
                        f"Sudah rugi lebih dari itu, tutup market. Harga searah: SL tetap.")
        if jw > 0 and isi_ts is not None:
            rows.append(f"⏳ <b>Batas waktu {jw:g} jam: {_jam_wib(isi_ts + jw * JAM)}</b>. Kalau sampai saat itu belum kena {tp_nm}, "
                        f"robot menyuruh tutup market. Sudah kena, posisi aman dan tidak makan slot.")
        elif jw > 0:
            rows.append(f"⏳ <b>Batas waktu {jw:g} jam sejak order terisi</b>. Belum kena {tp_nm} dalam waktu itu, "
                        f"robot menyuruh tutup market.")
        if st0 and st0.get("rem"):
            rows.insert(1, f"⛔ <b>{st0['alasan']}</b>. Trade tetap dicatat, tapi aturan uji menyarankan tidak entry dulu.")
        elif st0 and MD.cek_arah(st0, arah):
            rows.insert(1, f"⛔ <b>{MD.cek_arah(st0, arah)}</b>. Trade tetap dicatat, tapi aturan uji menyarankan tidak entry dulu.")
    except Exception as ex:
        print("[WARN] batas waktu entry", ex)
    if isi_ts is not None and not baru_isi:
        rows.append("Candle sejak jam terisi ikut dicek. Kalau TP atau SL sudah kena di rentang itu, kabarnya menyusul dalam 1 menit. "
                    "Kalau masih jalan dan ada posisi lama di koin dan arah yang sama, keduanya digabung otomatis.")
    rows.append("Robot memantau tiap menit dan mengabari saat terisi, TP, SL, batas waktu, atau ada kasus besar. "
                f"Ubah SL atau TP: /modify {kd} sl HARGA tp1 HARGA. Keluar lebih awal: /tutup {kd} HARGA")
    return "\n".join(rows)


# ---------------- /tutup /batal ----------------
def _parse_tutup(args):
    """KOIN [long|short] [30%] [harga] dengan urutan bebas, contoh /tp 25% 1000BONK 0.002959 atau /tp 1000BONK 25% 0.002959.
    Tanpa KOIN: posisi terbuka kamu satu-satunya, atau yang harganya cocok dengan harga yang ditulis.
    Angka tanpa % dibaca persen bila <= 100 dan jauh dari harga sekarang. Return (sym atau None, pct, harga, arah, koin terbuka)."""
    koin, lain = None, []
    for a in args:
        bukan_koin = a in ("LONG", "SHORT") or a.endswith("%") or _angka(a) is not None
        if koin is None and not bukan_koin:
            koin = a
        else:
            lain.append(a)
    pilihan = []
    if koin:
        sym = koin if koin.endswith("USDT") else koin + "USDT"
    else:
        sym = None
        pilihan = sorted({v["sym"] for v in _load()["open"].values() if v["status"] in ("TERISI", "TP1")})
        angka = [_angka(a) for a in lain if not a.endswith("%") and _angka(a) is not None]
        if len(pilihan) == 1:
            sym = pilihan[0]
        elif angka and pilihan:
            hl = {s_: harga_live(s_) or 0 for s_ in pilihan}
            cocok = [s_ for s_, p_ in hl.items() if p_ and abs(angka[0] - p_) / p_ <= 0.3]
            if len(cocok) == 1:
                sym = cocok[0]
    pct, harga, arah = 100.0, None, None
    px = None
    for a in lain:
        if a in ("LONG", "SHORT"):
            arah = a
        elif a.endswith("%") and _angka(a[:-1]) is not None:
            pct = _angka(a[:-1])
        elif _angka(a) is not None:
            x = _angka(a)
            if px is None:
                px = (harga_live(sym) if sym else 0) or 0
            if x <= 100 and (not px or abs(x - px) / px > 0.3):
                pct = x
            else:
                harga = x
    return sym, max(0.0, min(100.0, pct)), harga, arah, pilihan


def tutup(args, label="TUTUP"):
    """/tp KOIN [30%] [harga], /sl KOIN [50%] [harga], /tutup KOIN [harga]. Tanpa harga = harga sekarang."""
    if not args:
        return "Format: /tp 1000BONK 25% 0.002959 (koin, persen, harga). Urutan bebas. Tanpa harga = harga sekarang"
    sym, pct, harga, arah, pilihan = _parse_tutup(args)
    if not sym:
        return ("Koin tidak ketemu. Tulis nama koinnya, contoh /tp 1000BONK 25% 0.002959"
                + (f"\nPosisi kamu: {', '.join(s_.replace('USDT', '') for s_ in pilihan)}" if pilihan else ""))
    kd0 = sym.replace("USDT", "")
    live = harga_live(sym)
    px = harga or live
    if not px:
        return f"Harga {sym} tidak bisa diambil. Cek nama koinnya, contoh /tp {kd0} 25% 1.050"
    if harga and live and abs(harga - live) / live > 0.3:
        return (f"Harga {harga:g} terlalu jauh dari harga sekarang {live:g}. Kalau maksudnya persen, "
                f"tulis dengan tanda %, contoh /sl {kd0} 100%")
    now = int(time.time() * 1000)

    def f(d):
        rows = []
        for k in [k for k, v in d["open"].items() if v["sym"] == sym and (arah is None or v["arah"] == arah)]:
            it = d["open"][k]
            t = it["tick"]
            if it["status"] in ("TERISI", "TP1") and abs(_r_at(it, px)) > 15:
                rows.append(f"{sym} {it['arah']}: hasil {_r_at(it, px):+.1f}R tidak masuk akal, perintah dibatalkan. "
                            f"Cek lagi harganya.")
                continue
            if it["status"] == "MENUNGGU":
                if pct >= 100:
                    it = d["open"].pop(k)
                    it.update(status="BATAL", why="batal manual", result_r=0.0, closed_ts=now)
                    d["closed"].append(it)
                    rows.append(f"{sym} {it['arah']} belum terisi, order dibatalkan (tidak dihitung)")
                else:
                    rows.append(f"{sym} {it['arah']} belum terisi, tidak ada posisi yang bisa ditutup sebagian")
                continue
            r = _tutup_bagian(it, pct / 100, px, awal=True)
            if it["sisa"] <= 0.001:
                it = d["open"].pop(k)
                it.update(status="SELESAI", why="TUTUP", result_r=round(_real(it), 3), exit=px, closed_ts=now)
                d["closed"].append(it)
                pu = __import__("qse_modal").pnl_usdt(it)
                rows.append(f"{sym} {it['arah']} ditutup penuh di {fp(px, t)}\nHasil bagian ini {r:+.2f}R | total trade {it['result_r']:+.2f}R"
                            + (f" = <b>{pu:+.2f} USDT</b>" if pu is not None else ""))
            else:
                _MD = __import__("qse_modal")
                pu_b, pu_t = _MD.pnl_usdt(it, r), _MD.pnl_usdt(it, _real(it))
                rows.append(f"{sym} {it['arah']} {label} {pct:g}% dari posisi awal di {fp(px, t)}\nHasil bagian ini {r:+.2f}R"
                            + (f" = <b>{pu_b:+.2f} USDT</b>" if pu_b is not None else "")
                            + f" | sisa posisi {it['sisa'] * 100:.0f}% | sudah direalisasi {_real(it):+.2f}R"
                            + (f" = <b>{pu_t:+.2f} USDT</b>" if pu_t is not None else "")
                            + (f"\n💵 Entry yang masih jalan <b>{float(it['usdt']) * it['sisa']:,.2f} USDT</b> (awal {float(it['usdt']):,.2f}). "
                               f"Tidak cocok dengan Bybit? /modify {kd0} usdt ANGKA (isi nilai posisi yang tersisa)" if it.get("usdt") else ""))
                if r > 0 and it["status"] == "TERISI" and not it.get("tps_ts"):
                    # ambil profit sebagian manual = TP sebagian: TP 20% otomatis tidak dicatat lagi, SL ke entry
                    it["tps_ts"] = now
                    L_ = it["arah"] == "LONG"
                    rugi_sisi = (it["sl"] < it["entry"]) if L_ else (it["sl"] > it["entry"])
                    if rugi_sisi and not it.get("sl_manual"):
                        it["sl"] = it["entry"]
                        it["sl_kabar"] = it["entry"]
                        rows.append(f"👉 <b>Sekarang pindahkan SL ke entry {fp(it['entry'], t)}</b>\n"
                                    f"Bybit: posisi {kd0}, TP/SL, Entire Position, SL Trigger Price {fp(it['entry'], t)}, Confirm.\n"
                                    "Dicatat sebagai TP sebagian, jadi TP 20% otomatis tidak dicatat lagi. "
                                    "✅ <b>Posisi aman</b>: tidak makan slot berisiko dan bebas batas waktu.")
                    elif rugi_sisi:
                        rows.append(f"👉 <b>Supaya aman, pindahkan SL ke entry {fp(it['entry'], t)}</b> di Bybit, "
                                    f"lalu /modify {kd0} sl entry")
        if rows:
            try:
                rows += _jeda_pesan(d, now)          # tutup manual yang membuat 3 rugi beruntun: jeda entry 24 jam
            except Exception as ex:
                print("[WARN] jeda tutup", ex)
        return rows
    rows = ubah(f)
    return "\n\n".join(rows) if rows else f"Tidak ada trade kamu yang terbuka di {sym}" + (f" {arah}." if arah else ".")


def serok(args):
    """/serok KOIN long|short [harga] [lot 0.5]: tambah posisi di harga lebih baik dari entry.
    Lot tambahan dibatasi supaya total rugi kalau kena SL maksimal 1,5R dari risiko awal."""
    if len(args) < 2:
        return "Format: /serok PENDLE short 2.60 atau /serok PENDLE short (harga sekarang)"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    arah = next((a for a in args[1:] if a in ("LONG", "SHORT")), None)
    kunci_lv = ("SL", "TP", "TP1", "TP2", "TRAILING", "TRAIL")
    angka = [_angka(a) for j, a in enumerate(args[1:], 1) if a not in ("LONG", "SHORT", "LOT") and _angka(a) is not None
             and args[j - 1] not in kunci_lv and not a.endswith("%")]
    lot_minta = None
    if "LOT" in args:
        i = args.index("LOT")
        lot_minta = _angka(args[i + 1]) if i + 1 < len(args) else None
        angka = [x for x in angka if x != lot_minta]
    px = angka[0] if angka else harga_live(sym)
    if not px:
        return "Harga tidak bisa diambil, tulis harganya."

    def f(d):
        it = next((v for v in d["open"].values() if v["sym"] == sym and v["status"] in ("TERISI", "TP1")
                   and (arah is None or v["arah"] == arah)), None)
        if not it:
            return f"Tidak ada posisi jalan {sym}" + (f" {arah}" if arah else "") + "."
        L = it["arah"] == "LONG"
        t = it["tick"]
        if (L and px >= it["entry"]) or ((not L) and px <= it["entry"]):
            return f"Serok hanya di harga lebih baik dari entry {fp(it['entry'], t)}."
        sl = it["entry"] if it["status"] == "TP1" and not it.get("sl_manual") else it["sl"]
        if (L and px <= sl) or ((not L) and px >= sl):
            return "Harga serok sudah melewati SL. Tutup posisi dulu, jangan serok."
        it["risk0"], it["sisa"], it["real"] = _risk0(it), _sisa(it), _real(it)
        rugi_sl = it["real"] + it["sisa"] * _r_at(it, sl)
        r_add = ((sl - px) if L else (px - sl)) / it["risk0"]
        maks = (1.5 + rugi_sl) / -r_add if r_add < 0 else 0
        if maks <= 0.01:
            return f"Tidak bisa serok: rugi kalau kena SL sudah {rugi_sl:+.2f}R, batasnya -1.5R."
        x = min(lot_minta, maks) if lot_minta else maks
        e_baru = (it["sisa"] * it["entry"] + x * px) / (it["sisa"] + x)
        it.setdefault("serok", []).append(dict(harga=px, lot=x, ts=int(time.time() * 1000)))
        it["entry"], it["sisa"] = e_baru, it["sisa"] + x
        rugi_baru = it["real"] + it["sisa"] * _r_at(it, sl)
        return (f"{sym} {it['arah']} serok di {fp(px, t)}, tambah {x:.2f}x lot awal"
                + (f" (dibatasi dari {lot_minta:g}x)" if lot_minta and lot_minta > maks else "") +
                f"\nEntry rata-rata baru {fp(e_baru, t)} | ukuran sekarang {it['sisa']:.2f}x lot awal"
                f"\nKalau kena SL {fp(sl, t)}: {rugi_baru:+.2f}R. TP tetap, cek lagi dengan /status")
    return ubah(f)


def tambah(args):
    """QC 101 /tambah KOIN [long|short] USDT [harga]: tambah posisi jalan seperti di Bybit (serok di harga lebih jelek juga boleh).
    Entry baru = rata-rata tertimbang jumlah koin (sama dengan Avg Entry Bybit). Ukuran dalam lot awal naik sebanding jumlah koin,
    jadi R dan PNL USDT tetap konsisten. SL dan TP tidak berubah."""
    if not args:
        return "Format: /tambah HYPE SHORT 100 (USDT tambahan di harga sekarang) atau /tambah HYPE SHORT 100 68.95"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    arah = next((a for a in args[1:] if a in ("LONG", "SHORT")), None)
    angka = [_angka(a.replace("$", "")) for a in args[1:] if a not in ("LONG", "SHORT", "USDT", "MARKET", "$")
             and _angka(a.replace("$", "")) is not None]
    if not angka or angka[0] <= 0:
        return f"Ketik jumlah USDT tambahan, contoh /tambah {sym.replace('USDT', '')} {arah or 'SHORT'} 100"
    uadd = angka[0]
    px = angka[1] if len(angka) > 1 else harga_live(sym)
    if not px:
        return "Harga tidak bisa diambil, tulis harganya: /tambah KOIN ARAH USDT HARGA"

    def f(d):
        it = next((v for v in d["open"].values() if v["sym"] == sym and v["status"] in ("TERISI", "TP1")
                   and (arah is None or v["arah"] == arah)), None)
        if not it:
            return f"Tidak ada posisi jalan {sym}" + (f" {arah}" if arah else "") + ". Untuk posisi baru pakai 📝 Entry."
        if not it.get("usdt"):
            kd = sym.replace("USDT", "")
            return (f"Isi dulu besar posisi {sym} {it['arah']} yang lama: /modify {kd} {it['arah']} USDT ANGKA "
                    "(nilai entry yang masih jalan), lalu ulangi /tambah.")
        L = it["arah"] == "LONG"
        t = it["tick"]
        sl = it["entry"] if it["status"] == "TP1" and not it.get("sl_manual") else it["sl"]
        if (L and px <= sl) or ((not L) and px >= sl):
            return "Harga tambah sudah melewati SL. Tutup posisi dulu, jangan tambah."
        it["risk0"], it["sisa"], it["real"] = _risk0(it), _sisa(it), _real(it)
        n0 = float(it["usdt"]) * it["sisa"]
        c0 = n0 / it["entry"]
        cadd = uadd / px
        x = cadd / (c0 / it["sisa"])
        e_lama = it["entry"]
        it["entry"] = (n0 + uadd) / (c0 + cadd)
        it["sisa"] = it["sisa"] + x
        it["usdt"] = (n0 + uadd) / it["sisa"]
        if it.get("puncak"):
            it["puncak"] = float(it["puncak"]) + x
        it.setdefault("serok", []).append(dict(harga=px, lot=round(x, 4), usdt=uadd, ts=int(time.time() * 1000)))
        rugi = it["real"] + it["sisa"] * _r_at(it, sl)
        try:
            import qse_modal as MD
            k = MD.usdt_per_r(it)
            rugi_u = f" ({rugi * k:+.2f} USDT)" if k else ""
        except Exception:
            rugi_u = ""
        return (f"➕ <b>{sym} {it['arah']} ditambah {uadd:,.2f} USDT</b> di {fp(px, t)}\n"
                f"Entry rata-rata {fp(e_lama, t)} jadi <b>{fp(it['entry'], t)}</b> (samakan dengan Avg Entry di Bybit)\n"
                f"Nilai entry sekarang {n0 + uadd:,.2f} USDT, {c0 + cadd:,.4g} koin\n"
                f"SL {fp(sl, t)} | TP1 {fp(it['tp1'], t)} | TP2 {fp(it['tp2'], t)} tetap\n"
                f"Kalau kena SL: total {rugi:+.2f}R{rugi_u}")
    return ubah(f)


def buang_salah(args):
    """QC 101 /salah KOIN LONG|SHORT: buang posisi jalan yang salah catat (misal salah tekan arah). Tidak masuk riwayat dan rapor."""
    if len(args) < 2 or not any(a in ("LONG", "SHORT") for a in args[1:]):
        return "Format: /salah HYPE LONG (buang catatan posisi jalan yang salah, tidak dihitung di rapor)"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    arah = next(a for a in args[1:] if a in ("LONG", "SHORT"))

    def f(d):
        ks = [k for k, v in d["open"].items() if v["sym"] == sym and v["arah"] == arah]
        if not ks:
            return f"Tidak ada catatan {sym} {arah} yang jalan."
        for k in ks:
            d["open"].pop(k)
        return f"🗑️ Catatan {sym} {arah} dibuang ({len(ks)} posisi). Tidak masuk riwayat dan rapor. Posisi di Bybit tidak tersentuh."
    return ubah(f)


def hapus(args):
    """/hapus KOIN [long|short]: buang catatan trade selesai terakhir di koin itu (untuk data yang salah)."""
    if not args:
        return "Format: /hapus PENDLE atau /hapus PENDLE short"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    arah = next((a for a in args[1:] if a in ("LONG", "SHORT")), None)

    def f(d):
        # trade yang masih terbuka (salah entry) dihapus dulu, tanpa masuk ke catatan hasil
        for k in [k for k, v in d["open"].items() if v["sym"] == sym and (arah is None or v["arah"] == arah)]:
            it = d["open"].pop(k)
            return dict(buka=True, arah=it["arah"], status=it.get("status", "-"))
        for i in range(len(d["closed"]) - 1, -1, -1):
            c = d["closed"][i]
            if c["sym"] == sym and (arah is None or c["arah"] == arah):
                return d["closed"].pop(i)
        return None
    c = ubah(f)
    if not c:
        return f"Tidak ada trade terbuka atau catatan selesai di {sym}" + (f" {arah}." if arah else ".")
    if c.get("buka"):
        return (f"Trade terbuka dihapus: {sym} {c['arah']} ({c['status']}). "
                f"Tidak masuk catatan hasil, WR dan evaluasi tidak berubah.")
    return (f"Catatan dihapus: {sym} {c['arah']} | {c.get('why', '-')} {c.get('result_r', 0):+.2f}R. "
            f"WR dan evaluasi sudah dihitung ulang tanpa trade ini.")


def ubah_level(args):
    """/ubah KOIN sl 0.99 tp1 1.05 tp2 1.08, atau /ubah KOIN sl entry untuk geser SL ke titik impas."""
    if not args:
        return "Format: /modify AUSDT sl 0.99 tp1 1.05 tp2 1.08 atau /modify AUSDT sl entry"
    sym = args[0] if args[0].endswith("USDT") else args[0] + "USDT"
    arah_f = next((a for a in args[1:] if a in ("LONG", "SHORT")), None)
    args = [a for a in args if a not in ("LONG", "SHORT")]
    baru, i = {}, 1
    while i < len(args) - 1:
        k, v = args[i], args[i + 1]
        if k in ("SL", "TP", "TP1", "TP2"):
            key = {"TP": "tp1"}.get(k, k.lower())
            baru[key] = "ENTRY" if v in ("ENTRY", "BE") else _angka(v)
            i += 2
        elif k in ("USDT", "UANG", "MARGIN", "LEV", "LEVERAGE"):
            baru["lev" if k.startswith("LEV") else "usdt"] = _angka(v.rstrip("X").replace("$", ""))
            i += 2
        elif k in ("ENTRY", "MASUK", "HARGA"):          # QC 104 koreksi harga entry yang salah ketik
            baru["entry"] = _angka(v)
            i += 2
        else:
            i += 1
    if not baru or any(v is None for v in baru.values()):
        return "Format: /modify AUSDT sl 0.99 tp1 1.05 tp2 1.08, /modify AUSDT sl entry, atau /modify AUSDT entry 1.02"

    def f(d):
        rows = []
        for it in [v for v in d["open"].values() if v["sym"] == sym and (arah_f is None or v["arah"] == arah_f)]:
            it["risk0"] = _risk0(it)
            it["sisa"], it["real"] = _sisa(it), _real(it)
            L = it["arah"] == "LONG"
            if "entry" in baru:          # QC 104: harga entry salah ketik. SL, TP, dan nilai USDT tetap, R dihitung ulang dari entry baru.
                e_baru, e_lama = baru["entry"], it["entry"]
                sl_asli = it.get("sl0", it["sl"])
                if (L and not (sl_asli < e_baru < it["tp2"])) or ((not L) and not (it["tp2"] < e_baru < sl_asli)):
                    rows.append(f"{sym} {it['arah']}: entry {fp(e_baru, it['tick'])} harus di antara SL {fp(sl_asli, it['tick'])} "
                                f"dan TP2 {fp(it['tp2'], it['tick'])}. Cek lagi angkanya.")
                    continue
                if abs(it["sisa"] - 1) < 0.005 and abs(it["real"]) < 1e-9:
                    it["risk0"] = max(abs(e_baru - sl_asli), 1e-12)          # belum ada TP/serok: 1R = jarak entry baru ke SL
                it["entry_lama"] = e_lama
                it["entry"] = e_baru
                rows.append(f"✏️ {sym} {it['arah']}: entry dikoreksi {fp(e_lama, it['tick'])} jadi <b>{fp(e_baru, it['tick'])}</b>. "
                            "SL, TP, dan nilai USDT tetap. PNL dan R di Status dihitung dari entry baru.")
            for k, v in baru.items():
                if k == "entry":
                    continue
                if k == "usdt":          # QC 80 koreksi modal: angka yang diketik = nilai posisi yang masih jalan sekarang
                    it["usdt_lama"] = it.get("usdt")
                    it[k] = v / it["sisa"] if it["status"] in ("TERISI", "TP1") and it["sisa"] > 0.001 else v
                    continue
                if k == "lev":
                    it[k] = v
                    continue
                val = it["entry"] if v == "ENTRY" else v
                if k == "sl" and it["status"] == "MENUNGGU" and ((L and val >= it["entry"]) or ((not L) and val <= it["entry"])):
                    rows.append(f"{sym}: SL harus di bawah entry untuk LONG dan di atas entry untuk SHORT")
                    continue
                if k == "sl" and it["status"] in ("TERISI", "TP1") and v != "ENTRY":          # QC 102: SL salah sisi = langsung kena
                    _px = harga_live(sym) or 0
                    if _px and ((L and val >= _px) or ((not L) and val <= _px)):
                        rows.append(f"{sym} {it['arah']}: SL {fp(val, it['tick'])} sudah dilewati harga sekarang {fp(_px, it['tick'])}. "
                                    f"Cek lagi angkanya, SL {'LONG di bawah' if L else 'SHORT di atas'} harga.")
                        continue
                if k in ("tp1", "tp2") and ((L and val <= it["entry"]) or ((not L) and val >= it["entry"])):
                    rows.append(f"{sym} {it['arah']}: {k.upper()} {fp(val, it['tick'])} harus {'di atas' if L else 'di bawah'} entry "
                                f"{fp(it['entry'], it['tick'])}.")
                    continue
                it[k] = val
                if k == "sl":
                    it["sl_manual"] = True
                    if it["status"] == "MENUNGGU":
                        it["risk0"] = abs(it["entry"] - val)
            t = it["tick"]
            sl_now = it["entry"] if it["status"] == "TP1" and not it.get("sl_manual") else it["sl"]
            if "usdt" in baru or "lev" in baru:
                rows.append(f"{sym} {it['arah']}: " + teks_ukuran(dict(usdt=it.get("usdt"), lev=it.get("lev"), kelas=it.get("kelas")),
                                                                    it["entry"], it.get("sl0", it["sl"]), sym))
                if "usdt" in baru and abs(it["sisa"] - 1) > 0.005 and it["status"] in ("TERISI", "TP1"):
                    rows.append(f"✏️ Koreksi modal: entry yang masih jalan {float(it['usdt']) * it['sisa']:,.2f} USDT "
                                f"(sisa {it['sisa'] * 100:.0f}% posisi), entry awal dihitung ulang {float(it['usdt']):,.2f} USDT. "
                                "PNL USDT di Status ikut angka ini.")
                if not any(k in baru for k in ("sl", "tp1", "tp2", "entry")):
                    continue
            rows.append(f"{sym} {it['arah']} diperbarui\nSL {fp(it['sl'], t)} | TP1 {fp(it['tp1'], t)} | TP2 {fp(it['tp2'], t)}\n"
                        f"Kalau kena SL: total {_hasil_di(it, sl_now, 'SL'):+.2f}R"
                        + (f" | TP1: total {_hasil_di(it, it['tp1'], 'TP1'):+.2f}R" if it["status"] != "TP1" else "")
                        + f" | TP2: total {_hasil_di(it, it['tp2'], 'TP2'):+.2f}R")
        return rows
    rows = ubah(f)
    return "\n\n".join(rows) if rows else f"Tidak ada trade kamu yang terbuka di {sym}."


def batal(sym):
    def f(d):
        n = 0
        for k in [k for k, v in d["open"].items() if v["sym"] == sym and v["status"] == "MENUNGGU"]:
            it = d["open"].pop(k)
            it.update(status="BATAL", why="batal manual", result_r=0.0, closed_ts=int(time.time() * 1000))
            d["closed"].append(it)
            n += 1
        jalan = sum(1 for v in d["open"].values() if v["sym"] == sym)
        return n, jalan
    return ubah(f)


# ---------------- model posisi: sisa ukuran dan hasil yang sudah direalisasi ----------------
def _risk0(it):
    return it.get("risk0") or max(abs(it["entry"] - it["sl"]), 1e-12)


def _sisa(it):
    if "sisa" in it:
        return it["sisa"]
    return 0.5 if it["status"] == "TP1" else 1.0


def _real(it):
    if "real" in it:
        return it["real"]
    return 0.5 * abs(it["tp1"] - it["entry"]) / _risk0(it) if it["status"] == "TP1" else 0.0


def _r_at(it, px):
    return ((px - it["entry"]) if it["arah"] == "LONG" else (it["entry"] - px)) / _risk0(it)


# ---------------- batas waktu dan posisi aman (27 Okt 2026, uji di qse_modal dan riset/porto/pf_waktu3.py) ----------------
def _be(it):
    """QC 61: level R SL ke entry (tanpa TP 20%, tanpa jam ke-12 dan batas waktu) untuk posisi yang ikut jalur seperti EMA Cross."""
    try:
        import qse_strat as ST
        return ST.be_r(it.get("ikut")) if it.get("ikut") else None
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:2352", _ex)
        return None


def sudah_aman(it):
    """Posisi jalan yang sudah kena TP sebagian 20% atau TP1, atau SL-nya sudah di entry atau di sisi untung.
    Posisi seperti ini bebas batas waktu."""
    if it.get("status") not in ("TERISI", "TP1"):
        return False
    if it.get("tps_ts") or it["status"] == "TP1":
        return True
    return (it["sl"] >= it["entry"]) if it["arah"] == "LONG" else (it["sl"] <= it["entry"])


def _waktu_jam():
    import qse_modal as MD
    return MD.WAKTU_JAM


def batas_waktu(it):
    """Waktu (ms) batas posisi jalan = jam terisi + 30 jam (qse_modal.WAKTU_JAM). None kalau belum terisi."""
    if it.get("status") not in ("TERISI", "TP1") or _be(it):
        return None
    jw = _waktu_jam()
    t0 = it.get("fill_ts") or it.get("created_ts")
    return int(t0 + jw * JAM) if (jw > 0 and t0) else None


def teks_waktu_habis(it, px, now, ulang=False):
    """Pesan tebal TUTUP karena batas waktu, atau pengingatnya (ulang=True)."""
    t = it.get("tick") or 1e-8
    kd = it["sym"].replace("USDT", "")
    t0 = it.get("fill_ts") or it.get("created_ts") or now
    jam = (now - t0) / JAM
    jw = _waktu_jam()
    hasil = ""
    if px:
        r = _real(it) + _sisa(it) * _r_at(it, px)
        hasil = f"\nHarga sekarang {fp(px, t)}, hasil kira-kira {r:+.2f}R{_pmodal(r)}"
    if it.get("ikut"):
        import qse_strat as ST
        tps = ST.tp_sebagian(it["entry"], it["entry"] - (1 if it["arah"] == "LONG" else -1) * _risk0(it), it["arah"])
        belum = f"belum kena TP 20% di {fp(tps, t)}"
    else:
        belum = "belum kena TP1 dan SL masih di sisi rugi"
    if ulang:
        return (f"⏰ <b>PENGINGAT BATAS WAKTU  ·  {it['sym']} {it['arah']}</b>\n"
                f"↳ Masih terbuka, sudah {jam:.0f} jam sejak terisi dan {belum}.\n"
                f"👉 <b>Tutup MARKET di Bybit</b>, lalu catat: /tutup {kd}" + hasil +
                f"\nKalau sudah ditutup di Bybit, cukup catat /tutup {kd} HARGA")
    kenapa = ("Uji 2023-2026 aturan v150 (jam ke-12 dinamis, 30 jam, slot aman, jeda): NILAI 8+ total +298R lawan +270R aturan lama, "
              "drawdown 29R lawan 45R.")
    return (f"⏰ <b>BATAS WAKTU {jw:g} JAM  ·  {it['sym']} {it['arah']}</b>\n"
            f"↳ Terisi {_jam_wib(t0)}, sudah {jam:.0f} jam dan {belum}.\n"
            f"👉 <b>Tutup MARKET di Bybit sekarang</b>, lalu catat: /tutup {kd}" + hasil + f"\n{kenapa}")


# ---------------- aturan jam ke-8 dan jeda rugi beruntun (27 Okt 2026) ----------------
# Uji 2021-2026 sinyal live (riset/porto/pf_slpenuh2.py, pf_jeda.py, pf_final.py), satu orang 5 berisiko + 2 aman, batas 36 jam:
#   tanpa aturan ini              +393R PF 1.63 DD 34R  SL penuh 19.4%  SL penuh beruntun 10  kalah beruntun 15  rugi rata -0.73R
#   + jam ke-8 SL ke -0.5R        +390R PF 1.67 DD 27R  SL penuh  4.5%  SL penuh beruntun  8  kalah beruntun 13
#   + jeda 24 jam setelah 3 kalah +392R PF 1.75 DD 17R  SL penuh  4.3%  SL penuh beruntun  5  kalah beruntun 12  rugi rata -0.56R
# Kerugian beruntun terbesar -10.8R jadi -7.1R. Jam 8, 10, 12 dan level -0.4 sampai -0.6R hasilnya mirip (stabil). Jeda yang
# lanjut sendiri setelah 24 jam lebih stabil daripada menunggu sinyal robot menang. Jeda setelah 2 kalah merusak 2024-2026.
# Batas entry per candle dan batas searah memotong runtun tapi total turun 25-40%, tidak dipakai.
# v150 (29 Okt 2026, riset/upgrade/hasil_g13b.txt dan hasil_g13c.txt): jam pengecekan dipindah ke jam ke-12 dan dibuat dinamis:
# SL hanya digeser ke -0.5R kalau harga MELAWAN (di bawah entry untuk LONG). Harga searah tapi belum kena TP 20%: SL tetap.
# Uji 2023-2026 robot live (otak, rem harian, maks 4 searah): semua sinyal PF 1.22 -> 1.24, total +267R -> +287R, DD 41R -> 35R,
# NILAI 8+ PF 1.33 -> 1.37, +270R -> +298R, DD 45R -> 29R, WR naik 2 sampai 3 poin. Jam 10 dan 14 hasilnya mirip (stabil).
# Batas umur posisi belum aman 36 -> 30 jam. Umur 24 jam untuk SEMUA posisi diuji dan merusak: PF 1.07 dan total +104R.
JAM8, JAM8_R = 12, 0.5         # jam ke-12 belum kena TP 20%: rugi 0.5R atau lebih tutup, harga melawan SL naik ke -0.5R, searah SL tetap
JEDA_K, JEDA_JAM = 3, 24       # 3 rugi beruntun (urut waktu tutup): berhenti entry baru 24 jam, lalu hitungan mulai dari 0


def sl_jam8(it):
    """Harga SL -0.5R dari entry."""
    r0 = _risk0(it)
    return it["entry"] - JAM8_R * r0 if it["arah"] == "LONG" else it["entry"] + JAM8_R * r0


def waktu_jam8(it):
    """Waktu (ms) aturan jam ke-8 posisi jalan, atau None."""
    t0 = it.get("fill_ts") or it.get("created_ts")
    return int(t0 + JAM8 * JAM) if (t0 and it.get("status") in ("TERISI", "TP1") and not _be(it)) else None


def aturan_jam8(it, px, now):
    """Dicek tiap menit, sekali per posisi. Return (event, teks) atau None.
    Rugi 0.5R atau lebih: suruh tutup. Kalau belum: SL naik ke -0.5R (dicatat, dan diminta disamakan di Bybit)."""
    if it.get("status") != "TERISI" or sudah_aman(it) or "jam8" in it.get("alert", []):
        return None
    t8 = waktu_jam8(it)
    if not t8 or now < t8 or not px:
        return None
    it.setdefault("alert", []).append("jam8")
    bw = batas_waktu(it)
    if bw and now >= bw:
        return None                     # sudah lewat batas waktu: pesan BATAS WAKTU yang berlaku
    t = it.get("tick") or 1e-8
    kd = it["sym"].replace("USDT", "")
    L = it["arah"] == "LONG"
    tp_nm = "TP 20%" if it.get("ikut") else "TP1"
    r_now = _real(it) + _sisa(it) * _r_at(it, px)
    target = sl_jam8(it)
    gerak = (px - it["entry"]) / it["entry"] * 100 * (1 if L else -1)          # v150: persen gerak harga dari entry, tanpa R
    sl_pct = abs(target - it["entry"]) / it["entry"] * 100
    if _r_at(it, px) >= 0:
        return ("JAM8", f"✅ <b>JAM KE-{JAM8}  ·  {it['sym']} {it['arah']}  ·  SL TETAP</b>\n"
                        f"↳ Belum kena {tp_nm}, tapi harga searah ({gerak:+.1f}% dari entry, harga {fp(px, t)}). SL tidak digeser, "
                        f"biarkan posisi bernapas. Batas waktu tetap berlaku.\n"
                        "Uji 2023-2026: menggeser SL saat harga masih searah justru menyapu posisi yang akhirnya untung.")
    if _r_at(it, px) <= -JAM8_R:
        return ("JAM8", f"✂️ <b>TUTUP SEKARANG  ·  {it['sym']} {it['arah']}  ·  aturan jam ke-{JAM8}</b>\n"
                        f"↳ Sudah {JAM8} jam belum kena {tp_nm} dan harga melawan {gerak:+.1f}% dari entry{_pmodal(r_now)}, harga {fp(px, t)}.\n"
                        f"👉 <b>Tutup MARKET di Bybit sekarang</b>, lalu catat: /tutup {kd}\n"
                        "Uji 2021-2026: posisi seperti ini 72% berakhir kena SL penuh kalau ditahan.")
    if not ((target > it["sl"]) if L else (target < it["sl"])):
        return None                     # SL sudah lebih aman dari separuh jarak SL
    if it.get("sl_manual"):
        return ("JAM8", f"🛡 <b>GESER SL  ·  {it['sym']} {it['arah']}  ·  aturan jam ke-{JAM8}</b>\n"
                        f"↳ Sudah {JAM8} jam belum kena {tp_nm} dan harga melawan. SL kamu {fp(it['sl'], t)} (SL manual).\n"
                        f"👉 <b>Ubah SL di Bybit ke {fp(target, t)}</b> ({sl_pct:.1f}% dari entry), lalu /modify {kd} sl {fp(target, t)}")
    lama = it["sl"]
    it["sl"] = target
    it["sl_kabar"] = target
    return ("JAM8", f"🛡 <b>GESER SL  ·  {it['sym']} {it['arah']}  ·  aturan jam ke-{JAM8}</b>\n"
                    f"↳ Sudah {JAM8} jam belum kena {tp_nm} dan harga melawan ({gerak:+.1f}% dari entry, harga {fp(px, t)}).\n"
                    f"👉 <b>Ubah SL di Bybit ke {fp(target, t)}</b> (sebelumnya {fp(lama, t)}): TP/SL, Entire Position, "
                    f"SL Trigger Price. Kalau kena, rugi hanya {sl_pct:.1f}% dari entry{_pmodal(-0.5)}, separuh dari SL awal.\n"
                    "Uji 2023-2026: jam ke-12 dinamis menurunkan drawdown 45R ke 29R.")


def ukuran_entry(kv, uid=None):
    """Ukuran posisi yang dicatat saat /entry: USDT dan leverage yang diketik, atau bawaan profil Modal orang itu
    (entry utama, atau entry ringan kalau ditulis RINGAN). Return dict(usdt, lev, kelas)."""
    try:
        import qse_modal as MD
        p = MD.profil(uid) or {}
    except Exception:
        p = {}
    kelas = kv.get("KELAS") or "UTAMA"
    usdt = kv.get("USDT")
    if usdt is None and p.get("entry"):
        usdt = p["entry"] if kelas == "UTAMA" else (p.get("ringan") or p["entry"] * 2 / 3)
    lev = kv.get("LEV") or p.get("lev")
    return dict(usdt=float(usdt) if usdt else None, lev=float(lev) if lev else None, kelas=kelas)


def teks_ukuran(uk, entry, sl, sym=""):
    if not uk.get("usdt"):
        return ("💵 Ukuran belum dicatat. Tekan tombol 🟦 Utama atau 🟨 Ringan di bawah, atau isi profil di menu 💼 Modal "
                "(entry 150, lev 10) supaya PNL USDT di Status valid.")
    lev = uk.get("lev") or 1
    sl_pct = abs(entry - sl) / entry * 100 if entry else 0
    return (f"💵 <b>Ukuran dicatat: entry {uk['usdt']:,.0f} USDT, leverage {lev:g}x</b> ({'🟦 kelas utama' if uk.get('kelas', 'UTAMA') == 'UTAMA' else '🟨 kelas ringan'}). "
            f"Uang terpakai {uk['usdt'] / lev:,.2f} USDT, rugi kalau SL kena {uk['usdt'] * sl_pct / 100:,.2f} USDT. "
            "Status menampilkan PNL USDT dari angka ini. Salah? tekan tombol ukuran di bawah.")


def mode_ringan(closed):
    """QC 54: 3 SL beruntun (urut waktu tutup, hasil -0.5R atau lebih buruk) -> KELAS RINGAN dan SL ke entry di +0.3R sampai 1 TP.
    Uji aliran Abdul medali + GZH 2025-2026: tanpa aturan +319R DD 27.5R, aturan ini +342R DD 19.2R (jeda 24 jam lama +345R DD 18.7R)."""
    cl = sorted((c for c in closed if c.get("closed_ts") and c.get("result_r") is not None and c.get("status") != "BATAL"),
                key=lambda c: c["closed_ts"])
    n = 0
    for c in cl:
        r = float(c["result_r"])
        if r > 0.05:
            n = 0
        elif r <= -0.5:
            n += 1
    return dict(aktif=n >= 3, n=n)


def jeda_info(closed, now_ms=None):
    """Jeda entry per orang. 3 rugi beruntun (urut waktu tutup, hasil 0R atau kurang) -> berhenti entry baru 24 jam sejak
    rugi ketiga. Setelah jeda selesai hitungan mulai dari 0. Return dict(aktif, sampai ms, beruntun).
    v150 (9 Nov 2026, permintaan user): jeda rugi beruntun MATI supaya sinyal tidak tertahan. Nyalakan lagi dengan env QSE_JEDA=1."""
    if os.environ.get("QSE_JEDA", "0") != "1":
        return dict(aktif=False, sampai=None, beruntun=0, dihitung=[])
    now_ms = now_ms or int(time.time() * 1000)
    cl = sorted((c for c in closed if c.get("why") in ("SL", "BE", "TP2", "TUTUP") and c.get("closed_ts")),
                key=lambda c: c["closed_ts"])
    n, sampai, run = 0, None, []
    for c in cl:
        t = c["closed_ts"]
        if sampai is not None and t >= sampai:
            n, sampai, run = 0, None, []
        n = n + 1 if (c.get("result_r") or 0) <= 0 else 0
        run = (run + [c]) if n else []
        if sampai is None and n >= JEDA_K:
            sampai = int(t + JEDA_JAM * JAM)
    # trade yang dihitung (rugi beruntun terakhir), supaya penyebab jeda bisa dicek satu per satu
    dihitung = [dict(sym=c.get("sym", "?"), arah=c.get("arah", ""), why=c.get("why", ""), r=float(c.get("result_r") or 0),
                     ts=c["closed_ts"]) for c in run[-JEDA_K:]]
    if sampai is not None and now_ms >= sampai:
        return dict(aktif=False, sampai=sampai, beruntun=0, dihitung=[])
    return dict(aktif=sampai is not None, sampai=sampai, beruntun=n, dihitung=dihitung)


def teks_dihitung(jd):
    """'USELESSUSDT SHORT SL -0.50R (28/10 05:00 WIB), ...' untuk trade yang dihitung dalam rugi beruntun."""
    return ", ".join(f"{x['sym']} {x['arah']} {x['why']} {x['r']:+.2f}R ({_jam_wib(x['ts'])})" for x in jd.get("dihitung", []))


def pernah_dipakai(sym, arah, t_sinyal, uid=None):
    """Trade SATU orang di koin dan arah ini yang dibuka setelah sinyal terbit (t_sinyal detik) dan sudah keluar dengan
    hasil di bawah +0.3R (SL, tutup, atau BE). Dipakai supaya sinyal yang sudah kena SL kamu tidak tampil lagi sebagai
    'bisa diikuti' dan supaya tidak ada entry ulang di sinyal yang sama. Return dict(why, result_r, closed_ts) atau None.
    uid None = pengirim aktif. Catatan orang lain tidak ikut dihitung."""
    if not t_sinyal:
        return None
    try:
        d = _baca(_path_uid(uid)) if uid is not None else _load()
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:2566", _ex)
        return None
    batas = (float(t_sinyal) - 900) * 1000
    hasil = None
    for c in d.get("closed", []):
        if c.get("sym") != sym or c.get("arah") != arah or c.get("why") not in ("SL", "BE", "TUTUP", "TP2"):
            continue
        if (c.get("fill_ts") or c.get("created_ts") or 0) < batas or c.get("result_r") is None:
            continue
        if float(c["result_r"]) >= 0.3:
            continue
        if hasil is None or c.get("closed_ts", 0) > hasil["closed_ts"]:
            hasil = dict(why=c["why"], result_r=float(c["result_r"]), closed_ts=c.get("closed_ts", 0))
    return hasil


def baris_sudah_pakai(sym, arah, t_sinyal):
    """Per orang yang sudah memakai sinyal ini lalu keluar rugi atau impas. Untuk pesan grup, nama diambil dari catatan."""
    import html
    rows = []
    for u in daftar_pengguna():
        h = pernah_dipakai(sym, arah, t_sinyal, uid=u)
        if h:
            ket = {"SL": "kena SL", "BE": "keluar impas", "TUTUP": "kamu tutup", "TP2": "selesai"}.get(h["why"], h["why"])
            rows.append(f"⛔ <b>{html.escape(str(nama_pengguna(u)))}</b>: sinyal ini sudah kamu pakai, {ket} {h['result_r']:+.2f}R "
                        f"({_jam_wib(h['closed_ts'])}). Jangan entry ulang dari sinyal yang sama")
    return rows


def teks_jeda(jd):
    return (f"🚨 <b>REM DARURAT · JEDA ENTRY {JEDA_JAM} JAM</b>: {jd['beruntun']} trade terakhir rugi berturut-turut. "
            "Pasar sedang tidak normal untuk aturan robot.\n"
            + (f"Dihitung dari catatan kamu sendiri: {teks_dihitung(jd)}. Catatan orang lain tidak ikut dihitung.\n"
               if jd.get("dihitung") else "")
            + f"👉 <b>Jangan buka posisi baru sampai {_jam_wib(jd['sampai'])}</b>. Posisi yang masih jalan tetap ikut SL dan TP.\n"
            "Uji 2021-2026 (satu orang): jeda ini memangkas drawdown dari 27R ke 17R, total profit sama. Uji v150: "
            "tetap mengirim sinyal peluang tertinggi selama jeda justru menaikkan drawdown 29R ke 39R, jadi jeda penuh tetap dipakai. "
            "Kartu sinyal baru ditahan untuk kamu sampai jeda selesai.")


def _jeda_pesan(d, now):
    """Pesan jeda mulai dan jeda selesai, sekali per jeda. Menandai d."""
    jd = jeda_info(d.get("closed", []), now)
    if jd["aktif"] and d.get("jeda_kabar") != jd["sampai"]:
        d["jeda_kabar"] = jd["sampai"]
        return [teks_jeda(jd)]
    if (not jd["aktif"]) and d.get("jeda_kabar") and d.get("jeda_selesai") != d["jeda_kabar"] and now >= d["jeda_kabar"]:
        d["jeda_selesai"] = d["jeda_kabar"]
        return ["▶️ <b>JEDA SELESAI</b>: boleh entry sinyal baru lagi. Hitungan rugi beruntun mulai lagi dari 0."]
    return []


def _puncak(it):
    """Ukuran posisi terbesar yang pernah dipegang (1.0 = lot awal, lebih kalau ada gabungan). Dasar hitung persen TP manual."""
    return max(float(it.get("puncak") or 0.0), _sisa(it))


def _tutup_bagian(it, frac, px, awal=False):
    """Tutup sebagian posisi di harga px. Return R yang direalisasi dari bagian ini.
    awal=False: frac (0-1) dari SISA posisi (TP 20% robot, TP1 50%, tutup penuh).
    awal=True (QC 83, TP manual 25/50/75%): frac dari POSISI AWAL, sama dengan Bybit kalau kamu menutup jumlah yang sama tiap kali.
    Contoh entry 400 USDT: TP 25% dua kali = 100 + 100, sisa 200 (50%), bukan 225 (56%)."""
    sisa = _sisa(it)
    it["puncak"] = _puncak(it)
    frac = min(max(frac, 0.0), 1.0)
    bag = sisa if frac >= 0.999 else min(sisa, frac * it["puncak"]) if awal else sisa * frac
    r = bag * _r_at(it, px)
    it["real"] = _real(it) + r
    it["sisa"] = sisa - bag
    it["risk0"] = _risk0(it)
    return r


# ---------------- gabung posisi koin dan arah yang sama (seperti Bybit one-way) ----------------
def _gabung_ke(base, it):
    """Tambahkan posisi `it` ke `base`. Tiap trade dicatat 1R risiko, jadi jumlah koin `it` dalam satuan lot awal base
    = sisa_it x risk0_base / risk0_it. Entry jadi rata-rata tertimbang jumlah koin, R yang sudah direalisasi dijumlah.
    SL dan TP mengikuti base. Return tambahan ukuran (x lot awal base)."""
    rb, ri = _risk0(base), _risk0(it)
    x = _sisa(it) * rb / ri
    sb = _sisa(base)
    base["entry"] = (sb * base["entry"] + x * it["entry"]) / (sb + x)
    if base.get("puncak"):
        base["puncak"] = float(base["puncak"]) + x          # QC 83: dasar persen TP manual ikut membesar saat posisi digabung
    base["risk0"], base["real"], base["sisa"] = rb, _real(base) + _real(it), sb + x
    base["alert"] = sorted(set(base.get("alert", [])) | set(it.get("alert", [])))
    if not base.get("lev") and it.get("lev"):
        base["lev"] = it["lev"]
    base.setdefault("gabung", []).append(dict(no=it.get("no"), entry=it["entry"], lot=round(x, 4),
                                              ts=it.get("fill_ts") or it.get("created_ts"), jalur=it.get("jalur"),
                                              pola=it.get("pola"), skor=it.get("skor")))
    return x


def _gabung_semua(d, sym=None, arah=None, lv_user=None):
    """Satukan semua posisi TERISI dengan koin dan arah sama. Posisi tertua jadi induk.
    lv_user = {'SL','TP1','TP2'} dari /entry terbaru, dipasang ke posisi gabungan bila sisinya masuk akal.
    Return list dict(base, n, x, catatan)."""
    grup = {}
    for k, v in d["open"].items():
        if v["status"] != "TERISI" or (sym and v["sym"] != sym) or (arah and v["arah"] != arah):
            continue
        grup.setdefault((v["sym"], v["arah"]), []).append(k)
    out = []
    for keys in grup.values():
        if len(keys) < 2:
            continue
        keys.sort(key=lambda k: d["open"][k].get("no", 0))
        base = d["open"][keys[0]]
        x = sum(_gabung_ke(base, d["open"].pop(k)) for k in keys[1:])
        catatan = []
        L = base["arah"] == "LONG"
        e = base["entry"]
        for k, v in (lv_user or {}).items():
            kunci = k.lower()
            benar = (v < e) if (kunci == "sl") == L else (v > e)
            if benar:
                base[kunci] = v
            else:
                catatan.append(f"{k} {fp(v, base['tick'])} tidak dipakai karena salah sisi dari entry rata-rata")
        out.append(dict(base=base, n=len(keys), x=x, catatan=catatan))
    return out


def teks_gabung(g):
    """Satu blok pesan untuk posisi yang baru digabung."""
    b = g["base"]
    t = b["tick"]
    kd = b["sym"].replace("USDT", "")
    r_sl = _real(b) + _sisa(b) * _r_at(b, b["sl"])
    return (f"🔗 <b>{b['sym']} {b['arah']}: {g['n']} entry digabung jadi satu posisi</b>, sama seperti di Bybit.\n"
            f"Entry rata-rata {fp(b['entry'], t)} | ukuran {_sisa(b):.2f}x lot awal\n"
            f"SL {fp(b['sl'], t)} | TP1 {fp(b['tp1'], t)} | TP2 {fp(b['tp2'], t)}\n"
            f"Kalau kena SL: total {r_sl:+.2f}R"
            + ("".join(f"\n{c}" for c in g.get("catatan", [])))
            + f"\nGeser level: /modify {kd} sl HARGA tp1 HARGA tp2 HARGA")


# ---------------- pemantauan ----------------
def _jalan(it, rows, iv):
    """Proses candle (ts, high, low, close) untuk satu trade. Return daftar (event, teks)."""
    ev = []
    L = it["arah"] == "LONG"
    e = it["entry"]
    for ts, hi, lo, cl in rows:
        if ts <= it["last_ts"] - iv:
            continue
        it["last_ts"] = ts + iv
        if it["status"] == "MENUNGGU":
            stop = it.get("order") == "STOP"
            if not ((hi >= e if L else lo <= e) if stop else (lo <= e if L else hi >= e)):
                continue
            it["status"], it["fill_ts"] = "TERISI", ts
            it.setdefault("risk0", max(abs(e - it["sl"]), 1e-12))
            ev.append(("TERISI", "ORDER TERISI"))
        if it.get("ikut") and it["status"] == "TERISI":
            sl, tpj = it["sl"], it.get("tp_jalur")
            # QC 108: TP 20% sudah kena tapi SL di Bybit belum dikonfirmasi, harga menyentuh entry -> tanya sekali, status Bybit tidak diketahui
            if it.get("tps_ts") and not sl_dikonfirmasi(it) and not it.get("tanya_e") and ((lo <= e) if L else (hi >= e)):
                it["tanya_e"] = ts
                ev.append(("TANYA_E", teks_tanya_entry(it)))
            if it.get("tanya_e") and not it.get("tanya_jawab") and abs(sl - e) <= 1e-9 * abs(e):
                sl = _sl_awal(it)          # belum dijawab: jangan tutup diam-diam di entry, tunggu jawaban atau SL awal
            if (lo <= sl) if L else (hi >= sl):
                _tutup_bagian(it, 1.0, sl)
                res = _real(it)
                why = "SL" if res < 0 else ("BE" if abs(sl - e) <= 1e-9 * e or res < 0.2 else "TP2")
                it.update(status="SELESAI", why=why, result_r=round(res, 3), closed_ts=ts)
                ev.append((why, f"kena SL{' di entry (aman)' if why == 'BE' else ' berjalan' if res >= 0 else ''} di "
                                f"{fp(sl, it['tick'])}, selesai {res:+.2f}R"))
                return ev
            be_ = _be(it)
            if be_ and not it.get("tps_ts"):          # QC 61: SL ke entry di +0.4R, tanpa TP sebagian
                r0 = _risk0(it)
                lv = e + be_ * r0 if L else e - be_ * r0
                if (hi >= lv) if L else (lo <= lv):
                    it["tps_ts"] = it["be_ts"] = ts
                    rugi_sisi = (e > it["sl"]) if L else (e < it["sl"])
                    pindah = not it.get("sl_manual") and rugi_sisi
                    if pindah:
                        it["sl"] = e
                    it["sl_kabar"] = it["sl"]
                    tk, kd = it["tick"], it["sym"].replace("USDT", "")
                    ev.append(("TPS", f"🔒 <b>SL KE ENTRY  ·  {it['sym']} {it['arah']}</b>\n"
                               f"↳ Harga sampai {fp(lv, tk)} (untung +{be_:g}R). Tidak ada TP sebagian, posisi 100% tetap jalan.\n"
                               + (f"👉 <b>Ubah SL di Bybit ke entry {fp(e, tk)}</b>: TP/SL, Entire Position, SL Trigger Price {fp(e, tk)}, Confirm."
                                  if pindah else f"👉 SL kamu {fp(it['sl'], tk)}. Pindahkan ke entry {fp(e, tk)} lalu /modify {kd} sl entry."
                                  if rugi_sisi else f"SL sudah di {fp(it['sl'], tk)}, sudah aman.")
                               + "\nSisa ikut SL berjalan (pesan GESER SL). ✅ Posisi aman, tidak makan slot berisiko."))
            # TP sebagian 20% di +0.5R lalu SL ke entry (uji 2021-2026: win rate 73%, PF tetap)
            if not it.get("tps_ts"):
                import qse_strat as ST
                r0 = _risk0(it)
                tps = ST.tp_sebagian(e, e - (1 if L else -1) * r0, it["arah"])          # QC 127: LONG +1R
                if (hi >= tps) if L else (lo <= tps):
                    r = _tutup_bagian(it, ST.TPS_PORSI, tps)
                    it["tps_ts"] = ts
                    lgs = ST.tps_langsung_entry(it["arah"])          # QC 127: LONG TP di +1R, SL langsung entry
                    sn = e if lgs else ST.sl_napas(e, r0, it["arah"])          # QC 108: -0.25R dulu, entry di +1.0R
                    it["napas"] = ST.BUF_R > 0 and not lgs
                    if lgs and ST.BUF_R > 0:
                        it["lepas_ts"] = ts
                    rugi_sisi = (sn > it["sl"]) if L else (sn < it["sl"])          # SL masih lebih jauh dari target
                    pindah = not it.get("sl_manual") and rugi_sisi
                    if pindah:
                        it["sl"] = sn
                    it["sl_kabar"] = it["sl"]          # pesan GESER SL berikutnya dihitung dari SL ini
                    porsi = int(ST.TPS_PORSI * 100)
                    tk, kd = it["tick"], it["sym"].replace("USDT", "")
                    nm_sn = (f"{fp(sn, tk)} (-{ST.BUF_R:g}R, ruang napas)" if it["napas"] else f"entry {fp(e, tk)}")
                    langkah2 = (f"2. 👉 <b>Pindahkan SL ke {nm_sn}</b>: TP/SL, Entire Position, SL Trigger Price "
                                f"{fp(sn, tk)}, Confirm." if pindah else
                                f"2. 👉 <b>SL kamu masih {fp(it['sl'], tk)} (SL manual). Pindahkan ke {nm_sn}</b>: "
                                f"TP/SL, Entire Position, SL Trigger Price {fp(sn, tk)}, lalu /modify {kd} sl {fp(sn, tk)}."
                                if rugi_sisi else f"2. SL sudah di {fp(it['sl'], tk)}, sudah aman. Tidak perlu diubah.")
                    if it["napas"]:
                        langkah2 += (f"\n   Kenapa tidak langsung entry: 27% posisi yang sudah +0.5R menjilat entry dulu. Uji 2022-2026 SL -{ST.BUF_R:g}R "
                                     f"lalu entry di +{ST.BUF_LEPAS:g}R: total R naik di 4 periode (+135R, +125R, +89R, +44R). "
                                     f"Kalau kena, trade ini -0.10R. Robot mengabari saat untung +{ST.BUF_LEPAS:g}R ({fp(ST.lv_lepas(e, r0, it['arah']), tk)}) "
                                     f"untuk SL ke entry.")
                    sisa_tp = (f"ikut TP {fp(it['tp_jalur'], tk)}" if it.get("tp_jalur") else "ikut SL berjalan (pesan GESER SL)")
                    ev.append(("TPS", f"💰 <b>TP SEBAGIAN KENA  ·  {it['sym']} {it['arah']}</b>\n"
                               f"↳ Harga sampai {fp(tps, tk)} (untung {abs(tps - e) / e * 100:.2f}%). Robot sudah mencatat {porsi}% posisi ditutup. "
                               f"Tidak perlu /tp.\n"
                               f"<b>Lakukan di Bybit sekarang:</b>\n"
                               f"1. Order TP {porsi}% belum dipasang? Tutup {porsi}% sekarang: posisi {kd}, Close, Market, "
                               f"Quantity isi {porsi}% dari Qty (contoh Qty 49700, isi 9940), Confirm.\n"
                               f"{langkah2}\n"
                               f"3. Sisa {100 - porsi}% biarkan, {sisa_tp}."
                               + ("\n✅ <b>Posisi sekarang aman</b>: tidak makan slot berisiko dan bebas batas waktu"
                                  if (pindah or not rugi_sisi) else "")))
            if it.get("napas") and it.get("tps_ts") and not it.get("lepas_ts"):
                r0 = _risk0(it)
                import qse_strat as ST
                lp = ST.lv_lepas(e, r0, it["arah"])
                if (hi >= lp) if L else (lo <= lp):
                    it["lepas_ts"] = ts
                    tk, kd = it["tick"], it["sym"].replace("USDT", "")
                    rugi_e = (e > it["sl"]) if L else (e < it["sl"])
                    if rugi_e and not it.get("sl_manual"):
                        it["sl"] = e
                    it["sl_ok"] = False if rugi_e else it.get("sl_ok")
                    it["sl_kabar"] = it["sl"]
                    ev.append(("TPS", f"🔒 <b>SL KE ENTRY  ·  {it['sym']} {it['arah']}</b>\n"
                               f"↳ Untung sampai {fp(lp, tk)} (+{ST.BUF_LEPAS:g}R). Ruang napas selesai.\n"
                               + (f"👉 <b>Ubah SL di Bybit ke entry {fp(e, tk)}</b>: TP/SL, Entire Position, SL Trigger Price {fp(e, tk)}, Confirm. "
                                  f"Sesudah diubah, tekan tombol di bawah."
                                  if rugi_e else f"SL sudah di {fp(it['sl'], tk)}, tidak perlu diubah.")))
            tpb = it.get("tp_bybit")
            if tpb and tpb != tpj and abs(tpb - e) < abs(e) * 5 and ((hi >= tpb) if L else (lo <= tpb)):
                _tutup_bagian(it, 1.0, tpb)
                res = _real(it)
                it.update(status="SELESAI", why="TP2", result_r=round(res, 3), closed_ts=ts)
                ev.append(("TP2", f"KENA TP penuh kartu (order TP di Bybit) {fp(tpb, it['tick'])}, posisi selesai {res:+.2f}R, "
                                  "dipindah ke riwayat"))
                return ev
            if tpj and ((hi >= tpj) if L else (lo <= tpj)):
                _tutup_bagian(it, 1.0, tpj)
                res = _real(it)
                it.update(status="SELESAI", why="TP2", result_r=round(res, 3), closed_ts=ts)
                ev.append(("TP2", f"KENA TP jalur di {fp(tpj, it['tick'])}, tutup penuh, selesai {res:+.2f}R"))
                return ev
            continue
        if it["status"] in ("TERISI", "TP1"):
            sl, t1, t2 = it["sl"], it["tp1"], it["tp2"]
            if it["status"] == "TP1" and not it.get("sl_manual"):
                sl = e
            if (lo <= sl) if L else (hi >= sl):
                _tutup_bagian(it, 1.0, sl)
                res = _real(it)
                why = "SL" if res < 0 else "BE"
                it.update(status="SELESAI", why=why, result_r=round(res, 3), closed_ts=ts)
                ev.append((why, f"kena SL di {fp(sl, it['tick'])}, selesai {res:+.2f}R" if why == "SL" else
                           f"harga balik ke SL {fp(sl, it['tick'])} (sudah di titik aman), keluar dengan {res:+.2f}R"))
                return ev
            if it["status"] == "TERISI" and ((hi >= t1) if L else (lo <= t1)):
                r = _tutup_bagian(it, 0.5, t1)
                it["status"], it["tp1_ts"] = "TP1", ts
                ev.append(("TP1", f"KENA TP1, separuh ditutup {r:+.2f}R. " +
                           (f"SL kamu tetap di {fp(it['sl'], it['tick'])} (SL manual). <b>Supaya aman: /modify "
                            f"{it['sym'].replace('USDT', '')} sl entry</b>" if it.get("sl_manual")
                            else f"<b>Pindahkan SL di Bybit ke entry {fp(e, it['tick'])} sekarang</b>")))
            if it["status"] == "TP1" and ((hi >= t2) if L else (lo <= t2)):
                _tutup_bagian(it, 1.0, t2)
                res = _real(it)
                it.update(status="SELESAI", why="TP2", result_r=round(res, 3), closed_ts=ts)
                ev.append(("TP2", f"KENA TP2, selesai {res:+.2f}R"))
                return ev
    return ev


INGAT_SL_MENIT = (20, 60, 180)          # pengingat pindah SL setelah TP 20% kena: 20 menit, 1 jam, 3 jam. Berhenti setelah /slok


def tandai_robot(uid, lid):
    """QC 178: catatan ini dibuka auto entry. SL, TP, dan penutupan di Bybit dikerjakan robot, jadi tidak ada pengingat manual."""
    def f(d):
        it = d.get("open", {}).get(lid)
        if it:
            it["robot"] = True
            it["sl_ok"] = True
    lama = uid_aktif()
    pakai(str(uid))
    try:
        ubah(f)
    finally:
        pakai(lama)


def robot_ids():
    """QC 178: id catatan yang dipegang auto entry (juga posisi lama sebelum penanda robot ada)."""
    try:
        import qse_auto as AU
        return {str(ps.get("ledger")) for a in AU._baca().values() if isinstance(a, dict)
                for ps in (a.get("posisi") or {}).values() if ps.get("ledger")}
    except Exception as ex:
        __import__("config").diam("qse_saya.py:robot_ids", ex)
        return set()


def sl_dikonfirmasi(it):
    """True kalau SL di Bybit sudah di entry atau untung: kamu kirim /slok KOIN, atau /modify KOIN sl entry (SL manual
    di entry atau di sisi untung). QC 178: posisi robot selalu True (robot memindah SL di Bybit sendiri)."""
    if it.get("sl_ok") or it.get("robot"):
        return True
    if not it.get("sl_manual"):
        return False
    e, sl = it["entry"], it["sl"]
    if it.get("napas") and not it.get("lepas_ts"):          # QC 108: target sesudah TP 20% adalah -0.25R
        import qse_strat as ST
        e = ST.sl_napas(e, _risk0(it), it["arah"])
    return (sl <= e + (it.get("tick") or 1e-8) * 0.5) if it["arah"] == "SHORT" else (sl >= e - (it.get("tick") or 1e-8) * 0.5)


def teks_tanya_entry(it):
    """QC 108: harga menyentuh entry sesudah TP 20%, padahal SL di Bybit belum dikonfirmasi. Status Bybit ditanyakan."""
    tk, kd = it["tick"], it["sym"].replace("USDT", "")
    return (f"⚠️ <b>HARGA MENYENTUH ENTRY  ·  {it['sym']} {it['arah']}</b>\n"
            f"↳ Harga balik ke entry {fp(it['entry'], tk)} setelah TP 20%. Robot belum tahu SL di Bybit kamu di mana.\n"
            f"Apakah posisi di Bybit sudah tertutup impas (SL kamu di entry) atau masih jalan? Tekan salah satu tombol di bawah "
            f"supaya catatan robot sama dengan Bybit. Selama belum dijawab, robot tidak menutup posisi ini di entry.")


def sl_kena_entry(args):
    """/slkena KOIN: posisi di Bybit sudah tertutup impas di entry sesudah TP 20%. Robot menutup catatannya di entry."""
    if not args:
        return "Format: /slkena SOL. Artinya posisi SOL di Bybit sudah tertutup di entry."
    sym = args[0].upper() if args[0].upper().endswith("USDT") else args[0].upper() + "USDT"
    hasil = []

    def f(d):
        for k in list(d["open"].keys()):
            it = d["open"][k]
            if it["sym"] == sym and it.get("tps_ts") and it["status"] in ("TERISI", "TP1"):
                _tutup_bagian(it, 1.0, it["entry"])
                res = _real(it)
                it.update(status="SELESAI", why="BE", result_r=round(res, 3), closed_ts=int(time.time() * 1000), tanya_jawab="kena")
                d["closed"].append(d["open"].pop(k))
                hasil.append(res)
    ubah(f)
    return (f"🛑 {sym}: dicatat tertutup impas di entry, hasil {hasil[0]:+.2f}R (TP 20% tetap dihitung). Catatan robot sudah sama dengan Bybit."
            if hasil else f"Tidak ada posisi {sym} kamu yang TP 20%-nya sudah kena.")


def sl_masih_jalan(args):
    """/sljalan KOIN: posisi di Bybit masih jalan setelah harga menyentuh entry. SL dicatat seperti di Bybit (belum di entry)."""
    if not args:
        return "Format: /sljalan SOL. Artinya posisi SOL di Bybit masih jalan."
    sym = args[0].upper() if args[0].upper().endswith("USDT") else args[0].upper() + "USDT"
    hasil = []

    def f(d):
        import qse_strat as ST
        for it in d["open"].values():
            if it["sym"] == sym and it.get("tps_ts") and it["status"] in ("TERISI", "TP1"):
                it["tanya_jawab"] = "jalan"
                L = it["arah"] == "LONG"
                sn = ST.sl_napas(it["entry"], _risk0(it), it["arah"])
                if ((it["sl"] >= sn) if L else (it["sl"] <= sn)) and ST.BUF_R > 0:
                    it["sl"] = sn          # SL Bybit belum di entry: catat di level napas -0.25R, minta disamakan
                elif ST.BUF_R <= 0:
                    it["sl"] = _sl_awal(it)
                it["sl_kabar"] = it["sl"]
                hasil.append((it["sl"], it["tick"]))
    ubah(f)
    if not hasil:
        return f"Tidak ada posisi {sym} kamu yang TP 20%-nya sudah kena."
    sl, tk = hasil[0]
    return (f"▶️ {sym}: dicatat masih jalan. SL di catatan robot {fp(sl, tk)}. 👉 Samakan SL di Bybit ke {fp(sl, tk)} "
            f"(TP/SL, Entire Position, SL Trigger Price), lalu tekan ✅ atau kirim /slok {sym.replace('USDT', '')}.")


def perlu_ingat_sl(it):
    """TP 20% sudah kena, posisi masih jalan, tapi belum ada tanda SL di Bybit sudah dipindah ke entry."""
    return bool(it.get("tps_ts") and it["status"] in ("TERISI", "TP1") and not sl_dikonfirmasi(it))


def _ingat_sl(it, now):
    """Pengingat berulang (maks 3) supaya SL di Bybit benar-benar dipindah ke entry setelah TP 20% kena. Bybit tidak
    memindahkan SL sendiri. Lupa memindah mengubah hasil kalau harga balik: +0.1R jadi -0.7R."""
    if not perlu_ingat_sl(it):
        return None
    n = int(it.get("ingat_sl", 0))
    if n >= len(INGAT_SL_MENIT):
        return None
    ts = it.get("tps_ts") or now
    if not isinstance(ts, (int, float)) or ts <= 0:
        return None
    if now < ts + INGAT_SL_MENIT[n] * 60000:
        return None
    import qse_strat as ST
    it["ingat_sl"] = n + 1
    tk, kd = it["tick"], it["sym"].replace("USDT", "")
    e = it["entry"]
    rugi = ST.TPS_PORSI * ST.TPS_R - (1 - ST.TPS_PORSI)
    mnt = int((now - ts) / 60000)
    return (f"🔔 <b>PENGINGAT SL  ·  {it['sym']} {it['arah']}</b>  (ke-{n + 1} dari {len(INGAT_SL_MENIT)})\n"
            f"TP {int(ST.TPS_PORSI * 100)}% sudah kena {mnt} menit lalu. Bybit tidak memindah SL sendiri.\n"
            f"👉 <b>Pastikan SL di Bybit sudah di {fp(it['sl'], tk)}</b>: TP/SL, Entire Position, SL Trigger Price {fp(it['sl'], tk)}, Confirm.\n"
            f"Kalau lupa dan harga balik ke SL awal, sisa 80% posisi kena rugi penuh. Untung 20% tadi habis dan trade jadi rugi. "
            f"Sudah diubah? Kirim /slok {kd} supaya pengingat berhenti.")


def sl_napas_cmd(args):
    """/slnapas KOIN [ARAH]: SL ke -0.25R (ruang napas sesudah TP 20%, QC 108/115). SL ke entry nanti saat untung +1R."""
    import qse_strat as ST
    if not args:
        return "Format: /slnapas SOL LONG. SL dipindah ke -0.25R dari entry (ruang napas anti-sapu)."
    sym = args[0].upper() if args[0].upper().endswith("USDT") else args[0].upper() + "USDT"
    arah = args[1].upper() if len(args) > 1 and args[1].upper() in ("LONG", "SHORT") else None
    cocok = [v for v in _load()["open"].values() if v["sym"] == sym and v["status"] in ("TERISI", "TP1") and (arah is None or v["arah"] == arah)]
    if not cocok:
        return f"Tidak ada posisi {sym} kamu yang jalan."
    v = cocok[0]
    sn = ST.sl_napas(v["entry"], _risk0(v), v["arah"])
    hasil = ubah_level([sym.replace("USDT", ""), v["arah"], "SL", f"{sn:.10g}"])
    return (f"🫁 SL napas {sym} {v['arah']}: {fp(sn, v.get('tick'))} (-0.25R). Ubah juga di Bybit. SL ke entry saat untung +1R "
            f"({fp(ST.lv_lepas(v['entry'], _risk0(v), v['arah']), v.get('tick'))}).\n\n" + str(hasil))


def slok(args):
    """/slok KOIN: SL di Bybit sudah dipindah ke entry setelah TP 20% kena. Pengingat berhenti."""
    if not args:
        return "Format: /slok AUSDT. Artinya SL di Bybit sudah kamu pindah sesuai saran robot, pengingat berhenti."
    sym = args[0].upper() if args[0].upper().endswith("USDT") else args[0].upper() + "USDT"
    sl_ = []

    def f(d):
        n = 0
        for it in d["open"].values():
            if it["sym"] == sym and it.get("tps_ts"):
                it["sl_ok"] = True
                it.setdefault("tanya_jawab", "slok") if it.get("tanya_e") else None
                sl_.append((it["sl"], it["tick"]))
                n += 1
        return n
    n = ubah(f)
    return (f"✅ {sym}: dicatat SL di Bybit sudah di {fp(sl_[0][0], sl_[0][1])}. Pengingat berhenti." if n else
            f"Tidak ada posisi {sym} kamu yang TP 20%-nya sudah kena. Pengingat hanya jalan setelah TP 20% kena.")


@per_orang
def pantau():
    """Cek semua trade kamu dengan candle 1 menit. Aman dipanggil tiap menit. Return daftar pesan."""
    d0 = _load()
    if not d0["open"]:
        # tanpa posisi terbuka: hanya kabar jeda mulai atau selesai (file disimpan hanya kalau ada kabar baru)
        now0 = int(time.time() * 1000)
        if _jeda_pesan(dict(closed=d0.get("closed", []), jeda_kabar=d0.get("jeda_kabar"), jeda_selesai=d0.get("jeda_selesai")), now0):
            return ubah(lambda d: _jeda_pesan(d, now0))
        return []
    data = {}
    for sym in {v["sym"] for v in d0["open"].values()}:
        data[sym] = (_kline(sym, "1", 1000), _kline(sym, "60", 200))
    now = int(time.time() * 1000)

    peta_j = {}
    for v in d0["open"].values():
        if v["status"] == "TERISI" and (v.get("ikut") or str(v.get("jalur", "")) in JALUR_TERBUKTI()):
            peta_j[(v["sym"], v["arah"])] = jalur_posisi(v["sym"], v["arah"])
        elif v["status"] == "TERISI" and not v.get("ikut") and not v.get("sl_manual"):
            try:          # QC 157: posisi tercatat manual (kasus ATOM ELIT) disambung ke sinyal jalur yang searah dan entry-nya dekat
                jp_ = jalur_posisi(v["sym"], v["arah"])
                if jp_ and jp_.get("entry") and abs(float(jp_["entry"]) - float(v["entry"])) <= 1.5 * max(abs(float(v["entry"]) - float(v["sl"])), 1e-12):
                    peta_j[(v["sym"], v["arah"])] = jp_
            except Exception as _ex:
                __import__("config").diam("qse_saya.py:sambung", _ex)

    rid = robot_ids()

    def f(d):
        pesan = []
        ringan = mode_ringan(d.get("closed", []))
        for k in list(d["open"].keys()):
            it = d["open"][k]
            if str(it.get("id")) in rid and not it.get("robot"):          # QC 178: posisi robot lama tanpa penanda
                it["robot"] = True
                it["sl_ok"] = True
            kj = (it["sym"], it["arah"])
            if kj in peta_j and it["status"] == "TERISI":
                pesan += _sinkron_jalur(it, peta_j[kj])
            m1, h1 = data.get(it["sym"], ([], []))
            m1 = [x for x in m1 if x[0] + 60000 <= now]
            h1 = [x for x in h1 if x[0] + JAM <= now]
            awal = m1[0][0] if m1 else now
            ev = _jalan(it, [x for x in h1 if x[0] + JAM <= awal], JAM) if it["last_ts"] < awal else []
            ev += _jalan(it, m1, 60000)
            px = m1[-1][3] if m1 else 0
            # candle 1 menit yang masih berjalan (harga terakhir): langsung tutup kalau sudah menyentuh SL atau TP penuh
            ev += _cek_live(it, data.get(it["sym"], ([], []))[0], now)
            if it["status"] == "MENUNGGU":
                if now - it["created_ts"] > 24 * JAM and "24j" not in it["alert"]:
                    it["alert"].append("24j")
                    ev.append(("INFO", f"LIMIT belum terisi 24 jam. Pertimbangkan batal: /batal {it['sym'].replace('USDT', '')}"))
                jauh = ((px - it["entry"]) if it["arah"] == "LONG" else (it["entry"] - px)) / max(it["atr"], 1e-12)
                if px and jauh > 2.5 and "jauh" not in it["alert"]:
                    it["alert"].append("jauh")
                    ev.append(("INFO", f"LIMIT kejauhan, harga sudah {jauh:.1f} ATR dari entry. Peluang terisi hari ini kecil."))
            if it["status"] == "TP1" and px:
                ev += _trailing(it, h1, px)
            try:
                if it["status"] == "TERISI" and px and ringan["aktif"] and "be03" not in it["alert"]:
                    r_now = _r_at(it, px)
                    L_ = it["arah"] == "LONG"
                    if r_now >= 0.3 and ((it["sl"] < it["entry"]) if L_ else (it["sl"] > it["entry"])):
                        it["alert"].append("be03")
                        if not it.get("sl_manual"):
                            it["sl"] = it["entry"]
                        ev.append(("INFO", f"🧯 Mode ringan (3 SL beruntun): untung +{r_now:.2f}R. <b>Geser SL ke entry "
                                           f"{fp(it['entry'], it['tick'])}</b> sekarang, trade ini tidak boleh jadi rugi"))
            except Exception as ex:
                print("[WARN] be ringan", ex)
            # aturan jam ke-12: belum kena TP 20% -> rugi 0.5R atau lebih tutup, melawan SL naik ke -0.5R, searah SL tetap
            try:
                j8 = aturan_jam8(it, px, now)
                if j8:
                    ev.append(j8)
            except Exception as ex:
                print("[WARN] jam 8", ex)
            # batas waktu: posisi yang belum kena TP sebagian (belum aman) sejak terisi ditutup. Pengingat sekali 4 jam kemudian
            if it["status"] in ("TERISI", "TP1") and not sudah_aman(it):
                bw = batas_waktu(it)
                al = it.setdefault("alert", [])
                if bw and now >= bw and "waktu" not in al:
                    al.append("waktu")
                    it["waktu_ts"] = now
                    ev.append(("WAKTU", teks_waktu_habis(it, px, now)))
                elif bw and "waktu" in al and "waktu2" not in al and now >= it.get("waktu_ts", now) + 4 * JAM:
                    al.append("waktu2")
                    ev.append(("WAKTU", teks_waktu_habis(it, px, now, ulang=True)))
            if it.get("robot") and it["status"] in ("TERISI", "TP1") and px:
                # QC 178: posisi auto entry. Aturan TUTUP (jam ke-12 rugi 0.5R+, batas waktu) dijalankan robot sendiri: catatan
                # ditutup di harga sekarang, auto entry lalu menutup posisi di Bybit. Pesan "tutup di Bybit lalu /tutup" diganti laporan.
                tutup_r = [x for x in ev if x[0] == "WAKTU" or (x[0] == "JAM8" and "TUTUP SEKARANG" in x[1])]
                if tutup_r:
                    ev = [x for x in ev if x not in tutup_r]
                    _tutup_bagian(it, 1.0, px)
                    it.update(status="SELESAI", why="WAKTU" if tutup_r[0][0] == "WAKTU" else "JAM12", result_r=round(_real(it), 3),
                              exit=px, closed_ts=now)
                    pesan.append(f"🤖 <b>{it['sym']} {it['arah']} DITUTUP ROBOT</b> ({'batas waktu' if it['why'] == 'WAKTU' else 'aturan jam ke-12, rugi 0.5R atau lebih'})\n"
                                 f"↳ Harga {fp(px, it['tick'])}, hasil {it['result_r']:+.2f}R. Robot menutup posisi di Bybit, kamu tidak perlu apa-apa.")
                ev = [(e_, (t_.split("\n👉")[0] + "\n🤖 Robot sudah mengubah SL di Bybit, kamu tidak perlu apa-apa.") if "👉" in t_ else t_)
                      for e_, t_ in ev]
            ik = {"TERISI": "📥", "TP1": "💰", "TPS": "💰", "TP2": "🏆", "SL": "🛑", "BE": "⚖️", "INFO": "⚠️", "TRAIL": "📈"}
            for e, txt in ev:
                if e in ("WAKTU", "JAM8", "TPS", "TANYA_E"):
                    pesan.append(txt)
                    continue
                if e == "SL":
                    try:
                        import qse_ob as OB
                        OB.antri_sl(it["sym"], it["arah"], it["entry"], it["sl"], it.get("fill_ts") or it.get("created_ts"),
                                    "trade kamu")
                        txt += ". Analisa volume dikirim setelah candle 4J ini tutup"
                    except Exception as ex:
                        print("[WARN] antri SL", ex)
                if e == "TPS":
                    pesan.append(f"💰 <b>TP SEBAGIAN KENA  ·  {it['sym']} {it['arah']}</b>\n↳ {txt}. Entry {fp(it['entry'], it['tick'])}")
                    continue
                pesan.append(f"{ik.get(e, '•')} <b>{it['sym']} {it['arah']}</b>\n↳ {txt} | entry {fp(it['entry'], it['tick'])}")
            try:
                ing = _ingat_sl(it, now)
                if ing:
                    pesan.append(ing)
            except Exception as ex:
                print("[WARN] ingat SL", ex)
            if it["status"] == "SELESAI":
                try:
                    pu = __import__("qse_modal").pnl_usdt(it)
                    if pu is not None:
                        it["pnl_usdt"] = round(pu, 2)
                        pesan.append(f"💵 <b>{it['sym']} {it['arah']}</b> selesai {it.get('result_r', 0):+.2f}R = <b>{pu:+.2f} USDT</b> "
                                     f"(entry {it['usdt']:,.0f} USDT, {it.get('lev') or 1:g}x)")
                except Exception as ex:
                    print("[WARN] pnl usdt", ex)
                d["closed"].append(d["open"].pop(k))
        for g in _gabung_semua(d):          # LIMIT yang baru terisi atau catatan ganda lama: jadikan satu posisi
            pesan.append(teks_gabung(g))
        try:
            pesan += _jeda_pesan(d, now)      # 3 rugi beruntun: jeda entry 24 jam
        except Exception as ex:
            print("[WARN] jeda", ex)
        return pesan
    return ubah(f)


def _cek_live(it, m1raw, now):
    """Bug ARC 9 Nov: posisi yang sudah kena TP penuh atau SL ditutup di menit yang sama, tanpa menunggu candle 1 menit tutup."""
    if it["status"] not in ("TERISI", "TP1") or not m1raw:
        return []
    x = m1raw[-1]
    if x[0] + 60000 <= now:
        return []
    L = it["arah"] == "LONG"
    hi, lo = x[1], x[2]
    lv = [it.get("sl"), it.get("tp2"), it.get("tp_bybit"), it.get("tp_jalur")]
    kena = False
    for j, v in enumerate(lv):
        if not v:
            continue
        if j == 0:
            kena |= (lo <= v) if L else (hi >= v)
        else:
            kena |= (hi >= v) if L else (lo <= v)
    return _jalan(it, [x], 60000) if kena else []


def JALUR_TERBUKTI():
    out = {"saran ichimoku", "saran orderblock", "saran GZH", "saran trendline"}
    try:
        import qse_strat as ST
        out |= {"saran " + k for k in ST.STRAT}
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3147", _ex)
    return out


def _sinkron_jalur(it, jp):
    """Trade kamu dari jalur terbukti: pakai SL berjalan dan TP jalur. Return pesan."""
    t = it.get("tick") or 1e-8
    kd = it["sym"].replace("USDT", "")
    L = it["arah"] == "LONG"
    out = []
    if not it.get("ikut"):
        if not jp:
            return out
        it["ikut"], it["tp_jalur"] = jp["jalur"], jp.get("tp")
        it.setdefault("tp_bybit", it.get("tp2"))          # TP yang dipasang user di Bybit dari kartu (bug ARC 9 Nov)
        it["tp1"] = it["tp2"] = jp.get("tp") or it["entry"] * (100 if L else 0.01)
        out.append(f"🔄 <b>{it['sym']} {it['arah']}</b>\n↳ Posisi ini dari jalur {jp['nama']}. TP1 dan TP2 umum dihapus, "
                   f"sekarang ikut aturan jalur: SL berjalan {fp(jp['sl'], t)}, {_tp_teks(jp.get('tp'), t)}. "
                   f"Uji 2021-2026: aturan jalur +4568R, TP1/TP2 umum +2371R.\n👉 <b>Samakan SL di Bybit ke {fp(jp['sl'], t)}</b>, "
                   f"lalu /modify {kd} sl {fp(jp['sl'], t)}")
    if jp:
        lebih = (jp["sl"] > it["sl"]) if L else (jp["sl"] < it["sl"])
        if lebih and not it.get("sl_manual"):
            it["sl"] = jp["sl"]
        out += _kabar_geser(it, jp)
    elif "jalur_keluar" not in it["alert"]:
        it["alert"].append("jalur_keluar")
        cl = _jalur_tutup(it["sym"], it["arah"])
        why = {"SL": "SL berjalan tersentuh", "TP": "TP tersentuh", "WAKTU": "batas waktu habis"}.get((cl or {}).get("status"), "aturan keluar")
        out.append(f"🚨 <b>TUTUP SEKARANG  ·  {it['sym']} {it['arah']}</b>\n↳ Jalur keluar karena {why}"
                   + (f", hasil jalur {cl['R']:+.2f}R" if cl and cl.get("R") is not None else "")
                   + f". Tutup posisi di Bybit dengan MARKET sekarang, lalu catat: /tutup {kd} HARGA. "
                   f"Posisi yang ditahan setelah jalur keluar sudah di luar aturan yang diuji.")
    return out


def _kabar_geser(it, jp):
    """Pesan GESER SL per orang dari posisinya sendiri. SL tujuan = SL jalur, tapi tidak pernah mundur dari SL kamu
    (setelah TP sebagian SL sudah di entry, jadi SL jalur yang masih di bawah entry tidak dikabarkan). Dikirim kalau maju
    minimal 0.25R dari SL yang terakhir dikabarkan. Pengganti pesan GESER SL robot yang dulu sama untuk semua orang."""
    t = it.get("tick") or 1e-8
    L = it["arah"] == "LONG"
    if "sl_kabar" not in it:
        it["sl_kabar"] = it["sl"]          # posisi yang sudah jalan sebelum aturan ini: mulai dari SL sekarang, tanpa pesan
        return []
    lebih = (jp["sl"] > it["sl"]) if L else (jp["sl"] < it["sl"])
    tujuan = jp["sl"] if (it.get("sl_manual") and lebih) else it["sl"]
    maju = (tujuan - it["sl_kabar"]) if L else (it["sl_kabar"] - tujuan)
    if maju < 0.25 * _risk0(it):
        return []
    lama, it["sl_kabar"] = it["sl_kabar"], tujuan
    kd = it["sym"].replace("USDT", "")
    hasil = _real(it) + _sisa(it) * _r_at(it, tujuan)
    if it.get("sl_manual"):
        perintah = (f"SL jalur sekarang {fp(tujuan, t)}, SL kamu {fp(it['sl'], t)} (SL manual)\n"
                    f"👉 <b>Supaya ikut aturan jalur, ubah SL di Bybit ke {fp(tujuan, t)}</b>, lalu /modify {kd} sl {fp(tujuan, t)}")
    else:
        perintah = (f"👉 <b>Ubah SL di Bybit ke {fp(tujuan, t)}</b> (sebelumnya {fp(lama, t)}): TP/SL, Entire Position, "
                    f"SL Trigger Price, Confirm")
    return [f"🔁 <b>GESER SL  ·  {it['sym']} {it['arah']}</b>  ·  {TG_e(jp.get('nama', ''))}\n{perintah}\n"
            f"Kalau harga balik ke SL ini, hasil trade {hasil:+.2f}R" + (", untung sudah terkunci" if hasil > 0 else "")]


def _jalur_tutup(sym, arah):
    """Catatan keluar terakhir jalur robot untuk koin dan arah ini."""
    cl = []
    try:
        import qse_ichimoku as IC
        cl += IC.lihat().get("closed", [])
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3217", _ex)
    try:
        import qse_ob as OB
        cl += OB.lihat().get("closed", [])
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3222", _ex)
    try:
        import qse_strat as ST
        for k in ST.STRAT:
            cl += ST.lihat(k).get("closed", [])
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3228", _ex)
    try:
        import qse_ict as ICT          # QC 129
        cl += ICT.lihat().get("closed", [])
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3233", _ex)
    cl = [c for c in cl if c.get("sym") == sym and c.get("arah", "LONG") == arah]
    return max(cl, key=lambda c: c.get("selesai", 0)) if cl else None


def tren_teks(sym):
    """Arah objektif: close 4J terakhir terhadap EMA 50 dan EMA 200. Sama dengan patokan notif arah BTC."""
    try:
        import qse_strat as ST
        df = ST._k4(sym, 400)
        c = df["close"].values.astype(float)
        e50, e200 = float(ST._ema(c, 50)[-1]), float(ST._ema(c, 200)[-1])
        d = lambda e: "di atas" if c[-1] > e else "di bawah"
        return (f"{sym.replace('USDT', '')} 4J {d(e50)} EMA 50 ({(c[-1] / e50 - 1) * 100:+.1f}%) dan {d(e200)} EMA 200 "
                f"({(c[-1] / e200 - 1) * 100:+.1f}%)")
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3249", _ex)
        return ""


def _trailing(it, h1, px):
    """Saran trailing stop setelah TP1: puncak sejak TP1 dikurangi 1,5 ATR 4J (chandelier).
    Hanya dikirim bila mengunci lebih baik minimal 0,25 ATR dari SL sekarang atau saran sebelumnya."""
    a = it.get("atr") or 0
    if a <= 0:
        return []
    L = it["arah"] == "LONG"
    mulai = it.get("tp1_ts") or it.get("fill_ts") or 0
    bars = [x for x in h1 if x[0] >= mulai - JAM]
    if len(bars) < 2:
        return []
    trail = (max(x[1] for x in bars) - 1.5 * a) if L else (min(x[2] for x in bars) + 1.5 * a)
    stop = it["sl"] if it.get("sl_manual") else it["entry"]
    acuan = max(stop, it.get("trail_saran", stop)) if L else min(stop, it.get("trail_saran", stop))
    lebih = (trail - acuan) if L else (acuan - trail)
    aman = (px - trail) if L else (trail - px)
    if lebih < 0.25 * a or aman < 0.3 * a:
        return []
    it["trail_saran"] = trail
    kunci = _real(it) + _sisa(it) * _r_at(it, trail)
    t = it["tick"]
    return [("TRAIL", f"TRAILING STOP: <b>geser SL di Bybit ke {fp(trail, t)}</b>, kalau kena, trade selesai {'untung' if kunci > 0 else 'rugi'} sekitar {abs(trail - it['entry']) / it['entry'] * 100:.2f}% dari entry. "
                      f"Ketik /ubah {it['sym'].replace('USDT', '')} sl {fp(trail, t)}")]


def _cek_limit_menunggu(it, r):
    """Kasus untuk order Limit yang belum terisi. Return list (kunci, teks)."""
    out = []
    try:
        import qse_strat as ST
        df = ST._k4(it["sym"], 30)
        if df is None or len(df) < 22:
            return out
        o, h, l, c, v = (df[x].values.astype(float)[:-1] for x in ("open", "high", "low", "close", "volume"))
        L = it["arah"] == "LONG"
        e, sl, t = it["entry"], it["sl"], it.get("tick")
        if (L and c[-1] < sl) or ((not L) and c[-1] > sl):
            out.append(("batal", f"candle 4J tutup {fp(c[-1], t)} menembus SL {fp(sl, t)} sebelum order terisi. <b>Batalkan order</b>, struktur rusak."))
            return out
        va = v[-21:-1].mean()
        rng = max(h[-1] - l[-1], 1e-12)
        ekor = ((min(o[-1], c[-1]) - l[-1]) if L else (h[-1] - max(o[-1], c[-1]))) / rng
        tembus = (L and c[-1] < e) or ((not L) and c[-1] > e)
        if va > 0 and v[-1] >= 3 * va and tembus and ekor < 0.2:
            out.append(("batal", f"candle 4J volume {v[-1] / va:.1f}x rata-rata menembus entry tanpa ekor penolakan. "
                                 "<b>Pertimbangkan batal</b>, tekanan terlalu kuat."))
            return out
        px = r.get("live") or r.get("close") or c[-1]
        if px and abs(px - e) / e <= 0.01:
            out.append(("dekat", f"harga {fp(px, t)} mendekati area Limit {it['arah']} {fp(e, t)} ({abs(px - e) / e * 100:.2f}% lagi). "
                                  f"Bersiap pantulan, order tetap dipasang. Batal hanya kalau candle 4J tutup menembus SL {fp(sl, t)}."))
    except Exception as ex:
        print("[WARN] cek limit menunggu", ex)
    return out


@per_orang
def cek_4j(res_map):
    """Dipanggil tiap scan 4 jam: kasus besar yang melawan trade kamu. Tiap kasus dikabari sekali."""
    def f(d):
        pesan = []
        for it in d["open"].values():
            r = res_map.get((it["sym"], "240"))
            if not r or it.get("ikut") or str(it.get("jalur", "")) in JALUR_TERBUKTI():
                continue
            arah = it["arah"]
            if it["status"] == "MENUNGGU":
                # v150 9 Nov: order Limit belum terisi. Harga bergerak menjemput limit itu wajar (Limit SHORT di atas harus didatangi
                # harga naik). Batal hanya kalau candle 4J tutup menembus SL, atau candle 4J volume 3x menembus entry tanpa ekor tolak.
                for k, txt in _cek_limit_menunggu(it, r):
                    if k not in it["alert"]:
                        it["alert"].append(k)
                        pesan.append(f"{'🛑' if k == 'batal' else '🎯'} <b>{it['sym']} {arah}</b>\n↳ {txt}")
                continue
            kasus = []
            izin = r.get("izin", "LONG dan SHORT")
            if izin != "LONG dan SHORT" and not izin.startswith(arah):
                kasus.append(("btc", f"BTC 4J berbalik melawan {arah}, yang diizinkan {izin}"))
            ps = r.get("pasar", {})
            if ps.get("arah") and ps["arah"] != arah:
                kasus.append(("bias", f"bias robot untuk koin ini berbalik ke {ps['arah']}"))
            lw = [s for s in r["saran"] if s["eksekusi"] and s["arah"] != arah and not s["sudah_masuk"]]
            if lw:
                kasus.append(("lawan", f"robot memberi EKSEKUSI arah sebaliknya ({lw[0]['pola']})"))
            aktif = {k for k, _ in kasus}
            it["alert"] = [a for a in it["alert"] if a not in ("btc", "bias", "lawan", "rapor") or a in aktif]
            for k, txt in kasus:
                if k not in it["alert"]:
                    it["alert"].append(k)
                    try:
                        pesan.append(kabar_objektif(it, txt))
                    except Exception as ex:
                        print("[WARN] kabar objektif", ex)
                        pesan.append(f"📋 <b>{it['sym']} {arah}</b>\n• {txt}. Tahan sesuai SL dan TP (uji: keluar lebih awal menurunkan profit).")
        return pesan
    return ubah(f)


# ---------------- statistik ----------------
def _periode():
    now = int(time.time() * 1000)
    hari = (now + WIB_MS) // 86400000 * 86400000 - WIB_MS
    return [("hari ini", hari), ("7 hari", now - 7 * 86400000), ("30 hari", now - 30 * 86400000)]


def ringkas(closed, why_ok=("SL", "BE", "TP2", "TUTUP")):
    rows = []
    for nama, a in _periode():
        cl = [c for c in closed if c.get("why") in why_ok and c.get("closed_ts", 0) >= a]
        n = len(cl)
        w = sum(1 for c in cl if c["result_r"] > 0)
        net = sum(c["result_r"] for c in cl)
        rows.append(f"{nama}: {n} trade, WR {w / n * 100 if n else 0:.0f}%, {net:+.2f}R")
    return " | ".join(rows)


def ringkas_rapi(judul, closed, why_ok=("SL", "BE", "TP2", "TUTUP")):
    """WR per periode, plus hasil dalam persen modal (netral, 1R = 0.25% modal), dipisah total untung dan total rugi."""
    import qse_modal as MD
    pm = MD.pmodal
    rows = [f"<b>{judul}</b>"]
    for nama, a in _periode():
        cl = [c for c in closed if c.get("why") in why_ok and c.get("closed_ts", 0) >= a]
        n = len(cl)
        w = sum(1 for c in cl if c["result_r"] > 0)
        net = sum(c["result_r"] for c in cl)
        up = sum(c["result_r"] for c in cl if c["result_r"] > 0)
        dn = sum(c["result_r"] for c in cl if c["result_r"] < 0)
        teks = f"{'🟩' if net > 0 else '🟥' if net < 0 else '⬜'} <b>{nama.capitalize()}</b>: {n} trade  ·  WR {w / n * 100 if n else 0:.0f}%  ·  {net:+.2f}R"
        usd = [MD.pnl_usdt(c) for c in cl]
        usd = [x for x in usd if x is not None]
        if usd:
            teks += f"\n     💵 PNL tercatat {sum(usd):+.2f} USDT ({len(usd)} dari {n} trade punya ukuran USDT)"
        teks += (f"\n     {'PROFIT' if net >= 0 else 'RUGI'} {pm(net):+.2f}% modal{MD.usd_r(net)}"
                 f"\n     untung +{up:.2f}R (+{pm(up):.2f}%)  ·  rugi -{abs(dn):.2f}R (-{pm(abs(dn)):.2f}%)")
        rows.append(teks)
    return "\n".join(rows)


def floating(it, px):
    """Untung atau rugi berjalan. Return dict persen harga, R total (realisasi + berjalan), ROE, sisa, atau None."""
    if not px or it["status"] not in ("TERISI", "TP1"):
        return None
    e = it["entry"]
    pct = ((px - e) if it["arah"] == "LONG" else (e - px)) / e * 100
    sisa, real = _sisa(it), _real(it)
    r = real + sisa * _r_at(it, px)
    lev = it.get("lev")
    try:
        import qse_modal as MD
        usd = MD.pnl_usdt(it, r)
    except Exception:
        usd = None
    # QC 80: sesudah TP sebagian, entry yang masih jalan = entry awal x sisa. PNL dipisah: terkunci (sudah ditutup) dan berjalan (sisa)
    u0 = it.get("usdt")
    usd_real = (MD.pnl_usdt(it, real) if usd is not None else None)
    # QC 86: Value (USDT) di layar posisi Bybit = qty x harga sekarang (mark), bukan modal entry. SHORT untung = Value turun, LONG untung
    # = Value naik. Contoh TIA SHORT entry 0.4228, 354.6 koin: entry 149.9 USDT, harga 0.4196 -> Value 148.79, untung +1.13 USDT.
    qty = (float(u0) * sisa / e) if u0 and e else None
    return dict(pct=pct, r=r, real=real, sisa=sisa, roe=pct * lev if lev else None, lev=lev, usdt=u0, usd=usd,
                usdt_sisa=(float(u0) * sisa if u0 else None), usd_real=usd_real, qty=qty, value=(qty * px if qty else None),
                usd_jalan=(usd - usd_real if usd is not None and usd_real is not None else None))


def baris_pnl(fl, uid=None):
    """Tiga angka terpisah (permintaan user 9 Nov): PNL ROE seperti layar Bybit, PNL dolar, jarak harga asli."""
    lev, usd = fl.get("lev"), fl.get("usd")
    try:
        import qse_modal as MD
        p = MD.profil(uid)
        if p and usd is None:
            lev = lev or p["lev"]
            usd = (p["entry"] * fl["pct"] / 100 * fl["sisa"] + fl["real"] * p["modal"] * p["risiko"] / 100) if p.get("entry") \
                else fl["r"] * p["modal"] * p["risiko"] / 100
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3427", _ex)
    untung = fl["r"] >= 0
    rows = [f"{'🟩' if untung else '🟥'} <b>{'UNTUNG' if untung else 'RUGI'} {fl['r']:+.2f}R</b>"]
    if lev:
        rows.append(f"📊 PNL ROE: <b>{fl['pct'] * lev:+.2f}%</b> (pada {lev:g}x)")
    if usd is not None:
        if fl.get("usdt") and abs(fl.get("sisa", 1) - 1) > 0.005 and fl.get("usd_jalan") is not None:
            # QC 83: angka utama = PNL berjalan di sisa posisi (sama dengan Unrealized PNL di layar posisi Bybit). Yang sudah terkunci di bawahnya
            uj = fl["usd_jalan"]
            rows.append(f"💵 PNL Bybit (berjalan di sisa posisi): <b>{'+' if uj >= 0 else '-'}{abs(uj):.2f} USDT</b> "
                        f"(entry jalan <b>{fl['usdt_sisa']:,.2f} USDT</b>, sisa {fl['sisa'] * 100:.0f}% dari {fl['usdt']:,.2f})")
            rows.append(f"💰 Profit sudah terkunci (realized): <b>{fl['usd_real']:+.2f} USDT</b>  ·  total trade {usd:+.2f} USDT")
            usd = None
        elif fl.get("usdt"):
            ket = f" (entry {fl['usdt']:,.2f} USDT dicatat)"
        else:
            ket = " (perkiraan dari profil Modal)"
        if usd is not None:
            rows.append(f"💵 PNL: <b>{'+' if usd >= 0 else '-'}{abs(usd):.2f} USDT</b>" + ket)
    if fl.get("value"):
        rows.append(f"🧾 Value Bybit sekarang: <b>{fl['value']:,.2f} USDT</b> ({fl['qty']:,.4g} koin x harga sekarang)  ·  saat entry "
                    f"{fl['usdt_sisa']:,.2f}. Value {'naik' if fl['value'] >= fl['usdt_sisa'] else 'turun'} karena harga "
                    f"{'naik' if fl['value'] >= fl['usdt_sisa'] else 'turun'}, bukan modal berkurang"
                    + (" (SHORT untung saat Value turun)" if fl["value"] < fl["usdt_sisa"] and fl["pct"] > 0 else ""))
    rows.append(f"📏 Harga bergerak {abs(fl['pct']):.2f}% {'searah' if fl['pct'] >= 0 else 'melawan arah'} entry"
                + (f"  ·  sudah terkunci {fl['real']:+.2f}R" if abs(fl["real"]) > 0.005 else ""))
    return rows


NM_POS = {"MENUNGGU": "menunggu terisi", "TERISI": "posisi jalan", "TP1": "sudah TP1, SL di entry"}


def _peta_robot():
    """Hasil scan 4J terakhir per koin, dibaca sekali."""
    try:
        with open(HASIL) as f:
            return {r["symbol"]: r for r in json.load(f) if r.get("tf", "240") == "240"}
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3465", _ex)
        return {}


def baris_pasar():
    """Kondisi BTC dan berita yang dipakai robot sebelum memberi sinyal."""
    naik, ch3 = btc_1j()
    rb = ramal_btc4()
    bd = berita_depan(3)
    b1 = "-" if naik is None else f"{'naik' if naik else 'turun'} ({ch3:+.1f}% 3 jam)"
    b4 = "-"
    if rb:
        up = rb["p_up"]
        b4 = f"peluang naik {up:.0f}% ({'condong naik' if up >= 55 else 'condong turun' if up <= 45 else 'seimbang'})"
    br = "tidak ada"
    if bd:
        try:
            import qse_berita as BR
            br = f"{bd['judul']} jam {BR.jam_wib(bd['ts'])[6:]}"
        except Exception:
            br = bd["judul"]
    try:
        import qse_strat as ST
        b50 = ST.btc_ema50_teks()
    except Exception:
        b50 = ""
    bt = btc_teknik()
    return (f"🌐 Pasar: {b50 or 'BTC 4J -'} | " + (f"{bt} | " if bt else "") + f"BTC 1 jam {b1} | berita besar 3 jam ke depan: {br}"
            " | Arah BTC hanya info: uji 2021-2026, ikut arah BTC tidak menaikkan hasil jalur terbukti")


def _hasil_di(it, lv, jenis):
    """Total R seluruh trade kalau harga sampai level ini. TP1 menutup separuh sisa, TP2 dihitung lewat TP1 dulu.
    Posisi jalur yang belum kena TP 20%: TP jalur dihitung lewat TP 20% dulu (20% di +0.5R, 80% di TP).
    jenis TPS = hasil yang terkunci saat TP 20% kena, sisa 80% masih jalan dengan SL di entry."""
    sisa, real = _sisa(it), _real(it)
    if jenis == "TPS":
        import qse_strat as ST
        return real + sisa * ST.TPS_PORSI * ST.tps_r(it["arah"])
    if jenis == "TPJ" and it.get("ikut") and not it.get("tps_ts") and it["status"] in ("TERISI", "MENUNGGU") and not _be(it):
        import qse_strat as ST
        r = _r_at(it, lv); tr_ = ST.tps_r(it["arah"])
        if r > tr_:
            return real + sisa * (ST.TPS_PORSI * tr_ + (1 - ST.TPS_PORSI) * r)
        return real + sisa * r
    if jenis in ("SL", "TPJ"):
        return real + sisa * _r_at(it, lv)
    if jenis == "TP1":
        return real + 0.5 * sisa * _r_at(it, lv)
    if it["status"] == "TP1":
        return real + sisa * _r_at(it, lv)
    return real + 0.5 * sisa * _r_at(it, it["tp1"]) + 0.5 * sisa * _r_at(it, lv)


def _pmodal(R):
    """' (+0.13% modal)': R dalam persen modal di risiko standar 0.25% per trade (netral, tanpa isi modal)."""
    try:
        import qse_modal as MD
        return MD.teks_pmodal(R)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:3524", _ex)
        return ""


def _risk_teks():
    """'0.25% modal, berlaku untuk modal berapa pun' (netral) atau '1% modal = $1.55' kalau profil dolar sudah diisi."""
    try:
        import qse_modal as MD
        p = MD.profil()
        if p:
            return f"{p['risiko']:g}% modal = {MD._usd(p['modal'] * p['risiko'] / 100)}"
        return f"{MD.RISK_PCT:g}% modal, berlaku untuk modal berapa pun"
    except Exception:
        return "0.25% modal"


def _rm(R):
    """'+0.90R = +0.90% modal (+$1.40)' di risiko profil orang itu, atau netral 0.25% per R tanpa dolar."""
    try:
        import qse_modal as MD
        return MD.teks_r(R)
    except Exception:
        return f"{R:+.2f}R"


# ---------------- kartu posisi /status (27 Okt 2026: teknik, nilai, isi Bybit, sampai kapan) ----------------
def sl_terbaru(it, jp=None):
    """SL yang berlaku sekarang. TP1 tanpa SL manual = entry. Posisi jalur ikut SL jalur kalau lebih maju, tidak pernah mundur.
    Sama dengan kartu SL TERBARU."""
    L = it["arah"] == "LONG"
    sl = it["entry"] if (it["status"] == "TP1" and not it.get("sl_manual")) else it["sl"]
    if jp and not it.get("sl_manual") and jp.get("sl") and ((jp["sl"] > sl) if L else (jp["sl"] < sl)):
        sl = jp["sl"]
    return sl


def _sl_awal(it):
    r0 = _risk0(it)
    return it["entry"] - r0 if it["arah"] == "LONG" else it["entry"] + r0


def _alasan_sl(it, sl_now):
    """Kenapa SL sudah pindah dari SL awal, untuk baris SL terbaru."""
    t = it.get("tick") or 1e-8
    e = it["entry"]
    if it.get("napas") and not it.get("lepas_ts") and it.get("tps_ts"):
        import qse_strat as ST
        if abs(sl_now - ST.sl_napas(e, _risk0(it), it["arah"])) <= t * 0.5:
            return "TP 20% sudah kena, SL -0.25R ruang napas (ke entry di +1R)"
    if abs(sl_now - e) <= t * 0.5:
        if it.get("be_ts"):
            return f"untung +{_be(it) or 0.4:g}R, SL ke entry"
        if it.get("tps_ts"):
            return "TP 20% sudah kena, SL ke entry (untung sudah +1R)"
        if it["status"] == "TP1":
            return "TP1 sudah kena, SL ke entry"
        return "SL di entry"
    if "jam8" in it.get("alert", []) and abs(sl_now - sl_jam8(it)) <= t * 0.5:
        return f"aturan jam ke-{JAM8}, separuh jarak SL"
    if it.get("sl_manual"):
        return "SL manual kamu"
    return "SL berjalan jalur"


def _teks_gurita(p):
    """'🐙 Gurita bionik, 3 lengan aktif mendukung (...)' dari lengan yang benar-benar setuju, bukan teks mentah combo."""
    lg = p.get("lengan") or []
    nama = ""
    try:
        import qse_gurita as GR
        nama = ", ".join(GR.NAMA_LENGAN.get(x, x) for x in lg)
    except Exception:
        nama = ", ".join(map(str, lg))
    cb = p.get("combo")
    n = len(lg) if lg else (len(cb) if isinstance(cb, (list, tuple)) else (int(cb) if str(cb).isdigit() else 0))
    return f"🐙 Gurita bionik, {max(n, 1)} lengan aktif mendukung" + (f" ({nama})" if nama else "")


def hewan_asal(sym, arah, harga):
    """Cocokkan entry dengan kartu 🪰 lalat, 🐙 gurita, atau 🎯 Sniper S/R yang masih aktif (entry dalam 0.5%)."""
    dekat = lambda e: e and abs(e - harga) <= abs(harga) * 0.005
    try:
        import qse_lalat as LT
        for it in LT.state().get("open", {}).values():
            if it["sym"] == sym and it["arah"] == arah and dekat(it.get("entry")):
                lab = "medali" if it.get("medali") else "koin umum"
                return dict(jalur="lalat", pola=f"🪰 Lalat Abdul, Sniper S/R {lab}", skor=None)
    except Exception as ex:
        print("[WARN] asal lalat", ex)
    try:
        import qse_gurita as GR
        for p in GR._baca().get("pick", []):
            if p.get("R") is None and p["sym"] == sym and p["arah"] == arah and dekat(p.get("entry")):
                return dict(jalur="gurita", pola=_teks_gurita(p), skor=None)
    except Exception as ex:
        print("[WARN] asal gurita", ex)
    try:
        import qse_rencana as RC
        for r in (RC._baca().get("semua") or RC._baca().get("rows") or []):
            if r["sym"] == sym and r["arah"] == arah and dekat(r.get("entry")):
                return dict(jalur="sniper", pola="🎯 Sniper S/R " + ("medali" if r.get("spesialis") or r.get("cadangan") else "koin umum"), skor=None)
    except Exception as ex:
        print("[WARN] asal sniper", ex)
    return None


_ASAL_CACHE = {}


def label_rusak(it):
    """Posisi yang tekniknya tercatat sebagai judul pesan (bug catat_siaran sebelum QC 77)."""
    p = str(it.get("pola") or "")
    return it.get("jalur") == "saran siaran" or "SINYAL JALUR TERBUKTI" in p or "PINDAI PAKSA" in p or "SCAN 1 JAM" in p or "SINYAL 4 JAM" in p


def teknik_asal(it):
    """v180 QC 77: cari teknik asli sebuah posisi. 1. posisi robot jalur (masih jalan atau sudah selesai) di koin dan arah yang sama
    dalam 12 jam dari entry. 2. hitung ulang sinyal teknik di 3 candle 4J sebelum entry. Return (kunci, nama) atau (None, None)."""
    ts = it.get("fill_ts") or it.get("created_ts") or time.time()
    ts = ts / 1000 if ts > 1e11 else ts
    key = (it["sym"], it["arah"], int(ts))
    if key in _ASAL_CACHE:
        return _ASAL_CACHE[key]
    hasil = (None, None)
    try:
        import qse_strat as ST
        sumber = [(k, cfg["nama"], ST.lihat(k)) for k, cfg in ST.STRAT.items() if not cfg.get("manual")]
        for mod, k, nm in (("qse_ichimoku", "ichimoku", "Ichimoku"), ("qse_ob", "orderblock", "Order Block + Volume")):
            try:
                sumber.append((k, nm, __import__(mod).lihat()))
            except Exception as _ex:
                __import__("config").diam("qse_saya.py:3654", _ex)
        for k, nm, d in sumber:
            for x in list(d.get("open", {}).values()) + list(d.get("closed", []))[-200:]:
                if x.get("sym") == it["sym"] and x.get("arah") == it["arah"] and abs((x.get("t") or 0) - ts) <= 12 * 3600:
                    hasil = (k, nm); break
            if hasil[0]:
                break
        if not hasil[0]:
            df = ST._k4(it["sym"], 600)
            if df is not None and len(df) > 265:
                df = df[df.index + 14400000 <= ts * 1000 + 60000]
                bn = ST.btc_naik()
                for m in range(3):
                    d_ = df if m == 0 else df.iloc[:-m]
                    sg = {k: v for k, v in ST.sinyal(d_, bn, True).items() if v[0] == it["arah"]}
                    if not sg:
                        try:
                            import qse_ichimoku as IC
                            if IC._sinyal(d_)[0] == it["arah"]:
                                sg = {"ichimoku": 1}
                        except Exception as _ex:
                            __import__("config").diam("qse_saya.py:3675", _ex)
                    if sg:
                        k = max(sg, key=lambda z: ST.PF_JALUR.get(z, 1.0))
                        hasil = (k, (ST.STRAT.get(k) or {}).get("nama") or "Ichimoku"); break
    except Exception as ex:
        print("[WARN] teknik asal", it.get("sym"), ex)
    if len(_ASAL_CACHE) > 500:
        _ASAL_CACHE.clear()
    _ASAL_CACHE[key] = hasil
    return hasil


@per_orang
def perbaiki_label():
    """QC 77: posisi yang telanjur tercatat 'saran siaran' dipulihkan ke teknik aslinya, sekali. Return list teks (untuk log)."""
    def f(d):
        out = []
        for it in d["open"].values():
            if not label_rusak(it) or it.get("label_cek"):
                continue
            k, nm = teknik_asal(it)
            it["label_cek"] = True
            if k:
                it["pola_lama"] = it.get("pola"); it["jalur"] = "saran " + k; it["pola"] = nm
                out.append(f"{it['sym']} {it['arah']}: teknik dipulihkan ke {nm}")
        return out
    return ubah(f)


def info_teknik(it, jp=None):
    """Asal entry untuk kartu posisi: nama teknik, skor label saat sinyal, dan nama label. Dicatat saat /entry
    (skor_label, label_sinyal). Trade lama tanpa catatan diambil dari posisi robot jalur yang masih jalan."""
    import qse_strat as ST
    jalur = it.get("ikut") or it.get("jalur") or "manual"
    nama = (jp.get("nama") if (jp and it.get("ikut")) else None) or it.get("pola") or "manual"
    if label_rusak(it) and not it.get("ikut"):          # QC 77: label rusak dari versi lama, tampilkan teknik aslinya
        k_, nm_ = (ST.kunci_jalur(jp.get("jalur")), jp.get("nama")) if (jp and jp.get("jalur")) else teknik_asal(it)
        if k_:
            jalur, nama = "saran " + k_, nm_ or nama
    skor, label = it.get("skor_label"), it.get("label_sinyal")
    if skor is None and jp and jalur != "manual":
        try:
            skor = ST.prioritas(ST.kunci_jalur(jp.get("jalur") or jalur), jp)[0]
            label = ST.label_nama(jp)
        except Exception as ex:
            print("[WARN] nilai posisi", ex)
    return dict(jalur=jalur, k=ST.kunci_jalur(jalur), nama=nama, skor=skor, label=list(label or []))


def teks_nilai(skor):
    """'✅ <b>NILAI 8</b> (menang 72%, PF 1.4)' dari skor label sinyal."""
    import re
    import qse_strat as ST
    if skor is None:
        return "tidak tercatat"
    m = re.match(r"^(\S+) (NILAI \d+) \((.*)\)$", ST.kelas(skor) or "")
    if m:
        return f"{m.group(1)} <b>{m.group(2)}</b> ({m.group(3)})"
    return "di bawah NILAI 8 (skor label kurang dari 3)"


def _lama(ms):
    m = max(0, int(ms // 60000))
    if m < 60:
        return f"{m} menit"
    j = m // 60
    return f"{j} jam" if j < 48 else f"{j // 24} hari {j % 24} jam"


def panduan_bybit(it, sl_now, tp_full, part, trail, tunggu=False):
    """v173 QC 71: langkah demi langkah di aplikasi Bybit, tujuan tiap langkah, dan perkiraan hasil USDT serta ROE di tiap level.
    Porsi TP sebagian memakai hasil uji run_v173_tp (30 ribu sinyal 2023-2026): makin besar porsi yang ditutup di +0.5R makin kecil
    total R. 20% +0.109R (2024), +0.162R (2025), +0.005R (2026) per sinyal. 50% +0.080, +0.112, -0.004R. 25/50/25 +0.066, +0.101, -0.003R.
    30/70 +0.046, +0.072, -0.007R. Tanpa TP sebagian total R paling besar (+0.202, +0.362, +0.056R) tetapi win rate turun dari 60% ke 33%."""
    t = it.get("tick") or tick_of(None, it["entry"])
    f = lambda v: fp(v, t)
    e = it["entry"]; d = 1 if it["arah"] == "LONG" else -1
    usdt, lev = it.get("usdt"), it.get("lev")
    sisa = _sisa(it)

    def est(lv, porsi):
        """Perkiraan hasil kalau `porsi` (dari posisi awal) keluar di harga lv: teks USDT dan ROE."""
        g = (lv - e) * d / e
        tx = f"{g * 100:+.2f}% harga"
        if lev:
            tx += f", ROE {g * 100 * float(lev):+.1f}% (pada {float(lev):g}x)"
        if usdt:
            tx += f", <b>{float(usdt) * porsi * g:+.2f} USDT</b>" + (f" untuk {porsi * 100:.0f}% posisi" if porsi < 0.999 else "")
        return tx

    kd = it["sym"].replace("USDT", "")
    rows = ["🧭 <b>Langkah di Bybit dan tujuannya</b>"]
    n = 1
    buka = f"buat order {it.get('order') or 'LIMIT'} {kd}, centang TP/SL di form order" if tunggu else f"tab Positions, posisi {kd}, tekan TP/SL"
    rows.append(f"{n}. Buka {buka}, pilih tab <b>Entire Position</b>. Isi SL Trigger Price <b>{f(sl_now)}</b>"
                + (f" dan TP Trigger Price <b>{f(tp_full)}</b>" if tp_full else ", TP dikosongkan") + ", Confirm.\n"
                f"   Tujuan: batas rugi seluruh posisi. SL kena: {est(sl_now, sisa)}"
                + (f". TP kena: {est(tp_full, sisa if not part else max(sisa - part[0] / 100, 0))}" if tp_full else ""))
    n += 1
    if part:
        rows.append(f"{n}. Masih di TP/SL, pindah ke tab <b>Partial Position</b>. Proportion <b>{part[0]}%</b>, TP Trigger Price <b>{f(part[1])}</b>, "
                    f"SL dikosongkan, Confirm.\n"
                    f"   Tujuan: kunci sebagian untung lebih awal. Kena: {est(part[1], part[0] / 100)}")
        n += 1
        rows.append(f"{n}. Begitu TP sebagian kena, buka lagi Entire Position dan ganti SL Trigger Price ke entry <b>{f(e)}</b>.\n"
                    f"   Tujuan: sisa {max(sisa * 100 - part[0], 0):.0f}% posisi tidak bisa rugi lagi dan tidak makan slot berisiko")
        n += 1
    if trail:
        rows.append(f"{n}. Tab <b>Trailing Stop</b>: Retracement <b>{f(trail)}</b> (jarak harga), aktivasi dikosongkan, Confirm.\n"
                    f"   Tujuan: sisa posisi mengejar tren panjang. Untung jalur ini datang dari sedikit trade yang lari jauh")
        n += 1
    elif tp_full and part:
        rows.append(f"{n}. Sisa posisi dibiarkan sampai TP {f(tp_full)} atau SL di entry. Tujuan: bungkus profit utama tanpa menebak puncak")
    if part and part[0] <= 25:
        rows.append("📊 Porsi 20% dari uji 2023-2026: menutup 50% di level yang sama menurunkan hasil per sinyal dari +0.16R ke +0.11R (2025). "
                    "Mau lebih banyak di tangan, pakai tombol TP 25% / 50% / 75%, hasilnya tetap tercatat")
    if not usdt:
        rows.append(f"💡 Isi ukuran posisi supaya perkiraan USDT muncul: /ubah {kd} {it['arah']} USDT 150")
    return rows


def isi_bybit(it, jp=None, sl_now=None):
    """Angka siap ketik di Bybit (posisi, tombol TP/SL) dengan SL dan TP terbaru. Order menunggu: isi form order.
    Return list baris."""
    import qse_strat as ST
    t = it.get("tick") or tick_of(None, it["entry"])
    f = lambda v: fp(v, t)
    e = it["entry"]
    kd = it["sym"].replace("USDT", "")
    sl_now = sl_terbaru(it, jp) if sl_now is None else sl_now
    tunggu = it["status"] == "MENUNGGU"
    if it.get("ikut"):
        tp_full = it.get("tp_jalur")
        part = None if (it.get("tps_ts") or it["status"] == "TP1" or _be(it)) else (int(ST.TPS_PORSI * 100),
                                                                        ST.tp_sebagian(e, _sl_awal(it), it["arah"]))
        trail = None if tp_full else jarak_trailing(it, jp)
    else:
        tp_full = None if it.get("tanpa_tp") else it.get("tp2")
        dua = bool(tp_full) and it.get("tp1") is not None and abs(it["tp1"] - it["tp2"]) > abs(e) * 1e-9
        part = (50, it["tp1"]) if (dua and it["status"] in ("TERISI", "MENUNGGU")) else None
        trail = None
    kol = lambda nama, nilai: f"  {nama:<18}{nilai}"
    kosong = "kosongkan"
    if tunggu:
        rows = [f"📲 <b>Isi di Bybit</b>  ·  form order {kd}, centang TP/SL"]
        pre = [f"Order {it.get('order') or 'LIMIT'}", kol("Harga", f(e)), kol("TP", f(tp_full) if tp_full else kosong),
               kol("SL", f(sl_now))]
        if part:
            pre += ["Setelah terisi: Partial Position", kol("Proportion", f"{part[0]}%"), kol("TP Trigger Price", f(part[1]))]
    else:
        rows = [f"📲 <b>Isi di Bybit</b>  ·  posisi {kd}, tombol TP/SL"]
        pre = ["Entire Position", kol("TP Trigger Price", f(tp_full) if tp_full else kosong), kol("SL Trigger Price", f(sl_now))]
        if part:
            pre += ["Partial Position", kol("Proportion", f"{part[0]}%"), kol("TP Trigger Price", f(part[1]))]
    if trail:
        pre += ["Trailing Stop", kol("Mode", "jarak harga"), kol("Retracement", f(trail)), kol("Aktivasi", kosong)]
    rows.append("<pre>" + "\n".join(pre) + "</pre>")
    try:
        rows += panduan_bybit(it, sl_now, tp_full, part, trail, tunggu)
    except Exception as ex:
        print("[WARN] panduan bybit", ex)
    sl0 = _sl_awal(it)
    if not tunggu and abs(sl_now - sl0) > t * 0.5:
        rows.append(f"🔁 <b>SL terbaru {f(sl_now)}</b> (awal {f(sl0)}, {_alasan_sl(it, sl_now)}). Samakan di Bybit")
    if it.get("tps_ts"):
        rows.append(f"✅ TP {int(ST.TPS_PORSI * 100)}% sudah kena, Partial Position tidak perlu lagi")
        if it["status"] in ("TERISI", "TP1"):
            kd_ = it["sym"].replace("USDT", "")
            rows.append("✅ SL di Bybit sudah dikonfirmasi di entry" if sl_dikonfirmasi(it) else
                        f"⚠️ <b>SL di Bybit belum dikonfirmasi di {f(it['sl'])}</b>. Ubah di Bybit, lalu kirim /slok {kd_}")
    elif it["status"] == "TP1" and not it.get("ikut"):
        rows.append("✅ TP1 sudah kena, sisa posisi ikut TP2")
    return rows


def sampai_kapan(it, jp=None, sl_now=None):
    """Jadwal posisi: jam ke-12, batas 30 jam, atau posisi aman sampai TP, SL berjalan, dan batas jalur. Return list baris."""
    import qse_strat as ST
    t = it.get("tick") or tick_of(None, it["entry"])
    f = lambda v: fp(v, t)
    now = int(time.time() * 1000)
    kd = it["sym"].replace("USDT", "")
    ikut = bool(it.get("ikut"))
    tp_nm = f"TP {int(ST.TPS_PORSI * 100)}%" if ikut else "TP1"
    sl_now = sl_terbaru(it, jp) if sl_now is None else sl_now
    lm = ST.LAMA_JALUR.get(ST.kunci_jalur(it.get("ikut") or it.get("jalur") or ""))
    jw = _waktu_jam()
    rows = ["⏳ <b>Sampai kapan</b>"]
    if it["status"] == "MENUNGGU":
        rows.append(f"• Order belum terisi. Jam ke-{JAM8} dan batas {jw:g} jam mulai dihitung saat terisi. Robot mengabari saat terisi")
        if lm and ikut:
            rows.append(f"• Uji 2021-2026: {lm[0]}% kena {tp_nm} dalam {jw:g} jam, biasanya ±{lm[1]} jam setelah entry")
        return rows
    if sudah_aman(it):
        rows.append("• ✅ <b>Posisi aman</b>: SL di entry atau untung, tidak makan slot, bebas batas waktu")
        tp_full = it.get("tp_jalur") if ikut else (None if it.get("tanpa_tp") else it.get("tp2"))
        rows.append(f"• Keluar saat kena <b>TP {f(tp_full)}</b> atau SL {f(sl_now)}" if tp_full else
                    f"• Keluar saat SL berjalan kena (sekarang {f(sl_now)}). Robot mengabari tiap SL bergeser")
        if jp and ikut and jp.get("t"):
            mb = int(jp.get("maks_bar") or 60)
            akhir = int(jp["t"] * 1000 + mb * 4 * JAM)
            if akhir > now:
                rows.append(f"• Paling lama <b>{_jam_wib(akhir)}</b> (batas jalur {mb} candle 4J). Robot mengabari kalau harus tutup")
        if lm and ikut:
            rows.append(f"• Uji 2021-2026: posisi aman jalur ini biasanya selesai ±{ST._hari(lm[2])} setelah entry")
        return rows
    t8, bw = waktu_jam8(it), batas_waktu(it)
    alert = it.get("alert", [])
    if t8 and "jam8" not in alert and t8 > now and (not bw or t8 < bw):
        rows.append(f"• <b>{_jam_wib(t8)}</b> (jam ke-{JAM8}): belum kena {tp_nm} dan harga melawan, SL naik ke {f(sl_jam8(it))} (separuh jarak SL). "
                    "Rugi lebih dari itu, tutup market. Harga searah: SL tetap")
    elif "jam8" in alert:
        if abs(sl_now - sl_jam8(it)) <= t * 0.5:
            rows.append(f"• Jam ke-{JAM8} sudah lewat: SL sudah naik ke {f(sl_now)} (separuh jarak SL)")
        elif _r_at(it, sl_now) < -JAM8_R:
            rows.append(f"• Jam ke-{JAM8} sudah lewat dengan rugi lebih dari 0.5R: <b>robot menyarankan tutup</b>. "
                        f"Sudah ditutup di Bybit, catat /tutup {kd}")
    if bw:
        sisa = (bw - now) / JAM
        rows.append(f"• <b>Lewat batas {jw:g} jam: tutup market sekarang, lalu /tutup {kd}</b>" if sisa <= 0 else
                    f"• <b>{_jam_wib(bw)}</b> (batas {jw:g} jam, sisa {sisa:.0f} jam): belum kena {tp_nm}, tutup market")
    rows.append(f"• Kena {tp_nm} sebelum itu: SL ke entry, posisi aman, bebas batas waktu")
    if lm and ikut:
        rows.append(f"• Uji 2021-2026: {lm[0]}% kena {tp_nm} dalam {jw:g} jam, biasanya ±{lm[1]} jam setelah entry")
    return rows


def blok_posisi(no, it, px, r=None, pasar=None):
    """Satu posisi di /status: teknik dan nilainya, jam entry, untung rugi (R dan persen modal), level harga, angka siap
    isi di Bybit dengan SL dan TP terbaru, sampai kapan (jam ke-12, batas 30 jam, posisi aman), analisa untuk posisi di luar
    jalur terbukti, dan risiko dekat (BTC 1 jam, berita 3 jam). Tiap bagian dipisah baris kosong."""
    import qse_strat as ST
    t = it.get("tick") or tick_of(None, it["entry"])
    arah = it["arah"]
    L = arah == "LONG"
    e = it["entry"]
    jalur = it.get("jalur", "manual")
    jalan = it["status"] in ("TERISI", "TP1")
    now = int(time.time() * 1000)
    try:
        jp = jalur_posisi(it["sym"], arah) if (it.get("ikut") or jalur != "manual") else None
    except Exception as ex:
        print("[WARN] jalur posisi", ex)
        jp = None
    sl_now = sl_terbaru(it, jp)
    nm = NM_POS.get(it["status"], it["status"])
    if it["status"] == "TP1" and it.get("sl_manual"):
        nm = f"sudah TP1, SL manual {fp(it['sl'], t)}"
    elif it["status"] == "TERISI" and sudah_aman(it):
        nm = "posisi jalan, aman"
    n_gab = len(it.get("gabung", []))
    bagian = []
    # 1. asal entry: teknik, nilai, label, jam
    inf = info_teknik(it, jp)
    asal = []
    if inf["jalur"] == "manual":
        asal.append("📍 Teknik: <b>manual</b> (bukan sinyal robot)")
    elif inf["jalur"] in ("lalat", "gurita", "sniper"):
        asal.append(f"📍 Teknik: <b>{TG_e(inf['nama'])}</b>")
    elif not it.get("ikut") and inf["jalur"] not in JALUR_TERBUKTI():
        asal.append(f"📍 Teknik: <b>{TG_e(inf['nama'])}</b> ({TG_e(inf['jalur'])})")
        asal.append("🏅 Nilai: bukan sinyal jalur terbukti"
                    + (f", skor setup {it['skor']}/100" if it.get("skor") is not None else ""))
    else:
        asal.append(f"📍 Teknik: <b>{TG_e(inf['nama'])}</b>")
        if inf["skor"] is None:          # QC 83: teknik tanpa skor label (Tembus Trendline, GZH) tidak lagi ditulis "tidak tercatat"
            try:
                asal.append("🏅 Nilai: jalur terbukti, " + bukti_pendek(inf["jalur"], it.get("arah")))
            except Exception:
                asal.append("🏅 Nilai: jalur terbukti")
        else:
            asal.append(f"🏅 Nilai: {teks_nilai(inf['skor'])}")
        if inf["label"]:
            asal.append("🏷 Label: " + "  ·  ".join(inf["label"]))
    sisa = _sisa(it)
    if jalan:
        t0 = it.get("fill_ts") or it.get("created_ts") or now
        asal.append(f"🕐 Terisi <b>{_jam_wib(t0)}</b>  ·  sudah {_lama(now - t0)}  ·  {it.get('order', '')}"
                    + (f"  ·  sisa {sisa * 100:.0f}% posisi" if abs(sisa - 1) > 0.005 else "")
                    + (f"  ·  gabungan {n_gab + 1} entry" if n_gab else ""))
    else:
        asal.append(f"🕐 Order {it.get('order', '')} dicatat {_jam_wib(it.get('created_ts') or now)}, menunggu terisi")
    bagian.append(asal)
    # 2. untung rugi sekarang
    fl = floating(it, px)
    if fl:
        bagian.append(baris_pnl(fl))
    elif it["status"] == "MENUNGGU" and px:
        bagian.append([f"⏳ Harga {fp(px, t)}, {abs(px - e) / e * 100:.2f}% lagi ke entry"])
    try:
        import qse_unlock as UL          # token unlock >= 1% dalam 7 hari (jadwal DefiLlama)
        ul = UL.teks(it["sym"], arah)
        if ul:
            bagian.append([ul])
    except Exception as ex:
        print("[WARN] unlock status", ex)
    # 3. level harga
    acuan = px if (jalan and px) else e
    a = (r or {}).get("atr") or it.get("atr") or 0
    lv = [("SL", sl_now, "SL")]
    if it.get("ikut"):
        if not it.get("tps_ts") and it["status"] in ("TERISI", "MENUNGGU") and not _be(it):
            lv.append((f"TP {int(ST.TPS_PORSI * 100)}%", ST.tp_sebagian(e, _sl_awal(it), arah), "TPS"))
        if it.get("tp_jalur"):
            lv.append(("TP", it["tp_jalur"], "TPJ"))
    elif it.get("tanpa_tp"):
        pass
    elif it.get("tp1") == it.get("tp2"):
        lv.append(("TP", it["tp2"], "TPJ"))
    else:
        if it["status"] != "TP1":
            lv.append(("TP1", it["tp1"], "TP1"))
        lv.append(("TP2", it["tp2"], "TP2"))
    pc = lambda x: (x - e) / e * 100 * (1 if L else -1)      # + untung, - rugi (SHORT dibalik)
    w_p = max(len(fp(v, t)) for _, v, _ in lv + [("", e, ""), ("", px or e, "")])
    pre = [f"{'Entry':<8}{fp(e, t):>{w_p}}"]
    if px:
        pre.append(f"{'Harga':<8}{fp(px, t):>{w_p}}  {pc(px):+6.2f}%")
    waktu = []
    for nama, harga_lv, jenis in lv:
        R = _hasil_di(it, harga_lv, jenis)
        pre.append(f"{nama:<8}{fp(harga_lv, t):>{w_p}}  {pc(harga_lv):+6.2f}%  {R:+.2f}R")
        if jalan and px:
            w = teks_waktu(estimasi_jam(harga_lv - acuan, a, 4)) if a else ""
            waktu.append(f"{nama} {abs(harga_lv - px) / px * 100:.2f}% lagi" + (f" ({w})" if w and w != "-" else ""))
    if it.get("ikut") and not it.get("tp_jalur"):
        pre.append(f"{'TP':<8}{'trailing':>{w_p}}")
    elif it.get("tanpa_tp"):
        pre.append(f"{'TP':<8}{'tidak ada':>{w_p}}")
    tps = [v for nm_, v, _ in lv if nm_ != "SL"]
    if tps:
        pre.append(f"{'Range':<8}{abs(max(tps, key=lambda v: abs(v - sl_now)) - sl_now) / e * 100:>{w_p}.2f}%  SL ke TP")
    harga_rows = ["<pre>" + "\n".join(pre) + "</pre>"]
    if waktu:
        harga_rows.append("⏱ " + "  ·  ".join(waktu))
    bagian.append(harga_rows)
    # 4. angka siap isi di Bybit, 5. sampai kapan
    for fn, nm_fn in ((isi_bybit, "isi bybit"), (sampai_kapan, "sampai kapan")):
        try:
            bagian.append(fn(it, jp, sl_now))
        except Exception as ex:
            print(f"[WARN] {nm_fn}", ex)
    # 6. analisa (posisi di luar jalur terbukti) dan risiko dekat
    if jalan and not (it.get("ikut") or str(jalur) in JALUR_TERBUKTI()):
        an_rows = []
        try:
            an = analisa_lengkap(it, r, px or None)
            ik = {"MASIH SESUAI ANALISA": "✅", "MELEMAH": "⚠️", "BERBALIK": "🛑"}.get(an["vonis"], "🧭")
            an_rows.append(f"🧭 <b>Analisa sekarang: {ik} {an['vonis']}</b>"
                           + (f" (saat entry {it['nilai']})" if it.get("nilai") else ""))
            an_rows.append(f"🛠 <b>Saran</b>: {an['aksi']}")
            if an["vonis"] == "MASIH SESUAI ANALISA":
                if an["plus"]:
                    an_rows += ["💡 <b>Kenapa</b>"] + [f"• {z}" for z in an["plus"][:3]]
                if an["minus"]:
                    an_rows += ["⚠️ <b>Waspada</b>"] + [f"• {z}" for z in an["minus"][:3]]
            else:
                kenapa = ([an["harga"]] if an["harga"] else []) + an["minus"]
                an_rows += ["💡 <b>Kenapa</b>"] + [f"• {z}" for z in (kenapa[:4] or ["faktor pendukung berkurang"])]
                if an["plus"]:
                    an_rows += ["👍 <b>Yang masih mendukung</b>"] + [f"• {z}" for z in an["plus"][:2]]
        except Exception as ex:
            print("[WARN] analisa posisi", ex)
        dekat = []
        naik, ch3 = (pasar or {}).get("btc1", (None, 0.0))
        if naik is not None and naik != L:
            dekat.append(f"BTC 1 jam {'naik' if naik else 'turun'} ({ch3:+.1f}% 3 jam) melawan posisi ini")
        bd = (pasar or {}).get("berita")
        if bd:
            dekat.append(f"berita besar {bd['judul']} dalam 3 jam, pertimbangkan geser SL ke entry kalau sudah untung")
        if dekat:
            an_rows += ["⏰ <b>Risiko dekat</b>"] + [f"• {z}" for z in dekat]
        if an_rows:
            bagian.append(an_rows)
    kepala = [GARIS, f"{'🟢' if L else '🔴'} <b>{no}. {it['sym']} {arah}</b>  ·  {nm}"
              + (f"  ·  👤 {TG_e(it['oleh'])}" if it.get("oleh") else ""), GARIS]
    rows = list(kepala)
    for i, b in enumerate(x for x in bagian if x):
        if i:
            rows.append("")
        rows += b
    return "\n".join(rows)


def total_floating(op, harga):
    """Total floating posisi jalan: untung, rugi, dan bersih, dalam R dan persen modal (1R = 0.25% modal)."""
    up, dn = [], []
    for it in op:
        fl = floating(it, harga.get(it["sym"], 0.0))
        if fl:
            (up if fl["r"] >= 0 else dn).append((it, fl["r"]))
    if not up and not dn:
        return ""
    nama = lambda xs: ", ".join(x["sym"].replace("USDT", "") for x, _ in xs)
    t_up, t_dn = sum(v for _, v in up), sum(v for _, v in dn)
    net = t_up + t_dn
    return "\n".join([
        GARIS, f"💼 <b>TOTAL FLOATING  ·  {len(up) + len(dn)} posisi jalan</b>",
        f"🟩 Untung: <b>{_rm(t_up)}</b>" + (f"  ({len(up)} posisi: {nama(up)})" if up else "  (belum ada)"),
        f"🟥 Rugi: <b>{_rm(t_dn)}</b>" + (f"  ({len(dn)} posisi: {nama(dn)})" if dn else "  (tidak ada)"),
        "",
        f"{'🟩' if net >= 0 else '🟥'} <b>BERSIH {'PROFIT' if net >= 0 else 'RUGI'} {_rm(net)}</b>"])


def _status_bybit(d, bb, harga, uid):
    """QC 197: Status akun auto LIVE. Posisi dan hasil dari Bybit. Catatan /entry manual tetap memakai kartu rincinya."""
    import qse_auto as AU
    a = bb["a"]
    manual = [it for it in d["open"].values() if not it.get("robot") and str(it.get("id")) not in robot_ids()]
    ada = {(it["sym"], it["arah"]) for it in manual if it["status"] in ("TERISI", "TP1")}
    if bb.get("gagal"):          # Bybit tidak bisa dibaca: tampilkan catatan robot terakhir, jangan pernah menulis 0
        ps = [dict(symbol=p["sym"], side=p["side"], size=p["qty0"], avgPrice=p["entry"], stopLoss=p["sl"], takeProfit=p.get("tp") or 0, markPrice=harga.get(p["sym"]) or 0,
                   unrealisedPnl=((harga.get(p["sym"]) or p["entry"]) - p["entry"]) * p["qty0"] * (1 if p["side"] == "Buy" else -1)) for p in a.get("posisi", {}).values()]
    else:
        ps = bb["ps"]
    ps = [p for p in ps if (p["symbol"], "LONG" if p["side"] == "Buy" else "SHORT") not in ada]
    n = len(ps) + len(manual)
    kepala = [GARIS, f"👤 <b>TRADE KAMU ({n})</b>", "⚠️ Bybit sedang tidak bisa dibaca. Ini catatan terakhir robot, cek angkanya di Bybit." if bb.get("gagal") else
              f"💰 Saldo {bb['eq']:.2f} USDT, bebas {bb['av']:.2f} USDT"]
    try:
        import qse_modal as MD
        st = MD.status()
        if st["rem"] and manual:
            kepala.append(f"⛔ <b>{st['alasan']}</b>")
    except Exception as ex:
        print("[WARN] slot status", ex)
    blok = ["\n".join(kepala)]
    if not n:
        blok.append("Tidak ada trade terbuka.")
    blok += [AU.baris_posisi(p, a) for p in ps]
    if len(ps) > 1:
        blok.append(f"💼 Total untung rugi berjalan: <b>{sum(float(p.get('unrealisedPnl') or 0) for p in ps):+.2f} USDT</b>")
    if manual:
        pasar = dict(btc1=btc_1j(), berita=berita_depan(3)); peta = _peta_robot()
        blok += [blok_posisi(i, it, harga.get(it["sym"], 0.0), peta.get(it["sym"]), pasar) for i, it in enumerate(manual, len(ps) + 1)]
    try:
        blok.append(f"{GARIS}\n" + AU.teks_hasil_bybit(uid))
    except Exception as ex:
        __import__("config").diam("qse_saya.py:hasil_bybit", ex)
        blok.append(f"{GARIS}\n" + ringkas_rapi("📈 HASIL (catatan robot, Bybit gagal dibaca)", d["closed"]))
    return "\n\n".join(blok)


def status_saya(harga=None):
    d = _load()
    harga = harga if harga is not None else harga_semua()
    uid = uid_aktif(); bb = None          # QC 197: akun auto LIVE dibaca langsung dari Bybit, jadi semua posisi pasti terlihat
    try:
        import qse_auto as AU
        if AU.pakai_bybit(uid):
            try:
                eq, av, ps_ = AU.posisi_bybit(uid)
                bb = dict(eq=eq, av=av, ps=ps_, a=AU._akun(AU._baca(), uid))
            except Exception as ex:
                __import__("config").diam("qse_saya.py:status_bybit", ex)
                bb = dict(gagal=True, a=AU._akun(AU._baca(), uid))
    except Exception as ex:
        __import__("config").diam("qse_saya.py:status_auto", ex)
    if bb:
        return _status_bybit(d, bb, harga, uid)
    op = list(d["open"].values())
    n_jalan = sum(1 for it in op if it["status"] in ("TERISI", "TP1"))
    kepala = [GARIS, f"👤 <b>TRADE KAMU ({len(op)})</b>"
              + (f"  ·  {n_jalan} jalan" + (f", {len(op) - n_jalan} menunggu" if len(op) > n_jalan else "") if op else "")]
    try:
        import qse_modal as MD
        st = MD.status()
        kepala.append(f"🎯 Slot: <b>{st['n_posisi']}/{st['maks']} berisiko</b> + {st['n_aman']}/{st['maks_aman']} aman, "
                      f"sisa {st['sisa']}  ·  realisasi hari ini {_rm(st['hari_ini'])}")
        if st["rem"]:
            kepala.append(f"⛔ <b>{st['alasan']}</b>")
    except Exception as ex:
        print("[WARN] slot status", ex)
    blok = ["\n".join(kepala)]
    pasar = {}
    if not op:
        blok.append("Tidak ada trade terbuka.")
    else:
        pasar = dict(btc1=btc_1j(), berita=berita_depan(3))
        blok.append("🌐 <b>PASAR</b>\n" + "\n".join("• " + z.strip() for z in baris_pasar().replace("🌐 Pasar: ", "").split(" | ")))
    peta = _peta_robot() if op else {}
    for i, it in enumerate(op, 1):
        blok.append(blok_posisi(i, it, harga.get(it["sym"], 0.0), peta.get(it["sym"]), pasar))
    for fn, nm in ((lambda: total_floating(op, harga), "total floating"), (lambda: estimasi_semua(op), "estimasi semua")):
        try:
            x = fn()
            if x:
                blok.append(x)
        except Exception as ex:
            print(f"[WARN] {nm}", ex)
    blok.append(f"{GARIS}\n" + ringkas_rapi("📈 WR TRADE KAMU", d["closed"]))
    blok.append(wr_jalur(d["closed"]))
    if op:
        blok.append("ℹ️ <b>Cara baca</b>: persen dan R di tabel = hasil kalau harga sampai level itu, + untung dan - rugi "
                    f"(SHORT sudah dibalik). 1R = {_risk_teks()}. ⏱ jarak dari harga sekarang "
                    "dan perkiraan waktu.")
    return "\n\n".join(blok)


def estimasi_semua(op):
    """Kalau semua posisi jalan kena SL, dan kalau semua yang punya TP kena TP: total R dan persen modal (netral)."""
    jalan = [it for it in op if it["status"] in ("TERISI", "TP1")]
    if not jalan:
        return ""
    r_sl, r_tp, n_tp, n_trail = 0.0, 0.0, 0, 0
    for it in jalan:
        try:
            jp = jalur_posisi(it["sym"], it["arah"]) if it.get("ikut") else None
        except Exception:
            jp = None
        r_sl += _hasil_di(it, sl_terbaru(it, jp), "SL")
        if it.get("ikut"):
            tp = (it.get("tp_jalur"), "TPJ")
        elif it.get("tanpa_tp"):
            tp = (None, "")
        elif it.get("tp1") == it.get("tp2"):
            tp = (it.get("tp2"), "TPJ")
        else:
            tp = (it.get("tp2"), "TP2")
        if tp[0]:
            r_tp += _hasil_di(it, tp[0], tp[1])
            n_tp += 1
        else:
            n_trail += 1
    rows = [GARIS, "📐 <b>KALAU SEMUA KENA</b>",
            f"🛑 SL ({len(jalan)} posisi jalan): <b>{_rm(r_sl)}</b>"]
    if n_tp:
        rows.append(f"🏁 TP ({n_tp} posisi ber-TP): <b>{_rm(r_tp)}</b>")
    if n_trail:
        rows.append(f"〰️ {n_trail} posisi trailing tanpa TP tidak dihitung di TP, profitnya ikut sejauh harga lari.")
    return "\n".join(rows)


def tutup_semua(label="TUTUP"):
    """/tp all, /sl all, /tutup all: tutup semua posisi jalan kamu di harga sekarang."""
    d = _load()
    jalan = [(v["sym"], v["arah"]) for v in d["open"].values() if v["status"] in ("TERISI", "TP1")]
    if not jalan:
        return "Tidak ada posisi jalan yang bisa ditutup."
    rows, tot = [], 0.0
    for sym, arah in dict.fromkeys(jalan):
        hasil = tutup([sym, arah], label)
        rows.append(hasil)
        import re
        mm = re.search(r"total trade ([+-][\d.]+)R", hasil)
        if mm:
            tot += float(mm.group(1))
    rows.append(f"{'🟩' if tot >= 0 else '🟥'} <b>Total semua: {tot:+.2f}R{_pmodal(tot)}</b>")
    return "\n\n".join(rows)


URUT_JALUR = ("saran utama", "saran 1J", "saran cadangan", "saran cadangan 2", "saran fib", "saran siklus", "saran GZH",
              "saran momentum", "saran news", "saran ichimoku", "manual")


def wr_jalur(closed, hari=30):
    """WR 30 hari trade kamu dipisah menurut asal entry."""
    a = int(time.time() * 1000) - hari * 86400000
    rows = [f"🗂 <b>Menurut asal entry ({hari} hari)</b>"]
    sel = [c for c in closed if c.get("why") in ("SL", "BE", "TP2", "TUTUP") and c.get("closed_ts", 0) >= a]
    ada = {c.get("jalur", "manual") for c in sel}
    for j in [j for j in URUT_JALUR if j in ada] + sorted(ada - set(URUT_JALUR)):
        x = [c for c in sel if c.get("jalur", "manual") == j]
        w = sum(1 for c in x if c["result_r"] > 0)
        rows.append(f"• {j.capitalize()}: {len(x)} trade  ·  WR {w / len(x) * 100:.0f}%  ·  {sum(c['result_r'] for c in x):+.2f}R")
    if len(rows) == 1:
        rows.append("Belum ada trade yang selesai.")
    return "\n".join(rows)


# ---------------- belajar dari trade kamu ----------------
LOT_DASAR = {"saran utama": 1.0, "saran 1J": 0.5, "saran cadangan": 0.5, "saran cadangan 2": 0.25, "saran fib": 0.5,
             "saran siklus": 0.5, "manual": 0.5}
SELESAI = ("SL", "BE", "TP2", "TUTUP")


def _selesai(hari=90):
    a = int(time.time() * 1000) - hari * 86400000
    return [c for c in _load()["closed"] if c.get("why") in SELESAI and c.get("closed_ts", 0) >= a]


def _stat(x):
    n = len(x)
    w = sum(1 for c in x if c["result_r"] > 0)
    net = sum(c["result_r"] for c in x)
    return dict(n=n, wr=w / n * 100 if n else 0, avg=net / n if n else 0, net=net)


def lot_jalur(jalur):
    """Pengali lot dari hasil trade kamu sendiri. Baru menyesuaikan setelah 10 trade di jalur itu.
    Jalur terbukti memakai lot dari bukti uji 5 tahun, tidak diubah oleh beberapa trade pribadi."""
    if jalur in JALUR_TERBUKTI():
        try:
            return lot_angka(boleh_ikut(jalur)[3])
        except Exception:
            return 1.0
    dasar = LOT_DASAR.get(jalur, 0.5)
    st = _stat([c for c in _selesai() if c.get("jalur", "manual") == jalur])
    if st["n"] < 10:
        return dasar
    if st["avg"] >= 0.3 and st["wr"] >= 55:
        k = 1.5
    elif st["avg"] >= 0.1:
        k = 1.25
    elif st["avg"] < 0:
        k = 0.5
    else:
        k = 1.0
    return round(min(1.5, dasar * k) * 4) / 4 or 0.25


def evaluasi(hari=90):
    """Teks evaluasi trade kamu: per asal entry, pola, koin, hari, dan jam WIB."""
    cl = _selesai(hari)
    if not cl:
        return "Belum ada trade yang selesai dalam 90 hari. Catat entry dengan /entry supaya bisa dievaluasi."
    tot = _stat(cl)
    rows = [f"<b>📚 EVALUASI TRADE KAMU ({hari} hari)</b>",
            f"{tot['n']} trade | WR {tot['wr']:.0f}% | rata {tot['avg']:+.2f}R | total {tot['net']:+.2f}R"]

    def grup(judul, kunci, min_n=2, maks=4):
        g = {}
        for c in cl:
            g.setdefault(kunci(c), []).append(c)
        st = [(k, _stat(v)) for k, v in g.items() if len(v) >= min_n]
        if not st:
            return
        st.sort(key=lambda z: -z[1]["avg"])
        rows.append(f"\n<b>{judul}</b>")
        for k, s_ in st[:maks]:
            rows.append(f"{k}: {s_['n']} trade | WR {s_['wr']:.0f}% | rata {s_['avg']:+.2f}R")
        if len(st) > maks:
            k, s_ = st[-1]
            rows.append(f"Terlemah {k}: {s_['n']} trade | rata {s_['avg']:+.2f}R")

    def wib(c):
        return (c.get("fill_ts") or c.get("created_ts") or c.get("closed_ts", 0)) + 7 * 3600000
    hari_nm = ["Minggu", "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu"]
    grup("Asal entry", lambda c: c.get("jalur", "manual").capitalize(), 1)
    grup("Pola", lambda c: c.get("pola") if isinstance(c.get("pola"), str) and c.get("pola") else "manual")
    grup("Koin", lambda c: c["sym"])
    grup("Hari masuk", lambda c: hari_nm[int((wib(c) // 86400000 + 4) % 7)])
    grup("Jam masuk (WIB)", lambda c: f"{int(wib(c) % 86400000 // 3600000) // 4 * 4:02d}-{int(wib(c) % 86400000 // 3600000) // 4 * 4 + 4:02d}")
    rows.append("\n<b>Lot disarankan</b>")
    ada = {c.get("jalur", "manual") for c in cl}
    for j in [j for j in URUT_JALUR if j in ada or j in LOT_DASAR]:
        n = sum(1 for c in cl if c.get("jalur", "manual") == j)
        rows.append(f"{j.capitalize()}: {lot_jalur(j):g}x lot normal" + ("" if n >= 10 else f" (bawaan, baru {n}/10 trade)"))
    return "\n".join(rows)


# ---------------- estimasi waktu, zona emas, analisa posisi ----------------
def estimasi_jam(jarak, atr, tf_jam=4):
    """Perkiraan kasar waktu harga menempuh jarak tertentu dari volatilitas sekarang (pola acak: waktu ~ jarak kuadrat)."""
    if atr <= 0:
        return None
    s1 = atr / math.sqrt(tf_jam)
    return (abs(jarak) / s1) ** 2


def teks_waktu(jam):
    if jam is None:
        return "-"
    if jam < 1:
        return f"±{max(5, int(round(jam * 60 / 5) * 5))} menit"
    if jam < 48:
        return f"±{jam:.0f} jam"
    if jam < 24 * 7:
        return f"±{jam / 24:.0f} hari"
    return "lebih dari seminggu"


def konfirmasi_candle(p, arah):
    """Candle konfirmasi searah: candle berjalan tutup di 60% atas (LONG) atau bawah (SHORT) dan searah,
    atau candle tutup terakhir punya ekor penolakan minimal 40% range dan searah."""
    L = arah == "LONG"
    o, h, l, c = p.get("k_now") or (0, 0, 0, 0)
    rg = h - l
    if rg > 0 and ((c > o and (c - l) / rg >= 0.6) if L else (c < o and (h - c) / rg >= 0.6)):
        return True, "candle berjalan " + ("hijau dan tutup di atas" if L else "merah dan tutup di bawah")
    o, h, l, c = p.get("k_prev") or (0, 0, 0, 0)
    rg = h - l
    if rg > 0 and ((c > o and (min(o, c) - l) / rg >= 0.4) if L else (c < o and (h - max(o, c)) / rg >= 0.4)):
        return True, "candle sebelumnya menolak " + ("turun (ekor bawah panjang)" if L else "naik (ekor atas panjang)")
    return False, "belum ada candle konfirmasi"


def info_zona(r, px=None):
    """Jarak harga ke golden zone, estimasi tersentuh, konfirmasi candle, dan saran MARKET manual bila sudah siap."""
    p = r.get("pasar") or {}
    if not p:
        return None
    arah = p["arah"]
    L = arah == "LONG"
    c = px or r.get("live") or r["close"]
    a = r["atr"]
    t = r["tick"]
    lo, hi = sorted(p["gz"])
    glo, ghi = sorted(p["gp"])
    if (L and c < p["batal"]) or ((not L) and c > p["batal"]):
        return dict(teks=f"Harga sudah tembus batas batal {fp(p['batal'], t)}, setup zona emas gugur", siap=False)
    if lo <= c <= hi:
        jarak, posisi = 0.0, ("di dalam golden pocket" if glo <= c <= ghi else "di dalam golden zone")
    else:
        jarak = ((c - hi) if c > hi else (lo - c)) if L else ((lo - c) if c < lo else (c - hi))
        posisi = None
    out = dict(lo=lo, hi=hi, jarak_pct=abs(jarak) / c * 100 if c else 0, siap=False)
    tf_jam = r["tf_ms"] / 3600000
    if posisi:
        teks = f"GZ {fp(lo, t)}-{fp(hi, t)} | harga {posisi} | batal {fp(p['batal'], t)}"
    else:
        arah_zona = (c > hi) if L else (c < lo)
        if not arah_zona:
            return dict(teks=f"GZ {fp(lo, t)}-{fp(hi, t)} | harga sudah lewat zona ke arah berlawanan", siap=False)
        teks = (f"GZ {fp(lo, t)}-{fp(hi, t)} | jarak {out['jarak_pct']:.2f}% | perkiraan tersentuh "
                f"{teks_waktu(estimasi_jam(jarak, a, tf_jam))} | batal {fp(p['batal'], t)}")
    ok, alasan_c = konfirmasi_candle(p, arah)
    out["konf_candle"] = alasan_c
    if posisi and ok and p.get("btc_ok"):
        base = p["batal"] - a * 0.45 if L else p["batal"] + a * 0.45
        dist = (c - base) if L else (base - c)
        dist = min(max(dist if dist > 0 else a * 1.5, a * 1.0), a * 2.5)
        sl = c - dist if L else c + dist
        tp1 = c + 0.8 * dist if L else c - 0.8 * dist
        lv = (r.get("skill") or {}).get("res" if L else "sup") or []
        tp2 = next((x for x in lv if 1.2 * dist <= (x - c if L else c - x) <= 3 * dist), c + 1.8 * dist if L else c - 1.8 * dist)
        out.update(siap=True, entry=c, sl=sl, tp1=tp1, tp2=tp2)
        teks += (f"\nCandle: {alasan_c}\nSaran MARKET manual: entry {fp(c, t)} | SL {fp(sl, t)} | TP1 {fp(tp1, t)} | "
                 f"TP2 {fp(tp2, t)} | {__import__('qse_modal').teks_kelas(lot_jalur('manual'))}")
    else:
        teks += f"\nCandle: {alasan_c}" + ("" if p.get("btc_ok") else " | BTC belum mengizinkan arah ini")
        # rencana harga tetap diberikan supaya jelas: LIMIT di tengah golden pocket, SL di bawah batas batal
        e = (glo + ghi) / 2
        if posisi:
            e = c
        base = p["batal"] - a * 0.45 if L else p["batal"] + a * 0.45
        dist = (e - base) if L else (base - e)
        dist = min(max(dist if dist > 0 else a * 1.5, a * 1.0), a * 2.5)
        sl = e - dist if L else e + dist
        tp1 = e + 0.8 * dist if L else e - 0.8 * dist
        lv = (r.get("skill") or {}).get("res" if L else "sup") or []
        tp2 = next((x for x in lv if 1.2 * dist <= (x - e if L else e - x) <= 3 * dist), e + 1.8 * dist if L else e - 1.8 * dist)
        out.update(rencana=dict(order="MARKET" if posisi else "LIMIT", entry=e, sl=sl, tp1=tp1, tp2=tp2))
        teks += (f"\nRencana {'MARKET' if posisi else 'LIMIT'} {arah}: entry {fp(e, t)} | SL {fp(sl, t)} | "
                 f"TP1 {fp(tp1, t)} | TP2 {fp(tp2, t)}"
                 f"\n↳ pasang hanya setelah candle konfirmasi searah"
                 + ("" if p.get("btc_ok") else " dan BTC mengizinkan") + ". Kalau candle tutup tembus batal, lewati.")
    out["teks"] = teks
    return out


# ---------- v173 QC 71: pemindaian real-time posisi (candle 15 menit dan 1 jam, volume taker, S/R terdekat) ----------
_LIVE_CACHE = {}


def cek_live(sym, arah, ttl=60):
    """Kondisi pasar detik ini untuk posisi `arah` di `sym`. Return dict(plus, minus, patah, kunci, tick) atau None kalau data gagal.
    patah = candle 1 jam TUTUP di luar ayunan 12 jam terakhir melawan posisi (struktur 1J patah). kunci = level pengaman terdekat."""
    k = (sym, arah)
    c0 = _LIVE_CACHE.get(k)
    if c0 and time.time() - c0[0] < ttl:
        return c0[1]
    try:
        import bybit_fetch as _BF
        import numpy as np
        now = int(time.time() * 1000)
        d15 = _BF._raw(sym, "15", 60); d15 = d15[d15.index + 900000 <= now]
        d60 = _BF._raw(sym, "60", 80); d60 = d60[d60.index + 3600000 <= now]
        if len(d15) < 30 or len(d60) < 30:
            return None
        L = arah == "LONG"
        c15 = d15["close"].values.astype(float); o15 = d15["open"].values.astype(float)
        h60, l60, c60 = (d60[x].values.astype(float) for x in ("high", "low", "close"))
        ema = lambda x, n: __import__("pandas").Series(x).ewm(span=n, adjust=False).mean().values
        e9, e21 = ema(c15, 9)[-1], ema(c15, 21)[-1]
        plus, minus = [], []
        naik15 = e9 > e21
        hijau = int((c15[-3:] > o15[-3:]).sum())
        if naik15 == L:
            plus.append(f"tren 15 menit searah (EMA 9 {'di atas' if naik15 else 'di bawah'} EMA 21, {hijau if L else 3 - hijau} dari 3 candle terakhir searah)")
        else:
            minus.append(f"tren 15 menit melawan (EMA 9 {'di atas' if naik15 else 'di bawah'} EMA 21)")
        lo12, hi12 = float(l60[-13:-1].min()), float(h60[-13:-1].max())
        patah = bool((c60[-1] < lo12) if L else (c60[-1] > hi12))
        sup, res = float(l60[-48:].min()), float(h60[-48:].max())
        kunci = lo12 if L else hi12
        t = tick_of(None, c60[-1])
        if patah:
            minus.append(f"struktur 1 jam PATAH: candle 1J tutup {fp(c60[-1], t)} {'di bawah' if L else 'di atas'} ayunan 12 jam {fp(kunci, t)}")
        else:
            plus.append(f"struktur 1 jam utuh: belum ada candle 1J yang tutup {'di bawah' if L else 'di atas'} {fp(kunci, t)}")
        beli = None
        try:
            rr = requests.get(BYBIT_URL + "/v5/market/recent-trade", params={"category": "linear", "symbol": sym, "limit": 1000}, timeout=10)
            tr = rr.json().get("result", {}).get("list", [])
            if len(tr) >= 100:
                nb = sum(float(x["size"]) * float(x["price"]) for x in tr if x.get("side") == "Buy")
                nt = sum(float(x["size"]) * float(x["price"]) for x in tr)
                beli = nb / nt * 100 if nt > 0 else None
        except Exception:
            beli = None
        if beli is not None:
            if (beli >= 55) if L else (beli <= 45):
                plus.append(f"taker searah: {beli:.0f}% volume {len(tr)} transaksi terakhir adalah beli agresif")
            elif (beli <= 45) if L else (beli >= 55):
                minus.append(f"taker melawan: {beli:.0f}% volume {len(tr)} transaksi terakhir adalah beli agresif")
        out = dict(plus=plus, minus=minus, patah=patah, kunci=kunci, sup=sup, res=res, tick=t, beli=beli)
        _LIVE_CACHE[k] = (time.time(), out)
        return out
    except Exception as ex:
        print("[WARN] cek live", sym, ex)
        return None


def kabar_objektif(it, txt, px=None):
    """v173 QC 71: kabar posisi berbasis data, bukan seruan panik. Fakta pemicu, kondisi real-time, level kunci, dan apa kata uji."""
    arah = it["arah"]; L = arah == "LONG"
    t = it.get("tick") or tick_of(None, it["entry"])
    px = px or harga_live(it["sym"])
    rows = [f"📋 <b>{it['sym']} {arah}</b>", f"• Fakta baru: {txt}"]
    if px and it["status"] != "MENUNGGU":
        rows.append(f"• Posisi sekarang {_r_at(it, px):+.2f}R di harga {fp(px, t)} (entry {fp(it['entry'], t)}, SL {fp(it['sl'], t)})")
    lv = cek_live(it["sym"], arah, ttl=300) if it["status"] != "MENUNGGU" else None
    if lv:
        rows += [f"• {z}" for z in (lv["minus"] + lv["plus"])[:3]]
        rows.append(f"• Level kunci pengaman: {fp(lv['kunci'], lv['tick'])}. Selama candle 1 jam belum tutup {'di bawah' if L else 'di atas'} level itu, struktur masih utuh")
    if it["status"] == "MENUNGGU":
        rows.append("🛠 Order belum terisi. Membatalkan tidak ada ruginya, pertimbangkan batal.")
    elif lv and lv["patah"]:
        rows.append("🛠 Struktur 1 jam sudah patah. SL kamu tetap batas rugi. Jangan tambah posisi. Kalau mau mengurangi risiko, pakai TP 25% atau 50% "
                    "di tombol Kelola Posisi")
    else:
        rows.append("🛠 Tindakan menurut uji: tahan sesuai SL dan TP. Uji 2021-2026 pada jalur robot: keluar atau geser SL ke entry lebih awal "
                    "karena kabar seperti ini menurunkan profit 18%. Ini info, bukan perintah keluar")
    return "\n".join(rows)


@per_orang
def cek_darurat():
    """v174 QC 72: posisi jalan yang BELUM aman (belum kena TP awal) dan sedang untung, lalu di candle 4J terakhir muncul pola candle
    lawan bersama kejenuhan gabungan >= 50% atau bersama CHoCH / MSB lawan: kabar DARURAT sekali per posisi per candle.
    Uji run_v174_rusak: di kondisi ini menahan +0.162 / -0.050 / +0.211 / -0.133R, menutup +0.035 / +0.048 / +0.041 / +0.047R.
    Pola lawan saja TIDAK memicu darurat (menahan +0.07 sampai +0.35R, menutup +0.03R)."""
    import qse_pola as QPL

    def f(d):
        pesan = []
        for it in d["open"].values():
            if it.get("status") != "TERISI":
                continue
            px = harga_live(it["sym"])
            if not px:
                continue
            r = _r_at(it, px)
            if r <= 0.05:
                continue
            tl = QPL.tanda_lawan(it["sym"], it["arah"])
            if not tl or not tl["darurat"]:
                continue
            al = it.setdefault("alert", [])
            kunci = f"darurat{int(time.time() // 14400)}"
            if kunci in al:
                continue
            al.append(kunci)
            t = it.get("tick") or tick_of(None, it["entry"])
            pu = None
            try:
                pu = __import__("qse_modal").pnl_usdt(it, r)
            except Exception as _ex:
                __import__("config").diam("qse_saya.py:4491", _ex)
            st = "OVERSOLD" if it["arah"] == "SHORT" else "OVERBOUGHT"
            pesan.append(f"🚨 <b>DARURAT TP MANUAL / TUTUP SEKARANG: {it['sym']} {it['arah']}</b>\n"
                         f"• Tanda pembalikan di candle 4J terakhir: {tl['alasan']}\n"
                         f"• Pasar {st} {tl['jenuh']:.0f}%" + (" (EKSTREM)" if tl["jenuh"] >= 75 else "") + f". Posisi sekarang {r:+.2f}R"
                         + (f" = {pu:+.2f} USDT" if pu is not None else "") + f" di {fp(px, t)}, belum kena TP awal\n"
                         f"• Amankan sekarang: tombol <b>TP 50%</b> atau <b>TP penuh</b> di Kelola Posisi, sisanya SL ke entry {fp(it['entry'], t)}\n"
                         f"• Angka uji kondisi ini 2023-2026: menutup rata +0.04R di tiap tahun, menahan +0.16 / -0.05 / +0.21 / -0.13R (tidak konsisten)")
        return pesan
    return ubah(f)


@per_orang
def kawal():
    """v175 QC 73: kawal posisi jalan. Harga sudah 70% jalan menuju TP awal (+0.5R) atau titik SL ke entry (jalur tanpa TP sebagian):
    kabar sekali dengan tindakan yang jelas. Dilepas lagi kalau harga mundur jauh, supaya pendekatan berikutnya tetap dikabari."""
    def f(d):
        pesan = []
        for it in d["open"].values():
            if it.get("status") != "TERISI":
                continue
            px = harga_live(it["sym"])
            if not px:
                continue
            r = _r_at(it, px); be = _be(it); tgt = be or 0.5
            al = it.setdefault("alert", [])
            if 0.7 * tgt <= r < tgt and "dekat_tp" not in al:
                al.append("dekat_tp")
                t = it.get("tick") or tick_of(None, it["entry"])
                L = it["arah"] == "LONG"
                lv = it["entry"] + (1 if L else -1) * tgt * _risk0(it)
                pesan.append(f"🎯 <b>{it['sym']} {it['arah']} mendekati {'titik SL ke entry' if be else 'TP awal'}</b>\n"
                             f"• Sekarang {r:+.2f}R di {fp(px, t)}. Target {fp(lv, t)} (+{tgt:g}R), sisa {abs(lv / px - 1) * 100:.1f}%\n"
                             + (f"• Saat tersentuh: geser SL ke entry {fp(it['entry'], t)}. Sisa posisi ikut SL berjalan" if be else
                                (f"• Saat tersentuh: tutup 20% posisi (tombol TP 25% boleh), lalu geser SL ke "
                                 f"{fp(__import__('qse_strat').sl_napas(it['entry'], _risk0(it), it['arah']), t)} (-0.25R, ruang napas). "
                                 f"SL ke entry {fp(it['entry'], t)} baru saat untung +1R ({fp(__import__('qse_strat').lv_lepas(it['entry'], _risk0(it), it['arah']), t)})"
                                 if __import__('qse_strat').BUF_R > 0 else
                                 f"• Saat tersentuh: tutup 20% posisi (tombol TP 25% boleh), lalu geser SL ke entry {fp(it['entry'], t)}"))
                             + "\n• Pasang order TP sebagian di Bybit sekarang supaya tidak terlewat")
            elif r < 0.3 * tgt and "dekat_tp" in al:
                al.remove("dekat_tp")
        return pesan
    return ubah(f)


@per_orang
def cek_patah():
    """v173 QC 71: tiap 5 menit, posisi jalan yang struktur 1 jamnya baru patah dikabari sekali (data, bukan perintah keluar).
    Kabar dilepas lagi kalau struktur pulih, supaya patah berikutnya tetap dikabari."""
    def f(d):
        pesan = []
        for it in d["open"].values():
            if it.get("status") not in ("TERISI", "TP1"):
                continue
            lv = cek_live(it["sym"], it["arah"], ttl=240)
            if not lv:
                continue
            al = it.setdefault("alert", [])
            if lv["patah"] and "patah" not in al:
                al.append("patah")
                if os.environ.get("QSE_KABAR_PATAH", "0") == "1":          # QC 134: bukan aksi teruji, bikin panik, mati bawaan
                    pesan.append(kabar_objektif(it, "struktur 1 jam patah melawan posisi kamu"))
            elif not lv["patah"] and "patah" in al:
                al.remove("patah")
        return pesan
    return ubah(f)


def analisa_lengkap(it, r=None, px=None):
    """Apakah trade kamu masih sesuai analisa robot. Semua faktor dari scan 4J terakhir, jadi vonis hanya berubah
    saat scan baru, tidak naik turun tiap menit. Return dict(vonis, aksi, skor, plus, minus, harga)."""
    r = r or hasil_robot(it["sym"])
    px = px or harga_live(it["sym"])
    if not r:
        return dict(vonis="TIDAK ADA DATA", aksi="Pantau manual.", skor=0, plus=[], minus=["koin belum ada di scan terakhir"],
                    harga="")
    arah = it["arah"]
    L = arah == "LONG"
    p = r.get("pasar") or {}
    a = r["atr"] or 1e-12
    t = r["tick"]
    skor, plus, minus = 0, [], []
    if p.get("arah") == arah:
        skor += 1
        plus.append(f"bias robot masih {arah}")
    elif p.get("arah"):
        skor -= 2
        minus.append(f"bias robot berbalik ke {p['arah']}")
    izin = r.get("izin", "")
    if izin == "LONG dan SHORT" or izin.startswith(arah):
        skor += 1
        plus.append("BTC 4J mengizinkan arah ini")
    else:
        skor -= 1
        minus.append(f"BTC 4J melawan, yang diizinkan {izin}")
    eks = [x for x in r["saran"] if x["eksekusi"]]
    if any(x["arah"] == arah for x in eks):
        skor += 1
        plus.append("ada saran robot EKSEKUSI searah")
    if any(x["arah"] != arah for x in eks):
        skor -= 2
        minus.append("ada saran robot EKSEKUSI berlawanan")
    if p.get("zona_searah") and p.get("arah") == arah:
        skor += 1
        plus.append("harga di zona emas searah")
    if (L and px and px < p.get("batal", 0)) or ((not L) and px and px > p.get("batal", 1e18)):
        skor -= 2
        minus.append(f"struktur patah, harga tembus batas {fp(p['batal'], t)}")
    if r.get("skill"):
        nk = SK.konfirmasi(r["skill"], arah)[0]
        if nk >= 5:
            skor += 1
            plus.append(f"skill tambahan searah {nk}/8")
        elif nk <= 2:
            skor -= 1
            minus.append(f"skill tambahan lemah {nk}/8")
    sk = r.get("siklus") or {}
    if sk.get("c4P") is not None:
        c4 = sk["c4P"]
        if (c4 >= 55) if L else (c4 <= 45):
            skor += 1
            plus.append(f"peluang koin 4 jam searah ({c4:.0f}% naik)")
        elif (c4 <= 45) if L else (c4 >= 55):
            skor -= 1
            minus.append(f"peluang koin 4 jam melawan ({c4:.0f}% naik)")
    fl = (sk.get("aliran") or {}).get("skor")
    if fl is not None:
        if (fl >= 2) if L else (fl <= -2):
            skor += 1
            plus.append("aliran dana searah")
        elif (fl <= -2) if L else (fl >= 2):
            skor -= 1
            minus.append("aliran dana melawan")
    harga = ""
    if px:
        g = ((px - it["entry"]) if L else (it["entry"] - px)) / a
        if g < 0:
            harga = (f"harga {abs(g):.1f} ATR melawan entry, " +
                     ("masih dalam gerak normal 4J" if abs(g) < 1 else "sudah di luar gerak normal 4J"))
    lv = cek_live(it["sym"], arah) if it.get("status") in ("TERISI", "TP1") else None          # QC 71: kondisi detik ini
    if lv:
        skor += len(lv["plus"]) - len(lv["minus"]) - (2 if lv["patah"] else 0)
        plus += lv["plus"]; minus = lv["minus"] + minus
        harga = (harga + ". " if harga else "") + f"level kunci {fp(lv['kunci'], lv['tick'])}"
    if it.get("ikut") or str(it.get("jalur", "")) in JALUR_TERBUKTI():
        vonis = "MASIH SESUAI ANALISA" if skor >= 3 else "MELEMAH" if skor >= 0 else "BERBALIK"
        return dict(vonis=vonis, aksi="Ikuti aturan jalur terbukti: diam, biarkan SL berjalan dan TP jalur bekerja. Vonis ini info saja, "
                    "uji 2021-2026 keluar atau geser SL ke entry lebih awal menurunkan profit.",
                    skor=skor, plus=plus, minus=minus, harga=harga)
    if skor >= 3:
        vonis, aksi = "MASIH SESUAI ANALISA", "Tahan. Biarkan SL dan TP bekerja."
    elif skor >= 0:
        vonis, aksi = "MELEMAH", "Tahan dengan SL tetap, jangan tambah lot. Kalau sudah untung, geser SL ke entry."
    else:
        vonis, aksi = "BERBALIK", (f"Pertimbangkan kurangi risiko: /sl {it['sym'].replace('USDT', '')} {arah.lower()} 50% "
                                   f"atau geser SL lebih dekat dengan /modify.")
    return dict(vonis=vonis, aksi=aksi, skor=skor, plus=plus, minus=minus, harga=harga)


def analisa_posisi(it, r=None, px=None):
    """Bentuk lama: (vonis, alasan, aksi, skor). Alasan yang melawan ditaruh paling depan."""
    a = analisa_lengkap(it, r, px)
    return a["vonis"], ([a["harga"]] if a["harga"] else []) + a["minus"] + a["plus"], a["aksi"], a["skor"]


# ---------------- tahap 2: perkiraan hari, hari ini, pola terbaik, kalibrasi ----------------
HARI_NM = ["Minggu", "Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu"]


def perkiraan_hari(jam):
    """Jam dari sekarang -> 'Selasa malam' (WIB)."""
    if jam is None:
        return "-"
    ts = time.time() + jam * 3600 + 7 * 3600
    d = int((ts // 86400 + 4) % 7)
    h = int(ts % 86400 // 3600)
    bagian = "dini hari" if h < 5 else "pagi" if h < 11 else "siang" if h < 15 else "sore" if h < 18 else "malam"
    return f"{HARI_NM[d]} {bagian}"


def hari_ini_koin(r, arah):
    """Apakah hari ini termasuk hari bagus atau buruk untuk arah ini di koin ini (statistik candle 4J per hari WIB)."""
    mu = ((r.get("siklus") or {}).get("musim") or {}).get("hari") or {}
    semua = mu.get("semua") or {}
    if len(semua) < 5:
        return ""
    hari = HARI_NM[int(((time.time() + 7 * 3600) // 86400 + 4) % 7)]
    if hari not in semua:
        return ""
    urut = sorted(semua.items(), key=lambda z: z[1][0], reverse=(arah == "LONG"))
    rank = [k for k, _ in urut].index(hari)
    avg, wr = semua[hari]
    kelas = "bagus" if rank <= 1 else "buruk" if rank >= len(urut) - 2 else "biasa"
    return (f"Hari ini {hari}: rata candle {avg:+.2f}%, naik {wr:.0f}% | termasuk hari {kelas} untuk {arah} di koin ini "
            f"(terbaik {urut[0][0]}, terburuk {urut[-1][0]})")


def pola_top_teks(r, n=5):
    rows = []
    for p in (r.get("pola_top") or [])[:n]:
        rows.append(f"{p['pola']} {'B' if p['arah'] == 'LONG' else 'S'} | {p['net_r']:+.1f}R | {p['win']}/{p['loss']} | "
                    f"WR {p['wr']:.0f}% | PF {p['pf']:.2f}")
    return rows


def kalibrasi_teks(sym):
    """Angka bot untuk dicocokkan baris per baris dengan DASBOR TradingView di chart 4 jam."""
    sym = sym if sym.endswith("USDT") else sym + "USDT"
    r = hasil_robot(sym)
    if not r:
        return f"{sym} belum ada di scan 4 jam terakhir."
    t = r["tick"]
    rows = [f"<b>KALIBRASI {sym} TF 4J</b>",
            f"Candle uji {(r.get('candle') or 0) - (r.get('mulai') or 0)} (sama dengan angka 'candle' di DASBOR) | "
            f"total {r.get('candle', '-')} candle | "
            f"candle pertama {time.strftime('%d/%m/%Y', time.gmtime((r.get('awal_ts') or 0) / 1000 + 7 * 3600))} | "
            f"mulai uji {time.strftime('%d/%m/%Y %H:%M', time.gmtime((r.get('uji_ts') or 0) / 1000 + 7 * 3600))} WIB",
            f"Baris 16 Rapor robot: {r['rapor']} | {r['trd']}trd WR{r['wr']:.0f} PF{r['pf']:.2f} {r['net_r']:+.1f}R",
            f"Bias {r['bias']} | {r['btc']} | lolos {r.get('lolos', '-')}", "",
            "<b>POLA TERBAIK</b> (minimal 12 trade, sama seperti tabel DASBOR)"] + (pola_top_teks(r) or ["belum ada"]) + ["", "<b>SARAN</b>"]
    if not r["saran"]:
        rows.append("Sm1 sampai Sm5 kosong (mencari pola)")
    for x in r["saran"][:3]:
        rows.append(f"Sm{x['slot']} {x['pola']} | {x['mutu']} {'EKSEKUSI' if x['eksekusi'] else 'TAHAN, ' + x['alasan']} | "
                    f"E {fp(x['entry'], t)} SL {fp(x['sl'], t)} TP1 {fp(x['tp1'], t)} TP2 {fp(x['tp2'], t)}")
    rows.append("\nBandingkan dengan DASBOR di chart 4 jam (baris 16, tabel POLA TERBAIK, kolom Sm1). "
                "Kalau ada yang beda, kirim screenshot DASBOR dan pesan ini ke Claude.")
    return "\n".join(rows)


def sl_aman(r, arah, entry, sl):
    """Cek apakah SL rawan tersentuh ekor candle. Return teks atau ''."""
    w = ((r.get("pola_chart") or {}).get("wick") or {})
    a = r.get("atr") or 0
    if not w or a <= 0:
        return ""
    ekor = w["bawah" if arah == "LONG" else "atas"]
    p = r.get("pasar") or {}
    batal = p.get("batal")
    jarak = abs(entry - sl) / a
    teks = f"Ekor candle koin ini biasanya sampai {ekor:.2f} ATR ({ekor * a / entry * 100:.1f}%)"
    if batal and ((arah == "LONG" and sl > batal - ekor * a) or (arah == "SHORT" and sl < batal + ekor * a)):
        alt = batal - (ekor + 0.1) * a if arah == "LONG" else batal + (ekor + 0.1) * a
        if abs(entry - alt) / a <= 3.0:
            teks += (f". SL {jarak:.1f} ATR rawan kena ekor, SL aman alternatif {fp(alt, r['tick'])} "
                     f"({abs(entry - alt) / entry * 100:.1f}%, kecilkan lot supaya risiko tetap sama)")
    return teks


# ---------------- peringatan dini dan BTC berbalik (dipanggil listener tiap 15 menit) ----------------
def _ema(xs, n):
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e = x * k + e * (1 - k)
    return e


_BTC1 = {}


def btc_1j():
    """Arah BTC 1 jam: close candle tutup terakhir di atas EMA20 = naik. Return (naik|None, ubah 3 jam %).
    Ukuran yang SAMA dipakai gerbang sinyal dan peringatan dini, jadi sinyal tidak lahir melawan BTC lalu langsung diperingatkan."""
    if time.time() - _BTC1.get("t", 0) < 60:
        return _BTC1["naik"], _BTC1["ch3"]
    try:
        btc = _kline("BTCUSDT", "60", 60)
        cls = [x[3] for x in btc[:-1]]
        naik = cls[-1] > _ema(cls[-40:], 20)
        ch3 = (cls[-1] / cls[-4] - 1) * 100 if len(cls) > 4 else 0.0
    except Exception:
        naik, ch3 = None, 0.0
    _BTC1.update(t=time.time(), naik=naik, ch3=ch3)
    return naik, ch3


_AKTIF = {}


def arah_aktif(sym):
    """Semua arah yang sedang aktif di koin ini dari SEMUA jalur: trade kamu, saran robot (utama, 1J, cadangan,
    fib, siklus), momentum dan news, Ichimoku, dan GZH yang menunggu candle tutup. Return list (arah, asal).
    Peta semua koin dibangun sekali per 30 detik supaya loop sinyal tidak membaca file berulang."""
    if time.time() - _AKTIF.get("t", 0) >= 30:
        peta = {}
        tambah = lambda sy, ar, asal: peta.setdefault(sy, []).append((ar, asal))
        for v in _load()["open"].values():
            tambah(v["sym"], v["arah"], "trade kamu")
        try:
            import qse_fixprofit as FX
            for v in FX.load()["open"].values():
                if v["status"] in ("MENUNGGU", "TERISI", "TP1"):
                    tambah(v["sym"], v["arah"], "saran robot")
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4786", _ex)
        try:
            import qse_catat as CT
            for v in CT._baca()["open"]:
                tambah(v["sym"], v["arah"], "saran " + v["jalur"])
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4792", _ex)
        try:
            import qse_ichimoku as IC
            for v in IC.lihat()["open"].values():
                tambah(v["sym"], v["arah"], "Ichimoku")
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4798", _ex)
        try:
            import qse_ob as OB
            for v in OB.lihat()["open"].values():
                tambah(v["sym"], "LONG", "Order Block")
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4804", _ex)
        try:
            import qse_strat as ST
            for k, cfg in ST.STRAT.items():
                for v in ST.lihat(k)["open"].values():
                    tambah(v["sym"], v["arah"], cfg["nama"])
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4811", _ex)
        try:
            import qse_alarm as AL
            for a in AL._lihat()["list"]:
                if a.get("jenis") == "gzh":
                    tambah(a["sym"], "LONG" if a["L"] else "SHORT", "GZH")
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:4818", _ex)
        _AKTIF.update(t=time.time(), peta=peta)
    return list(_AKTIF["peta"].get(sym, []))


def cek_lintas(sym, arah):
    """Penjaga yang sama untuk semua jalur: jangan membalik arah koin yang masih aktif di jalur mana pun,
    dan jangan buka sinyal baru 3 jam sebelum berita besar USD. Return alasan ditahan, kosong bila lolos."""
    lawan = next((asal for a, asal in arah_aktif(sym) if a != arah), None)
    if lawan:
        return f"masih ada {('LONG' if arah == 'SHORT' else 'SHORT')} aktif di koin ini ({lawan}), robot tidak membalik arah"
    bd = berita_depan(3)
    if bd:
        return f"berita besar {bd['judul']} dalam 3 jam"
    return ""


_BD = {}


def berita_depan(jam=3):
    """Berita besar USD dalam `jam` ke depan (kalender ekonomi). None bila tidak ada.
    Kalender dibaca paling sering sekali per menit, gagal pun ditunggu, supaya loop sinyal tidak tertahan."""
    now = int(time.time() * 1000)
    if now - _BD.get("t", 0) >= 60000:
        _BD["t"] = now
        try:
            import qse_berita as BR
            _BD["kal"] = BR.kalender()
        except Exception:
            _BD.setdefault("kal", [])
    return next((e for e in _BD.get("kal", []) if 0 < e["ts"] - now <= jam * JAM), None)


@per_orang
def peringatan_dini(now=None):
    """QC 134 ANALISA ULANG (pengganti peringatan tingkat 1-2-3 yang membuat panik). Uji 2021-2026 jalur terbukti: tutup setengah di
    -0.4R profit turun 18%, keluar di -0.4R turun 37%, keluar di -0.7R turun 19%. Yang terbaik: diam, biarkan SL bekerja.
    Jadi robot hanya mengirim dua jenis pesan, masing-masing sekali per posisi:
    1. Rugi berjalan sudah 40% jalan ke SL: ANALISA ULANG, MASIH AMAN, IKUTI SL (cek ulang sinyal asal, SL, aturan tutup berikutnya).
    2. Sinyal asal sudah selesai atau batal di buku robot padahal posisimu masih jalan: TUTUP SEKARANG (aturan keluar jalur).
    Aturan tutup teruji lain (jam ke-12 rugi >= 0.5R, batas 30 jam, darurat, Hidung Abdul) tetap dikirim oleh pantau() seperti biasa."""
    d = _load()
    jalan = [it for it in d["open"].values() if it["status"] in ("TERISI", "TP1")]
    pesan = []
    if not jalan:
        return pesan
    now = now or time.time()
    tandai = {}
    for it in jalan:
        px = harga_live(it["sym"])
        if not px:
            continue
        kunci = it.get("id", it["sym"])
        L = it["arah"] == "LONG"; t = it.get("tick") or 1e-8; e = it["entry"]
        risk = it.get("risk0") or abs(e - it["sl"]) or 1e-12
        ke_sl = ((e - px) if L else (px - e)) / risk
        jp = jalur_posisi(it["sym"], it["arah"]) if it.get("ikut") else None
        if it.get("ikut") and jp is None:
            if it.get("dini_tutup"):
                continue          # sudah disuruh tutup sekali
            tandai[kunci] = "tutup"
            pesan.append(f"🛑 <b>TUTUP SEKARANG  ·  {it['sym']} {it['arah']}</b>\n"
                         f"Sinyal asal posisi ini sudah selesai di buku robot (kena SL jalur, trailing, atau batas waktu). Alasan entry sudah habis.\n"
                         f"<b>Lakukan:</b> tutup posisi di Bybit (Close, Market), lalu /tutup {it['sym'].replace('USDT', '')} {fp(px, t)}.")
            continue
        try:          # QC 142: koin liar (HMSTR) dikawal lebih rapat, keputusan di 0.3R dan 0.7R
            import qse_liar as LI_
            liar_ = LI_.liar(it["sym"])[0]
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:liar_dini", _ex)
            liar_ = False
        if liar_ and ke_sl >= 0.7 and it.get("dini_yakin") and not it.get("dini_liar2"):
            tandai[kunci] = "liar2"
            pesan.append(f"🐹 <b>KAWAL KOIN LIAR  ·  {it['sym']} {it['arah']}: TETAP TAHAN, JANGAN CL</b>\n"
                         f"Harga {fp(px, t)}, rugi berjalan {-ke_sl:+.2f}R. SL {fp(it['sl'], t)} tetap batas rugi, tidak bisa lebih dari 1R.\n"
                         "📊 Uji khusus koin liar 2022-2026 (run_v262): CL di -0.7R atau sesudah 6-12 jam masih minus tidak lolos 4 periode "
                         "(latih -19R sampai -75R). Koin liar sering balik dari sini.\n"
                         "👉 <b>Keputusan robot: biarkan SL bekerja.</b> Kalau sinyal asal selesai, robot langsung kirim TUTUP SEKARANG.")
            continue
        if ke_sl < (0.3 if liar_ else 0.4) or it.get("dini_yakin"):
            continue
        tandai[kunci] = "yakin"
        sl_now = it["sl"]
        f0 = (it.get("fill_ts") or it.get("created_ts") or now * 1000) / 1000
        jam = (now - f0) / 3600
        cek_ = []
        if jp:
            cek_.append(f"✅ Sinyal asal ({TG_e(jp.get('nama', ''))}) masih berlaku di buku robot. Alasan entry belum batal.")
        else:
            cek_.append("✅ Posisi manual: batas rugimu tetap SL yang kamu pasang.")
        cek_.append(f"✅ SL {fp(sl_now, t)} belum kena. Rugi maksimal sudah dihitung di lot, tidak bisa lebih besar dari itu.")
        if it.get("ikut") and not _be(it) and not it.get("tps_ts") and jam < JAM8:
            cek_.append(f"⏳ Pemeriksaan berikutnya jam ke-{JAM8} ({_jam_wib((f0 + JAM8 * 3600) * 1000)}): kalau saat itu rugi 0.5R atau lebih, "
                        f"robot yang akan menyuruh tutup. Sampai itu, tidak perlu apa-apa.")
        cek_.append("📊 Uji 2021-2026: tutup manual di titik ini menurunkan profit 18 sampai 37%, karena banyak posisi seperti ini balik untung.")
        if liar_:
            cek_.append("🐹 KOIN LIAR (seperti HMSTR). Uji khusus koin liar (run_v262): CL di -0.5R, -0.6R, atau saat koin melawan BTC "
                        "tidak lolos 4 periode (latih -88R, -36R, -3R). Robot kabari lagi di rugi 0.7R.")
        pesan.append(f"🛡 <b>ANALISA ULANG  ·  {it['sym']} {it['arah']}: MASIH AMAN, IKUTI SL</b>\n"
                     f"Harga {fp(px, t)}, rugi berjalan {-ke_sl:+.2f}R. Saya cek ulang:\n" + "\n".join(cek_)
                     + "\n👉 <b>Tidak perlu lakukan apa pun.</b> Kalau posisi harus ditutup, robot akan mengirim <b>TUTUP SEKARANG</b>.")
    if tandai:
        def f(dd):
            for v in dd["open"].values():
                k = v.get("id", v["sym"])
                if tandai.get(k) == "yakin":
                    v["dini_yakin"] = now
                elif tandai.get(k) == "liar2":
                    v["dini_liar2"] = now
                elif tandai.get(k) == "tutup":
                    v["dini_tutup"] = now
        ubah(f)
    return pesan


def psikologis(p):
    """Angka bulat terdekat (kelipatan setengah satuan terbesar) bila jaraknya di bawah 1,5%."""
    if p <= 0:
        return None
    m = 10 ** math.floor(math.log10(p))
    lv = round(p / (m / 2)) * (m / 2)
    return lv if lv > 0 and abs(lv - p) / p <= 0.015 else None


def fib_teks(r):
    """Fib retracement 0.618/0.65, extension, dan angka psikologis untuk koin ini."""
    p = r.get("pasar") or {}
    if not p.get("fib_hi"):
        return ""
    t = r["tick"]
    c = r.get("live") or r["close"]
    lo, hi = sorted(p["gp"])
    naik = p["leg"] == "naik"
    tx = (f"Fib kaki {'naik' if naik else 'turun'} {fp(p['fib_lo'], t)}-{fp(p['fib_hi'], t)} | 0.618-0.65 {fp(lo, t)}-{fp(hi, t)}"
          + (" (harga di sini)" if lo <= c <= hi else f" (jarak {min(abs(c - lo), abs(c - hi)) / c * 100:.1f}%)")
          + f" | extension 1.272 {fp(p['e127'], t)}, 1.618 {fp(p['e161'], t)}")
    ps = psikologis(c)
    if ps:
        tx += f" | dekat angka psikologis {fp(ps, t)}"
    return tx


def nilai_gzh(r):
    """Skor setup Golden Zone Hunter 0-100 dari semua aspek. Return (skor, arah, alasan_plus, alasan_minus, bt)."""
    g = r.get("gzh") or {}
    L = g.get("puncak")
    arah = "LONG" if L else "SHORT"
    bt = g.get("bt") or {}
    if bt.get("n", 0) < 8 and g.get("bt1j"):
        bt = g["bt1j"]
    plus, minus, sk = [], [], 0
    if bt.get("n", 0) >= 8 and bt["pf"] >= 1.5 and bt["wr"] >= 55:
        sk += 30
        plus.append(f"backtest GZH koin ini kuat ({bt['n']}x, WR {bt['wr']:.0f}%, PF {bt['pf']:.2f})")
    elif bt.get("n", 0) >= 8 and bt["pf"] >= 1.2:
        sk += 20
        plus.append(f"backtest GZH koin ini untung ({bt['n']}x, WR {bt['wr']:.0f}%, PF {bt['pf']:.2f})")
    else:
        minus.append(f"backtest GZH koin ini belum terbukti ({bt.get('n', 0)}x, WR {bt.get('wr', 0):.0f}%, "
                     f"PF {bt.get('pf', 0):.2f})")
    p = r.get("pasar") or {}
    if p.get("arah") == arah:
        sk += 15
        plus.append(f"bias robot {arah} searah")
    else:
        minus.append(f"bias robot {p.get('arah', '-')}, berlawanan")
    izin = r.get("izin", "")
    if izin == "LONG dan SHORT" or izin.startswith(arah):
        sk += 10
        plus.append("BTC 4J mengizinkan")
    else:
        minus.append(f"BTC 4J melawan ({izin})")
    if r.get("skill"):
        nk = SK.konfirmasi(r["skill"], arah)[0]
        sk += round(nk / 8 * 15)
        (plus if nk >= 5 else minus).append(f"skill tambahan {nk}/8")
    si = r.get("siklus") or {}
    c4, cd = si.get("c4P"), si.get("cDP")
    if c4 is not None and cd is not None:
        if (c4 >= 55 and cd >= 50) if L else (c4 <= 45 and cd <= 50):
            sk += 10
            plus.append(f"peluang 4J {c4:.0f}% naik, harian {cd:.0f}%")
        else:
            minus.append(f"peluang 4J {c4:.0f}% naik, harian {cd:.0f}%")
    fl = (si.get("aliran") or {}).get("skor")
    if fl is not None and ((fl >= 1) if L else (fl <= -1)):
        sk += 5
        plus.append("aliran dana searah")
    try:
        import qse_makro as MK
        if MK.kali_lot(arah) >= 1:
            sk += 5
        else:
            minus.append("tekanan makro AS untuk LONG")
    except Exception:
        sk += 5
    return min(100, sk), arah, plus, minus, bt


GZH_DEKAT_ATR = 0.5      # peringatan GZH MENDEKAT saat harga tinggal 0.5 ATR dari 0.618
GZH_MAKS_HARI = 4        # sinyal sentuh GZH paling banyak per hari (WIB), supaya tidak banjir saat pasar bergerak serentak
GZH_SKOR_DEKAT = 80      # (lama) peringatan MENDEKAT hanya untuk setup skor tinggi
_BTC_GZ = {}


def gzh_searah(arah, close, e200):
    """Syarat GZH dari uji 6 tahun 111 koin: searah tren besar (close vs EMA 200 4J) dan searah BTC 4J (close vs EMA 50).
    Return (lolos, alasan)."""
    L = arah == "LONG"
    if e200 and ((close > e200) != L):
        return False, f"lawan tren besar (harga {'di bawah' if L else 'di atas'} EMA 200)"
    if time.time() - _BTC_GZ.get("t", 0) > 600:
        try:
            import qse_strat as ST
            _BTC_GZ.update(t=time.time(), naik=ST.btc_naik())
        except Exception:
            _BTC_GZ.update(t=time.time(), naik=None)
    bn = _BTC_GZ.get("naik")
    if bn is not None and bn != L:
        return False, f"BTC 4J {'turun' if L else 'naik'} (di {'bawah' if L else 'atas'} EMA 50)"
    return True, ""


def sentuh_fib(min_skor=70):
    """Notif saat harga menyentuh 0.618 Golden Zone Hunter, hanya bila setup layak:
    sentuhan pertama di kaki fib itu, datang dari sisi 0, skor semua aspek minimal 70 dan backtest GZH koin ini untung.
    Satu koin paling sering sekali per 24 jam."""
    if os.environ.get("QSE_GZH", "0") != "1":
        return []          # v150: GZH dimatikan 5 Nov 2026. Uji 183 koin 2025-2026 sekitar impas sampai negatif (QC 44, 53). QSE_GZH=1 menyalakan
    try:
        with open(os.path.join(STATE_DIR, "screening_terbaru.json")) as f:
            lama = json.load(f)
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5033", _ex)
        return []
    cal = [r for r in lama if r.get("tf", "240") == "240" and r.get("gzh") and not r["gzh"].get("sudah")]
    if not cal:
        return []
    harga = harga_semua()
    fpath = os.path.join(STATE_DIR, "sentuh_fib.json")
    try:
        with open(fpath) as f:
            st = json.load(f)
    except Exception:
        st = {}
    px_lama, sudah, koin = st.get("px", {}), st.get("sudah", {}), st.get("koin", {})
    dekat = st.get("dekat", {})
    sinyal = st.get("sinyal", {})          # sinyal GZH terkirim, untuk asal entry dan skor di /status
    hari = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
    jatah = st.get("jatah", {}) if st.get("jatah", {}).get("hari") == hari else {"hari": hari, "n": 0}
    now = time.time()
    out = []
    try:
        cal.sort(key=lambda r: -nilai_gzh(r)[0])          # jatah harian dipakai setup skor tertinggi dulu
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5054", _ex)
    for r in cal:
        sym, px = r["symbol"], harga.get(r["symbol"])
        if not px:
            continue
        g, t = r["gzh"], r["tick"]
        lv = g["levels"]
        L = g["puncak"]
        e = lv["0.618"]
        p0 = px_lama.get(sym)
        px_lama[sym] = px
        kunci = f"{sym}|{g['start']:.10g}|{g['end']:.10g}"
        if kunci not in sudah and kunci not in dekat and now - koin.get(sym, 0) >= 86400:
            a0 = g.get("atr") or r["atr"]
            jr = ((px - e) if L else (e - px)) / a0 if a0 else 99.0
            if 0 < jr <= GZH_DEKAT_ATR:          # peringatan persiapan, sekali per kaki fib
                dekat[kunci] = int(now)
                sk0, ar0, _, _, bt0 = nilai_gzh(r)
                if (TAMPIL_SEMUA or gzh_searah(ar0, r["close"], r.get("e200"))[0]) and jatah["n"] < GZH_MAKS_HARI:
                    out.append(f"👀 <b>GZH MENDEKAT {sym} {ar0}</b> | skor setup {sk0}/100\n"
                               f"Harga {fp(px, t)}, tinggal {jr:.1f} ATR ({abs(px - e) / px * 100:.1f}%) dari fib 0.618 di "
                               f"{fp(e, t)}. Siapkan order. Aku kabari lagi saat harga menyentuh dan saat candle 4J tutup.")
        if p0 is None or kunci in sudah:
            continue
        datang = (p0 > e >= px) if L else (p0 < e <= px)
        if not datang:
            continue
        sudah[kunci] = int(now)          # kaki ini sudah tersentuh, tidak dipakai lagi
        if now - koin.get(sym, 0) < 86400:
            continue
        skor, arah, plus, minus, bt = nilai_gzh(r)
        ok_s, why_s = gzh_searah(arah, px, r.get("e200"))
        if not TAMPIL_SEMUA and not ok_s:
            print(f"[GZH] {sym} {arah} disentuh, tidak dikirim: {why_s}")
            continue
        why = cek_lintas(sym, arah)
        if why:
            print(f"[GZH] {sym} {arah} ditahan: {why}")
            continue
        if jatah["n"] >= GZH_MAKS_HARI:
            print(f"[GZH] {sym} skor {skor} tidak dikirim, jatah {GZH_MAKS_HARI} sinyal hari ini habis")
            continue
        jatah["n"] += 1
        koin[sym] = int(now)
        a = g.get("atr") or r["atr"]
        sl = lv["1.0"] - 0.2 * a if L else lv["1.0"] + 0.2 * a
        sinyal[sym] = dict(arah=arah, entry=e, sl=sl, tp1=lv["0.0"], tp2=lv["0.0"], skor=skor, t=int(now))
        _, tkb, ik, lot_b = boleh_ikut("saran GZH", arah, skor)
        jam_k = time.strftime("%H:%M", time.gmtime((int(now // 14400) + 1) * 14400 + 7 * 3600))
        out.append(f"👀 <b>GZH DISENTUH  ·  {sym} {arah}</b>\n"
                   f"Belum entry. Tunggu candle 4J tutup jam {jam_k} WIB.\n"
                   f"Kalau tutup {'di atas' if L else 'di bawah'} {fp(e, t)} dan masih searah tren dan BTC, robot kirim "
                   f"GZH TERKONFIRMASI dengan entry dan SL.")
        try:
            import qse_alarm as _AL
            _AL.tambah_gzh(sym, L, e, sl, lv["0.0"], lv["0.0"], t, skor=skor, wr=bt.get("wr"), dikirim=True)
        except Exception as ex:
            print("[WARN] gzh tunggu", ex)
    batas = now - 7 * 86400
    with open(fpath + ".tmp", "w") as f:
        json.dump(dict(px=px_lama, sudah={k: v for k, v in sudah.items() if v > batas},
                       dekat={k: v for k, v in dekat.items() if v > batas},
                       koin={k: v for k, v in koin.items() if v > batas},
                       sinyal={k: v for k, v in sinyal.items() if v["t"] > now - 3 * 86400}, jatah=jatah), f)
    os.replace(fpath + ".tmp", fpath)
    return out[:5]


def _st_txt(nama, b, tf=""):
    if not b or not b.get("n"):
        return f"{nama}: belum pernah muncul di sejarah koin ini"
    nilai = "untung" if b["pf"] >= 1.2 else "impas" if b["pf"] >= 0.95 else "rugi"
    return (f"{nama}: {int(b['n'])}x | WR {b['wr']:.0f}% | PF {b['pf']:.2f} | rata {b['avg']:+.2f}R"
            + (f" ({tf})" if tf else "") + f", {nilai}" + (" (sampel kecil)" if b["n"] < 8 else ""))


def backtest_teks(r):
    """Backtest semua teknik di koin ini, supaya tidak ada koin tanpa data uji."""
    rows = ["<b>Backtest semua teknik di koin ini</b>"]
    rows.append(f"Robot DASBOR v150 (pelacak 5 saran, sama dengan DASBOR): {r['trd']} trade | WR {r['wr']:.0f}% | "
                f"PF {r['pf']:.2f} | {r['net_r']:+.1f}R"
                + (", koin ini masih baru jadi pelacak belum sempat entry" if r["trd"] == 0 else ""))
    pt = r.get("pola_top") or r.get("pola_kecil") or []
    if pt:
        rows.append("90 pola terbaik: " + ", ".join(f"{p['pola']} {'B' if p['arah'] == 'LONG' else 'S'} "
                                                  f"{p['win']}/{p['loss']} {p['net_r']:+.1f}R" for p in pt[:3])
                    + (" (sampel kecil)" if not r.get("pola_top") else ""))
    g = r.get("gzh") or {}
    if g.get("bt"):
        rows.append(_st_txt("Golden Zone Hunter", g["bt"], g["bt"].get("tf", "4J")))
        if g.get("bt1j"):
            rows.append(_st_txt("Golden Zone Hunter", g["bt1j"], "1J, karena sampel 4J sedikit"))
    ch = (r.get("pola_chart") or {}).get("chart") or {}
    if ch.get("n"):
        rows.append(f"Chart pattern {ch['nama']}: {ch['n']}x, berhasil {ch['wr']:.0f}%")
    try:
        import qse_uji as QU
        u = QU.uji_koin(r["symbol"], r["tick"])
        tf = u.get("tf", "4J")
        rows += [_st_txt("Zona emas + skill (cadangan)", u["cadangan"], tf), _st_txt("Fib golden pocket", u["fib"], tf),
                 _st_txt("Siklus pola kembar", u["siklus"], tf)]
    except Exception as ex:
        rows.append(f"Uji zona emas, fib, dan siklus gagal dihitung: {str(ex)[:80]}")
    rows.append("PF di atas 1.2 artinya teknik itu untung di koin ini. Di bawah 1, teknik itu sering rugi di sini.")
    return "\n".join(rows)


@per_orang
def cek_limit(now=None):
    """QC 128: order LIMIT yang belum terisi dari sinyal jalur. Kalau sinyalnya sudah tidak berlaku (buku jalur robot sudah menutup
    sinyal itu, atau lewat batas waktu entry valid di kartu), robot mengabari sekali: BATALKAN LIMIT. Return list teks."""
    import qse_strat as ST
    now = now or time.time()
    pesan = []

    def f(d):
        for it in d["open"].values():
            if it.get("status") != "MENUNGGU" or not it.get("ikut") or it.get("batal_kabar"):
                continue
            k = ST.kunci_jalur(it["ikut"]); jp = jalur_posisi(it["sym"], it["arah"]); why = None
            if jp is None:
                why = "sinyal jalurnya sudah selesai di buku robot (kena SL, TP, atau batal), jadi alasan entry sudah hilang"
            else:
                b = ST.batas_masuk(jp, k)
                if b and now > b[2]:
                    why = (f"lewat batas waktu entry valid ({time.strftime('%d/%m %H:%M', time.gmtime(b[2] + 7 * 3600))} WIB). "
                           f"Uji entry telat: sesudah batas ini untungnya hilang")
            if why:
                it["batal_kabar"] = now
                kd = it["sym"].replace("USDT", "")
                pesan.append(f"🚫 <b>BATALKAN LIMIT  ·  {it['sym']} {it['arah']}</b>\n"
                             f"↳ Order LIMIT di {fp(it['entry'], it.get('tick') or 0.0001)} belum terisi, dan {why}.\n"
                             f"<b>Lakukan:</b> di Bybit buka Orders, Cancel order {it['sym']}. Lalu ketik /batal {kd} supaya robot berhenti memantau.")
    ubah(f)
    return pesan


SL_RUTIN_MENIT = int(os.environ.get("QSE_SL_RUTIN", "20") or 20)          # QC 124: 0 = mati. QC 134: tiap 20 menit (dulu 40)


@per_orang
def peta_sl():
    """QC 124: peta SL rutin tiap 40 menit untuk semua posisi jalan. Isi: harga sekarang, untung dalam R, SL yang berlaku sekarang,
    dan langkah SL berikutnya (TP 20% lalu -0.25R, lalu entry di +1R). Info saja, aturan SL tidak berubah. Return [teks] atau []."""
    import qse_strat as ST
    jalan = [it for it in _load()["open"].values() if it["status"] in ("TERISI", "TP1")]
    rows = []
    for it in sorted(jalan, key=lambda v: v["sym"]):
        try:
            t = it.get("tick") or tick_of(None, it["entry"])
            L = it["arah"] == "LONG"; e = it["entry"]; r0 = _risk0(it)
            jp = jalur_posisi(it["sym"], it["arah"])
            sl = sl_terbaru(it, jp)
            px = harga_live(it["sym"])
            r = _r_at(it, px) if px else None
            ik = "🟢" if L else "🔴"
            kep = f"{ik} <b>{it['sym']} {it['arah']}</b>" + (f"  ·  harga {fp(px, t)} ({r:+.2f}R)" if px else "")
            if abs(sl - e) <= t * 0.5 or ((sl > e) if L else (sl < e)):
                tahap = "✅ SL sudah di entry atau lebih maju. Posisi aman, ikuti SL berjalan."
            elif it.get("tps_ts") and it.get("napas") and not it.get("lepas_ts"):
                lp = ST.lv_lepas(e, r0, it["arah"])
                tahap = (f"🫁 Tahap 2 ruang napas. Saat harga {fp(lp, t)} (+{ST.BUF_LEPAS:g}R): geser SL ke entry {fp(e, t)}"
                         + (f", sisa {abs(lp / px - 1) * 100:.1f}%" if px else ""))
            elif it.get("ikut") and _be(it) and not it.get("tps_ts"):
                lv_ = e + (1 if L else -1) * _be(it) * r0
                tahap = f"⏳ Tahap 1. Saat harga {fp(lv_, t)} (+{_be(it):g}R): geser SL ke entry {fp(e, t)}" + (f", sisa {abs(lv_ / px - 1) * 100:.1f}%" if px else "")
            elif it.get("ikut") and not it.get("tps_ts"):
                tps = ST.tp_sebagian(e, _sl_awal(it), it["arah"])
                tahap = (f"⏳ Tahap 1. Saat harga {fp(tps, t)} (+{ST.tps_r(it['arah']):g}R): tutup 20%, lalu SL ke "
                         + (f"{fp(ST.sl_napas(e, r0, it['arah']), t)} (-{ST.BUF_R:g}R). Entry baru di +{ST.BUF_LEPAS:g}R" if not ST.tps_langsung_entry(it["arah"]) else f"entry {fp(e, t)}")
                         + (f". Sisa {abs(tps / px - 1) * 100:.1f}%" if px else ""))
            else:
                tahap = "Posisi manual. SL ikuti rencana kamu sendiri."
            if it.get("ikut"):          # QC 134: status analisa ulang di tiap peta, konsisten dengan pesan ANALISA ULANG
                tahap += ("\n✅ Analisa ulang: sinyal asal masih berlaku, ikuti SL. Tidak perlu apa-apa." if jp else
                          "\n🛑 Sinyal asal sudah selesai di buku robot: <b>TUTUP SEKARANG</b>.")
            rows.append(kep + f"\n🛑 <b>SL sekarang {fp(sl, t)}</b>\n" + tahap)
        except Exception as ex:
            print("[WARN] peta SL", it.get("sym"), ex)
    if not rows:
        return []
    return ["🧭 <b>QSE v150 | PETA SL RUTIN</b>\nTiap " + str(SL_RUTIN_MENIT) + " menit, posisi dianalisa ulang. Samakan SL di Bybit dengan angka ini.\n\n" + "\n\n".join(rows)]


def _robot_lain():
    """QC 197: posisi robot di luar buku catatan (SHORT saat BTC crash), '' kalau tidak ada."""
    try:
        import qse_auto as AU
        return AU.tanpa_buku()
    except Exception as ex:
        __import__("config").diam("qse_saya.py:robot_lain", ex)
        return ""


def kartu_sl(tidur=False):
    """Kartu SL terbaru semua posisi kamu, dipakai untuk pin SL tiap 4J, /tidur, dan pesan jam 22:00 WIB.
    Uji 2021-2026 jalur trailing (Ichimoku, EMA, RSI, MSB, 16.7 ribu trade, data 1 jam):
    geser SL tiap candle 4J +1933R PF 1.26, geser terlewat saat tidur 22-06 WIB +2102R PF 1.28,
    Trailing Stop Bybit jarak tetap 3 ATR +2474R PF 1.31. Return (teks, tanda) atau ("", None)."""
    jalan = [it for it in _load()["open"].values() if it["status"] in ("TERISI", "TP1")]
    if not jalan:
        return "", None
    rows, tanda = [], []
    for it in sorted(jalan, key=lambda v: (v.get("oleh") or "", v["sym"])):
        t = it.get("tick") or 1e-8
        jp = jalur_posisi(it["sym"], it["arah"])
        L = it["arah"] == "LONG"
        e = it["entry"]
        # SL milik orang itu sendiri: ikut SL jalur kalau lebih maju, tidak pernah mundur (setelah TP sebagian SL di entry).
        # Fungsi yang sama dipakai /status, jadi angka SL di kartu ini dan di /status selalu sama.
        sl = sl_terbaru(it, jp)
        tanda.append((it.get("oleh") or "", it["sym"], it["arah"], round(sl, 10)))
        ik = "🟢" if L else "🔴"
        siapa = f"  ·  👤 {TG_e(it['oleh'])}" if it.get("oleh") else ""
        pc = ((sl - e) if L else (e - sl)) / e * 100 if e else 0.0
        rows_sl = [f"🛑 <b>SL {fp(sl, t)}</b> (" + ("di entry, aman" if abs(pc) < 0.01 else f"{pc:+.1f}% dari entry"
                   + (", untung terkunci" if pc > 0 else "")) + ")"
                   + (f"  ·  SL manual, SL jalur {fp(jp['sl'], t)}" if jp and it.get("sl_manual") and abs(jp["sl"] - sl) > 1e-12 else "")]
        if jp and it.get("ikut") and not it.get("tps_ts") and _be(it):
            lv_ = e + (1 if L else -1) * _be(it) * _risk0(it)
            rows_sl.append(f"🔒 <b>SL ke entry saat harga {fp(lv_, t)}</b> (+{_be(it):g}R), belum kena. Tanpa TP sebagian")
        elif jp and it.get("ikut") and not it.get("tps_ts"):
            try:
                import qse_strat as ST
                tps = ST.tp_sebagian(e, e - (1 if L else -1) * _risk0(it), it["arah"])
                rows_sl.append(f"💰 <b>TP 20% di {fp(tps, t)}</b> belum kena. Setelah kena, <b>pindahkan SL ke "
                              + (f"{fp(__import__('qse_strat').sl_napas(e, _risk0(it), it['arah']), t)} (-0.25R)</b>, ke entry saat untung +1R"
                                 if not __import__('qse_strat').tps_langsung_entry(it["arah"]) else f"entry {fp(e, t)}</b>"))
            except Exception as _ex:
                __import__("config").diam("qse_saya.py:5273", _ex)
        elif it.get("be_ts"):
            rows_sl.append("🔒 SL sudah ke entry (+0.4R)")
        elif it.get("tps_ts"):
            rows_sl.append("💰 TP sebagian 20% sudah kena")
        try:
            bw = batas_waktu(it)
            if bw and not sudah_aman(it):
                t8 = waktu_jam8(it)
                if t8 and "jam8" not in it.get("alert", []) and t8 > int(time.time() * 1000):
                    rows_sl.append(f"🛡 <b>Jam ke-{JAM8} {_jam_wib(t8)}</b>: belum kena TP dan harga melawan, SL naik ke {fp(sl_jam8(it), t)} (separuh jarak SL)")
                rows_sl.append(f"⏳ <b>Batas waktu {_jam_wib(bw)}</b>: belum kena TP sampai saat itu, tutup market")
        except Exception as ex:
            print("[WARN] batas waktu kartu SL", ex)
        if jp and not jp.get("tp"):
            jarak = jarak_trailing(it, jp)          # termasuk MSB setelah untung 2R: trailing 5% harga
            rows.append(f"{ik} <b>{it['sym']} {it['arah']}</b>  ·  {TG_e(jp['nama'])}{siapa}\n" + "\n".join(rows_sl) + "\n"
                        f"<pre>{it['sym']} {it['arah']}\nSL       {fp(sl, t)}\nTrailing {fp(jarak, t)} ({jarak / e * 100:.1f}%)</pre>\n"
                        f"Pasang Trailing Stop Bybit jarak {fp(jarak, t)}. Bybit menggeser SL sendiri, aman ditinggal tidur.")
        elif jp:
            rows.append(f"{ik} <b>{it['sym']} {it['arah']}</b>  ·  {TG_e(jp['nama'])}{siapa}\n" + "\n".join(rows_sl) + "\n"
                        f"<pre>{it['sym']} {it['arah']}\nSL {fp(sl, t)}\nTP {fp(jp['tp'], t)}</pre>\n"
                        "SL dan TP tetap. Pastikan keduanya terpasang di Bybit, lalu tinggal saja.")
        else:
            rows.append(f"{ik} <b>{it['sym']} {it['arah']}</b>  ·  manual{siapa}\n" + "\n".join(rows_sl) + "\n"
                        f"<pre>{it['sym']} {it['arah']}\nSL  {fp(sl, t)}\nTP1 {fp(it['tp1'], t)}\nTP2 {fp(it['tp2'], t)}</pre>\n"
                        "Pastikan SL terpasang di Bybit.")
    kepala = ("😴 <b>QSE v150 | SIAP TIDUR</b>\nCek tiap posisi di bawah, samakan di Bybit, lalu tinggal tidur."
              if tidur else "📌 <b>QSE v150 | SL TERBARU POSISI KAMU</b>\nDisematkan dan diperbarui tiap candle 4J tutup.")
    kaki = ("Kenapa aman: semua SL tersimpan di server Bybit, jalan walau HP mati. Uji 2021-2026: Trailing Stop Bybit "
            "PF 1.31, geser manual tiap 4J PF 1.26, geser terlewat saat tidur PF 1.28. Tidur tidak merugikan.\n"
            "Sinyal jam 23:00 dan 03:00 WIB masih bisa kamu ikuti pagi di laporan 07:05, selama harga masih dekat entry robot."
            ) if tidur else "Untuk jalur tanpa TP, Trailing Stop Bybit lebih bagus dari geser manual (uji 2021-2026: PF 1.31 lawan 1.26)."
    return kepala + "\n\n" + "\n\n".join(rows) + "\n\n" + kaki, tanda


def TG_e(x):
    import telegram_notify as TG
    return TG.e(x)


def sinyal_jalur(jam=False, hanya_lapis=False):
    """/scan dan /sinyal4j: sinyal jalur terbukti yang bisa diikuti SEKARANG, aturan sama dengan pesan 4 jam:
    sinyal maks 2 candle 4J dan harga masih dalam 0.5R dari entry robot (EMA, RSI, McGinley, SnR, SMC, Ichimoku),
    MSB, Order Block, dan GZH hanya sinyal candle terakhir. Koin yang kamu pegang tidak ditampilkan."""
    import qse_strat as ST
    try:
        import qse_catat as CT
        import qse_modal as MD
        r7 = CT.rem7()
        rem7_teks = (f"🧯 <b>REM 7 HARI AKTIF</b>: trade kertas robot 7 hari terakhir {r7['n']} trade, rugi setara "
                     f"{abs(r7['total_r']):.1f} kali SL penuh. Hanya sinyal NILAI 10 yang ditampilkan, pakai setengah lot. "
                     "Normal lagi otomatis saat total 7 hari pulih.") if r7["aktif"] else ""
    except Exception as ex:
        print("[WARN] rem 7 hari sinyal4j", ex)
        rem7_teks = ""
    sumber = []
    try:
        import qse_ichimoku as IC
        sumber.append(("ichimoku", "Ichimoku", IC.lihat()["open"].values()))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5334", _ex)
    try:
        import qse_ob as OB
        sumber.append(("orderblock", "Order Block", OB.lihat()["open"].values()))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5339", _ex)
    for k, cfg in ST.STRAT.items():
        sumber.append((k, cfg["nama"], ST.lihat(k)["open"].values()))
    telat_ok = {"ema_short", "rsi_vol", "mcginley", "snr_vol", "smc_choch", "ichimoku"}
    # Pesan grup (tanpa pengirim): koin disembunyikan hanya kalau SEMUA orang sudah memegangnya. Kalau hanya sebagian, sinyal
    # tetap tampil dan tiap orang yang memegang diberi baris sendiri. Perintah dari satu orang: hanya miliknya.
    pegang_per = {}
    if uid_aktif() is None:
        for u in daftar_pengguna():
            pegang_per[u] = {v["sym"] for v in _baca(_path_uid(u))["open"].values() if v["status"] in ("TERISI", "TP1")}
        pegang = set.intersection(*pegang_per.values()) if pegang_per else set()
    else:
        pegang = {v["sym"] for v in _load()["open"].values() if v["status"] in ("TERISI", "TP1")}
    now = time.time()
    tutup = int(now // 14400) * 14400
    try:
        btc_up = ST.btc_naik()          # BTC 4J di atas EMA 50: sinyal searah BTC ditaruh paling atas
    except Exception:
        btc_up = None
    n_otak = 0
    penuh, n_penuh = set(), 0
    if uid_aktif() is not None:
        try:
            import qse_modal as MD
            penuh = set(MD.status().get("penuh_arah") or [])          # posisi berisiko searah kamu sudah maks
        except Exception as ex:
            print("[WARN] batas searah", ex)
    kartu = []
    tel_ = []             # QC 171: calon TELAT PULLBACK (sinyal 1-2 candle lalu yang masih valid)
    batal_ = []           # QC 72: sinyal yang dibatalkan karena struktur berubah atau kapok
    dipakai = []          # sinyal yang sudah kamu pakai dan keluar rugi atau impas: tidak ditawarkan lagi
    for k, nama, items in sumber:
        for it in items:
            if it["sym"] in pegang:
                continue
            ph = pernah_dipakai(it["sym"], it["arah"], it.get("t"), uid=uid_aktif()) if uid_aktif() is not None else None
            if ph:
                dipakai.append(f"{it['sym']} {it['arah']} ({ph['why']} {ph['result_r']:+.2f}R)")
                continue
            L = it["arah"] == "LONG"
            t = it.get("tick") or 1e-8
            baru = it.get("t", 0) >= tutup - 60
            px = harga_live(it["sym"]) or 0
            risk = it.get("risk") or abs(it["entry"] - it.get("sl0", it["sl"]))
            d = ((px - it["entry"]) * (1 if L else -1) / risk) if (px and risk) else None
            umur = (now - it.get("t", now)) / 14400
            sl = it["sl"]
            if baru and d is not None:
                baru = abs(d) <= 0.5 and ((px > sl) if L else (px < sl))       # harga sudah lari: tidak ditampilkan
            masih = (k in telat_ok and umur <= ST.umur_maks(k) and d is not None and abs(d) <= 0.5 and ((px > sl) if L else (px < sl))
                     and not (it.get("tp") and ((px >= it["tp"]) if L else (px <= it["tp"]))))
            if it.get("uji_live"):
                continue          # QC 74: kelompok uji live (rugi di uji mundur), dicatat robot, tidak ditawarkan
            if it.get("otak_saring"):
                n_otak += 1
                continue          # disaring otak robot: dicatat, tidak ditawarkan
            if it["arah"] in penuh:
                n_penuh += 1
                continue          # posisi berisiko searah kamu sudah maks
            if masih and not baru:
                masih = not sl_tersentuh(it, it.get("sl0", sl))          # SL awal robot sudah tersentuh sejak sinyal: tidak valid
            if not (baru or masih):
                continue
            # v174 QC 72: sinyal candle sebelumnya yang strukturnya berubah DIBATALKAN, tidak pernah dikirim ulang sebagai kelas ringan
            if it.get("batal"):
                batal_.append(f"{it['sym']} {it['arah']} ({nama}: {it['batal']})")
                continue
            try:
                kp_ = __import__("qse_nyawa").kapok(it["sym"], it["arah"])
            except Exception:
                kp_ = ""
            if kp_:
                batal_.append(f"{it['sym']} {it['arah']} ({nama}: {kp_})")
                continue
            tl_ = None
            if not baru:
                try:
                    tl_ = __import__("qse_pola").tanda_lawan(it["sym"], it["arah"])
                except Exception:
                    tl_ = None
                if tl_ and tl_["batal"]:
                    batal_.append(f"{it['sym']} {it['arah']} ({nama}: {tl_['alasan']})")
                    continue
            if it.get("tp"):
                tp = fp(it["tp"], t)
            else:
                jr = it.get("trail_atr", 3.0) / it.get("sl_atr", 2.0) * risk if risk else 0
                tp = (f"tanpa, Trailing Stop Bybit Retracement {fp(jr, t)}" if jr
                      else "tanpa, pakai SL berjalan")
            ket = ("🆕 sinyal candle ini" if baru else
                   f"harga sekarang {abs(px / it['entry'] - 1) * 100:.1f}% {'di atas' if px > it['entry'] else 'di bawah'} entry robot "
                   f"{fp(it['entry'], t)}, masih valid")
            if it.get("combo"):
                ket += f"  ·  ⭐ COMBO {len(it['combo']) + 1}"
            if it.get("combo_raja"):
                ket += "  ·  👑 COMBO RAJA"
            if it.get("combo_fix"):
                ket += "  ·  💎 COMBO FIX PROFIT"
            if it.get("combo_emas"):
                ket += "  ·  🏆 COMBO EMAS"
            if it.get("pullback"):
                ket += "  ·  🔁 pullback"
            try:
                import qse_gurita as GR_
                _g = GR_.baris_kartu(k, it["sym"], it["arah"])
                if _g:
                    ket += "\n" + _g
            except Exception as ex:
                print("[WARN] gurita kartu", ex)
            if len(it.get("mutu_plus") or []) >= 3:
                ket += "  ·  💎 mutu tinggi"
            if it.get("vol_tinggi"):
                ket += "  ·  🔊 volume pasar tinggi"
            if it.get("dom_turun"):
                ket += "  ·  📉 BTC.D turun"
            searah = btc_up is not None and (btc_up == L)
            if btc_up is not None:
                ket += "  ·  🧭 searah BTC" if searah else "  ·  ↔️ lawan arah BTC"
            e_val = px or it["entry"]
            jr_ = None if it.get("tp") else (it.get("trail_atr", 3.0) / it.get("sl_atr", 2.0) * risk if risk else None)
            blok = blok_salin(e_val, sl, it.get("tp"), it.get("tp"), "MARKET", t,
                              catatan_tp=("" if it.get("tp") else "tanpa, pakai Trailing Stop"),
                              sym=it["sym"], arah=it["arah"], rentang=ST.batas_masuk(it, k), sebagian=True)
            try:
                import qse_btcmap as BM_
                n_ = ST.prioritas(k, it)[0]
                skor_ = next(z for z in BM_.SKOR if n_ >= z[0])
                skor_t = (("🏆 <b>PRIORITAS UTAMA</b>  ·  " if n_ >= 8 else "") + f"💯 Skor <b>{skor_[1]}/100</b> ({skor_[2]}, uji PF {skor_[4]}, "
                          f"WR {skor_[5]})")
            except Exception:
                skor_t = ""
            pr_k = it.get("profil") or {}
            bukti = (f"📊 Koin ini di jalur ini 2024-2026: {pr_k['n24']} sinyal, WR {pr_k['wr24']:.0f}%, PF {pr_k['pf24']:.2f}" if pr_k else "")
            langkah = cara_pasang(it["sym"], it["arah"], e_val, sl, t, tp=it.get("tp"), trail=jr_, ringkas=True, be=ST.be_r(k))
            jg_, ju_ = [], False
            try:
                import qse_jagoan as JG          # QC 63: label Jagoan juga di daftar sinyal harian, jagoan sejati paling atas
                jg_ = JG.tandai(k, it)
                ju_ = bool(jg_ and JG.kelas_utama(it.get("jagoan")))
            except Exception as ex:
                print("[WARN] jagoan sinyal harian", ex)
            try:
                import qse_klaster as KS          # v170 QC 66: skor klaster Tren di daftar sinyal harian
                _kt = KS.baris(k, it)
                if _kt:
                    skor_t = (skor_t + "\n" if skor_t else "") + _kt
            except Exception as ex:
                print("[WARN] klaster sinyal harian", ex)
            try:          # QC 122: skor sinyal 0-100 di daftar sinyal valid
                import qse_skor as SKR
                _s, _kl, _bt = SKR.skor(k, it)
                if _bt:
                    skor_t = (skor_t + "\n" if skor_t else "") + _bt
            except Exception as ex:
                print("[WARN] skor sinyal harian", ex)
            if k == "ema_short" and not ju_:          # QC 116: kelas ringan menang atas label prioritas, satu keputusan saja
                skor_t = skor_t.replace("🏆 <b>PRIORITAS UTAMA</b>  ·  ", "")
                skor_t = (skor_t + "\n" if skor_t else "") + ("🟨 KELAS RINGAN, lot 0.2x: EMA Cross SHORT 12 bulan PF 0.84, 6 bulan 0.78 "
                                                              "(uji v231). Kelas = rapor teknik, SKOR SINYAL = nilai sinyal ini. Lot akhir = lot kelas x lot skor.")
            elif ju_:
                skor_t = (skor_t + "\n" if skor_t else "") + "🟦 KELAS UTAMA: koin jagoan sejati"
            try:          # QC 116: hari condong naik menahan SHORT baru, juga di daftar sinyal valid
                import qse_pagi as PG_
                if it["arah"] == "SHORT" and PG_.short_tahan():
                    skor_t = ("⛔ <b>DITAHAN HARI INI</b>: hari condong naik. Uji v231: SHORT di hari ini PF 0.61 / 1.16 / 0.97 / 0.81, "
                              "meski vonis SHORT (0.68 / 1.22 / 1.03 / 0.82). Jangan entry sampai 06:00 WIB besok.\n" + skor_t)
            except Exception as ex:
                print("[WARN] tahan short harian", ex)
            # QC 72: empat keterangan wajib di tiap koin: teknik, kelas, struktur, keputusan
            kls_ = "🟨 KELAS RINGAN" if (k == "ema_short" and not ju_) or it.get("ringan") else "🟦 KELAS UTAMA"
            if d is not None and d > 0.25:
                kpt_ = f"⏳ TUNGGU HARGA JEMPUT di {fp(it['entry'], t)} (harga sudah lari {d:.1f}R, masuk sekarang jarak SL melebar)"
            else:
                kpt_ = "✅ AMBIL SEKARANG (Market)"
            if "DITAHAN HARI INI" in skor_t:          # QC 116
                kpt_ = "⛔ TAHAN, jangan entry hari ini (hari condong naik)"
            jn_ = f", kejenuhan lawan {tl_['jenuh']:.0f}%" if tl_ and tl_["jenuh"] >= 50 else ""
            id_ = (f"🏷 Teknik: <b>{nama}</b>  ·  {kls_}  ·  Struktur: ✅ valid searah"
                   + (" (sinyal candle ini)" if baru else f" (candle terakhir tanpa pola lawan, tanpa CHoCH lawan{jn_})") + f"\n🧭 Keputusan: <b>{kpt_}</b>")
            if jam and not baru and d is not None and 1 <= umur <= 2.5:
                tel_.append((k, it, px, d))          # QC 171 calon TELAT PULLBACK
            kartu.append((ST.prioritas(k, it), (ju_, searah), "".join(z + "\n" for z in jg_)
                         + f"{'🟢' if L else '🔴'} <b>{it['sym']} {it['arah']}</b>  ·  {nama} TF 4J  ·  MARKET\n" + id_ + "\n"
                         + (skor_t + "\n" if skor_t else "") + f"ℹ️ {ket}\n"
                         + blok + "".join("\n" + z for z in ST.batas_masuk_teks(it, k)) + ("\n" + bukti if bukti else "")
                         + "\n" + langkah
                         + "".join("\n" + z for z in (baris_sudah_pakai(it["sym"], it["arah"], it.get("t")) if uid_aktif() is None else []))
                         + "".join(f"\nℹ️ <b>{TG_e(str(nama_pengguna(u)))}</b> sudah memegang {it['sym']}, sinyal ini untuk yang lain"
                                   for u, ss in pegang_per.items() if it["sym"] in ss)))
    kepala = "📡 <b>QSE v150 | SINYAL JALUR TERBUKTI SEKARANG</b>"
    # order Tembus Trendline yang masih menunggu (STOP atau LIMIT, berlaku 24 jam): ikut ditampilkan supaya sama dengan cek per jam
    tunggu = []
    jauh_tt = 0
    try:
        import qse_fixprofit as FX
        for v in FX.load()["open"].values():
            if v.get("status") != "MENUNGGU" or not v.get("tt") or v["sym"] in pegang:
                continue
            t = v.get("tick") or tick_of(None, v["entry"])
            px = harga_live(v["sym"]) or 0
            sisa = (v.get("exp_ts", 0) / 1000 - now) / 3600
            if sisa <= 0:
                continue
            jr = abs(px - v["entry"]) / v["entry"] * 100 if px else 0
            if jr > 3:
                jauh_tt += 1          # order STOP jauh jarang tersentuh dalam 24 jam, tidak ditampilkan supaya tidak menunggu sia-sia
                continue
            jarak = f", harga sekarang {fp(px, t)} ({jr:.1f}% dari entry)" if px else ""
            tunggu.append(f"⏳ <b>{v['sym']} {v['arah']}</b>  ·  Tembus Trendline  ·  order {v.get('order', '')} menunggu{jarak}, "
                          f"berlaku {sisa:.0f} jam lagi\n🏷 Teknik: <b>Tembus Trendline</b>  ·  "
                          f"{'🟨 KELAS RINGAN' if v.get('ringan') or v.get('kelas') == 'RINGAN' else '🟦 KELAS UTAMA'}  ·  Struktur: garis belum ditembus"
                          f"\n🧭 Keputusan: <b>⏳ TUNGGU HARGA JEMPUT</b> (pasang order {v.get('order', 'STOP')} di entry, jangan Market)\n<pre>{v['sym']} {v['arah']}\nEntry {fp(v['entry'], t)} {v.get('order', '')}\n"
                          f"SL    {fp(v['sl'], t)}\nTP1   {fp(v['tp1'], t)}\nTP2   {fp(v['tp2'], t)}</pre>")
    except Exception as ex:
        print("[WARN] sinyal4j trendline", ex)
    if jauh_tt:
        tunggu.append(f"ℹ️ {jauh_tt} order Tembus Trendline lain masih lebih dari 3% dari harga, jarang tersentuh sebelum kedaluwarsa 24 jam, "
                      "jadi tidak ditampilkan. Order STOP baru terisi kalau harga MENEMBUS entry.")
    blok_tunggu = ("\n\n⏳ <b>ORDER MENUNGGU TERISI</b> (Tembus Trendline, pasang order ini di Bybit, bukan MARKET)\n\n"
                   + "\n\n".join(tunggu)) if tunggu else ""
    try:          # QC 157: tiap sinyal valid memperlihatkan LAPIS, LAPIS 1 paling atas, koin liar tidak ditawarkan
        import qse_elit as QE_s
        k2 = []
        for p_, key_, x_ in kartu:
            if QE_s.aktif() and QE_s.koin_liar(x_):
                continue
            k2.append((p_, key_, QE_s.tandai(x_, *QE_s._sym_arah(x_))))
        kartu = k2
        rk_ = QE_s.rank
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:lapis", _ex)
        rk_ = lambda _t: 0
    kartu.sort(key=lambda z: (rk_(z[2]), z[1], z[0]), reverse=True)          # LAPIS dulu, jagoan sejati, searah BTC, label, PF jalur
    n_sem = len([1 for z in kartu if not (ST.lolos_mode(z[0]) or z[1][0] or rk_(z[2]))])
    kartu = [z for z in kartu if ST.lolos_mode(z[0]) or z[1][0] or rk_(z[2])]          # QC 63: jagoan sejati lolos, QC 157: LAPIS lolos
    if jam and tel_ and time.gmtime().tm_hour % 4 == 0:          # QC 171 TELAT PULLBACK, dicek di jam pertama sesudah candle 4J tutup seperti uji
        try:
            import qse_auto as AU_t
            import qse_skor as SKR_t
            if AU_t.pengguna_auto():
                for k_, it_, px_, g_ in tel_:
                    s_, _kl, _b = SKR_t.skor(k_, it_)
                    m72_ = (SKR_t.M72_TERAKHIR.get((it_["sym"], it_["arah"])) or (0, None))[1]
                    if AU_t.telat_cocok(s_, g_, m72_):
                        AU_t.telat(it_["sym"], it_["arah"], px_, float(it_.get("sl0", it_["sl"])), k_)
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:telat", _ex)
    if jam:          # QC 169 (pilihan user): sinyal yang sekarang LAPIS di daftar per jam ikut auto entry sebagai SUSULAN (lot x0.5)
        try:
            import qse_auto as AU_s
            if AU_s.pengguna_auto() and os.environ.get("QSE_AUTO_SUSUL", "0") == "1":          # QC 170: mati bawaan (gagal uji v319)
                for _p, _k, x_ in kartu:
                    if rk_(x_):
                        AU_s.sinyal(x_, time.time(), susulan=True)
        except Exception as _ex:
            __import__("config").diam("qse_saya.py:auto_susul", _ex)
    if hanya_lapis:          # QC 157 /elit: hanya sinyal terkuat (LAPIS 1, 2, 3) yang masih valid di harga sekarang
        def rb_(x):          # QC 192: status robot di tiap kartu
            try:
                import qse_auto as AU_r
                b_ = AU_r.baris_robot(*QE_s._sym_arah(x))
                return b_ + "\n" if b_ else ""
            except Exception as _ex:
                __import__("config").diam("qse_saya.py:baris_robot", _ex)
                return ""
        kartu = [f"{ST.medali(i)} <b>ELIT {i}</b>\n{rb_(x)}{x}" for i, (p, _, x) in enumerate([z for z in kartu if rk_(z[2])], 1)]
        if not kartu:
            return ("💎 <b>SINYAL ELIT</b>\nBelum ada sinyal 💎 LAPIS 1, 🔷 LAPIS 2, atau 🟢 LAPIS 3 yang masih valid di harga sekarang. "
                    "Semua jalur sudah dicek. Sinyal baru dicek tiap candle 4J tutup: 03, 07, 11, 15, 19, 23 WIB.")
        return ("💎 <b>SINYAL ELIT</b> (masih valid di harga sekarang, terkuat paling atas). Sinyal yang sudah kamu pegang diberi tanda.\n\n"
                + "\n\n".join(kartu[:6]) + (f"\n\n+{len(kartu) - 6} sinyal LAPIS lain" if len(kartu) > 6 else ""))
    if n_sem and not jam:
        blok_tunggu += (f"\n\nℹ️ {n_sem} sinyal dengan nilai di bawah "
                        "8 (skor label di bawah 3) disembunyikan otomatis, karena hasil ujinya jauh lebih rendah.")
    if batal_:
        blok_tunggu += ("\n\n🚫 <b>DIBATALKAN OTOMATIS</b> (struktur berubah atau kapok, ⛔ JANGAN AMBIL): " + "  ·  ".join(batal_[:10]))
    if dipakai and not jam:
        blok_tunggu += ("\n\n⛔ Disembunyikan karena sudah kamu pakai dan keluar rugi atau impas (tidak ditawarkan lagi): "
                        + ", ".join(dipakai) + ". Catatan orang lain di grup tidak ikut.")
    if n_penuh and not jam:
        blok_tunggu += (f"\n\n⛔ {n_penuh} sinyal {'/'.join(sorted(penuh))} disembunyikan: posisi berisiko searah kamu sudah maks 4. "
                        "Tunggu satu posisi aman atau selesai.")
    if n_otak and not jam:
        blok_tunggu += (f"\n\n🧠 {n_otak} sinyal ditahan otak robot (profil koin belum lulus, peluang untung paling rendah, atau cocok celah live). "
                        "Tetap dicatat robot untuk penilaian mingguan.")
    kartu = [f"{ST.medali(i)} <b>PRIORITAS {i}</b>\n{x}" for i, (p, _, x) in enumerate(kartu, 1)]
    arti = []
    if kartu:
        arti.append("📲 <b>Arti langkah singkat di tiap sinyal</b>\n"
                     "1. Buka posisi Market, lalu TP/SL > Entire Position: isi SL.\n"
                     "2. TP/SL > Partial Position: Proportion 20, isi harga ambil untung 20%.\n"
                     "3. Setelah 20% kena, ubah SL ke harga entry: sisa posisi tidak bisa rugi.\n"
                     "4. Sisa 80%: isi TP kalau ada, atau Trailing Stop (Retracement = angka yang tertulis, aktivasi kosongkan).\n"
                     "5. Ketik /entry lalu tempel blok supaya robot memantau.")
    try:
        import qse_pagi as PG
        _bb = PG.baris_btc_sinyal() if kartu else ""
    except Exception:
        _bb = ""
    if rem7_teks:
        _bb = (rem7_teks + ("\n" + _bb if _bb else "")) if (kartu or jam) else _bb
        blok_tunggu = "\n\n" + rem7_teks + blok_tunggu
    if jam:          # dipakai cek per jam: hanya kartu yang masih valid, format sama dan bisa disalin (maks 5, pesan tidak terpotong)
        return ("\n\n".join(([_bb] if _bb else []) + kartu[:5] + arti)
                + (f"\n\n+{len(kartu) - 5} sinyal valid lain, ketik /sinyal4j" if len(kartu) > 5 else ""))
    if not kartu:
        return (kepala + "\nSemua jalur sudah dicek di harga sekarang: belum ada sinyal yang masih valid (SL belum tersentuh, harga "
                "masih dekat entry robot, belum lewat batas waktu). Robot tidak memaksa sinyal: entry di luar aturan ini belum "
                "teruji. Sinyal baru dikirim tiap candle 4J tutup (03, 07, 11, 15, 19, 23 WIB lewat 5 menit)." + blok_tunggu)
    return (kepala + "\nHanya sinyal yang masih valid di harga sekarang (harga masih dekat entry robot, SL belum tersentuh, belum lewat "
            "batas waktu), urut dari prioritas 1. Satu sinyal = satu kotak, tekan lama blok untuk salin.\n\n"
            + "\n\n".join(([_bb] if _bb else []) + kartu + arti) + blok_tunggu)



SIAGA_AMBANG = float(os.environ.get("QSE_SIAGA_AMBANG", "0.3"))          # QC 104: 0.5 jadi 0.3, hanya SHORT (v205)


@per_orang
def siaga_berita():
    """60-75 menit sebelum CPI atau FOMC (QC 93 HIDUNG ABDUL): posisi yang untung minimal +0.5R ditutup, sisanya ditahan dengan SL tetap.
    Uji v197 (riset/upgrade/run_v197_hidung.py, riset/berita/hasil_v197_hidung.txt): posisi siaran yang sedang jalan saat CPI/FOMC,
    aturan keluar live, biaya 0.15%, beda lawan tahan:
      tutup yang untung >= +0.5R : latih Jul22-24 +23.4R, uji 2025-Okt26 +75.6R, 12 bulan +66.9R, 6 bulan +51.5R (plus di semua periode,
                                   ambang 0.5 sampai 3R semua plus).
      tutup semua yang untung (aturan lama): latih -21.0R, uji +87.0R. Menutup untung kecil 0 sampai +1R merusak latih (-113R).
      CL posisi minus (ide QC 93): latih +3.4R, uji -24.6R, 12 bulan -12.9R. Sesudah rilis (H+1) lebih jelek. TIDAK dipasang.
    NFP dan PCE: tutup yang untung rugi di uji (-114R), CL minus hampir nol (+2R). Tidak ada aksi.
    QC 104 penajaman (run_v205_hidung2.py, run_v205b.py, riset/berita/hasil_v205_hidung2.txt), beda lawan tahan semua:
      aturan lama (LONG dan SHORT >= +0.5R)   : latih +23.4R, uji +75.6R, 12 bulan +66.9R, 6 bulan +51.5R.
      SHORT saja >= +0.3R (dipasang)          : latih +81.3R, uji +108.2R, 12 bulan +71.1R, 6 bulan +53.1R. Lebih baik di 4 periode.
      LONG >= +0.3R ditutup                   : latih -55.6R, uji -18.4R, 12 bulan +3.3R, 6 bulan +2.4R. LONG sekarang DITAHAN.
      Waktu aksi 1, 4, 8, 12, 24 jam sebelum rilis tidak lebih baik dari 2 jam secara konsisten. TP 50% separuh hasilnya."""
    try:
        import qse_berita as BR
        kal = BR.kalender()
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5625", _ex)
        return []
    now = int(time.time() * 1000)
    ev = [e for e in kal if 60 * 60000 <= e["ts"] - now <= 75 * 60000 and BR.hidung_jadwal(e["judul"])]          # QC 108: + GDP, NFP
    if not ev:
        return []
    e = ev[0]
    kunci = f"siaga{e['ts']}"
    d = _load()
    if kunci in d.get("siaga", []):
        return []
    ubah(lambda dd: dd.update(siaga=(dd.get("siaga", []) + [kunci])[-50:]))
    return siaga_baris(e["judul"], [it for it in d["open"].values() if it["status"] in ("TERISI", "TP1")])


UJI_HIDUNG = {"CPI": "+69R, +86R, +59R, +44R", "FOMC": "+69R, +86R, +59R, +44R", "GDP": "+30R, +25R, +27R, +12R", "NFP": "+9R, +11R, +6R, +5R", "PPI": "+51R, +6R, +19R, +5R"}


def siaga_baris(judul, jalan, harga=None):
    """Baris SIAGA untuk posisi jalan. harga = fungsi sym -> harga (untuk tes). Arah yang ditutup per jenis rilis (QC 108)."""
    harga = harga or harga_live
    a = SIAGA_AMBANG
    try:
        import qse_berita as BR
        tutup, nama = BR.hidung_jadwal(judul) or ("SHORT", "CPI")
    except Exception:
        tutup, nama = "SHORT", "CPI"
    tahan = "LONG" if tutup == "SHORT" else "SHORT"
    if not jalan:
        return [f"👃 <b>HIDUNG ABDUL</b>: {judul} sekitar 1 jam lagi. {_robot_lain() or 'Tidak ada posisi jalan.'} Sinyal baru ditahan sampai 1 jam sesudah rilis."]
    rows = [f"👃 <b>HIDUNG ABDUL</b>: {judul} sekitar 1 jam lagi.\nAturan teruji: posisi <b>{tutup}</b> yang untung minimal <b>+{a:g}R</b> "
            f"ditutup sekarang. Posisi {tahan}, untung kecil, dan posisi minus DITAHAN dengan SL tetap (menutup {tahan} atau CL sebelum {nama} "
            f"tidak terbukti). Uji Jul 2022-Okt 2026 lawan tahan semua, latih, uji, 12 bulan, 6 bulan: {UJI_HIDUNG.get(nama, '')}."]
    for it in jalan:
        px = harga(it["sym"])
        fl = floating(it, px) if px else None
        kd = it["sym"].replace("USDT", "")
        if fl and fl["r"] >= a and it["arah"] == tutup:
            rows.append(f"✅ <b>{it['sym']} {tutup}</b> untung {fl['r']:+.2f}R. <b>TUTUP sekarang</b> dengan MARKET, lalu /tutup {kd} HARGA")
        elif fl and fl["r"] >= a:
            rows.append(f"⏸️ <b>{it['sym']} {it['arah']}</b> untung {fl['r']:+.2f}R. Tahan, SL tetap (menutup {tahan} sebelum {nama} tidak terbukti).")
        elif fl and fl["r"] > 0:
            rows.append(f"⏸️ <b>{it['sym']} {it['arah']}</b> untung kecil {fl['r']:+.2f}R (di bawah +{a:g}R). Tahan, SL tetap.")
        else:
            rows.append(f"⏸️ <b>{it['sym']} {it['arah']}</b> " + (f"minus {fl['r']:+.2f}R" if fl else "") + ". Tahan, biarkan SL bekerja. Jangan CL.")
    return rows


def sl_tersentuh(it, sl):
    """True kalau harga sudah menyentuh SL sejak sinyal terbit (candle 1 jam Bybit, termasuk candle yang sedang jalan).
    Ledger jalur hanya membaca candle 4J yang sudah tutup, jadi sumbu yang menyentuh SL di candle berjalan belum tercatat.
    Sinyal seperti itu sudah selesai untuk robot (uji entry telat hanya memakai sinyal yang belum kena SL). Gagal ambil data = False."""
    try:
        t0 = int(it.get("t", 0) * 1000)
        if not t0 or not sl:
            return False
        jam = int((time.time() * 1000 - t0) / 3600000) + 3
        import bybit_fetch as _B
        df = _B._raw(it["sym"], "60", max(5, min(jam, 300)))
        df = df[df.index + 3600000 > t0]
        if not len(df):
            return False
        return bool((df["low"].min() <= sl) if it.get("arah", "LONG") == "LONG" else (df["high"].max() >= sl))
    except Exception as ex:
        print("[WARN] cek SL tersentuh", it.get("sym"), ex)
        return False


@per_orang
def posisi_berita():
    """Baris posisi jalan untuk pengingat berita bertahap: pair, arah, untung rugi sekarang (R)."""
    rows = []
    for it in _load()["open"].values():
        if it["status"] not in ("TERISI", "TP1"):
            continue
        px = harga_live(it["sym"])
        fl = floating(it, px) if px else None
        rows.append(f"💼 {it['sym']} {it['arah']} " + (f"{fl['r']:+.2f}R" if fl else "harga belum ada"))
    return rows


def btc_teknik():
    """Kondisi BTC 4J menurut tiap teknik. Info saja. Uji 2021-2026: 6/6 naik diikuti BTC naik 24 jam kemudian 51.3%,
    sama dengan rata-rata semua candle (51.3%). 0/6 diikuti BTC turun 46.4%. Tidak meramal arah."""
    try:
        import numpy as np
        import qse_strat as ST
        import qse_ichimoku as IC
        df = ST._k4("BTCUSDT", 600)
        h, l, c = (df[k].values.astype(float) for k in ("high", "low", "close"))
        md = ST._mcginley(c[-600:])
        tk = (IC._hh(h, 9) + IC._ll(l, 9)) / 2
        kj = (IC._hh(h, 26) + IC._ll(l, 26)) / 2
        sa = ((tk + kj) / 2)[-27]
        sb = ((IC._hh(h, 52) + IC._ll(l, 52)) / 2)[-27]
        st = [("EMA50", c[-1] > ST._ema(c, 50)[-1]), ("EMA200", c[-1] > ST._ema(c, 200)[-1]),
              ("EMA20/50", ST._ema(c, 20)[-1] > ST._ema(c, 50)[-1]), ("McGinley", c[-1] > md[-1]),
              ("Ichimoku", c[-1] > np.nanmax([sa, sb])), ("RSI", ST._rsi(c)[-1] > 50)]
        n = sum(1 for _, v in st if v)
        return ("BTC 4J per teknik: " + ", ".join(f"{k} {'naik' if v else 'turun'}" for k, v in st)
                + f" = {n}/6 naik. Info kondisi saja: uji 2021-2026, 6/6 naik diikuti BTC naik 24 jam kemudian 51%, "
                  "sama dengan rata-rata, jadi tidak dipakai menyaring sinyal")
    except Exception as ex:
        print("[WARN] btc teknik", ex)
        return ""


def cek_jalur(sym, arah=None, entry=None):
    """/cek (21 Okt 2026): narasi singkat yang hanya memakai hal teruji. Gambaran koin, sinyal jalur dan validitasnya,
    posisi kamu, kesiapan combo dan mutu untuk LONG dan SHORT, waktu, lalu kesimpulan aksi."""
    if sym == "BTCUSDT":
        import qse_btcarah as BA          # /cek BTC: arah per teknik 1W 1D 4J, peluang, sentimen. Tanpa sinyal entry.
        return BA.analisa()
    import qse_strat as ST
    import qse_porto as PO
    px = harga_live(sym) or 0
    if not px:
        return f"Harga {sym} tidak ditemukan. Cek nama koinnya, contoh /cek SOL"
    t = tick_of(hasil_robot(sym), px)
    now = time.time()
    df = ST._k4(sym, 600)
    nama = sym.replace("USDT", "")
    rows = [f"<b>CEK {nama}</b>" + (f"  ·  rencana {arah}" if arah else "")]
    # 1. gambaran koin
    if df is not None and len(df) > 210:
        c = df["close"].values.astype(float)
        h, l, v = (df[k].values.astype(float) for k in ("high", "low", "volume"))
        e20, e50, e200 = ST._ema(c, 20)[-1], ST._ema(c, 50)[-1], ST._ema(c, 200)[-1]
        a = ST._atr(h, l, c)[-1]
        ch24 = (px / c[-7] - 1) * 100 if len(c) > 7 else 0
        vp = (v[-101:-1] <= v[-1]).mean() * 100
        besar = "naik" if px > e200 else "turun"
        pendek = "naik" if e20 > e50 else "turun"
        rows += ["", "📍 <b>GAMBARAN</b>",
                 f"Harga {fp(px, t)}, {ch24:+.1f}% dalam 24 jam. Tren besar {besar} (harga {'di atas' if px > e200 else 'di bawah'} "
                 f"EMA 200 4J), tren pendek {pendek} (EMA 20 {'di atas' if e20 > e50 else 'di bawah'} EMA 50)"
                 + (". Tren besar dan pendek searah." if besar == pendek else ", jadi sedang pullback atau awal pembalikan."),
                 f"Gerak normal per candle 4J sekitar {a / px * 100:.1f}% ({fp(a, t)}). Volume candle terakhir lebih besar dari "
                 f"{vp:.0f}% candle sebelumnya" + (", termasuk tinggi." if vp >= 80 else ".")]
    # 1b. tentang koin
    try:
        rows += ["", "📘 <b>TENTANG KOIN</b>"] + tentang_koin(sym, df, px)
    except Exception as ex:
        print("[WARN] tentang koin", ex)
    # 1b2. tokenomics dan unlock: jadwal resmi DefiLlama dulu (teruji, LONG baru ditahan 7 hari sebelum unlock >= 1%),
    # perkiraan dari lonjakan pasokan CoinGecko hanya untuk koin yang tidak punya jadwal
    jadwal_ul = []
    try:
        import qse_unlock as UL
        jadwal_ul = UL.dekat(sym, hari=30, min_pct=0.5, now=now)
    except Exception as ex:
        print("[WARN] jadwal unlock", ex)
    try:
        import qse_fundamental as FD
        try:
            tk_ = FD.tokenomik(sym)
        except Exception as ex:
            print("[WARN] tokenomik", ex)
            tk_ = {}
        if tk_.get("rows") or jadwal_ul:
            rows += ["", "🔓 <b>TOKENOMICS DAN UNLOCK</b>"] + tk_.get("rows", [])
        for e in jadwal_ul[:3]:
            rows.append(f"📅 Jadwal unlock: <b>{e['pct']:.1f}% pasokan {UL._jam(e['t'])}</b> ({UL._sisa(e['t'], now)}, DefiLlama)"
                        + (". LONG baru ditahan robot sampai lewat unlock (uji 2021-2026: LONG 7 hari sebelum unlock PF 0.28)"
                           if e["pct"] >= UL.MIN_PCT and e["t"] - now <= UL.HARI_TAHAN * 86400 else ""))
        if not jadwal_ul and tk_.get("unlock_ts") and 0 <= tk_["unlock_ts"] - now <= 5 * 86400:
            rows.append(f"⚠️ Perkiraan unlock +{tk_['unlock_pct']:g}% pasokan dalam {max(0, (tk_['unlock_ts'] - now) / 86400):.0f} hari "
                        "(dari lonjakan pasokan CoinGecko, bukan jadwal resmi). Untuk LONG, pakai SL disiplin di sekitar tanggal itu.")
    except Exception as ex:
        print("[WARN] tokenomik", ex)
    # 1c. berita terbaru
    try:
        import qse_news as NW
        bk = NW.berita_koin(sym)
        rows += ["", "📰 <b>BERITA TERBARU</b> (3 hari, info saja, bukan alasan entry)"] + (bk or ["Tidak ada berita penting tentang koin ini."])
    except Exception as ex:
        print("[WARN] berita koin", ex)
    # 2. sinyal jalur terbukti
    valid, lewat = [], []
    for it in jalur_aktif(sym):
        k = it["jalur"].replace("saran ", "")
        L = it["arah"] == "LONG"
        bm = ST.batas_masuk(it, k)
        sl_now = it.get("sl", it.get("sl0"))
        ok = bool(bm) and bm[0] <= px <= bm[1] and now <= bm[2] and ((px > sl_now) if L else (px < sl_now))
        lb = ST.label_nama(it)
        rj = it.get("risk") or abs(it["entry"] - it.get("sl0", it["sl"]))
        if it.get("tp"):
            keluar = f"TP {fp(it['tp'], t)}"
        else:
            jr = it.get("trail_atr", 3.0) / it.get("sl_atr", 2.0) * rj
            keluar = f"tanpa TP, Trailing Stop jarak {fp(jr, t)} ({jr / it['entry'] * 100:.1f}%)"
        judul = (f"{'🟢' if L else '🔴'} <b>{it['nama']} {it['arah']}</b>"
                 + (f"  ·  ⭐ {' + '.join(lb)}" if lb else ""))
        if ok:
            blok = (judul + f"\n<pre>{sym} {it['arah']}\nEntry {fp(px, t)} MARKET\n"
                    + ((baris_range(bm, t) + "\n") if bm else "") + f"SL    {fp(sl_now, t)}\nTP    "
                    + (fp(it['tp'], t) if it.get("tp") else keluar) + "</pre>\n" + "\n".join(ST.batas_masuk_teks(it, k)))
            valid.append((ST.prioritas(k, it), blok, it["arah"]))
        else:
            why = ("sudah lewat batas waktu" if bm and now > bm[2] else
                   f"harga sudah {abs(px - it['entry']) / (rj or 1e-12):.1f}R dari entry robot" if bm else "sudah tidak valid")
            lewat.append(judul + f"\nEntry robot {fp(it['entry'], t)}, SL sekarang {fp(sl_now, t)}, {keluar}. "
                         f"Untuk entry baru {why}, jadi lewati. Kalau sudah pegang, ikuti SL dan TP jalur.")
    valid.sort(key=lambda z: z[0], reverse=True)
    rows += ["", "🎯 <b>SINYAL JALUR TERBUKTI</b>"]
    if valid:
        rows.append(f"Ada {len(valid)} sinyal yang masih valid di harga sekarang, urut dari prioritas tertinggi.")
        for _, x, _ in valid:
            rows += ["", x]
    if lewat:
        for x in lewat:
            rows += ["", x]
    if not valid and not lewat:
        rows.append("Belum ada. Tidak satu pun dari 10 teknik terbukti memberi sinyal di koin ini dalam 2 candle 4J terakhir.")
    # 3. posisi kamu
    pos = [v for v in _load()["open"].values() if v["sym"] == sym]
    if pos:
        rows += ["", "👤 <b>POSISI KAMU</b>"]
        for v in pos:
            fl = floating(v, px)
            rows.append(f"{v['arah']} {NM_ST.get(v['status'], v['status'])}, entry {fp(v['entry'], t)}, SL {fp(v['sl'], t)}"
                        + (f", berjalan {fl['r']:+.2f}R" if fl else "")
                        + (". Ikut aturan jalur, tahan sampai SL atau TP." if v.get("ikut") else "."))
    # 4. kesiapan sinyal
    rows += ["", "🔬 <b>KALAU NANTI MUNCUL SINYAL</b>"]
    for a in ([arah] if arah else ["LONG", "SHORT"]):
        try:
            _, mp, mm = ST.mutu(df, a)
            cb = ST._combo(df, "cek", a, ST.btc_naik(), sym) if df is not None else []
            jl = [x for x in cb if ST.nama_ke_kunci(x)]
            if ST.mutu_buang(mp, mm):
                mutu_t = f"mutu rendah ({', '.join(mm)}), sinyal {a} di candle ini akan dibuang robot"
            elif len(mp) >= 3:
                mutu_t = f"MUTU TINGGI ({', '.join(mp)})"
            else:
                mutu_t = (f"mutu normal, {len(mp)} dari 4 kondisi plus" + (f" ({', '.join(mp)})" if mp else "")
                          + (f", minus: {', '.join(mm)}" if mm else ""))
            if len(jl) >= 5:
                cb_t = f"sudah {len(jl)} teknik searah, sinyal baru bisa jadi COMBO RAJA"
            elif jl:
                cb_t = f"{len(jl)} teknik sudah searah ({', '.join(jl)}), sinyal baru akan ber-COMBO"
            else:
                cb_t = "belum ada teknik lain yang searah, sinyal baru kemungkinan tanpa label combo"
            rows.append(f"• {a}: {mutu_t}. Untuk combo, {cb_t}.")
        except Exception as ex:
            print("[WARN] cek mutu", ex)
    # 5. waktu
    nxt = (int(now // 14400) + 1) * 14400
    waktu = [f"Candle 4J berikutnya tutup jam {time.strftime('%H:%M', time.gmtime(nxt + 7 * 3600))} WIB, sinyal baru dicek saat itu."]
    hh = PO.hari()
    if hh == "senin":
        waktu.append("Hari ini Senin: hanya sinyal COMBO EMAS, COMBO FIX, COMBO RAJA, COMBO 3+, atau berlabel BTC.D TURUN "
                     "yang dikirim.")
    elif hh == "akhir_pekan":
        waktu.append("Akhir pekan: sinyal tetap dikirim dengan lot setengah, kecuali berlabel BTC.D TURUN lot penuh.")
    bd = berita_depan(3)
    if bd:
        waktu.append(f"Berita besar USD {bd['judul']} dalam 3 jam, sinyal baru ditahan sampai 1 jam sesudah rilis.")
    try:
        waktu.append("BTC: " + ST.btc_ema50_teks().split(" ", 1)[1] + ". Info saja, tidak dipakai menyaring sinyal.")
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5886", _ex)
    try:
        import qse_pagi as PG
        lu_ = PG.pasar_luas() or {}
        if lu_.get("dom_turun") is not None:
            waktu.append("BTC.D: " + ("tren TURUN, altcoin lebih kuat dari BTC. Sinyal SHORT di koin ini dapat label 📉 BTC.D TURUN "
                                      "(uji 2017-2026 SHORT PF 1.57, 1.34, 1.68, biasanya 1.09, 1.18, 1.24)." if lu_["dom_turun"] else
                                      "tren NAIK, BTC lebih kuat dari altcoin. Sinyal SHORT altcoin hasil biasa."))
    except Exception as ex:
        print("[WARN] btc.d cek", ex)
    rows += ["", "🕐 <b>WAKTU DAN PASAR</b>"] + waktu
    # 6. kesimpulan
    rows += ["", "✅ <b>KESIMPULAN</b>"]
    lawan = [x for x in valid if arah and x[2] != arah]
    searah = [x for x in valid if not arah or x[2] == arah]
    if lawan and not searah:
        rows.append(f"Sinyal terbukti di {nama} justru {lawan[0][2]}, berlawanan dengan rencana {arah} kamu. Jangan {arah}. "
                    f"Kalau mau masuk, ikuti sinyal {lawan[0][2]} di atas.")
    elif searah:
        rows.append(f"Ada sinyal valid. Ambil yang paling atas: salin blok Entry, SL, dan TP ke /entry, pasang SL dan TP atau "
                    f"Trailing Stop di Bybit, lalu biarkan sampai kena.")
    elif pos:
        rows.append("Tidak ada sinyal baru. Posisi kamu tetap ikuti SL dan TP, jangan keluar lebih awal.")
    else:
        rows.append(f"Belum ada alasan untuk entry {nama} sekarang. Di uji 2021-2026 hanya sinyal dari teknik terbukti yang "
                    f"untung, jadi tunggu sinyal muncul di laporan 4J atau cek lagi dengan /sinyal4j.")
    if entry and arah and not valid:
        rows.append(f"Rencana {arah} di {fp(entry, t)} tidak didukung sinyal terbukti.")
    if sym == "BTCUSDT":
        try:
            rows += ["", spot_btc()]
        except Exception as ex:
            print("[WARN] spot btc", ex)
    rows += ["", f"Analisa lama yang lebih panjang: /cekdetail {nama}"]
    return "\n".join(rows)


def tentang_koin(sym, df, px):
    """Profil koin untuk /cek: bidang, peringkat, market cap, likuiditas di Bybit, gerak harian, performa, hari terbaik
    (aturan teruji robot), dan riwayat sinyal robot di koin ini. Return list baris."""
    import qse_fundamental as FD
    out = []
    f = {}
    try:
        f = FD.coingecko(sym) or {}
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5932", _ex)
    if f:
        rk = f.get("rank")
        kelas = ("koin besar" if rk and rk <= 20 else "koin menengah" if rk and rk <= 100 else
                 "koin kecil" if rk and rk <= 300 else "koin mikro, geraknya bisa sangat liar")
        out.append(f"{f.get('nama', sym)}" + (f" bergerak di bidang {', '.join(f['kategori'][:3])}" if f.get("kategori") else "")
                   + f". Market cap {FD._uang(f.get('mcap'))}" + (f", peringkat #{rk}" if rk else "") + f", termasuk {kelas}.")
        perf = [(n, f.get(k)) for n, k in (("7 hari", "p7"), ("30 hari", "p30"), ("1 tahun", "p1y")) if f.get(k) is not None]
        if perf or f.get("ath_pct") is not None:
            out.append("Riwayat harga: " + ", ".join(f"{n} {v:+.1f}%" for n, v in perf)
                       + (f". Saat ini {abs(f['ath_pct']):.0f}% di bawah rekor tertinggi ({f.get('ath_tgl', '-')})"
                          if f.get("ath_pct") is not None else "") + ".")
    try:
        import bybit_fetch as B
        tk = B.get_tickers()
        urut = sorted((v["turnover"], s_) for s_, v in tk.items() if s_.endswith("USDT"))[::-1]
        pos = next((i for i, (_, s_) in enumerate(urut, 1) if s_ == sym), None)
        if pos:
            out.append(f"Likuiditas: peringkat {pos} dari {len(urut)} koin futures Bybit menurut nilai transaksi 24 jam "
                       f"({FD._uang(tk[sym]['turnover'])})" + (". Makin likuid, makin bagus hasil teknik robot di uji."
                                                                if pos <= 50 else ". Di luar 50 besar, sebagian teknik robot tidak dipakai di koin ini."))
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5954", _ex)
    if df is not None and len(df) > 200:
        h, l, c = (df[k].values.astype(float) for k in ("high", "low", "close"))
        hari_ = [(h[i:i + 6].max() - l[i:i + 6].min()) / c[i + 5] * 100 for i in range(len(c) - 180, len(c) - 5, 6)]
        ch = [abs(c[i + 6] / c[i] - 1) * 100 for i in range(len(c) - 186, len(c) - 6, 6)]
        if hari_:
            out.append(f"Gerak harian 30 hari terakhir: rentang rata-rata {sum(hari_) / len(hari_):.1f}% per hari, perubahan "
                       f"rata-rata {sum(ch) / len(ch):.1f}% per hari.")
    out.append("Hari terbaik untuk sinyal (uji semua koin 2021-2026): Selasa sampai Jumat (PF 1.32-1.50). Senin hanya sinyal "
               "combo atau berlabel BTC.D TURUN, akhir pekan lot setengah kecuali BTC.D TURUN. Aturan ini berlaku sama untuk "
               "semua koin.")
    try:
        import qse_catat as CT
        rs = [c_["R"] for _, _, c_ in CT._tutup_terbukti() if c_.get("sym") == sym]
        if rs:
            out.append(f"Riwayat sinyal robot di koin ini (live): {len(rs)} trade, WR {sum(r > 0 for r in rs) / len(rs) * 100:.0f}%, "
                       f"total {sum(rs):+.1f}R.")
    except Exception as _ex:
        __import__("config").diam("qse_saya.py:5972", _ex)
    return out


def spot_btc():
    """Bagian SPOT BTC di /cek BTC. Uji BTC harian Agu 2017 - Okt 2026.
    Skor tren 0-3 (harga di atas EMA200 harian, tren mingguan naik, RSI harian di atas 60), 30 dan 90 hari ke depan:
    2017-21: skor 3 +14.0% (naik 67%) / +48.3%, skor 2 +3.6% / +16.3%, skor 1 -1.0% / +21.3%, skor 0 +4.5% / +12.2%.
    2022-26: skor 3 +5.9% (naik 58%) / +11.7%, skor 2 +3.2% / +7.6%, skor 1 -1.1% / +9.8%, skor 0 +0.5% / +3.6%.
    Cara beli (100 per minggu, 2018-2026): DCA +416%, hanya saat RSI<30 +369%, hanya saat tren mingguan naik +385%,
    hanya di bawah EMA200 +390%. Tidak ada aturan waktu beli yang mengalahkan DCA. Hari dan jam beli beda < 1%."""
    import json
    import bybit_fetch as B
    import pandas as pd
    D = B._raw("BTCUSDT", "D", 400)
    c = D["close"].values.astype(float)
    if len(c) < 210:
        return ""
    px = c[-1]
    e200 = pd.Series(c).ewm(span=200, adjust=False).mean().values[-1]
    d = pd.Series(c).diff()
    up = d.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = float((100 - 100 / (1 + up / dn)).iloc[-1])
    w = pd.Series(c[::-1][::7][::-1])
    wk_naik = bool(w.iloc[-1] > w.ewm(span=20, adjust=False).mean().iloc[-1])
    dd = px / c[-90:].max() - 1
    skor = int(px > e200) + int(wk_naik) + int(rsi > 60)
    sej = {3: ("tren kuat", "+14.0% (naik 67%)", "+5.9% (naik 58%)"),
           2: ("tren cukup", "+3.6% (naik 46%)", "+3.2% (naik 50%)"),
           1: ("tren lemah", "-1.0% (naik 40%)", "-1.1% (naik 45%)"),
           0: ("tren turun", "+4.5% (naik 56%)", "+0.5% (naik 57%)")}[skor]
    try:
        with open(os.path.join(STATE_DIR, "state.json")) as f:
            n_dca = json.load(f).get("dca_n", 0)
    except Exception:
        n_dca = 0
    rows = ["🪙 <b>SPOT BTC</b> (beli untuk disimpan)",
            "",
            f"Kondisi tren sekarang skor {skor}/3 ({sej[0]}): harga {'di atas' if px > e200 else 'di bawah'} EMA200 harian "
            f"({(px / e200 - 1) * 100:+.1f}%), tren mingguan {'naik' if wk_naik else 'turun'}, RSI harian {rsi:.0f}. "
            f"Harga {dd * 100:+.0f}% dari puncak 90 hari.",
            f"Sejarah 30 hari setelah kondisi skor {skor}: {sej[1]} di 2017-2021, {sej[2]} di 2022-2026. "
            f"Rata-rata semua hari: +6.1% dan +2.3%. Skor 3 paling bagus di kedua periode, artinya BTC yang sedang kuat "
            f"cenderung lanjut, bukan malah turun.",
            "",
            "Cara beli yang paling untung di uji 2018-2026 adalah beli rutin tiap minggu dengan jumlah sama (+416%). "
            "Semua cara menunggu waktu beli kalah: tunggu RSI di bawah 30 (+369%), hanya saat tren naik (+385%), "
            "hanya di bawah EMA200 (+390%). Hari dan jam beli tidak berpengaruh, bedanya kurang dari 1%.",
            "",
            f"✅ Jadwal kamu: beli Rp100.000 tiap Senin pagi" + (f", sudah {n_dca} minggu berjalan" if n_dca else "")
            + ". Tetap beli berapa pun skor tren minggu ini. Skor di atas hanya gambaran, bukan alasan menunda atau menambah."]
    return "\n".join(rows)


_SERENTAK = {}


@per_orang
def posisi_serentak():
    """Kabar kalau semua posisi jalan (minimal 3) minus dan total floating turun 1R atau lebih dalam 2 jam.
    Sekali per 4 jam per orang. Info saja: SL di Bybit tetap yang membatasi rugi."""
    d = _load()
    jalan = [it for it in d["open"].values() if it["status"] in ("TERISI", "TP1")]
    u = uid_aktif() or ""
    now = time.time()
    if len(jalan) < 3:
        _SERENTAK.pop(u, None)
        return []
    hg = harga_semua()
    fl = [(it, floating(it, hg.get(it["sym"]))) for it in jalan]
    fl = [(it, f) for it, f in fl if f]
    if len(fl) < 3:
        return []
    tot = sum(f["r"] for _, f in fl)
    st = _SERENTAK.setdefault(u, {"riw": [], "t": 0})
    st["riw"] = [(t, r) for t, r in st["riw"] if now - t <= 7200] + [(now, tot)]
    puncak = max(r for _, r in st["riw"])
    if not all(f["r"] < 0 for _, f in fl) or puncak - tot < 1.0 or now - st["t"] < 4 * 3600:
        return []
    st["t"] = now
    baris = [f"Semua {len(fl)} posisi jalan sedang minus. Total {tot:+.2f}R{_pmodal(tot)}, turun {puncak - tot:.2f}R dalam 2 jam."]
    for it, f in sorted(fl, key=lambda z: z[1]["r"]):
        baris.append(f"🔴 {it['sym']} {it['arah']} {f['r']:+.2f}R  ·  SL {fp(it['sl'], it.get('tick') or tick_of(None, it['sl']))}")
    baris += ["↳ Pastikan semua SL terpasang di Bybit. Jangan geser SL menjauh dan jangan tambah posisi.",
              "↳ Uji 2021-2026: tutup lebih awal saat pasar bergejolak menurunkan profit 18 sampai 78%, jadi biarkan SL yang bekerja."]
    return ["\n".join(baris)]


@per_orang
def kabar_profit():
    """Dipanggil listener tiap menit. Kabar saat posisi kamu jalan ke arah untung, tiap tahap sekali:
    posisi ber-TP tetap: 25%, 50%, dan 90% jarak ke TP (100% = pesan KENA TP yang sudah ada).
    posisi trailing (tanpa TP): untung berjalan +3R, dengan SL jalur terbaru dan profit yang sudah terkunci.
    Posisi manual (bukan dari jalur): +0.5R tutup 20% lalu SL ke entry. Posisi dari jalur dikabarkan pantau() saat TP sebagian
    tersentuh (uji 2021-2026: win rate 73%, PF 1.56, lawan 45% dan 1.54 dengan TP bertahap lama)."""
    import qse_strat as ST
    d = _load()
    pesan, tandai = [], {}
    for k, it in d["open"].items():
        if it["status"] not in ("TERISI", "TP1"):
            continue
        px = harga_live(it["sym"])
        if not px:
            continue
        L = it["arah"] == "LONG"
        t = it.get("tick") or tick_of(None, px)
        risk = it.get("risk0") or abs(it["entry"] - it["sl"]) or 1e-12
        untung = (px - it["entry"]) if L else (it["entry"] - px)
        sudah = list(it.get("tp_tahap") or [])
        tp = it.get("tp_jalur") if it.get("ikut") else (it.get("tp2") if it.get("tp2") and not it.get("tanpa_tp") else None)
        jauh = (tp - it["entry"]) * (1 if L else -1) if tp else 0
        r_b = untung / risk
        jp0 = jalur_posisi(it["sym"], it["arah"]) if it.get("ikut") else None
        kk = ST.kunci_jalur(jp0["jalur"]) if jp0 else ""
        # TP bertahap lama (25% di 1R, 50% di 2R) diganti TP sebagian 20% di +0.5R lalu SL ke entry, dikabarkan pantau()
        if r_b >= 0.5 and not it.get("ikut") and "S05" not in sudah and not it.get("tps_ts"):
            sudah.append("S05")
            pesan.append(f"💰 <b>TP SEBAGIAN  ·  {it['sym']} {it['arah']}  ·  +0.5R</b>\n"
                         f"↳ Harga {fp(px, t)}. <b>Kalau TP 20% belum terpasang, tutup 20% sekarang</b>\n"
                         f"👉 <b>Lalu pindahkan SL di Bybit ke entry {fp(it['entry'], t)}</b> dan catat: "
                         f"/modify {it['sym'].replace('USDT', '')} sl entry. Sisanya biarkan.")
        if tp and jauh > 0 and jauh < risk * 50:
            prog = untung / jauh
            for lv, nm in ((0.9, "90"), (0.5, "50"), (0.25, "25")):
                if prog >= lv and nm not in sudah:
                    sudah += [x for x in ("25", "50", "90") if float(x) / 100 <= lv and x not in sudah]
                    if nm != "90":
                        break   # 25% dan 50% menuju TP tidak dikabarkan supaya tidak ramai
                    pesan.append(f"{'🎯' if nm == '90' else '📈'} <b>{it['sym']} {it['arah']}  ·  {nm}% MENUJU TP</b>\n"
                                 f"↳ {fp(px, t)}, TP {fp(tp, t)}. Biarkan order TP Bybit yang menutup.")
                    break
        elif not tp:
            r_now = untung / risk
            for lv in (3,):
                nm = f"{lv}R"
                if r_now >= lv and nm not in sudah:
                    sudah += [f"{x}R" for x in range(1, lv + 1) if f"{x}R" not in sudah]
                    jp = jalur_posisi(it["sym"], it["arah"])
                    sl_j = it["sl"]
                    if jp and not it.get("sl_manual") and ((jp["sl"] > sl_j) if L else (jp["sl"] < sl_j)):
                        sl_j = jp["sl"]          # SL jalur lebih maju dipakai, tidak pernah mundur dari SL kamu
                    kunci_r = _real(it) + _sisa(it) * _r_at(it, sl_j)
                    pesan.append(f"📈 <b>{it['sym']} {it['arah']}  ·  UNTUNG +{lv}R</b>\n"
                                 f"↳ Harga {fp(px, t)} ({r_now:+.2f}R). <b>SL kamu sekarang {fp(sl_j, t)}</b>"
                                 + (f", profit terkunci {kunci_r:+.2f}R" if kunci_r > 0 else "")
                                 + ". Trailing Stop Bybit menggeser SL sendiri, biarkan jalan sampai kena.")
                    break
        if sudah != list(it.get("tp_tahap") or []):
            tandai[k] = sudah
    if tandai:
        def f(dd):
            for k, v in tandai.items():
                if k in dd["open"]:
                    dd["open"][k]["tp_tahap"] = v
        ubah(f)
    return pesan
