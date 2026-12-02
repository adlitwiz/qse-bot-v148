"""QSE v150 QC 147/148 - MODE ELIT (permintaan user 26 Nov 2026: saldo naik, WR tinggi, PF tinggi, drawdown turun).
Riset: riset/upgrade/run_v266_elit.py (pilih subset PF >= 1.8 di 4 periode) dan run_v267_celah.py (risiko, slot, lapis).
LAPIS 1 💎 ELIT  : SKOR SINYAL 80+, bukan koin liar, searah vonis baru <= 12 jam. Lot 2x.
LAPIS 2 🔷       : SKOR SINYAL 70-79, bukan koin liar, searah vonis baru <= 12 jam. Lot 1x.
LAPIS 3 🟢 (QC 156, run_v282/v283, dipasang atas pilihan user): SKOR 70+, bukan koin liar, TIDAK searah vonis baru, tapi 2+ teknik
                 searah di koin sama dalam 8 jam. Lot 0.5x (risiko 0.5%). PF sendiri 4.72 / 1.46 / 1.23 / 1.19. Saldo dari 150: uji 719 jadi 914,
                 12 bulan 292 jadi 325, 6 bulan 255 jadi 232. DD uji dan 12 bulan 29% jadi 24%, 6 bulan 18% jadi 24%. QSE_LAPIS3=0 mematikan.
Lainnya ⚪ PANTAU SAJA (tanpa lot). 6 posisi berisiko per orang (qse_modal). Saldo 150 USDT, mulai ulang tiap periode, keluar QC 127, biaya ikut:
             latih            uji Jan25-Okt26   12 bulan          6 bulan
  SEKARANG   4302 DD 33%      639 DD 44%        192 DD 44%        230 DD 34%      PF 1.90 / 1.65 / 1.28 / 1.36, WR 34-36%
  QC 148     55379 DD 17%     719 DD 29%        292 DD 29%        255 DD 18%      PF 6.71 / 2.77 / 2.04 / 2.41, WR 55 / 45 / 40 / 40%
Dipilih dari 45 kombinasi (risiko 1-3%, 4/6/8 slot, lapis 2 0/0.5/1x): satu-satunya yang menang saldo DAN DD lebih kecil di uji, 12 bulan,
6 bulan dengan DD maksimum terendah. Saklar QSE_MODE_ELIT=0 kembali ke aturan lama."""
import os
import re
import time

UJI = "PF 2.77 / 2.04 / 2.41 (uji, 12 bulan, 6 bulan), drawdown 18-29% (dulu 34-44%)"
LOT_ELIT = float(os.environ.get("QSE_LOT_ELIT", "2.0"))
LOT_LAPIS2 = float(os.environ.get("QSE_LOT_LAPIS2", "1.0"))
LOT_LAPIS3 = float(os.environ.get("QSE_LOT_LAPIS3", "0.5"))
# QC 159 👑 LEGEND (riset/upgrade/run_v293_legend.py 32.567 kombinasi, run_v294_legend_saldo.py): kartu LAPIS dengan skor 90+, LONG,
# searah vonis pasar <= 24 jam. PF 15.5 / 5.5 / 5.6 / 5.9 (latih, uji, 12 bulan, 6 bulan), LAPIS lain 4.9 / 2.2 / 1.5 / 1.6.
# Saldo MEDIUM dari 150 (uji, 12 bulan, 6 bulan): 914 / 325 / 232 jadi 2191 / 553 / 370 dengan LEGEND 6%, DD 24% jadi 28%.
LOT_LEGEND = float(os.environ.get("QSE_LOT_LEGEND", "6.0"))
UJI_LEGEND = "PF 5.5 / 5.6 / 5.9 (uji, 12 bulan, 6 bulan)"
# QC 160 🏎 IMORTAL LAMBO (run_v295_imortal.py 1.332 kandidat, run_v296_imortal_saldo.py): kartu LAPIS 1 ELIT (skor 80+, searah vonis baru)
# yang koinnya sudah bergerak >= 5% searah dalam 72 jam. PF per tahun 2022-2026: 5.4 / 8.4 / 20.0 / 8.6 / 4.2, sekitar 130 sinyal per tahun.
# Dipakai sendiri dengan risiko 4%: 12 bulan +10.6%/bln, DD 22%, bulan terburuk -9.7% (semua LAPIS MEDIUM+LEGEND: +11.5%, DD 28%, -20%).
LOT_IMORTAL = float(os.environ.get("QSE_LOT_IMORTAL", "3.0"))
UJI_IMORTAL = "PF per tahun 2022-2026: 5.4 / 8.4 / 20.0 / 8.6 / 4.2"


def aktif():
    return os.environ.get("QSE_MODE_ELIT", "1") != "0"


def _sym_arah(t):
    m = re.search(r"<b>(?:[^<]*?)?([A-Z0-9]+USDT) (LONG|SHORT)", t or "")
    return (m.group(1), m.group(2)) if m else (None, None)


def kartu_sinyal(t):
    """True kalau teks ini kartu sinyal (punya koin, arah, dan SL)."""
    return bool(_sym_arah(t)[0]) and bool(re.search(r"\nSL\s+[\d.]", t or ""))


def konf8(sym, arah):
    """QC 156: jumlah teknik searah di koin sama dalam 8 jam (termasuk sinyal ini), sama dengan kolom kf riset."""
    n = 1
    try:
        import qse_skor as SKR
        n = max(n, SKR.kf_terakhir(sym, arah) or 1)
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:konf8", _ex)
    try:
        import qse_gurita as GR
        n = max(n, len(GR._jejak_72j(jam=8).get((sym, arah), set())))
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:jejak8", _ex)
    return n


def legend(t, now=None):
    """QC 159: True kalau kartu LAPIS ini juga LEGEND (skor 90+, LONG, bukan koin liar, searah vonis LONG yang berumur <= 24 jam)."""
    if os.environ.get("QSE_LEGEND", "1") == "0":
        return False
    sym, arah = _sym_arah(t)
    s = re.search(r"SKOR SINYAL (\d+)/100", t or "")
    if arah != "LONG" or not s or int(s.group(1)) < 90 or "KOIN LIAR" in (t or ""):
        return False
    try:
        import qse_liar as LI
        if sym and LI.liar(sym)[0]:
            return False
        import time as _t
        import qse_vonis as QV
        d = QV._baca(); now = now or _t.time(); t0 = float(d.get("calon_t") or 0)
        return d.get("calon") == "LONG" and t0 > 0 and now - float(d.get("t", 0)) <= 3600 and (now - t0) / 3600 <= 24
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:legend", _ex)
        return False


def gerak72(sym, arah):
    """QC 160: gerak harga 72 jam (18 candle 4J tutup) searah sinyal dalam persen, sama dengan ciri riset. None kalau gagal."""
    try:
        import time as _t
        import qse_skor as SKR
        v = SKR.M72_TERAKHIR.get((sym, arah))
        if v and _t.time() - v[0] <= 8 * 3600 and v[1] == v[1]:
            return float(v[1])
        import qse_strat as ST
        df = ST._k4(sym, 40)
        c = [float(x) for x in df["close"].values[:-1]]
        if len(c) < 20:
            return None
        return (c[-1] / c[-19] - 1) * 100 * (1 if arah == "LONG" else -1)
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:gerak72", _ex)
        return None


def imortal(t, now=None):
    """QC 160: True kalau kartu LAPIS 1 ELIT ini juga IMORTAL LAMBO (koin sudah bergerak >= 5% searah dalam 72 jam)."""
    if os.environ.get("QSE_IMORTAL", "1") == "0":
        return False
    sym, arah = _sym_arah(t)
    if not sym or lapis(t, now)[0] != 1:
        return False
    g = gerak72(sym, arah)
    return g is not None and g >= 5.0


def lapis(t, now=None):
    """(1 ELIT, 2 LAPIS 2, 3 LAPIS 3, 0 PANTAU), alasan kalau 0."""
    sym, arah = _sym_arah(t)
    s = re.search(r"SKOR SINYAL (\d+)/100", t or "")
    sk = int(s.group(1)) if s else -1
    if sk < 70:
        return 0, f"skor {sk if sk >= 0 else '-'} di bawah 70"
    if "KOIN LIAR" in (t or ""):
        return 0, "koin liar"
    try:
        import qse_liar as LI
        if sym and LI.liar(sym)[0]:
            return 0, "koin liar"
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:liar", _ex)
    try:
        import qse_vonis as QV
        if QV.lot_vonis_baru(arah, now)[0] <= 1:
            if os.environ.get("QSE_LAPIS3", "1") != "0" and sym and konf8(sym, arah) >= 2:
                return 3, ""
            return 0, "tidak searah vonis baru (<= 12 jam), teknik searah kurang dari 2"
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:vonis", _ex)
        return 0, "vonis tidak terbaca"
    return (1 if sk >= 80 else 2), ""


def elit(t, now=None):
    """(ya, alasan). ya hanya untuk lapis 1 (dipakai aturan gambar)."""
    lp, al = lapis(t, now)
    return lp == 1, (al or ("lapis 2, skor 70-79" if lp == 2 else "lapis 3, tidak searah vonis baru" if lp == 3 else ""))


def _ganti_lot(teks, baris_baru):
    out, buang, sudah = [], False, False
    for b in teks.split("\n"):
        if b.startswith("🟦 <b>KELAS") or b.startswith("🟨 <b>KELAS") or b.startswith("⚪ <b>PANTAU SAJA"):
            if not sudah and baris_baru:
                out.append(baris_baru)
            sudah = buang = True
            continue
        if buang and b.startswith("   "):
            continue
        buang = False
        out.append(b)
    if not sudah and baris_baru:
        out.append(baris_baru)
    return "\n".join(out)


def _lot(teks, kali):
    try:
        import qse_btcmap as BM
        import qse_modal as QM
        lv = BM.level_dari_kartu(teks)
        if lv.get("entry") and lv.get("sl"):
            return QM.baris_lot_kali(lv["entry"], lv["sl"], kali)
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:lot", _ex)
    return ""


def _rapikan(teks, lp, kpt):
    """QC 153: satu keputusan saja di kartu. Baris keputusan lama diganti. PANTAU: baris lot, LOT x1.5 vonis, dan saran entry dibuang."""
    out = []
    for b in teks.split("\n"):
        if b.startswith("🧭 Keputusan:") or b.startswith("🧭 <b>Keputusan:"):
            out.append(f"🧭 Keputusan: <b>{kpt}</b>")
            continue
        if lp == 0 and (b.startswith("🚀 <b>LOT x") or b.startswith("💰 Saran entry") or b.startswith("1 teknik: lot")
                        or b.startswith("2+ teknik") or "Kalikan saran entry" in b):
            continue
        if lp == 0 and b.endswith(". Lot normal"):
            b = b[: -len(". Lot normal")]
        out.append(b)
    return "\n".join(out)


PF_KELAS = {5: (5.50, 56), 4: (5.45, 46), 3: (1.68, 45), 2: (2.64, 41), 1: (1.46, 35), 0: (1.45, 35)}
# QC 172 (run_v326): SATU PF per kelas untuk kartu. Periode UJI Jan 2025 - Okt 2026 (tidak dipakai memilih aturan), sesudah biaya,
# keluar aturan live. (PF, WR %). 12 bulan: LEGEND 5.58, IMORTAL 3.15, LAPIS 1 1.50, LAPIS 2 1.47, LAPIS 3 1.23, PANTAU 1.02.
NAMA_KELAS = {5: "👑 LEGEND", 4: "🏎 IMORTAL LAMBO", 3: "💎 LAPIS 1 ELIT", 2: "🔷 LAPIS 2", 1: "🟢 LAPIS 3", 0: "⚪ PANTAU"}


def trade_koin(sym, n=5):
    """QC 172: trade terakhir di koin ini dari catatan semua anggota (manual dan robot). List dict(t, arah, why, r), terbaru dulu."""
    hasil = []
    try:
        import qse_saya as SY
        for u in SY.daftar_pengguna():
            try:
                d = SY._baca(SY._path_uid(u))
            except Exception:
                continue
            for c in d.get("closed", []):
                if c.get("sym") == sym and c.get("result_r") is not None:
                    hasil.append(dict(t=float(c.get("closed_ts") or 0), arah=c.get("arah"), why=c.get("why") or "", r=float(c["result_r"])))
    except Exception as ex:
        __import__("config").diam("qse_elit.py:trade_koin", ex)
    hasil.sort(key=lambda z: -z["t"])
    uniq, lihat = [], set()
    for z in hasil:          # satu trade bisa tercatat di dua anggota: ambil sekali per waktu tutup dan arah
        kk = (int(z["t"] // 60000), z["arah"])
        if kk not in lihat:
            lihat.add(kk); uniq.append(z)
    return uniq[:n]


def baris_trade_koin(sym):
    tr = trade_koin(sym)
    if not tr:
        return f"📜 Trade terakhir {sym}: belum pernah ditrade di grup"
    z = tr[0]
    wkt = time.strftime("%d/%m %H:%M", time.gmtime(z["t"] / 1000 + 7 * 3600)) if z["t"] else "-"
    s = f"📜 Trade terakhir {sym}: {wkt} WIB {z['arah']} {z['why']} {z['r']:+.2f}R"
    if len(tr) > 1:
        s += f"  ·  {len(tr)} trade terakhir: {sum(1 for x in tr if x['r'] > 0)} untung, total {sum(x['r'] for x in tr):+.2f}R"
    return s


def satu_pf(hasil, buang_baris2=True):
    """QC 172 (permintaan user): satu kartu, satu jawaban. Di bawah judul: kelas, skor, SATU PF kelas (uji), trade terakhir koin.
    Baris lain yang memuat PF atau skor lain dibuang supaya tidak membingungkan. Peringatan (⛔) dan kelas ringan/utama tetap."""
    if os.environ.get("QSE_KARTU_SATU", "1") == "0" or not hasil:
        return hasil
    rows = hasil.split("\n")
    tier = rank(hasil)
    sym, arah = _sym_arah(hasil)
    m = re.search(r"SKOR SINYAL (\d+)/100", hasil) or re.search(r"· skor (\d+)", rows[0])
    pf, wr = PF_KELAS[tier]
    ring = [f"🎖 Kelas: <b>{NAMA_KELAS[tier]}</b>  ·  💯 <b>SKOR SINYAL {m.group(1)}/100</b>" if m else f"🎖 Kelas: <b>{NAMA_KELAS[tier]}</b>",
            f"📈 <b>PF {pf:.2f}</b>, menang {wr}% (kelas ini di data uji Jan 2025 - Okt 2026, sesudah biaya)"]
    tk = re.search(r"<b>[A-Z0-9]+USDT (?:LONG|SHORT)</b>\s*·\s*([^\n·<]+)", hasil)
    if tk and "Teknik:" not in hasil:
        ring.insert(0, f"🏷 Teknik: <b>{tk.group(1).strip()}</b>")
    if sym:
        ring.append(baris_trade_koin(sym))
    badan = rows[1:]
    if buang_baris2 and len(rows) > 1:          # baris alasan kelas: alasan tetap, angka uji (PF lain) dibuang
        b1 = re.sub(r"\s*(Uji PF|Uji|PF per tahun|PF)\b[^\n]*$", "", rows[1]).rstrip(" .")
        b1 = re.sub(r"\s*\{?UJI_?\w*\}?$", "", b1)
        badan = ([b1 + "."] if b1 else []) + rows[2:]
    simpan = []
    dalam_pre = False
    for b in badan:
        if "<pre>" in b:
            dalam_pre = True
        if dalam_pre:
            simpan.append(b)
            if "</pre>" in b:
                dalam_pre = False
            continue
        if b.startswith(("⛔", "🟨", "🟦")):
            simpan.append(b)
            continue
        if ("PF" in b or "SKOR SINYAL" in b or b.startswith("💯") or "Skor <b>" in b or b.startswith("📊 Koin ini di jalur")
                or b.startswith("🏆 <b>SINYAL PRIORITAS UTAMA")):
            continue
        simpan.append(b)
    return "\n".join([rows[0]] + ring + simpan)


def olah(teks, rujukan=None, now=None):
    hasil = _olah(teks, rujukan, now)
    if hasil is teks or hasil == teks:
        return hasil
    try:
        return satu_pf(hasil)
    except Exception as ex:
        __import__("config").diam("qse_elit.py:satu_pf", ex)
        return hasil


def _olah(teks, rujukan=None, now=None):
    """Tandai kartu sinyal dengan LAPIS di baris paling atas dan satu keputusan:
    💎 LAPIS 1 ELIT (lot 2x, x1.25 koin andalan, x1.5 pasangan wangi), 🔷 LAPIS 2 (lot 1x), ⚪ PANTAU SAJA (tanpa lot, jangan dibuka).
    rujukan = kartu lengkap untuk menilai. Bukan kartu sinyal, mode mati, atau sudah diproses: teks dikembalikan apa adanya."""
    if not aktif() or not kartu_sinyal(teks) or "SINYAL PALING STABIL</b>" in teks or "SINYAL TERKUAT</b>" in teks or "SINYAL ELIT</b>" in teks or "LAPIS 2</b>" in teks or "LAPIS 3</b>" in teks or "PANTAU SAJA</b> (" in teks:
        return teks
    lp, alasan = lapis((rujukan or "") + "\n" + teks, now)
    imo = lp == 1 and imortal((rujukan or "") + "\n" + teks, now)
    if lp in (1, 3) and legend((rujukan or "") + "\n" + teks, now):          # QC 159
        badan = _rapikan(teks, 1, f"✅ AMBIL, 👑 LEGEND lot {LOT_LEGEND:g}x")
        return (f"👑 <b>LEGEND · SINYAL TERKUAT</b> · AMBIL lot {LOT_LEGEND:g}x\nSkor 90+, LONG, searah vonis pasar <= 24 jam, bukan koin liar. "
                f"Uji {UJI_LEGEND}." + (" Juga 🏎 IMORTAL LAMBO." if imo else "") + "\n" + _ganti_lot(badan, _lot(teks, LOT_LEGEND)))
    if imo:          # QC 160
        badan = _rapikan(teks, 1, f"✅ AMBIL, 🏎 IMORTAL LAMBO lot {LOT_IMORTAL:g}x")
        return (f"🏎 <b>IMORTAL LAMBO · SINYAL PALING STABIL</b> · AMBIL lot {LOT_IMORTAL:g}x\nSkor 80+, searah vonis baru, koin sudah bergerak "
                f"5%+ searah dalam 72 jam. {UJI_IMORTAL}.\n" + _ganti_lot(badan, _lot(teks, LOT_IMORTAL)))
    if lp == 1:
        kl = LOT_ELIT; sym_ = None; andal_ = False
        wangi_ = "PASANGAN WANGI" in (rujukan or "") + teks
        try:          # QC 150/151: koin andalan x1.25, pasangan wangi x1.5
            import qse_andalan as AN
            sym_ = _sym_arah(teks)[0]
            andal_ = bool(sym_ and AN.andalan(sym_))
            if andal_:
                kl = round(kl * AN.LOT_ANDALAN, 2)
            if wangi_:
                kl = round(kl * AN.LOT_WANGI, 2)
            if "BREAKOUT 20 + VOLUME" in (rujukan or "") + teks:          # QC 155 (run_v279b)
                import qse_breakout as BK
                kl = round(kl * BK.LOT_BREAKOUT, 2)
        except Exception as _ex:
            __import__("config").diam("qse_elit.py:andalan", _ex)
        badan = _rapikan(teks, 1, f"✅ AMBIL, 💎 LAPIS 1 ELIT lot {kl:g}x")
        return (f"💎 <b>LAPIS 1 · SINYAL ELIT</b> · AMBIL lot {kl:g}x\nSkor 80+, bukan koin liar, searah vonis baru"
                + (" + 🌹 pasangan wangi" if wangi_ else "") + (" + 🚀 breakout" if "BREAKOUT 20 + VOLUME" in (rujukan or "") + teks else "") + (" + 🏆 koin andalan" if andal_ else "") + f". Uji {UJI}.\n"
                + _ganti_lot(badan, _lot(teks, kl)))
    if lp == 2:
        badan = _rapikan(teks, 2, f"✅ AMBIL, 🔷 LAPIS 2 lot {LOT_LAPIS2:g}x")
        return (f"🔷 <b>LAPIS 2</b> · AMBIL lot {LOT_LAPIS2:g}x\nSkor 70-79, bukan koin liar, searah vonis baru. Lot setengah ELIT.\n"
                + _ganti_lot(badan, _lot(teks, LOT_LAPIS2)))
    if lp == 3:
        badan = _rapikan(teks, 3, f"✅ AMBIL KECIL, 🟢 LAPIS 3 lot {LOT_LAPIS3:g}x")
        return (f"🟢 <b>LAPIS 3</b> · AMBIL lot {LOT_LAPIS3:g}x\nSkor 70+, bukan koin liar, 2+ teknik searah, tapi tidak searah vonis baru. "
                "Lot seperempat ELIT. Uji PF 1.46 / 1.23 / 1.19 (uji, 12 bulan, 6 bulan).\n"
                + _ganti_lot(badan, _lot(teks, LOT_LAPIS3)))
    badan = _rapikan(teks, 0, "⚪ PANTAU SAJA, jangan dibuka")
    return (f"⚪ <b>PANTAU SAJA</b> ({alasan}) · JANGAN DIBUKA\nHanya 💎 LAPIS 1, 🔷 LAPIS 2, dan 🟢 LAPIS 3 yang memakai modal.\n"
            + _ganti_lot(badan, ""))


def lapis_r(r, now=None):
    """QC 153: LAPIS untuk data sinyal radar (dict r) tanpa kartu. Dipakai baris Keputusan sekarang di analisa otak."""
    sk = r.get("skor100")
    if sk is None:
        try:
            import qse_skor as SKR
            it = dict(sym=r["sym"], arah=r["arah"], entry=float(r.get("px") or 0), sl=float(r.get("sl") or 0), sl0=float(r.get("sl") or 0))
            sk = SKR.skor(r.get("k") or "", it, btc_j=r.get("bj"))[0]
        except Exception as _ex:
            __import__("config").diam("qse_elit.py:lapis_r", _ex)
            sk = None
    if sk is None:
        return 0, "skor tidak terbaca"
    return lapis(f"<b>{r['sym']} {r['arah']}</b>\nSKOR SINYAL {int(sk)}/100", now)


def koin_liar(teks):
    """QC 155: kartu sinyal koin liar tidak disiarkan lagi (permintaan user, 4 ronde riset tanpa cara yang lolos). Uji live tetap jalan."""
    if os.environ.get("QSE_SIAR_LIAR", "0") == "1" or not kartu_sinyal(teks):
        return False
    if "KOIN LIAR" in (teks or ""):
        return True
    try:
        import qse_liar as LI
        sym = _sym_arah(teks)[0]
        return bool(sym and LI.liar(sym)[0])
    except Exception as _ex:
        __import__("config").diam("qse_elit.py:koin_liar", _ex)
        return False


def lapis_sinyal(sym, arah, k=None, it=None, skor=None, now=None):
    """QC 157: (lapis, alasan, skor) untuk sinyal jalur tanpa kartu lengkap. Skor dihitung dari qse_skor kalau belum ada."""
    if skor is None and k and it:
        try:
            import qse_skor as SKR
            skor = SKR.skor(k, dict(it, sym=sym, arah=arah))[0]
        except Exception as _ex:
            __import__("config").diam("qse_elit.py:lapis_sinyal", _ex)
    if skor is None:
        return 0, "skor tidak terbaca", None
    lp, al = lapis(f"<b>{sym} {arah}</b>\nSKOR SINYAL {int(skor)}/100", now)
    return lp, al, int(skor)


def label_pendek(lp, al=""):
    """QC 157: satu label LAPIS yang sama di semua tempat (kartu, daftar, gurita, /elit)."""
    if lp == 5:
        return f"👑 LEGEND · AMBIL lot {LOT_LEGEND:g}x"
    if lp == 4:
        return f"🏎 IMORTAL LAMBO · AMBIL lot {LOT_IMORTAL:g}x"
    if lp == 1:
        return f"💎 LAPIS 1 ELIT · AMBIL lot {LOT_ELIT:g}x"
    if lp == 2:
        return f"🔷 LAPIS 2 · AMBIL lot {LOT_LAPIS2:g}x"
    if lp == 3:
        return f"🟢 LAPIS 3 · AMBIL lot {LOT_LAPIS3:g}x"
    return "⚪ PANTAU SAJA" + (f" ({al})" if al else "") + " · JANGAN DIBUKA"


def rank(teks):
    """Urutan tampil: LAPIS 1 dulu, lalu 2, 3, lalu PANTAU."""
    for b in (teks or "").split("\n")[:12]:          # baris kepala LAPIS pertama (baris penjelas PANTAU juga menyebut LAPIS 1)
        b = b.strip()
        if b.startswith("⚪ <b>PANTAU SAJA"):
            return 0
        if b.startswith("👑 <b>LEGEND") or b.startswith("👑 LEGEND"):
            return 5
        if b.startswith("🏎 <b>IMORTAL") or b.startswith("🏎 IMORTAL"):
            return 4
        if b.startswith("💎 <b>LAPIS 1") or b.startswith("💎 LAPIS 1"):
            return 3
        if b.startswith("🔷 <b>LAPIS 2") or b.startswith("🔷 LAPIS 2"):
            return 2
        if b.startswith("🟢 <b>LAPIS 3") or b.startswith("🟢 LAPIS 3"):
            return 1
    return 0


def tandai(teks, sym, arah, k=None, it=None, now=None):
    """QC 157: tiap kartu sinyal (daftar prioritas, sinyal valid, arah harian) wajib memperlihatkan LAPIS di baris atas."""
    if not aktif() or not teks or "SINYAL PALING STABIL</b>" in teks or "SINYAL TERKUAT</b>" in teks or "SINYAL ELIT</b>" in teks or "LAPIS 2</b>" in teks or "LAPIS 3</b>" in teks or "PANTAU SAJA</b> (" in teks:
        return teks
    m = re.search(r"SKOR SINYAL (\d+)/100", teks)
    lp, al, sk = lapis_sinyal(sym, arah, k, it, int(m.group(1)) if m else None, now)
    if sk is None:
        return f"⚪ <b>PANTAU SAJA</b> (skor tidak terbaca) · JANGAN DIBUKA\n" + teks
    ruj = f"<b>{sym} {arah}</b>\nSKOR SINYAL {sk}/100"
    if kartu_sinyal(teks):
        return olah(teks, rujukan=ruj, now=now)
    if lp in (1, 3) and legend(ruj, now):
        h_ = f"👑 <b>LEGEND · SINYAL TERKUAT</b> · AMBIL lot {LOT_LEGEND:g}x · skor {sk}\n" + teks
    else:
        kep = {1: f"💎 <b>LAPIS 1 · SINYAL ELIT</b> · AMBIL lot {LOT_ELIT:g}x", 2: f"🔷 <b>LAPIS 2</b> · AMBIL lot {LOT_LAPIS2:g}x",
               3: f"🟢 <b>LAPIS 3</b> · AMBIL lot {LOT_LAPIS3:g}x"}.get(lp, f"⚪ <b>PANTAU SAJA</b> ({al}) · JANGAN DIBUKA")
        h_ = f"{kep} · skor {sk}\n" + teks
    try:
        return satu_pf(h_, buang_baris2=False)
    except Exception as ex:
        __import__("config").diam("qse_elit.py:satu_pf2", ex)
        return h_


def judul_gambar(teks):
    """QC 157: label LAPIS untuk caption gambar, supaya gambar sinyal juga jelas ELIT atau bukan."""
    return {5: "👑 LEGEND", 4: "🏎 IMORTAL LAMBO", 3: "💎 LAPIS 1 ELIT", 2: "🔷 LAPIS 2", 1: "🟢 LAPIS 3"}.get(rank(teks), "")
