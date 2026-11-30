"""QSE v150 QC 135 - CEKLIS BELI BTC SPOT (DCA Senin dan beli kedua saat koreksi).
Pesan jadwal beli dikirim dengan tombol ✅ per orang dan ✅ semua, lalu disematkan supaya tidak tenggelam. Tiap tombol mengubah pesan
(daftar siapa yang sudah beli). Kalau semua anggota sudah ceklis, pin dilepas. Belum semua sampai 20:00 WIB: pengingat sekali.
Aturan waktu beli tidak berubah (uji 2018-2026: beli rutin mingguan, beli tambahan saat koreksi hasilnya sama dengan hari tetap).
QC 163 (permintaan user 1 Des 2026): pengingat lama tidak bisa diceklis (tombol hanya di pesan pagi yang tertutup pin sinyal) dan hanya sekali.
Sekarang: Senin WAJIB, kartu ceklis dikirim ulang dan disematkan ulang TIAP JAM 09:00-22:00 WIB sampai semua anggota ceklis.
Harga beli tiap orang dicatat saat menekan ✅. Beli tambahan (maks 2 per minggu, maks 1 per hari): BTC 2% atau lebih di bawah harga
beli terakhir seseorang, atau koreksi 5% dari puncak 7 hari. Senin + koreksi = 🌟 GOLDEN MOMENT."""
import json
import os
import time
import telegram_notify as TG
from config import STATE_DIR

FILE = os.path.join(STATE_DIR, "dca.json")


def _baca():
    try:
        with open(FILE) as f:
            return json.load(f)
    except Exception:
        return {"pesan": {}}


def _tulis(d):
    os.makedirs(STATE_DIR, exist_ok=True)
    d["pesan"] = dict(list(d["pesan"].items())[-20:])
    with open(FILE + ".tmp", "w") as f:
        json.dump(d, f)
    os.replace(FILE + ".tmp", FILE)


def anggota():
    """(uid, nama) semua anggota yang punya catatan robot."""
    import qse_saya as SY
    out = []
    for u in SY.daftar_pengguna():
        if u:
            out.append((str(u), SY.nama_pengguna(u)))
    return out


def tombol(kunci, jenis="dca"):
    if jenis == "tidur":          # QC 152 ceklis siap tidur
        return {"inline_keyboard": [[{"text": "✅ SL saya sudah di Bybit", "callback_data": f"d:ok:{kunci}"[:64]},
                                     {"text": "✅ Semua sudah", "callback_data": f"d:all:{kunci}"[:64]}]]}
    return {"inline_keyboard": [[{"text": "✅ Saya sudah beli", "callback_data": f"d:ok:{kunci}"[:64]},
                                 {"text": "✅ Semua sudah beli", "callback_data": f"d:all:{kunci}"[:64]}]]}


def _isi(p):
    sudah = p.get("sudah", {})
    ang = anggota()
    belum = [nm for u, nm in ang if u not in sudah]
    kata = "Sudah pasang SL" if p.get("jenis") == "tidur" else "Sudah beli"
    baris = (f"\n\n✅ <b>{kata}:</b> " + ", ".join(sudah.values())) if sudah else "\n\n⬜ Belum ada yang ceklis."
    if sudah and belum:
        baris += "\n⬜ <b>Belum:</b> " + ", ".join(belum)
    elif sudah and not belum:
        baris += "\n🎉 Semua sudah pasang, aman ditinggal tidur." if p.get("jenis") == "tidur" else "\n🎉 Semua sudah beli minggu ini."
    return p["teks"] + baris


def kirim(teks, kunci, jenis="dca", wajib=False):
    """Kirim pesan dengan tombol ceklis, sematkan. jenis dca (beli BTC) atau tidur (QC 152 siap tidur). Return id pesan atau None."""
    d = _baca()
    p = dict(teks=teks, sudah={}, t=time.time(), ingat=False, jenis=jenis, wajib=wajib)
    ids = TG.send([_isi(p)], markup=tombol(kunci, jenis)) or []
    p["mid"] = ids[0] if ids else None
    if p["mid"]:
        try:
            TG.pin(p["mid"])
        except Exception as ex:
            print("[WARN] dca pin", ex)
    d["pesan"][kunci] = p
    _tulis(d)
    return p["mid"]


def _segarkan(p, kunci):
    if not p.get("mid"):
        return
    try:
        import qse_menu as QM
        selesai = all(u in p.get("sudah", {}) for u, _ in anggota())
        QM._api("editMessageText", message_id=p["mid"], text=_isi(p), parse_mode="HTML",
                reply_markup=json.dumps({"inline_keyboard": []} if selesai else tombol(kunci, p.get("jenis", "dca"))))
        if selesai:
            TG.unpin(p["mid"])
    except Exception as ex:
        print("[WARN] dca edit", ex)


def _harga_btc():
    try:
        import bybit_fetch as B
        return float(B.harga("BTCUSDT") or 0)
    except Exception as ex:
        __import__("config").diam("qse_dca.py:harga", ex)
        return 0.0


def _catat_beli(d, uid, nama):
    """QC 163: harga BTC saat seseorang menekan ✅ = harga beli terakhirnya."""
    px = _harga_btc()
    if px > 0:
        d.setdefault("beli", {})[str(uid)] = dict(px=px, t=time.time(), nama=nama)


def dari_update(cq, uid, nama):
    """Dipanggil listener untuk tombol. Return True kalau tombol milik ceklis DCA."""
    data = (cq or {}).get("data") or ""
    if not data.startswith("d:"):
        return False
    _, jenis, kunci = (data.split(":", 2) + ["", ""])[:3]
    d = _baca(); p = d["pesan"].get(kunci)
    try:
        import qse_menu as QM
        QM._api("answerCallbackQuery", callback_query_id=cq.get("id"), chat_id=None,
                text="Tercatat" if jenis == "ok" else "Tercatat semua")
    except Exception as _ex:
        __import__("config").diam("qse_dca.py:98", _ex)
    if not p:
        return True
    p.setdefault("sudah", {})
    if jenis == "all":
        for u, nm in anggota():
            p["sudah"][u] = nm
            if p.get("jenis", "dca") == "dca":
                _catat_beli(d, u, nm)
        p["sudah"].setdefault(str(uid), nama or "anggota")
    else:
        p["sudah"][str(uid)] = nama or "anggota"
        if p.get("jenis", "dca") == "dca":
            _catat_beli(d, uid, nama or "anggota")
    d["pesan"][kunci] = p
    _tulis(d)
    _segarkan(p, kunci)
    return True


def ingat_tidur(now=None):
    """QC 152: 45 menit sesudah kartu SIAP TIDUR, anggota yang belum ceklis diingatkan sekali. Return list teks."""
    now = now or time.time()
    d = _baca(); out = []
    for kunci, p in d["pesan"].items():
        if p.get("jenis") != "tidur" or p.get("ingat") or not (2700 <= now - p.get("t", 0) <= 4 * 3600):
            continue
        belum = [nm for u, nm in anggota() if u not in p.get("sudah", {})]
        p["ingat"] = True
        if belum:
            out.append(f"😴 <b>PENGINGAT SIAP TIDUR</b>: {', '.join(belum)} belum ceklis SL di Bybit. Posisi yang SL-nya belum digeser "
                       "bisa balik ke SL saat kamu tidur. Samakan SL di Bybit dengan kartu yang disematkan, lalu tekan ✅.")
    if out or any(p.get("jenis") == "tidur" for p in d["pesan"].values()):
        _tulis(d)
    return out


def kirim_ulang(kunci, p, awalan):
    """QC 163: kirim ulang kartu ceklis (dengan tombol) ke bawah obrolan dan sematkan ulang. Pesan lama dilepas dari sematan."""
    lama = p.get("mid")
    ids = TG.send([awalan + "\n\n" + _isi(p)], markup=tombol(kunci, p.get("jenis", "dca"))) or []
    if not ids:
        return False
    p["mid"] = ids[0]
    try:
        TG.pin(p["mid"])
        if lama:
            TG.unpin(lama)
    except Exception as ex:
        __import__("config").diam("qse_dca.py:pin_ulang", ex)
    return True


def _wib(now):
    return time.gmtime(now + 7 * 3600)


def jaga(now=None):
    """QC 163, dipanggil tiap putaran listener: (1) Senin wajib dikirim ulang tiap jam 09-22 WIB sampai semua ceklis,
    (2) beli tambahan saat BTC 2% di bawah harga beli terakhir seseorang atau koreksi 5% dari puncak 7 hari. Return jumlah pesan."""
    now = now or time.time()
    w = _wib(now); d = _baca(); n = 0
    hari_ = time.strftime("%Y-%m-%d", w)
    for kunci, p in list(d["pesan"].items()):
        if p.get("jenis", "dca") != "dca" or time.strftime("%Y-%m-%d", _wib(p.get("t", 0))) != hari_:
            continue
        belum = [nm for u, nm in anggota() if u not in p.get("sudah", {})]
        if not belum or not (9 <= w.tm_hour <= 22) or now - float(p.get("ulang_t", p.get("t", 0))) < 3600:
            continue
        if not p.get("wajib") and w.tm_hour != 20:
            continue          # beli tambahan: diingatkan sekali jam 20
        p["ulang_t"] = now
        if kirim_ulang(kunci, p, (f"🔔 <b>WAJIB BELI BTC HARI INI</b> (Senin): {', '.join(belum)} belum ceklis. Diingatkan tiap jam sampai ceklis."
                                  if p.get("wajib") else f"🪙 <b>PENGINGAT BELI BTC</b>: {', '.join(belum)} belum ceklis.")):
            n += 1
    if n:
        _tulis(d)
    n += _tambahan(now)
    return n


def _tambahan(now):
    if os.environ.get("QSE_DCA_TAMBAH", "1") == "0":
        return 0
    w = _wib(now); d = _baca()
    if w.tm_wday == 0 or not (9 <= w.tm_hour <= 21) or now - float(d.get("cek_t", 0)) < 3600:
        return 0
    d["cek_t"] = now
    minggu = time.strftime("%G-%V", w)
    tb = d.setdefault("tambah", {})
    if tb.get("minggu") != minggu:
        tb.clear(); tb.update(minggu=minggu, n=0, hari="")
    if tb["n"] >= 2 or tb["hari"] == time.strftime("%Y-%m-%d", w):
        _tulis(d)
        return 0
    px = _harga_btc()
    if px <= 0:
        _tulis(d)
        return 0
    bawah = [(v.get("nama") or u, v["px"]) for u, v in d.get("beli", {}).items() if v.get("px") and px <= v["px"] * 0.98]
    koreksi = 0.0
    try:
        import bybit_fetch as B
        Dd = B._raw("BTCUSDT", "D", 10)
        c7 = Dd["close"].values.astype(float)[-7:]
        koreksi = (px / max(c7.max(), px) - 1) * 100
    except Exception as ex:
        __import__("config").diam("qse_dca.py:koreksi", ex)
    if not bawah and koreksi > -5:
        _tulis(d)
        return 0
    tb["n"] += 1; tb["hari"] = time.strftime("%Y-%m-%d", w)
    _tulis(d)
    teks = (f"🪙 <b>QSE v150 | BELI BTC TAMBAHAN</b> (ke-{tb['n']} dari maks 2 minggu ini)\nHarga BTC sekarang {px:,.0f} USDT"
            + (f", koreksi {koreksi:.1f}% dari puncak 7 hari" if koreksi <= -5 else "") + ".\n"
            + "".join(f"• {nm}: harga beli terakhir {b:,.0f}, sekarang {(px / b - 1) * 100:+.1f}%\n" for nm, b in bawah)
            + "Kalau ada dana tambahan, beli sekarang dengan jumlah biasa, lalu tekan ✅. Jadwal wajib tetap Senin.")
    kirim(teks, f"dcat{int(now)}")
    return 1


def ingat(now=None):
    """QC 163: diganti jaga() (kirim ulang dengan tombol). Tetap ada supaya pemanggil lama aman. Return list kosong."""
    return []


def ingat_lama(now=None):
    """20:00 WIB: pesan beli hari ini yang belum diceklis semua anggota diingatkan sekali. Return list teks."""
    now = now or time.time()
    if not (13 * 3600 <= now % 86400 <= 14 * 3600):          # 20:00-21:00 WIB
        return []
    d = _baca(); out = []
    for kunci, p in d["pesan"].items():
        if p.get("ingat") or now - p.get("t", 0) > 20 * 3600 or p.get("jenis") == "tidur":
            continue
        belum = [nm for u, nm in anggota() if u not in p.get("sudah", {})]
        if belum:
            p["ingat"] = True
            out.append(f"🪙 <b>PENGINGAT BELI BTC</b>: {', '.join(belum)} belum ceklis beli hari ini. "
                       "Tekan ✅ di pesan yang disematkan kalau sudah beli.")
    if out:
        _tulis(d)
    return out
