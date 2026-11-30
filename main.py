"""QSE v150 Bot - pindai semua perpetual USDT Bybit, kirim sinyal ke Telegram.
Jadwal: tiap jam (TF 1J), dan tiap candle 4H tutup (TF 4J + 1J). Paksa semua TF: python main.py semua"""
import os
import sys
import csv
import json
import time
import datetime as dt
import traceback
import warnings
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor

from config import P, BYBIT_URL
from config import (STATE_DIR, TV_BARS, H1_BARS, FETCH_THREADS, PROC_WORKERS, ONLY_SYMBOLS, FP, TFS,
                    SCAN_MIN_TURNOVER, MAX_MENIT, CEK_JAM, ALARM_KONF, RAPOR_OK, CEK_1J)

os.makedirs(STATE_DIR, exist_ok=True)
os.environ.setdefault("NUMBA_CACHE_DIR", os.path.join(STATE_DIR, "numba_cache"))
warnings.filterwarnings("ignore")

import bybit_fetch as B
import qse_fixprofit as FX
import qse_perintah as QP
import qse_saya as SY
import qse_skill as SK
import qse_berita as BR
import qse_siklus as SIK
import qse_alarm as AL
import qse_uji as QU
import qse_modal as MD
import qse_pola as PL
import qse_makro as MK
import telegram_notify as TG

MIN_BARS = 300
H4 = 4 * 3600 * 1000
_BTC = {}


def _init(btc):
    global _BTC
    _BTC = btc
    warnings.filterwarnings("ignore")


def _work(sym, tick, pk, tfs):
    import qse_scan
    out, err = [], None
    for tf in tfs:
        try:
            if tf == "240":
                df = pk["h4c"]
                if len(df) < MIN_BARS:
                    continue
                h4 = pk["h4"]
                live = h4.iloc[-TV_BARS:] if len(h4) > len(df) and _ms(h4.index[-1]) + H4 > time.time() * 1000 else None
                out.append(qse_scan.process(sym, df, pk["h1c"], pk["d"], pk["w"], _BTC["h4c"], tick, "240",
                                            lim_h=FP["limit_hours"], btc_live=_BTC["h4"], df_live=live,
                                            h1_live=pk.get("h1")))
                try:          # EMA 200 candle 4J tutup terakhir, untuk jalur Tembus Trendline searah tren
                    out[-1]["e200"] = float(df["close"].ewm(span=200, adjust=False).mean().iloc[-1])
                except Exception as _ex:
                    __import__("config").diam("main.py:62", _ex)
            else:
                df = pk["h1c"].iloc[-(TV_BARS - 1):]
                if len(df) < MIN_BARS:
                    continue
                out.append(qse_scan.process(sym, df, None, pk["d"], pk["w"], _BTC["h4"], tick, "60", pk["h4"],
                                            _BTC["h1c"], lim_h=FP["limit_hours"], btc_live=_BTC["h4"]))
        except Exception:
            err = traceback.format_exc(limit=3)
    return out, err


def _ms(ts):
    return int(ts.value // 1_000_000)


def _open_syms():
    try:
        return {v["sym"] for v in FX.load()["open"].values()}
    except Exception:
        return set()


def _split(df, iv_ms):
    now = int(time.time() * 1000)
    ts = df.index.values.astype("datetime64[ms]").astype("int64")
    return df[ts + iv_ms <= now]


def fetch(sym, run4):
    if run4:
        h4 = B.get_klines(sym, "240", TV_BARS, closed_only=False)
        n1 = (H1_BARS - 1) if H1_BARS > 0 else len(h4) * 4 + 400
    else:
        h4 = B.get_klines(sym, "240", 1600, closed_only=False)
        n1 = TV_BARS
    h1 = B.get_klines(sym, "60", max(n1, TV_BARS), closed_only=False)
    return dict(h4=h4, h4c=_split(h4, H4).iloc[-(TV_BARS - 1):], h1c=_split(h1, 3600000), h1=h1,
                d=B.get_klines(sym, "D", 1500, closed_only=False), w=B.get_klines(sym, "W", 400, closed_only=False))


STATE = os.path.join(STATE_DIR, "state.json")


def _st_load():
    try:
        with open(STATE) as f:
            return json.load(f)
    except Exception as _ex:
        __import__("config").diam("main.py:111", _ex)
        return {}


def _st_update(upd):
    """Ubah sebagian state dengan kunci file, aman dipakai bersamaan dengan qse_listener.py."""
    import fcntl
    with open(STATE + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        st = _st_load()
        st.update(upd)
        with open(STATE + ".tmp", "w") as f:
            json.dump(st, f)
        os.replace(STATE + ".tmp", STATE)


def _listener_hidup():
    try:
        return time.time() - os.path.getmtime(os.path.join(STATE_DIR, "listener.alive")) < 180
    except OSError:
        return False


def perintah():
    """Cadangan bila qse_listener.py tidak aktif: proses perintah Telegram saat bot jalan."""
    if _listener_hidup():
        return
    st = _st_load()
    cmds, off = TG.ambil_perintah(st.get("tg_offset", 0))
    if off != st.get("tg_offset", 0):
        _st_update({"tg_offset": off})
    if cmds:
        print("Perintah diproses:", QP.proses(cmds, dari_main=True))


def trade_saya():
    """Pantau trade kamu (/entry). Aman walau listener juga jalan, tiap candle hanya diproses sekali."""
    try:
        pesan = SY.pantau()
    except Exception as ex:
        print("[WARN] pantau trade kamu:", ex)
        return
    if pesan:
        TG.send(["👤 <b>QSE v150 | TRADE KAMU</b>\n\n" + "\n".join(pesan)])


_SCAN = {}


def _radar(results, sudah, maks=6):
    """Koin rapor A/B dengan saran mutu A/B yang entry-nya belum tersentuh tapi paling dekat, plus perkiraan waktunya."""
    out = []
    for r in results:
        if r["tf"] != "240" or r["rapor"] not in ("A", "B") or r["symbol"] in sudah:
            continue
        c = r.get("live") or r["close"]
        best = None
        for x in r["saran"]:
            if x["sudah_masuk"] or x["mutu"] not in ("A", "B") or not r["atr"]:
                continue
            L = x["arah"] == "LONG"
            if (L and c <= x["sl"]) or ((not L) and c >= x["sl"]) or (L and c >= x["tp1"]) or ((not L) and c <= x["tp1"]):
                continue
            x = dict(x, skor=_skor(r, x, SY.ramal_btc4()))
            if not SY.TAMPIL_SEMUA and not SY.boleh_ikut("saran utama", x["arah"], x["skor"])[0]:
                continue
            if _gerbang(r, x):
                continue          # skor di bawah batas, BTC, atau berita melawan: jangan dipajang sebagai setup
            jarak = abs(c - x["entry"]) / r["atr"]
            if best is None or jarak < best[0]:
                best = (jarak, x)
        if best and best[0] <= 3:
            out.append((best[0], r, best[1]))
    out.sort(key=lambda z: z[0])
    rows = []
    for jarak, r, x in out[:maks]:
        c = r.get("live") or r["close"]
        t = r["tick"]
        jam = SY.estimasi_jam(c - x["entry"], r["atr"], 4)
        v = "EKSEKUSI" if x["eksekusi"] else "TAHAN, " + x["alasan"]
        rows.append(f"{IKON.get(x['arah'], '')} <b>{TG.e(r['symbol'])} {x['arah']}</b> | rapor {r['rapor']} | {TG.e(x['pola'])} "
                    f"mutu {x['mutu']}\n{_tanda_baris(r, x)}\n{_tabel(x, t, r['symbol'], x['arah'])}\n"
                    f"Jarak {abs(c - x['entry']) / c * 100:.2f}% | perkiraan tersentuh {SY.teks_waktu(jam)}\n↳ DASBOR: {TG.e(v)}")
    return rows


def _susun_scan(now):
    """Satu pesan /scan yang padat: kondisi pasar, kesimpulan, sinyal 4J dan 1J, koin unggulan, radar, zona emas, posisi."""
    d4, d1 = _SCAN.get("4j") or {}, _SCAN.get("1j") or {}
    res = d4.get("results") or []
    jam = now.astimezone(WIB).strftime("%d/%m %H:%M WIB")
    siap = [(r, x) for r, x in (d4.get("baru") or []) + (d4.get("masih") or [])]
    lain = (d4.get("cad") or []) + (d4.get("sik") or []) + (d4.get("fib") or []) + (d4.get("cad2") or [])
    s1j = d1.get("baru") or []
    sudah = {r["symbol"] for r, _ in d4.get("sel") or []}
    ung = _unggulan(res, sudah) if res else []
    rad = _radar(res, sudah | {r["symbol"] for r, *_ in lain}) if res else []
    # kondisi pasar
    pas = [f"🔎 <b>QSE v150 | SCAN SEKARANG</b>\n{jam}"]
    kond = []
    bt = next((r for r in res), None)
    if bt:
        kond.append(f"{TG.e(bt['btc'])} | arah diizinkan {bt.get('izin', '-')}")
    try:
        c = d4["b1"]["close"].values
        kond.append(f"BTC 1 jam {(c[-1] / c[-2] - 1) * 100:+.2f}% | 3 jam {(c[-1] / c[-4] - 1) * 100:+.2f}%")
    except Exception as _ex:
        __import__("config").diam("main.py:217", _ex)
    ctx = d4.get("ctx")
    if ctx:
        kond += [TG.e(x) for x in _berita_baris(ctx)]
    mb = MK.baris()
    if mb:
        kond.append(TG.e(mb))
    kartu = ((d4.get("blocks") or [""])[0]).split("\n")
    kond += [x for x in kartu if x.startswith(("🚀", "👤", "📡"))]
    kond.append(f"Dinilai ulang: {len(res)} koin rapor A/B dan posisi kamu (4J), {d1.get('n', 0)} koin (1J)")
    pas.append("🧭 <b>KONDISI PASAR</b>\n" + "\n".join(kond))
    # kesimpulan
    if siap or s1j:
        top = siap[0] if siap else (s1j[0][0], s1j[0][1])
        kes = (f"Ada {len(siap)} sinyal 4J dan {len(s1j)} sinyal 1J yang siap. Yang paling aku utamakan: "
               f"<b>{TG.e(top[0]['symbol'])} {top[1]['arah']}</b> ({TG.e(top[1]['pola'])}). Detailnya di bawah.")
    elif lain:
        kes = (f"Sinyal utama belum ada, tapi ada {len(lain)} saran jalur tambahan (lot lebih kecil). "
               f"Cek detailnya di bawah sebelum masuk.")
    elif ung:
        kes = ("Belum ada sinyal yang lolos semua syarat. Ada koin unggulan yang entry-nya dekat, tapi masih tertahan "
               "saringan. Boleh dipantau, jangan buru-buru.")
    elif rad:
        x = rad[0].split("\n")[0]
        kes = f"Belum ada yang layak entry sekarang. Koin yang paling dekat ke entry: {x}. Pasang /alert di level entry-nya."
    else:
        kes = "Pasar belum kasih peluang yang layak. Lebih baik tunggu laporan 4 jam berikutnya atau notif zona emas."
    pas.append("💬 <b>KESIMPULAN</b>\n" + kes)
    # isi dari cek 4J dan 1J tanpa header lama
    isi = [b for b in (d4.get("blocks") or [])[1:] if "Belum ada saran 4J baru" not in b]
    isi += [b for b in (d1.get("blocks") or [])[1:] if "Belum ada saran TF 1J" not in b]
    blocks = pas + isi
    if ung and not any("KOIN UNGGULAN" in b for b in blocks):
        blocks.append(f"{GARIS}\n⭐ <b>KOIN UNGGULAN DENGAN SARAN TERJANGKAU ({len(ung)})</b>\n\n" + "\n\n".join(ung))
    if rad:
        blocks.append(f"{GARIS}\n📍 <b>RADAR ENTRY TERDEKAT</b>\nRapor A/B, entry belum tersentuh, urut dari yang paling dekat. "
                      "Cocok dipasang /alert.\n\n" + "\n\n".join(rad))
    pos = [it for it in SY.lihat()["open"].values() if it["status"] in ("TERISI", "TP1")]
    if pos and not any("ANALISA POSISI" in b for b in blocks):
        peta = {r["symbol"]: r for r in res}
        blocks.append(f"{GARIS}\n👤 <b>POSISI KAMU ({len(pos)})</b>\n\n" +
                      "\n\n".join(_blok_posisi_analisa(it, peta.get(it["sym"]) or SY.hasil_robot(it["sym"])) for it in pos))
    return blocks


def scan_sekarang():
    """Dipanggil /scan lewat listener: nilai ulang koin rapor A/B di 4J dan 1J dengan harga terkini, kirim hasilnya."""
    import fcntl
    now = dt.datetime.now(dt.timezone.utc)
    lk = open(os.path.join(STATE_DIR, ".lock"), "a")
    try:
        fcntl.flock(lk, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        TG.send(["🔎 <b>QSE v150 | SCAN SEKARANG</b>\nScan terjadwal sedang berjalan. Hasilnya ikut terkirim sebentar lagi."])
        return
    try:
        _SCAN.clear()
        cek_cepat(now, paksa=True)
        if CEK_1J:
            cek_1j(now, paksa=True)
        TG.send(_susun_scan(now))
    except Exception:
        TG.send(["🔎 <b>QSE v150 | SCAN SEKARANG</b>\nScan gagal: " + TG.e(traceback.format_exc()[-300:])])
    finally:
        fcntl.flock(lk, fcntl.LOCK_UN)


def main():
    now = dt.datetime.now(dt.timezone.utc)
    if len(sys.argv) > 1 and sys.argv[1] == "--scan":
        scan_sekarang()
        return
    import fcntl
    _kunci = open(os.path.join(STATE_DIR, ".main.lock"), "a")
    try:
        fcntl.flock(_kunci, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("main.py lain sedang jalan, run ini dilewati.")
        return
    import signal

    def _kelamaan(*_):
        raise TimeoutError("main.py jalan lebih dari 50 menit, dihentikan supaya jadwal berikutnya tidak terkunci")
    signal.signal(signal.SIGALRM, _kelamaan)
    signal.alarm(50 * 60)

    def _penjaga_keras():
        # cadangan bila SIGALRM tidak bisa memutus (macet di thread lain atau saat Python menutup pool)
        time.sleep(52 * 60)
        print("[FATAL] main.py lewat 52 menit, keluar paksa supaya kunci jadwal lepas", flush=True)
        try:
            TG.send(["⚠️ <b>QSE v150 | SCAN TERLALU LAMA</b>\nmain.py lewat 52 menit dan aku hentikan paksa. "
                     "Jadwal berikutnya tetap jalan. Log: ~/qse_state/main.log"])
        except Exception as _ex:
            __import__("config").diam("main.py:311", _ex)
        os._exit(3)
    import threading
    threading.Thread(target=_penjaga_keras, daemon=True).start()
    _st_update({"main_mulai": time.time()})
    semua =len(sys.argv) > 1 and sys.argv[1] == "semua"
    tutup4 = (int(time.time() * 1000) // H4) * H4          # jam tutup candle 4J terakhir
    st = _st_load()
    run4 = "240" in TFS and (semua or tutup4 > st.get("scan4", 0))
    tfs = [t for t in TFS if (t == "60" and SARAN_DASBOR_1J) or (t == "240" and run4)]
    try:
        perintah()
        if tfs:
            scan(now, run4, tfs)
            if run4:
                _st_update({"scan4": tutup4})
                if CEK_1J:
                    cek_1j(now)
        else:
            jam_ini = int(time.time() // 3600)
            if _st_load().get("jam_cek") == jam_ini and not semua:
                print("Cek per jam untuk jam ini sudah jalan.")
                return
            _st_update({"jam_cek": jam_ini})
            pantau(now)
            if CEK_JAM and "240" in TFS:
                cek_cepat(now)
            if CEK_1J:
                cek_1j(now)
            uji_mingguan()
        try:
            _pin_rapikan()          # lepas pin saran yang sudah tidak berlaku (batal, kena SL, selesai)
        except Exception as ex:
            print("[WARN] rapikan pin", ex)
        _st_update({"main_ok": time.time()})
    except SystemExit:
        raise
    except Exception as ex:
        traceback.print_exc()
        TG.send([f"<b>QSE v150 | BOT GAGAL JALAN</b>\n{TG.e(type(ex).__name__)}: {TG.e(str(ex)[:300])}\n"
                 f"Log lengkap: ~/qse_state/main.log"])
        raise
    finally:
        signal.alarm(0)


def _evaluasi_saran(led, now):
    """Hasil semua saran robot kemarin dan 7 hari (simulasi dari level saran, bukan trade kamu)."""
    b = int(dt.datetime(now.year, now.month, now.day, tzinfo=dt.timezone.utc).timestamp() * 1000)
    rows = [GARIS, "📊 <b>EVALUASI SARAN ROBOT</b> (simulasi level saran, bukan trade kamu)"]
    for nama, a in (("Kemarin", b - 86400000), ("7 hari", b - 7 * 86400000)):
        cl = [c for c in led["closed"] if c.get("why") in ("SL", "BE", "TP2") and a <= c.get("closed_ts", 0) < b]
        if not cl:
            rows.append(f"{nama}: belum ada saran yang selesai")
            continue
        g = {}
        for c in cl:
            j = ("trendline" if c.get("tt") else "cadangan" if c.get("cadangan") else "siklus" if c.get("siklus") else "fib" if c.get("fib")
                 else "cadangan 2" if c.get("cad2") else "1J" if c.get("tf") == "60" else "utama")
            g.setdefault(f"{c['pola']} ({j})", []).append(c["result_r"])

        def st(x):
            w = [v for v in x if v > 0]
            rugi = -sum(v for v in x if v < 0)
            return len(x), len(w) / len(x) * 100, (sum(w) / rugi if rugi > 0 else 9.9), sum(x)
        semua = [v for x in g.values() for v in x]
        n, wr, pf, net = st(semua)
        rows.append(f"{'🟩' if net >= 0 else '🟥'} <b>{nama}</b>: {n} saran  ·  WR {wr:.0f}%  ·  PF {pf:.2f}  ·  total {net:+.2f}R")
        if len(g) > 1:
            urut = sorted(((k, st(v)) for k, v in g.items()), key=lambda z: -z[1][3])
            k, s_ = urut[0]
            rows.append(f"↳ profit terbanyak: {TG.e(k)} {s_[3]:+.2f}R ({s_[0]} saran, PF {s_[2]:.2f})")
            akur = max(((k, st(v)) for k, v in g.items() if len(v) >= 2), key=lambda z: (z[1][1], z[1][2]), default=None)
            if akur:
                rows.append(f"↳ paling akurat: {TG.e(akur[0])} WR {akur[1][1]:.0f}% PF {akur[1][2]:.2f} ({akur[1][0]} saran)")
    return "\n".join(rows)


def _pin_berlaku(isi, led):
    """Pin saran masih berlaku selama salah satu saran di dalamnya masih tercatat terbuka (menunggu, terisi, TP1)."""
    if isi == "lap":
        return True
    buka = {(v["sym"], v["arah"]) for v in led["open"].values()}
    return any(tuple(p) in buka for p in isi)


def _pin_rapikan(led=None):
    """Lepas pin saran (4 jam atau prospek) yang semua sarannya sudah batal, kena SL, atau selesai."""
    meta = dict(_st_load().get("pin_meta") or {})
    if not meta:
        return
    led = led or FX.load()
    for m, isi in list(meta.items()):
        if not _pin_berlaku(isi, led):
            TG.unpin(int(m))
            meta.pop(m)
    _st_update({"pin_meta": meta})


def _naikkan_pin_ichi():
    """Pin sinyal jalur candle 4J ini dinaikkan lagi setelah laporan 4 jam disematkan, supaya tetap paling atas."""
    st = _st_load()
    import qse_strat as ST
    slots = ["pin_sl", "pin_gzh"] + [f"pin_{k}" for k in ST.STRAT] + ["pin_strat", "pin_ob", "pin_ichi"]
    t4 = int(time.time() // 14400) * 14400
    for slot in slots:              # hanya pin sinyal candle 4J ini yang dinaikkan lagi, pin candle lama sudah dilepas
        mid = st.get(slot)
        if mid and st.get(slot + "_t", 0) >= t4 - 60:
            TG.unpin(mid)
            TG.pin(mid)


def _pin(ids, jenis="saran4", isi=None, led=None):
    """Slot pin saran. jenis:
    saran4 = laporan 4 jam yang ada sarannya: SEMUA pin saran lama dilepas, pin ini dipasang
    lap4   = laporan 4 jam tanpa saran: hanya pin laporan lama dan pin saran yang sudah tidak berlaku yang dilepas
    prospek = sinyal prospek atau saran 1 jam: ditambahkan, tidak melepas apa pun
    Pin peringatan dini trade kamu (pin_dini) diurus listener dan tidak pernah disentuh di sini."""
    if not ids or not ids[0]:
        return
    st = _st_load()
    meta = dict(st.get("pin_meta") or {})
    for m in (st.get("pin_ids") or []):                 # pin dari versi lama: anggap pin saran 4 jam
        meta.setdefault(str(m), "lap")
    err = TG.pin(ids[0])
    if err:
        if time.time() - st.get("pin_warn", 0) > 86400:
            TG.send([f"⚠️ <b>QSE v150 | PIN GAGAL</b>\nTelegram: {TG.e(str(err))}\nJadikan bot admin grup dengan izin "
                     f"<b>Sematkan pesan</b> (Pin messages), lalu sinyal berikutnya otomatis disematkan."])
            _st_update({"pin_warn": time.time()})
        return
    led = (led or FX.load()) if jenis == "lap4" else None
    for m, lama in list(meta.items()):
        if jenis in ("saran4", "lap4"):          # laporan 4 jam baru: semua pin laporan dan saran candle lama dilepas
            TG.unpin(int(m))
            meta.pop(m)
    meta[str(ids[0])] = "lap" if jenis == "lap4" else [list(p) for p in (isi or [])]
    _st_update({"pin_meta": meta, "pin_ids": [], "pin_id": ids[0]})
    _naikkan_pin_ichi()


def _konteks_berita(b1):
    """Kalender, delisting, dan guncangan BTC. Guncangan menahan sinyal baru 3 jam."""
    now_ms = int(time.time() * 1000)
    st = _st_load()
    g = BR.guncang(b1) if b1 is not None and len(b1) else None
    tahan = st.get("guncang_sampai", 0)
    kirim = None
    if g:
        if now_ms > tahan:
            kirim = g
        tahan = max(tahan, now_ms + 3 * 3600000)
        _st_update({"guncang_sampai": tahan})
    return dict(jeda=BR.jeda(now_ms), hari=BR.hari_ini(now_ms), delist=BR.delisting(),
                tahan=tahan if now_ms < tahan else 0, guncang=g, kirim_guncang=kirim)


SKOR_MIN = int(os.environ.get("QSE_SKOR_MIN", "50"))
GERBANG_BTC = os.environ.get("QSE_GERBANG_BTC", "1") != "0"
BERITA_DEPAN_JAM = 3


SKOR_LONGGAR = int(os.environ.get("QSE_SKOR_LONGGAR", "45"))
JAM_LONGGAR = 12          # WIB: kalau sampai jam ini belum ada sinyal sama sekali, saringan dilonggarkan sedikit
JAM_LONGGAR2 = 18         # WIB: masih sepi juga, batas skor turun lagi supaya hari itu tetap ada satu sinyal
SKOR_LONGGAR2 = 40


def _batas_longgar():
    jam = (int(time.time()) + 7 * 3600) % 86400 // 3600
    return SKOR_LONGGAR2 if jam >= JAM_LONGGAR2 else SKOR_LONGGAR


def _hari0_ms():
    now = int(time.time() * 1000)
    return (now + 7 * 3600000) // 86400000 * 86400000 - 7 * 3600000


def _ada_sinyal_hari_ini(led):
    """Sudah ada sinyal apa pun hari ini (WIB)? Cek semua jalur: robot, cadangan, fib, siklus, 1J, momentum, news,
    Ichimoku, dan Golden Zone Hunter."""
    h0 = _hari0_ms()
    # hanya sinyal yang benar-benar tampil (bisa diikuti). Sinyal tersembunyi tetap dicatat, tapi tidak dihitung,
    # supaya pelonggaran jam 12 dan 18 tetap jalan kalau hari itu belum ada sinyal yang bisa kamu ikuti
    for it in list(led["open"].values()) + led["closed"][-300:]:
        if ((it.get("start_ts") or it.get("sent_ts") or 0) >= h0
                and SY.boleh_ikut(SY._jalur_led(it), it.get("arah"), it.get("skor"))[0]):
            return True
    try:
        import qse_catat as CT
        d = CT._baca()
        peta = {"momentum": "saran momentum", "news_searah": "saran news", "news_mandiri": "saran news",
                "ichimoku": "saran ichimoku"}
        if any(it.get("t", 0) * 1000 >= h0 and SY.boleh_ikut(peta.get(it.get("jalur"), "lain"), it.get("arah"))[0]
               for it in d["open"] + d["closed"][-300:]):
            return True
    except Exception as _ex:
        __import__("config").diam("main.py:508", _ex)
    try:
        import qse_ichimoku as IC
        d = IC.lihat()
        if any(it.get("t", 0) * 1000 >= h0 for it in list(d["open"].values()) + d["closed"][-100:]):
            return True
    except Exception as _ex:
        __import__("config").diam("main.py:515", _ex)
    try:
        import qse_strat as ST
        for k in ST.STRAT:
            d = ST.lihat(k)
            if any(it.get("t", 0) * 1000 >= h0 for it in list(d["open"].values()) + d["closed"][-100:]):
                return True
    except Exception as _ex:
        __import__("config").diam("main.py:523", _ex)
    try:
        import qse_ob as OB
        d = OB.lihat()
        if any(it.get("t", 0) * 1000 >= h0 for it in list(d["open"].values()) + d["closed"][-100:]):
            return True
    except Exception as _ex:
        __import__("config").diam("main.py:530", _ex)
    return False


def _slot_longgar(led):
    """Boleh pakai saringan longgar? Hanya setelah jam 12 WIB, hari itu belum ada sinyal sama sekali,
    dan jatah 1 sinyal longgar per hari belum terpakai."""
    jam = (int(time.time()) + 7 * 3600) % 86400 // 3600
    if jam < JAM_LONGGAR:
        return False
    hari = time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))
    if _st_load().get("longgar_hari") == hari:
        return False
    return not _ada_sinyal_hari_ini(led)


def _gerbang(r, x, skor=True, led=None, longgar=False):
    """Cek wajib sebelum sinyal keluar, urut: skor setup, izin BTC 4J, BTC 1 jam, berita besar 3 jam ke depan,
    dan larangan membalik arah. Return alasan ditahan, kosong bila lolos. QSE_GERBANG_BTC=0 mematikan cek BTC 1 jam."""
    arah = x["arah"]
    batas = _batas_longgar() if longgar else SKOR_MIN
    if skor and x.get("skor") is not None and x["skor"] < batas:
        return f"skor setup {x['skor']}/100, minimal {batas}"
    izin = r.get("izin", "LONG dan SHORT")
    if izin != "LONG dan SHORT" and not izin.startswith(arah):
        return f"BTC 4J hanya mengizinkan {izin}"
    lawan = SY.btc_melawan(arah) if (GERBANG_BTC and not longgar) else []          # BTC 1 jam (ramalan 4 jam terbukti merusak hasil kalau dipakai menahan)
    if lawan:
        return "; ".join(lawan) + f", melawan {arah}"
    bd = SY.berita_depan(BERITA_DEPAN_JAM)
    if bd:
        return f"berita besar {bd['judul']} {BR.jam_wib(bd['ts'])}, tunggu sampai lewat"
    for it in ((led or {}).get("open") or {}).values():
        if it.get("sym") == r["symbol"] and it.get("arah") != arah and it.get("status") in ("MENUNGGU", "TERISI", "TP1"):
            return f"masih ada saran {it['arah']} aktif di koin ini, robot tidak membalik arah"
    return SY.cek_lintas(r["symbol"], arah)          # jalur lain: trade kamu, momentum, news, Ichimoku, GZH


def _saring_berita(sel, ctx, led=None):
    out = []
    for r, x in sel:
        why = ""
        if r["symbol"] in ctx["delist"]:
            why = "pengumuman delisting Bybit"
        elif ctx["tahan"]:
            why = "pasar bergejolak, sinyal baru ditahan sampai " + BR.jam_wib(ctx["tahan"])
        elif ctx["jeda"]:
            why = f"jeda berita {ctx['jeda']['judul']} {BR.jam_wib(ctx['jeda']['ts'])}"
        else:
            why = _gerbang(r, x, led=led)
            if (why and led is not None and _slot_longgar(led) and not _gerbang(r, x, led=led, longgar=True)
                    and SY.boleh_ikut("saran 1J" if r.get("tf") == "60" else "saran utama", x["arah"], x.get("skor"))[0]):
                # hari ini sepi: satu sinyal terbaik boleh lolos dengan skor minimal 45 tanpa cek BTC 1 jam
                x["longgar"] = why
                _st_update({"longgar_hari": time.strftime("%Y-%m-%d", time.gmtime(time.time() + 7 * 3600))})
                print(f"[GERBANG] {r['symbol']} {x['arah']} lolos saringan longgar (ketat: {why})")
                why = ""
        if why:
            x["buang"] = why
            print(f"[GERBANG] {r['symbol']} {x['arah']} ditahan: {why}")
            continue
        out.append((r, x))
    return out


def _berita_baris(ctx):
    rows = []
    if ctx["hari"]:
        rows.append("Berita hari ini: " + ", ".join(f"{TG.e(e['judul'])} {BR.jam_wib(e['ts'])[6:]}"
                                                    for e in ctx["hari"][:5]))
    if ctx["jeda"]:
        rows.append(f"⚠️ JEDA BERITA {TG.e(ctx['jeda']['judul'])}: sinyal baru ditahan")
    if ctx["tahan"]:
        rows.append("⚠️ PASAR BERGEJOLAK: sinyal baru ditahan sampai " + BR.jam_wib(ctx["tahan"]))
    return rows


def _cad_status(led):
    """Hasil saran cadangan. Mati otomatis bila setelah 30 trade WR di bawah 50% atau PF di bawah 1.2."""
    cl = [c for c in led["closed"] if c.get("cadangan") and c.get("why") in ("SL", "BE", "TP2")]
    n = len(cl)
    menang = sum(c["result_r"] for c in cl if c["result_r"] > 0)
    kalah = -sum(c["result_r"] for c in cl if c["result_r"] < 0)
    wr = sum(1 for c in cl if c["result_r"] > 0) / n * 100 if n else 0
    pf = menang / kalah if kalah > 0 else (9.9 if menang > 0 else 0)
    mati = n >= 30 and (wr < 50 or pf < 1.2)
    return dict(n=n, wr=wr, pf=pf, mati=mati, cl=cl)


def _cadangan(results, sel, led, tickers, ctx, rb, maks=3, konf_min=5):
    """Saran cadangan dari koin rapor A/B di zona emas searah bias, izin BTC, konfirmasi skill tinggi."""
    if _cad_status(led)["mati"] or ctx["tahan"] or ctx["jeda"] or not QU.aktif("cadangan"):
        return []
    st = _st_load()
    tutup = str(int(time.time() * 1000) // H4 * H4)
    sisa = maks - st.get("cad_n", {}).get(tutup, 0)
    if sisa <= 0:
        return []
    ada = {r["symbol"] for r, _ in sel} | _posisi_kamu()
    ada |= {v["sym"] for v in led["open"].values() if v.get("cadangan") and v["status"] == "MENUNGGU"}
    cand = []
    for r in results:
        p, sk = r.get("pasar") or {}, r.get("skill")
        if (r["tf"] != "240" or r["rapor"] not in ("A", "B") or r["symbol"] in ada or r["symbol"] in ctx["delist"]
                or not p.get("zona_searah") or not p.get("btc_ok") or not sk):
            continue
        arah = p["arah"]
        n_k, _, ok = SK.konfirmasi(sk, arah)
        if n_k < konf_min:
            continue
        tk = tickers.get(r["symbol"]) or {}
        if tk and (tk.get("turnover", 0) < FP["min_turnover"] or tk.get("spread", 0) > FP["max_spread_pct"]):
            continue
        if FX._muted(led, r["symbol"], "Cadangan zona emas", arah):
            continue
        L = arah == "LONG"
        c, a = r.get("live") or r["close"], r["atr"]
        lo, hi = sorted(p["gp"] if p.get("in_gp") else p["gz"])
        mid = (lo + hi) / 2
        if L:
            if c < lo - 0.5 * a or c > hi + 0.25 * a:
                continue
            order, e = ("MARKET", c) if c <= mid else ("LIMIT", mid)
        else:
            if c > hi + 0.5 * a or c < lo - 0.25 * a:
                continue
            order, e = ("MARKET", c) if c >= mid else ("LIMIT", mid)
        base = p["batal"] - a * P["slBuf"] if L else p["batal"] + a * P["slBuf"]
        dist = (e - base) if L else (base - e)
        if not dist > 0:
            dist = a * 1.5
        dist = min(max(dist, a * P["slMinA"]), a * P["slMaxA"])
        sl = e - dist if L else e + dist
        tp1 = e + 0.8 * dist if L else e - 0.8 * dist
        lv = sk.get("res" if L else "sup") or []
        tp2 = next((x for x in lv if (x - e if L else e - x) >= 1.2 * dist and (x - e if L else e - x) <= 3 * dist),
                   e + 1.8 * dist if L else e - 1.8 * dist)
        tab = next((x.get("p_tab") for x in r["saran"] if x["arah"] == arah and x.get("p_tab")), None)
        tab4 = next((x.get("p_tab4") for x in r["saran"] if x["arah"] == arah and x.get("p_tab4")), None)
        gap = abs(c - e) / a if a > 0 else 0
        dummy = dict(p_tab=tab, p_isi=100.0, p_tab4=tab4, p_isi4=100.0)
        p24 = 100.0 if order == "MARKET" else (FX._p_live(dummy, gap) if tab else None)
        p4 = 100.0 if order == "MARKET" else (FX._p_live(dummy, gap, "p_tab4", "p_isi4") if tab4 else None)
        if order == "LIMIT" and p24 is not None and p24 < FP["min_fill"]:
            continue
        risk = abs(e - sl)
        x = dict(cadangan=True, pola="Cadangan zona emas", alasan_pola="zona emas + skill tambahan", arah=arah,
                 mutu="C", golden=False, zona_emas=True, order=order, entry=e, sl=sl, tp1=tp1, tp2=tp2,
                 rr1=abs(tp1 - e) / risk, rr2=abs(tp2 - e) / risk, p_isi=p24, p_isi4=p4, p_tab=tab, p_tab4=tab4,
                 win=0, loss=0, wr=0.0, net_r=0.0, ev=0.0, dur=0.0, tersentuh=False, eksekusi=True,
                 sudah_masuk=False, slot=0, breakout=False, konf=n_k, konf_ok=ok,
                 p_arah=next((y.get("p_arah") for y in r["saran"] if y["arah"] == arah), 50.0),
                 n_arah=next((y.get("n_arah") for y in r["saran"] if y["arah"] == arah), 0))
        x["skor"] = n_k * 8 + (10 if r["rapor"] == "A" else 4) + (5 if order == "MARKET" else 0)
        cand.append((r, x))
    cand.sort(key=lambda z: (z[1]["konf"], z[0]["rapor"] == "A", z[0]["wr"]), reverse=True)
    return cand[:sisa]


def _catat_cadangan(led, cad):
    """Daftarkan saran cadangan ke catatan, hitung jatah per candle. Return daftar (r, x, tag)."""
    out = []
    for r, x in cad:
        tag = FX.register(led, r, x)
        if tag:
            out.append((r, x, tag))
    if out:
        st = _st_load()
        tutup = str(int(time.time() * 1000) // H4 * H4)
        n = dict(st.get("cad_n", {}))
        n[tutup] = n.get(tutup, 0) + sum(1 for _, _, t in out if t == "BARU")
        _st_update({"cad_n": {k: v for k, v in n.items() if int(k) >= int(tutup) - 6 * H4}})
    return out


def _bersih_dasbor(led):
    """Saran dasbor (bukan Tembus Trendline) yang masih MENUNGGU dibatalkan diam-diam: jalurnya sudah dimatikan."""
    for key in [k for k, v in led["open"].items() if v.get("status") == "MENUNGGU" and not v.get("tt")]:
        try:
            FX._close(led, key, led["open"][key], 0.0, "saran dasbor dimatikan", int(time.time() * 1000))
            led["open"][key]["status"] = "BATAL"
        except Exception as ex:
            print("[WARN] bersih dasbor", ex)


def _posisi_kamu():
    """Koin yang sedang kamu pegang (dari /entry): posisi jalan atau sudah TP1."""
    return {v["sym"] for v in SY.lihat()["open"].values() if v["status"] in ("TERISI", "TP1")}


def _catat_jalur(led, items, kunci):
    """Daftarkan saran jalur tambahan (cadangan atau siklus), hitung jatah per candle. Return (r, x, tag)."""
    out = []
    for r, x in items:
        why = _gerbang(r, x, skor=False, led=led)
        if why:
            print(f"[GERBANG] {r['symbol']} {x['arah']} ({kunci}) ditahan: {why}")
            continue
        tag = FX.register(led, r, x)
        if tag:
            out.append((r, x, tag))
    if out:
        st = _st_load()
        tutup = str(int(time.time() * 1000) // H4 * H4)
        n = dict(st.get(kunci, {}))
        n[tutup] = n.get(tutup, 0) + sum(1 for _, _, t in out if t == "BARU")
        _st_update({kunci: {k: v for k, v in n.items() if int(k) >= int(tutup) - 6 * H4}})
    return out


def _siklus_saran(results, sel, cad, led, tickers, ctx, maks=3):
    """Saran dari QSE SIKLUS: pola kembar teruji + arah 4J dan 1D + aliran dana (dengan OI) + BTC searah."""
    if ctx["tahan"] or ctx["jeda"] or not QU.aktif("siklus"):
        return []
    st = _st_load()
    tutup = str(int(time.time() * 1000) // H4 * H4)
    sisa = maks - st.get("sik_n", {}).get(tutup, 0)
    if sisa <= 0:
        return []
    ada = {r["symbol"] for r, _ in sel} | {r["symbol"] for r, _, _ in cad} | _posisi_kamu()
    cand = []
    for r in results:
        sk = (r.get("siklus") or {}).get("saran")
        if not sk or r["tf"] != "240" or r["symbol"] in ada or r["symbol"] in ctx["delist"]:
            continue
        tk = tickers.get(r["symbol"]) or {}
        if tk and (tk.get("turnover", 0) < FP["min_turnover"] or tk.get("spread", 0) > FP["max_spread_pct"]):
            continue
        if FX._muted(led, r["symbol"], "Siklus pola kembar", sk["arah"]):
            continue
        L = sk["arah"] == "LONG"
        c = r.get("live") or r["close"]
        if (L and (c <= sk["sl"] or c >= sk["tp1"])) or ((not L) and (c >= sk["sl"] or c <= sk["tp1"])):
            continue
        ch, oisk = SIK.oi_skor(r["symbol"], BYBIT_URL, r["siklus"]["pr_ch"])
        dana = r["siklus"]["aliran"]["skor"] + oisk
        if (L and dana < 0) or ((not L) and dana > 0):
            continue
        r["siklus"]["aliran"]["oi"], r["siklus"]["aliran"]["skor_oi"] = ch, dana
        order, e = sk["order"], sk["entry"]
        if order == "MARKET" or (L and c <= e) or ((not L) and c >= e):
            order, e = "MARKET", c
        risk = abs(e - sk["sl"])
        if risk <= 0:
            continue
        pk = r["siklus"]["pola"]
        x = dict(siklus=True, pola="Siklus pola kembar", alasan_pola="pola kembar teruji", arah=sk["arah"], mutu="S",
                 golden=False, zona_emas=False, order=order, entry=e, sl=sk["sl"], tp1=sk["tp1"], tp2=sk["tp2"],
                 rr1=abs(sk["tp1"] - e) / risk, rr2=abs(sk["tp2"] - e) / risk, p_isi=100.0 if order == "MARKET" else None,
                 p_isi4=None, win=0, loss=0, wr=0.0, net_r=0.0, ev=0.0, dur=0.0, tersentuh=False, eksekusi=True,
                 sudah_masuk=False, slot=0, breakout=False, dana=dana, hitR=sk["hitR"],
                 naik=pk["up"] * 100, nM=pk["n"], uji=f"{pk['hitN']}/{pk['hitT']}")
        cand.append((r, x))
    cand.sort(key=lambda z: (z[1]["hitR"], abs(z[1]["naik"] - 50), z[1]["nM"]), reverse=True)
    return cand[:sisa]


def _konfluensi(r, arah, zona=False):
    """Faktor pendukung di luar syarat v150. Tidak menyaring, hanya menambah keyakinan."""
    L = arah == "LONG"
    ok = []
    if zona:
        ok.append("zona emas")
    if r.get("skill") and SK.konfirmasi(r["skill"], arah)[0] >= 6:
        ok.append("skill 6/8+")
    sk = r.get("siklus") or {}
    pk = sk.get("pola") or {}
    if pk.get("n", 0) >= 3 and ((pk["up"] >= SIK.MIN_UP) if L else (pk["up"] <= 1 - SIK.MIN_UP)):
        ok.append("pola kembar")
    fl = (sk.get("aliran") or {}).get("skor", 0)
    if (fl >= 2) if L else (fl <= -2):
        ok.append("aliran dana")
    c4, cd = sk.get("c4P"), sk.get("cDP")
    if c4 is not None and cd is not None and ((c4 >= 55 and cd >= 55) if L else (c4 <= 45 and cd <= 45)):
        ok.append("arah 4J dan 1D")
    ch = (r.get("pola_chart") or {}).get("chart") or {}
    if ch.get("arah") == ("NAIK" if L else "TURUN"):
        ok.append(ch["nama"])
    return len(ok), ok


def _lev_maks(x):
    slp = abs(x["entry"] - x["sl"]) / x["entry"] if x["entry"] > 0 else 1
    return max(1, min(FP["lev_cap"], int(1 / (slp * 1.3 + 0.006))))


def _alasan_cad(rs, ctx):
    if not QU.aktif("cadangan"):
        return "Tidak ada: jalur ini dimatikan uji mundur karena hasil 6 bulannya jelek."
    if ctx and (ctx["tahan"] or ctx["jeda"]):
        return "Tidak ada: sinyal baru sedang ditahan (jeda berita atau pasar bergejolak)."
    z = [r for r in rs if r["rapor"] in ("A", "B") and (r.get("pasar") or {}).get("zona_searah")
         and r["pasar"].get("btc_ok")]
    if not z:
        return "Tidak ada: belum ada koin rapor A/B di zona emas yang diizinkan BTC."
    best = max(SK.konfirmasi(r.get("skill"), r["pasar"]["arah"])[0] for r in z)
    return (f"Tidak ada: {len(z)} koin di zona emas, konfirmasi skill tertinggi {best}/8, "
            f"butuh minimal 5/8. Koinnya ada di bagian 3 untuk analisa manual.")


def _alasan_sik(rs, ctx):
    if not QU.aktif("siklus"):
        return "Tidak ada: jalur ini dimatikan uji mundur karena hasil 6 bulannya jelek."
    if ctx and (ctx["tahan"] or ctx["jeda"]):
        return "Tidak ada: sinyal baru sedang ditahan (jeda berita atau pasar bergejolak)."
    n = sum(1 for r in rs if ((r.get("siklus") or {}).get("saran")))
    if n:
        return f"Tidak ada: {n} kandidat pola kembar tertahan aliran dana, likuiditas, atau posisi kamu."
    return ("Tidak ada: belum ada pola kembar yang teruji dan searah dengan arah 4J, 1D, aliran dana, dan BTC "
            "di candle ini.")


def _blok_sik(no, r, x, tag, led):
    sk = r["siklus"]
    pk = sk["pola"]
    arah_txt = "naik" if x["arah"] == "LONG" else "turun"
    k = [f"{pk['n']} pola harga mirip di sejarah, sesudahnya {arah_txt} "
         f"{x['naik'] if x['arah'] == 'LONG' else 100 - x['naik']:.0f}%, teruji {x['uji']} tepat",
         f"Peluang naik: 4J {sk['c4P']:.0f}%, harian {sk['cDP']:.0f}%, BTC {r['bProb']:.0f}%",
         f"Aliran dana skor {x['dana']:+d}/4"]
    return _kartu(no, r, x, "saran siklus", "SARAN BARU" if tag == "BARU" else "entry diperbarui", led, kenapa=k)


def _konf_candle(p, arah):
    return SY.konfirmasi_candle(p, arah)[0]


def _fib_saran(results, sudah, led, tickers, ctx, maks=3):
    """Saran skill tambahan: harga di golden pocket 0.618-0.65 searah bias, konfirmasi skill minimal 5/8,
    candle konfirmasi, BTC mengizinkan. SL di luar ujung kaki fib plus ekor candle khas koin, TP1 ujung kaki, TP2 1.272."""
    if ctx["tahan"] or ctx["jeda"] or not QU.aktif("fib"):
        return []
    st = _st_load()
    tutup = str(int(time.time() * 1000) // H4 * H4)
    sisa = maks - st.get("fib_n", {}).get(tutup, 0)
    if sisa <= 0:
        return []
    cand = []
    for r in results:
        p, sk = r.get("pasar") or {}, r.get("skill")
        if (r["tf"] != "240" or r["symbol"] in sudah or r["symbol"] in ctx["delist"] or r["rapor"] == "D buruk"
                or not p.get("in_gp") or not p.get("zona_searah") or not p.get("btc_ok") or not sk):
            continue
        arah = p["arah"]
        L = arah == "LONG"
        n_k, _, ok = SK.konfirmasi(sk, arah)
        if n_k < 5 or not _konf_candle(p, arah):
            continue
        tk = tickers.get(r["symbol"]) or {}
        if tk and (tk.get("turnover", 0) < FP["min_turnover"] or tk.get("spread", 0) > FP["max_spread_pct"]):
            continue
        if FX._muted(led, r["symbol"], "Fib golden pocket", arah):
            continue
        c, a = r.get("live") or r["close"], r["atr"]
        w = ((r.get("pola_chart") or {}).get("wick") or {}).get("bawah" if L else "atas", 0.45)
        buf = max(0.45, w + 0.1) * a
        sl = p["fib_lo"] - buf if L else p["fib_hi"] + buf
        tp1 = p["fib_hi"] if L else p["fib_lo"]
        tp2 = p["e127"]
        risk = abs(c - sl)
        if risk <= 0 or risk > 3 * a or (L and not (sl < c < tp1 < tp2)) or ((not L) and not (sl > c > tp1 > tp2)):
            continue
        rr1, rr2 = abs(tp1 - c) / risk, abs(tp2 - c) / risk
        if rr1 < 0.8 or rr2 < 1.5:
            continue
        x = dict(fib=True, pola="Fib golden pocket", alasan_pola="0.618-0.65 + skill", arah=arah, mutu="F", golden=False,
                 zona_emas=True, order="MARKET", entry=c, sl=sl, tp1=tp1, tp2=tp2, rr1=rr1, rr2=rr2, p_isi=100.0,
                 p_isi4=100.0, win=0, loss=0, wr=0.0, net_r=0.0, ev=0.0, dur=0.0, tersentuh=False, eksekusi=True,
                 sudah_masuk=False, slot=0, breakout=False, konf=n_k, konf_ok=ok)
        cand.append((r, x))
    cand.sort(key=lambda z: (z[1]["konf"], z[0]["rapor"] in ("A", "B"), z[1]["rr2"]), reverse=True)
    return cand[:sisa]


def _cadangan2(results, sudah, led, tickers, ctx, maks=3):
    """Saran cadangan 2: rapor robot A/B dan saran mutu A/B yang di DASBOR masih TAHAN (alasan ditulis).
    Tetap lewat semua saringan harga dan fix profit. Lot kecil."""
    if ctx["tahan"] or ctx["jeda"]:
        return []
    st = _st_load()
    tutup = str(int(time.time() * 1000) // H4 * H4)
    sisa = maks - st.get("cad2_n", {}).get(tutup, 0)
    if sisa <= 0:
        return []
    keras = ("harga sudah lewat", "rapor", "SL", "spike", "jebakan", "sudah")
    salinan = []
    for r in results:
        if r["tf"] != "240" or r["rapor"] not in ("A", "B") or r["symbol"] in sudah or r["symbol"] in ctx["delist"]:
            continue
        sar = []
        for x in r["saran"]:
            if x["eksekusi"] or x["sudah_masuk"] or x["mutu"] not in ("A", "B") or any(k in x["alasan"] for k in keras):
                continue
            y = dict(x, eksekusi=True, cad2=True, alasan_tahan=x["alasan"])
            sar.append(y)
        if sar:
            salinan.append(dict(r, saran=sar))
    sel, _ = FX.select(salinan, tickers, led)
    for r, x in sel:
        x["skor"] = _skor(r, x, SY.ramal_btc4())
    sel.sort(key=lambda z: z[1]["skor"], reverse=True)
    return sel[:sisa]


def _trendline(results, sudah, led, ctx, maks=5):
    """Jalur Tembus Trendline searah tren: pola Tembus Trendline di DASBOR, SHORT, close 4J di bawah EMA 200, saran baru
    (belum tersentuh). Rapor, mutu, dan status DASBOR tidak dipakai, sama dengan uji 5 tahun 108 koin (PF 1.47).
    Level entry, SL, TP1, TP2 dari DASBOR. Return [(r, x)]."""
    if ctx["tahan"] or ctx["jeda"]:
        return []
    st = _st_load()
    seen = list(st.get("tt_seen", []))
    out = []
    for r in results:
        if r["tf"] != "240" or r["symbol"] in sudah or r["symbol"] in ctx["delist"] or not r.get("e200"):
            continue
        if r["close"] >= r["e200"]:
            continue
        for x in r["saran"]:
            if x["pola"] != "Tembus Trendline" or x["arah"] != "SHORT" or x["order"] == "TUNGGU":
                continue
            if x.get("sudah_masuk") or x.get("tersentuh") or x.get("sl_kena") or x.get("tp1_kena"):
                continue
            k = f"{r['symbol']}|{x.get('idx')}|{x['entry']:.10g}"
            if k in seen:
                continue
            seen.append(k)
            why = ""
            bd = SY.berita_depan(BERITA_DEPAN_JAM)
            if bd:
                why = f"berita besar {bd['judul']}"
            for it in led["open"].values():
                if it.get("sym") == r["symbol"] and it.get("arah") != "SHORT" and it.get("status") in ("MENUNGGU", "TERISI", "TP1"):
                    why = "masih ada saran LONG aktif di koin ini"
            why = why or SY.cek_lintas(r["symbol"], "SHORT")
            if why:
                print(f"[TRENDLINE] {r['symbol']} ditahan: {why}")
                continue
            y = dict(x, tt=True, eksekusi=True)
            try:
                y["skor"] = _skor(r, y, SY.ramal_btc4())
            except Exception:
                y["skor"] = None
            out.append((r, y))
            break
    _st_update({"tt_seen": seen[-600:]})
    return out[:maks]


def _blok_tt(no, r, x, tag, led):
    k = [f"Pola Tembus Trendline di DASBOR ({TG.e(x.get('alasan_pola', 'harga menembus garis tren'))})",
         "Harga 4J di bawah EMA 200: tren turun"]
    if "STOP" in x["order"]:
        # v150: uji 30 koin 2023-2026 (riset/v150/hasil_tt_sentuh.txt lawan hasil_tt_tutup4j.txt): order Conditional yang terisi saat
        # harga menyentuh entry PF 2.62 (107 trade), menunggu candle 4J tutup di bawah entry lalu MARKET PF 0.72 (88 trade). Cara lama dibuang.
        o1 = (f"Pasang sekarang di Bybit: Conditional, Sell, Trigger Price {TG.fp(x['entry'], r.get('tick'))} (Last Price), Market. "
              f"Isi SL dan TP1 di order itu juga. Order terisi sendiri saat harga turun menyentuh entry. Kalau 24 jam belum terisi, batalkan")
    else:
        o1 = f"Pasang {x['order']} di {TG.fp(x['entry'], r.get('tick'))}, berlaku 24 jam"
    cara = [o1,
            "TP1: tutup separuh, pindahkan SL ke harga entry", "Sisanya ke TP2"]
    teks = _kartu(no, r, x, "saran trendline", "SARAN BARU" if tag == "BARU" else "entry diperbarui", led, kenapa=k, cara=cara)
    try:
        rows = teks.split("\n")
        i = next((n for n, z in enumerate(rows) if "BISA DIIKUTI" in z or "TIDAK DISARANKAN" in z), None)
        if i is not None:
            rows[i + 1:i + 1] = nilai_tt(x)
        teks = "\n".join(rows)
    except Exception as ex:
        print("[WARN] nilai trendline", ex)
    try:
        import qse_jagoan as JG          # QC 62: label mahkota Jagoan / 🌱 Berpotensi di kartu Tembus Trendline
        jg = JG.tandai("trendline", dict(sym=r["symbol"], arah=x["arah"]), mesin=(x.get("win", 0), x.get("loss", 0)))
        if jg:
            teks = "\n".join(jg) + "\n" + teks
    except Exception as ex:
        print("[WARN] jagoan trendline", ex)
    return teks


# v150: skor Tembus Trendline. Uji ulang 3 Nov 2026 (riset/v150/hasil_tt.txt, tt_kumpul.py + tt_nilai.py): mesin QSE yang sama dengan
# bot, dijalankan mundur tiap 3 candle 4J di 30 koin Bybit, candle 1D/1W berjalan dibangun dari 1J yang sudah tutup, order STOP harus
# terisi dalam 24 jam, SL dicek dulu, biaya 0.15%: 107 trade 2023-2026, WR 83%, PF 2.62 (2025 PF 1.96, 2026 PF 1.68).
# Cara masuk yang diuji: order Conditional terisi saat harga menyentuh entry. Menunggu candle 4J tutup lalu MARKET PF 0.72 (dibuang).
# FOKUS BTC SHORT (searah) PF 3.11 (n 43), TAHAN PF 3.14 (n 37), LONG (lawan) PF 1.63 (n 27, 2025 PF 0.17).
# Rekam jejak koin dari mesin tidak memilah: semua sinyal yang dikeluarkan mesin sudah punya minimal 10 trade dengan PF di atas 1.5.
TT_UJI = dict(n=107, wr=83, pf=2.62, pf26=1.68, searah=3.11, tahan=3.14, lawan=1.63)


def nilai_tt(x):
    """Baris skor, komando BTC, dan rekam jejak koin untuk kartu Tembus Trendline."""
    fokus = None
    try:
        import qse_btcmap as BM
        fokus = BM.peta().get("fokus")
    except Exception as ex:
        print("[WARN] peta btc trendline", ex)
    lawan = fokus is not None and fokus not in (x["arah"], "TAHAN")
    skor = 60 if lawan else 75
    u = TT_UJI
    rows = [f"💯 <b>Skor {skor}/100</b>  ·  uji 2023-2026 30 koin: {u['n']} trade, WR {u['wr']}%, PF {u['pf']:.2f} (2026 PF {u['pf26']:.2f})"]
    if fokus is None:
        rows.append("🧭 Peta BTC belum terbaca, anggap skor 60")
    elif lawan:
        rows.append(f"🧭 BTC fokus {fokus}: <b>lawan arah</b>, PF uji {u['lawan']:.2f}. Skor di bawah 75, lewati kalau ikut syarat ambil")
    else:
        rows.append(f"🧭 BTC fokus {fokus}: {'searah' if fokus == x['arah'] else 'netral'}, PF uji {u['searah'] if fokus == x['arah'] else u['tahan']:.2f}")
    if x.get("win", 0) + x.get("loss", 0) > 0:
        rows.append(f"📊 Koin ini di pola ini (mesin DASBOR): {x.get('win', 0)} TP, {x.get('loss', 0)} SL, PF {x.get('pf', 0):.2f}")
    return rows


def _blok_fib(no, r, x, tag, led):
    k = [TG.e(SY.fib_teks(r)), f"Skill searah {x['konf']}/8: {', '.join(x['konf_ok'])}",
         f"Candle: {TG.e(SY.konfirmasi_candle(r['pasar'], x['arah'])[1])}"]
    cara = ["Masuk MARKET sekarang, SL di luar ekor candle khas koin ini",
            "TP1 di puncak kaki fib: tutup separuh, pindahkan SL ke harga entry", "Sisanya ke extension 1.272 (TP2)"]
    return _kartu(no, r, x, "saran fib", "SARAN BARU" if tag == "BARU" else "entry diperbarui", led, kenapa=k, cara=cara)


def _blok_cad2(no, r, x, tag, led):
    return _kartu(no, r, x, "saran cadangan 2", f"DASBOR masih TAHAN ({x['alasan_tahan']})", led)


def _baris_waktu(r, x):
    jam_c = r["tf_ms"] / 3600000
    e1 = SY.estimasi_jam(x["tp1"] - x["entry"], r["atr"], jam_c)
    e2 = SY.estimasi_jam(x["tp2"] - x["entry"], r["atr"], jam_c)
    return (f"Perkiraan tersentuh: TP1 {SY.teks_waktu(e1)} ({SY.perkiraan_hari(e1)}) | "
            f"TP2 {SY.teks_waktu(e2)} ({SY.perkiraan_hari(e2)})")


def _blok_cad(no, r, x, tag, led):
    k = [f"Harga di zona emas searah bias robot, BTC mengizinkan",
         f"Skill searah {x['konf']}/8: {', '.join(x['konf_ok'])}",
         f"Rapor robot {r['rapor']}, WR {r['wr']:.0f}%"]
    return _kartu(no, r, x, "saran cadangan", "SARAN BARU" if tag == "BARU" else "entry diperbarui", led, kenapa=k)


def _wr_baris(led):
    """Winrate hanya dari trade yang benar-benar kamu entry (/entry), plus status uji mundur jalur tambahan."""
    us = SY.daftar_pengguna()
    bag = []
    for u in us:
        SY.pakai(u)
        try:
            d = SY.lihat()
            judul = "📈 WR TRADE KAMU" + (f" · {SY.nama_pengguna(u)}" if len(us) > 1 else "")
            if len(us) > 1 and not d["closed"] and not d["open"]:
                continue
            bag.append(SY.ringkas_rapi(judul, d["closed"]) + "\n\n" + SY.wr_jalur(d["closed"]))
        finally:
            SY.pakai(None)
    out = f"{GARIS}\n" + "\n\n".join(bag)
    if QU.lihat():
        out += "\n\n" + QU.ringkas()
    return out


def cek_1j(now, jalur_aktif=True, paksa=False):
    """Saran TF 1J selektif: hanya koin rapor 4J A/B, arah 1J searah bias 4J, lolos semua syarat v150 di chart 1 jam.
    Statistik rapor robot 1J dicatat sebagai uji jalur 1J. Tidak menghapus cek per jam TF 4J."""
    t0 = time.time()
    if not SARAN_DASBOR_1J:
        if paksa:
            _SCAN["1j"] = dict(blocks=["🔎 <b>QSE v150 | SCAN SEKARANG TF 1J</b>\nSaran 1J dimatikan: uji 111 koin data 1 jam "
                                       "2020-2026, tidak ada aturan 1J yang untung setelah biaya (PF 1.00 sampai 1.11). "
                                       "Pakai sinyal 4J jalur terbukti."], baru=[], n=0)
        return
    try:
        with open(os.path.join(STATE_DIR, "screening_terbaru.json")) as f:
            lama = json.load(f)
    except Exception as _ex:
        __import__("config").diam("main.py:1103", _ex)
        return
    r4 = {r["symbol"]: r for r in lama if r.get("tf", "240") == "240" and r["rapor"] in ("A", "B")}
    if not r4:
        return
    syms = B.get_symbols()
    tickers = B.get_tickers()
    b4 = B.get_klines("BTCUSDT", "240", TV_BARS, closed_only=False)
    b1 = B.get_klines("BTCUSDT", "60", TV_BARS, closed_only=True)
    _init(dict(h4=b4, h4c=_split(b4, H4).iloc[-(TV_BARS - 1):], h1c=b1))
    led = FX.load()
    FX.antrian_terapkan(led)
    hasil = []
    for sym in [s for s in r4 if s in syms]:
        try:
            pk = fetch(sym, True)
            out, err = _work(sym, syms[sym], pk, ["60"])
            if err:
                print(f"[ERROR] 1J {sym}\n{err}")
            hasil += out
        except Exception as ex:
            print(f"[ERROR] 1J {sym}: {ex}")
    QU.catat_1j([r for r in hasil if r["rapor"] in ("A", "B")])
    for r in hasil:
        r["tk"] = tickers.get(r["symbol"])
        lp = (tickers.get(r["symbol"]) or {}).get("last", 0)
        if lp > 0:
            r["live"] = lp
        bias4 = (r4[r["symbol"]].get("pasar") or {}).get("arah")
        for x in r["saran"]:
            if bias4 and x["arah"] != bias4:
                x["eksekusi"] = False          # 1J wajib searah bias 4J
                x["alasan"] = "lawan bias 4J"
        r["rapor_1j"] = r["rapor"]
        if r["rapor"] in ("A", "B"):                 # syarat ganda: rapor 4J A/B dan rapor 1J A/B
            r["rapor"] = r4[r["symbol"]]["rapor"]
    events = [(ev, dict(it)) for ev, it in FX.recheck(led, {(r["symbol"], r["tf"]): r for r in hasil}, ["60"])]
    events = [(ev, it) for ev, it in events if ev == "BATAL"]
    baru = []
    if jalur_aktif and QU.aktif("1j"):
        sel, _ = FX.select(hasil, tickers, led)
        for r, x in sel:
            x["skor"] = _skor(r, x, SY.ramal_btc4())
        jalan = _posisi_kamu()
        sel = [(r, x) for r, x in sel if r["symbol"] not in jalan]
        ctx = _konteks_berita(b1)
        sel = _saring_berita(sel, ctx, led)
        sel.sort(key=lambda z: (z[1]["golden"], z[1]["skor"]), reverse=True)
        for r, x in sel[:3]:
            tag = FX.register(led, r, x)
            if tag:
                baru.append((r, x, tag))
            elif paksa:
                baru.append((r, x, "MASIH"))
    FX.antrian_terapkan(led)
    FX.save(led)
    if not (baru or events or paksa):
        print(f"Cek TF 1J {len(hasil)} koin, tidak ada saran baru. {time.time() - t0:.0f}s")
        return
    jam = now.astimezone(WIB).strftime("%d/%m %H:%M WIB")
    judul = "🔎 <b>QSE v150 | SCAN SEKARANG TF 1J</b>" if paksa else "🕐 <b>QSE v150 | SARAN TF 1J</b>"
    blocks = [f"{judul}\n{jam if paksa else SY.baris_jadwal(3600000)}\n"
              f"Syarat ganda: rapor 4J A/B, rapor 1J A/B, dan searah bias 4J | dinilai {len(hasil)} koin"]
    if not jalur_aktif or not QU.aktif("1j"):
        blocks.append("Jalur TF 1J sedang dimatikan uji mundur karena hasil historisnya jelek.")
    if baru:
        blocks.append(f"{GARIS}\n🆕 <b>SARAN TF 1J ({len(baru)})</b>")
        st_ = {"BARU": "SINYAL BARU", "UPDATE": "ENTRY DIPERBARUI", "MASIH": "masih valid"}
        blocks += [_blok(i, r, x, f"{x['mutu']} EKSEKUSI, " + st_.get(tg, tg), led) for i, (r, x, tg) in enumerate(baru, 1)]
    elif paksa:
        blocks.append("Belum ada saran TF 1J yang lolos semua syarat di harga sekarang.")
    if events:
        blocks.append(f"{GARIS}\n❌ <b>SARAN 1J DIBATALKAN</b>\n" + "\n".join(TG.hasil(ev, it, syms) for ev, it in events))
    if paksa:
        _SCAN["1j"] = dict(blocks=blocks, baru=baru, n=len(hasil))
        return
    TG.send(blocks)
    for b in blocks:
        print(b, "\n")


def uji_mingguan(paksa=False):
    """Uji mundur saran cadangan dan siklus, seminggu sekali di run per jam (bukan jam scan 4 jam)."""
    u = QU.lihat()
    if not paksa and u and u.get("versi") == QU.VERSI and time.time() * 1000 - u.get("ts", 0) < 7 * 86400000:
        return
    try:
        with open(os.path.join(STATE_DIR, "screening_terbaru.json")) as f:
            lama = json.load(f)
    except Exception as _ex:
        __import__("config").diam("main.py:1192", _ex)
        return
    tickers = B.get_tickers()
    syms = B.get_symbols()
    pilih = [r["symbol"] for r in lama if r.get("tf", "240") == "240" and r["rapor"] in ("A", "B")]
    pilih += [s for s, _ in sorted(tickers.items(), key=lambda z: -z[1].get("turnover", 0))[:20]]
    daftar = [(s, syms[s]) for s in dict.fromkeys(pilih) if s in syms][:45]
    b4 = B.get_klines("BTCUSDT", "240", TV_BARS)

    def ambil(sym):
        return (B.get_klines(sym, "240", TV_BARS - 1), B.get_klines(sym, "60", (TV_BARS - 1) * 4 + 400),
                B.get_klines(sym, "D", 1500, closed_only=False), B.get_klines(sym, "W", 400, closed_only=False))
    print(f"Uji mundur {len(daftar)} koin...")
    u = QU.jalankan(daftar, ambil, b4)
    TG.send([QU.ringkas(u) + "\n\nJalur yang hasilnya jelek otomatis berhenti mengirim saran."])


def _blok_posisi_analisa(it, r):
    px = (r or {}).get("live") or 0
    if it.get("ikut"):
        # posisi dari jalur terbukti: vonis MELEMAH/BERBALIK tidak ditampilkan. Uji 2021-2026 sinyal jalur yang dinilai
        # berisiko tetap untung (PF 1.1-1.5), dan keluar lebih awal menurunkan profit 18-78%
        px = px or SY.harga_live(it["sym"]) or 0
        fl = SY.floating(it, px) if px else None
        t = it.get("tick") or 1e-8
        tpj = it.get("tp_jalur")
        try:
            import qse_strat as ST
            r0 = SY._risk0(it)
            tps = ST.tp_sebagian(it["entry"], it["entry"] - (1 if it["arah"] == "LONG" else -1) * r0, it["arah"])
            sb = ("💰 TP sebagian 20% sudah kena, SL di entry atau lebih baik." if it.get("tps_ts") else
                  f"💰 <b>TP 20% di {TG.fp(tps, t)}</b>, setelah kena <b>pindahkan SL ke entry {TG.fp(it['entry'], t)}</b>.")
        except Exception:
            sb = ""
        return (f"{IKON.get(it['arah'], '')} <b>{TG.e(it['sym'])} {it['arah']}</b>  ·  "
                + (f"👤 {TG.e(it['oleh'])}  ·  " if it.get("oleh") else "")
                + (f"{fl['pct']:+.2f}% dari entry" if fl else "posisi jalan") + "\n"
                f"✅ Ikut aturan jalur: <b>SL {TG.fp(it['sl'], t)}</b>, "
                + (f"<b>TP {TG.fp(tpj, t)}</b> penuh" if tpj else "Trailing Stop jalur") + ". Tahan sampai salah satu kena, "
                "robot mengabari kalau jalur keluar (TUTUP SEKARANG)." + (f"\n{sb}" if sb else ""))
    an = SY.analisa_lengkap(it, r, px or None)
    fl = SY.floating(it, px) if px else None
    ik = {"MASIH SESUAI ANALISA": "✅", "MELEMAH": "⚠️", "BERBALIK": "🛑"}.get(an["vonis"], "•")
    head = f"{IKON.get(it['arah'], '')} <b>{TG.e(it['sym'])} {it['arah']}</b> | {SY.NM_POS.get(it['status'], it['status'])}"
    if it.get("oleh"):
        head += f" | 👤 {TG.e(it['oleh'])}"
    if fl:
        head += f" | {fl['pct']:+.2f}% dari entry"
    sesuai = an["vonis"] == "MASIH SESUAI ANALISA"
    kenapa = an["plus"] if sesuai else ([an["harga"]] if an["harga"] else []) + an["minus"]
    rows = [head.replace(" | ", "  ·  "), f"{ik} <b>{an['vonis']}</b>", "💡 <b>Kenapa</b>"]
    rows += [f"• {TG.e(z)}" for z in kenapa[:5]] or ["• -"]
    if sesuai and an["minus"]:
        rows += ["⚠️ <b>Waspada</b>"] + [f"• {TG.e(z)}" for z in an["minus"][:3]]
    if not sesuai and an["plus"]:
        rows += ["👍 <b>Yang masih mendukung</b>"] + [f"• {TG.e(z)}" for z in an["plus"][:2]]
    jl = it.get("jalur") or ""
    tk_ = SY.tingkat_bukti(jl, it["arah"])[0] if jl else ""
    if tk_ in ("TERBUKTI", "TERBUKTI LIVE"):
        rows.append(f"🛠 <b>Saran</b>: posisi dari jalur terbukti ({TG.e(SY.NAMA_JALUR.get(jl, jl))}). Ikuti SL dan TP jalur. "
                    f"Vonis di atas info saja: di uji 2021-2026 sinyal jalur terbukti yang dinilai berisiko tetap untung, "
                    f"jangan keluar lebih awal hanya karena vonis ini.")
    else:
        rows.append(f"🛠 <b>Saran</b>: {TG.e(an['aksi'])}")
    return "\n".join(rows)


@SY.per_orang
def _cek_posisi_berubah(res_map):
    """Kabari bila vonis analisa posisi kamu berubah (misalnya dari MASIH SESUAI ke MELEMAH atau BERBALIK)."""
    out = []
    ganti = {}
    for k, it in SY.lihat()["open"].items():
        if it["status"] not in ("TERISI", "TP1") or it.get("ikut"):
            continue          # posisi jalur terbukti tidak dikabari perubahan vonis
        r = res_map.get(it["sym"]) or SY.hasil_robot(it["sym"])
        if not r:
            continue
        vonis = SY.analisa_posisi(it, r, r.get("live"))[0]
        if it.get("vonis_pos") and vonis != it["vonis_pos"]:
            out.append(_blok_posisi_analisa(it, r) + f"\nSebelumnya: {it['vonis_pos']}")
        if vonis != it.get("vonis_pos"):
            ganti[k] = vonis
    if ganti:
        def f(d):
            for k, v in ganti.items():
                if k in d["open"]:
                    d["open"][k]["vonis_pos"] = v
        SY.ubah(f)
    return out


def _unggulan(results, sudah_valid, maks=10):
    """Koin rapor A+/A/B atau GOLDEN MOMENT dengan saran EKSEKUSI mutu A/B yang entry-nya terjangkau:
    MARKET di harga sekarang, LIMIT dengan peluang terisi 4 jam minimal 60%, atau STOP yang tinggal 0,5 ATR."""
    out = []
    for r in results:
        if r["tf"] != "240" or (r["rapor"] not in ("A", "B") and not r.get("golden")):
            continue
        c = r.get("live") or r["close"]
        for x in r["saran"]:
            if not x["eksekusi"] or x["sudah_masuk"] or x["mutu"] not in ("A", "B"):
                continue
            y = dict(x, skor=_skor(r, x, SY.ramal_btc4()))
            if not SY.TAMPIL_SEMUA and not SY.boleh_ikut("saran utama", y["arah"], y["skor"])[0]:
                continue          # hanya setup yang bisa diikuti yang dipajang
            if FX._order_live(r, y):          # sudah lewat entry, SL, TP1, atau kejauhan: tidak terjangkau
                continue
            if r["symbol"] not in sudah_valid and _gerbang(r, y):
                continue          # skor di bawah batas, BTC, atau berita melawan: jangan dipajang sebagai unggulan
            jarak = abs(c - y["entry"]) / r["atr"] if r["atr"] else 9
            dekat = y["order"] == "MARKET" or (y["order"] == "LIMIT" and y.get("p_isi4", 0) >= 60) or \
                (y["order"] == "STOP" and jarak <= 0.5)
            if not dekat:
                continue
            x = y
            t = r["tick"]
            label = "A+" if _aplus(r) else r["rapor"]
            status = ("sudah dikirim sebagai sinyal valid" if r["symbol"] in sudah_valid else
                      "belum valid: " + (x.get("saring") or x.get("buang") or "tertahan saringan fix profit (volume, spread, "
                                         "funding, atau TP1 terlalu dekat setelah fee)"))
            out.append((not x.get("golden"), label != "A+", r["rapor"] != "A", jarak,
                        f"{IKON.get(x['arah'], '')} <b>{TG.e(r['symbol'])} {x['arah']}</b>  ·  rapor {label}"
                        + (" | 🌟 GOLDEN MOMENT" if x.get("golden") else "") + f" | {TG.e(x['pola'])} mutu {x['mutu']}"
                        f"\n{_tanda_baris(r, x)}\n"
                        f"{_tabel(x, t, r['symbol'], x['arah'])}\n"
                        f"Jarak {abs(c - x['entry']) / c * 100:.2f}% ({jarak:.1f} ATR)"
                        + (f" | peluang terisi 4 jam {x.get('p_isi4', 0):.0f}%" if x["order"] != "MARKET" else "")
                        + f"\n↳ {TG.e(status)}"))
            break
    out.sort(key=lambda z: z[:4])
    return [z[4] for z in out[:maks]]


def _kartu_jam(results, b1, led):
    """Kartu ringkas yang selalu ada tiap jam: BTC, posisi kamu, saran aktif, koin paling bergerak."""
    rows = []
    try:
        c = b1["close"].values
        ch1, ch3 = (c[-1] / c[-2] - 1) * 100, (c[-1] / c[-4] - 1) * 100
        rows.append(f"₿ BTC {c[-1]:,.0f}  ·  1 jam {ch1:+.2f}%  ·  3 jam {ch3:+.2f}%")          # v150: peta BTC satu baris di bawah
    except Exception as _ex:
        __import__("config").diam("main.py:1333", _ex)
    pos = [it for it in SY.lihat()["open"].values() if it["status"] in ("TERISI", "TP1")]
    if pos:
        peta = {r["symbol"]: r for r in results}
        grup = {}
        for it in pos:
            px = (peta.get(it["sym"]) or {}).get("live") or SY.harga_live(it["sym"])
            fl = SY.floating(it, px) if px else None
            grup.setdefault(it.get("oleh") or "", []).append(
                f"{'🟩' if fl and fl['r'] >= 0 else '🟥' if fl else '⬜'} {it['sym']} {it['arah']} "
                + (f"{fl['pct']:+.1f}%" if fl else "-"))
        for nm, bag in grup.items():
            rows.append(f"👤 <b>Posisi {TG.e(nm) if nm else 'kamu'}</b> ({len(bag)})\n" + "\n".join(bag))
        rows.append("↳ Diam, biarkan SL dan TP jalur bekerja. Gerak BTC 1 jam bukan alasan keluar.")
    # QC 83 (kasus POWR Adli): order yang BELUM terisi ikut tampil per orang, dengan jarak harga ke entry
    try:
        antre = [it for it in SY.lihat()["open"].values() if it["status"] == "MENUNGGU"]
        if antre:
            peta = {r["symbol"]: r for r in results}
            grup = {}
            for it in antre:
                px = (peta.get(it["sym"]) or {}).get("live") or SY.harga_live(it["sym"])
                t_ = it.get("tick") or 0.0001
                grup.setdefault(it.get("oleh") or "", []).append(
                    f"⏳ {it['sym']} {it['arah']} {it.get('order', '')} entry {TG.fp(it['entry'], t_)}"
                    + (f", harga {TG.fp(px, t_)}, {abs(px - it['entry']) / it['entry'] * 100:.2f}% lagi" if px else ""))
            for nm, bag in grup.items():
                rows.append(f"👤 <b>Order menunggu {TG.e(nm) if nm else 'kamu'}</b> ({len(bag)})\n" + "\n".join(bag))
    except Exception as ex:
        print("[WARN] order menunggu per jam", ex)
    try:
        sv = SY.sinyal_jalur(jam=True)
        if sv:
            rows.append("📡 <b>SINYAL MASIH VALID DI HARGA SEKARANG</b> (urut prioritas, tekan lama blok untuk salin ke /entry)\n\n" + sv)
        else:
            rows.append("📡 Belum ada sinyal jalur terbukti yang valid di harga sekarang")
    except Exception as ex:
        print("[WARN] sinyal per jam", ex)
    peta_px = {r["symbol"]: (r.get("live") or r["close"], r["tick"]) for r in results}
    jr_ = lambda v: abs((peta_px.get(v["sym"], (v["entry"], 0))[0] - v["entry"]) / v["entry"]) * 100
    aktif = [v for v in led["open"].values() if v["status"] == "MENUNGGU" and jr_(v) <= 3]   # yang jauh jarang terisi
    if aktif:
        rows.append(f"⏳ Order Tembus Trendline dekat entry (maks 3%): {len(aktif)} (detail di /sinyal4j)")
    for v in sorted(aktif, key=jr_)[:5]:
        px, t = peta_px.get(v["sym"], (None, 0.0001))
        rows.append(f"↳ {v['sym']} {v['arah']} entry {TG.fp(v['entry'], t)}"
                    + (f", harga {TG.fp(px, t)}, jarak {abs(px - v['entry']) / v['entry'] * 100:.2f}%" if px else ""))
    sisa = (H4 - int(time.time() * 1000) % H4) / 60000
    rows.append(f"⏳ Laporan 4 jam berikutnya {int(sisa // 60)} jam {int(sisa % 60)} menit lagi")
    # baris "paling bergerak" dihapus: uji 2021-2026 entry di 3 koin paling bergerak tiap candle 4J PF 0.97 (ikut arah)
    # dan 0.97 (lawan arah), jadi bukan petunjuk entry
    return "\n".join(rows)


def cek_cepat(now, paksa=False):
    """Tiap jam di tengah candle 4J: nilai ulang koin rapor A/B (dan koin yang punya order menunggu) memakai
    candle 4J yang sedang berjalan, persis seperti panel DASBOR. Kirim hanya sinyal baru, entry yang bergeser,
    pembatalan, dan alarm zona emas. Rapor dan pilihan pola tetap dari candle tutup, jadi kualitas tidak berubah."""
    t0 = time.time()
    path = os.path.join(STATE_DIR, "screening_terbaru.json")
    try:
        with open(path) as f:
            lama = json.load(f)
    except Exception:
        print("Belum ada hasil scan 4 jam, cek per jam dilewati.")
        return
    led = FX.load()
    FX.antrian_terapkan(led)
    target = {r["symbol"] for r in lama if r.get("tf", "240") == "240" and r["rapor"] in RAPOR_OK}
    target |= {v["sym"] for v in led["open"].values() if v["status"] == "MENUNGGU" and v.get("tf", "240") == "240"}
    target |= {v["sym"] for v in SY.lihat()["open"].values()}        # posisi kamu selalu dipantau
    if not target:
        return
    syms = B.get_symbols()
    tickers = B.get_tickers()
    target = [s for s in target if s in syms]
    b4 = B.get_klines("BTCUSDT", "240", TV_BARS, closed_only=False)
    b1 = B.get_klines("BTCUSDT", "60", TV_BARS, closed_only=True)
    _init(dict(h4=b4, h4c=_split(b4, H4).iloc[-(TV_BARS - 1):], h1c=b1))
    results, events = [], []
    with ThreadPoolExecutor(max_workers=FETCH_THREADS) as net:
        for s, f in [(s, net.submit(fetch, s, True)) for s in target]:
            try:
                pk = f.result()
            except Exception as ex:
                print(f"[ERROR] ambil {s}: {ex}")
                continue
            events += [(ev, dict(it)) for ev, it in FX.update(led, s, pk["h1c"])]
            out, err = _work(s, syms[s], pk, ["240"])
            if err:
                print(f"[ERROR] {s}\n{err}")
            results += out
    for r in results:
        r["tk"] = tickers.get(r["symbol"])
        lp = (tickers.get(r["symbol"]) or {}).get("last", 0)
        if lp > 0:
            r["live"] = lp
    res_map = {(r["symbol"], r["tf"]): r for r in results}
    events += [(ev, dict(it)) for ev, it in FX.recheck(led, res_map, ["240"])]
    sel, _ = FX.select(results, tickers, led)
    for r, x in sel:
        x["skor"] = _skor(r, x, SY.ramal_btc4())
    sel.sort(key=lambda z: (z[1]["golden"], z[1]["skor"]), reverse=True)
    jalan = _posisi_kamu()
    sel = [(r, x) for r, x in sel if r["symbol"] not in jalan]
    ctx = _konteks_berita(b1)
    sel = _saring_berita(sel, ctx, led)
    if not SARAN_DASBOR_4J:
        sel = []                       # saran dasbor 4J dimatikan, order lama yang masih menunggu ikut dibatalkan
        _bersih_dasbor(led)
    events += [(ev, dict(it)) for ev, it in FX.ganti(led, sel)]
    tag_of = {id(x): (FX.register(led, r, x) or "sudah dikirim") for r, x in sel}
    baru = [(r, x) for r, x in sel if tag_of[id(x)] in ("BARU", "UPDATE")]
    if SARAN_DASBOR_4J:
        cad = _catat_jalur(led, _cadangan(results, sel, led, tickers, ctx, None), "cad_n")
        sik = _catat_jalur(led, _siklus_saran(results, sel, cad, led, tickers, ctx), "sik_n")
        sudah = ({r["symbol"] for r, _ in sel} | {r["symbol"] for r, _, _ in cad} | {r["symbol"] for r, _, _ in sik}
                 | _posisi_kamu())
        fib = _catat_jalur(led, _fib_saran(results, sudah, led, tickers, ctx), "fib_n")
        sudah |= {r["symbol"] for r, _, _ in fib}
        cad2 = _catat_jalur(led, _cadangan2(results, sudah, led, tickers, ctx), "cad2_n")
    else:
        cad, sik, fib, cad2 = [], [], [], []
    events = [(ev, it) for ev, it in events if ev == "BATAL"]
    info = []
    for e in BR.pengingat():
        info.append(f"⚠️ BERITA BESAR {TG.e(e['judul'])} {BR.jam_wib(e['ts'])}. Sinyal jalur tetap jalan (uji 2021-2026: "
                    f"sinyal yang masuk dekat FOMC tidak lebih jelek). Posisi jalan: untuk CPI/FOMC robot mengirim SIAGA 1 jam "
                    f"sebelum (tutup yang untung >= +0.5R, tahan sisanya), berita lain tahan sesuai aturan jalur.")
    if ctx["kirim_guncang"]:
        g = ctx["kirim_guncang"]
        info.append(f"⚠️ PASAR BERGEJOLAK: BTC {'NAIK' if g['pct'] > 0 else 'TURUN'} tajam, {g['x']:.1f} kali gerak normal, 3 jam terakhir {g['pct']:+.1f}%. "
                    f"Sinyal baru ditahan 3 jam. Posisi jalan: tahan sesuai aturan jalur, SL di Bybit yang melindungi "
                    f"(uji 2021-2026: geser SL ke entry menurunkan profit 18%).")
    # alarm zona emas untuk trading manual, sekali per koin per candle 4J
    st = _st_load()
    sudah = st.get("alarm_zona", {})
    tutup = int(time.time() * 1000) // H4 * H4
    alarm = []
    ada = {r["symbol"] for r, _ in sel} | {r["symbol"] for r, _, _ in cad} | {r["symbol"] for r, _, _ in sik}
    for r in (results if SARAN_DASBOR_4J else []):
        p = r.get("pasar") or {}
        if r["symbol"] in ada or r["rapor"] not in ("A", "B") or not p.get("zona_searah") or not p.get("btc_ok"):
            continue
        n_k = SK.konfirmasi(r.get("skill"), p["arah"])[0]
        if n_k >= ALARM_KONF and (paksa or sudah.get(r["symbol"]) != tutup):
            if not paksa:
                sudah[r["symbol"]] = tutup
            zi = SY.info_zona(r) or {}
            alarm.append(f"{IKON.get(p['arah'], '')} <b>{TG.e(r['symbol'])} {p['arah']}</b> | rapor {r['rapor']} | konf {n_k}/8\n"
                         + (TG.e(zi["teks"]) + "\n" if zi.get("teks") else "")
                         + f"DASBOR: {TG.e(_status_dasbor(r))}")
    _st_update({"alarm_zona": {k: v for k, v in sudah.items() if v >= tutup - H4}})
    pos_berubah = _cek_posisi_berubah({r["symbol"]: r for r in results})
    FX.antrian_terapkan(led)
    FX.save(led)
    # perbarui hasil scan untuk /cek tanpa menghapus koin lain
    peta = {(r["symbol"], r["tf"]): r for r in results}
    lama = [peta.pop((r["symbol"], r.get("tf", "240")), r) for r in lama] + list(peta.values())
    with open(path, "w") as f:
        json.dump(lama, f, default=float)
    masih = [(r, x) for r, x in sel if tag_of[id(x)] == "sudah dikirim"] if paksa else []
    jam = now.astimezone(WIB).strftime("%d/%m %H:%M WIB")
    judul = "🔎 <b>QSE v150 | SCAN SEKARANG TF 4J</b>" if paksa else "⏱️ <b>QSE v150 | CEK PER JAM TF 4J</b>"
    blocks = [f"{judul}\n{jam}\n" + _kartu_jam(results, b1, led)]
    if paksa and SARAN_DASBOR_4J:
        ung = _unggulan(results, {r["symbol"] for r, _ in sel})
        if ung:
            blocks.append(f"{GARIS}\n⭐ <b>KOIN UNGGULAN DENGAN SARAN TERJANGKAU ({len(ung)})</b>\n"
                          "Rapor A+, A, B, atau GOLDEN MOMENT yang punya saran EKSEKUSI dan entry-nya dekat. "
                          "Yang belum masuk sinyal valid ditulis alasannya.\n\n" + "\n\n".join(ung))
    if paksa and not (baru or masih or cad or sik or fib or cad2):
        blocks.append("Belum ada saran 4J baru yang lolos semua syarat di harga sekarang." if SARAN_DASBOR_4J else
                      "Saran 4J hanya dari jalur terbukti dan dikirim saat candle 4J tutup. Lihat pesan SINYAL 4 JAM yang disematkan.")
    if not paksa and SARAN_DASBOR_4J:
        # notif per jam selalu punya isi yang bisa dipakai: koin unggulan dan setup terdekat, lengkap dengan harga
        sudah_j = {r["symbol"] for r, _ in sel} | {r["symbol"] for r, _, _ in cad} | {r["symbol"] for r, _, _ in sik}
        ung = _unggulan(results, sudah_j, maks=3)
        if ung:
            blocks.append(f"{GARIS}\n⭐ <b>KOIN UNGGULAN JAM INI ({len(ung)})</b>\nSaran EKSEKUSI yang entry-nya masih "
                          "terjangkau dari harga sekarang.\n" + SY.baris_konteks() + "\n\n" + "\n\n".join(ung))
        rad = _radar(results, sudah_j | {r["symbol"] for r, _ in sel}, maks=3)
        if rad:
            blocks.append(f"{GARIS}\n🎯 <b>SETUP TERDEKAT ({len(rad)})</b>\nEntry belum tersentuh. Pasang alarm, jangan "
                          "masuk sebelum harga sampai.\n\n" + "\n\n".join(rad))
        if not (ung or rad or baru or cad or sik or fib or cad2 or alarm):
            blocks.append("Belum ada setup dekat yang layak. Robot tetap memantau tiap jam.")
    if masih:
        blocks.append(f"{GARIS}\n✅ <b>SARAN 4J MASIH VALID ({len(masih)})</b>")
        blocks += [_blok(i, r, x, f"{x['mutu']} EKSEKUSI, masih valid", led) for i, (r, x) in enumerate(masih, 1)]
    if info:
        blocks.append(f"{GARIS}\n⚠️ <b>PERINGATAN PASAR</b>\n" + "\n".join(info))
    if pos_berubah:
        blocks.append(f"{GARIS}\n👤 <b>ANALISA POSISI KAMU BERUBAH</b>\n\n" + "\n\n".join(pos_berubah))
    if baru:
        blocks.append(f"{GARIS}\n🆕 <b>SINYAL BARU DI TENGAH CANDLE ({len(baru)})</b>")
        for i, (r, x) in enumerate(baru, 1):
            st_ = f"{x['mutu']} EKSEKUSI, " + ("SINYAL BARU" if tag_of[id(x)] == "BARU" else "ENTRY DIPERBARUI")
            if x.get("tersentuh"):
                st_ += ", entry pernah tersentuh"
            blocks.append(_blok(i, r, x, st_, led))
    if fib:
        blocks.append(f"{GARIS}\n📐 <b>SARAN SKILL FIB 0.618-0.65 ({len(fib)})</b>")
        blocks += [_blok_fib(i, r, x, tg, led) for i, (r, x, tg) in enumerate(fib, 1)]
    if cad2:
        blocks.append(f"{GARIS}\n🟠 <b>SARAN CADANGAN 2 ({len(cad2)})</b>\nRapor A/B, saran mutu A/B yang di DASBOR masih TAHAN.")
        blocks += [_blok_cad2(i, r, x, tg, led) for i, (r, x, tg) in enumerate(cad2, 1)]
    if cad:
        blocks.append(f"{GARIS}\n🟡 <b>SARAN CADANGAN ({len(cad)})</b>\nDari zona emas dan skill tambahan.")
        blocks += [_blok_cad(i, r, x, tg, led) for i, (r, x, tg) in enumerate(cad, 1)]
    if sik:
        blocks.append(f"{GARIS}\n🔵 <b>SARAN SIKLUS ({len(sik)})</b>\nDari pola kembar dan siklus pasar.")
        blocks += [_blok_sik(i, r, x, tg, led) for i, (r, x, tg) in enumerate(sik, 1)]
    if events:
        blocks.append(f"{GARIS}\n❌ <b>SARAN DIBATALKAN</b>\n" + "\n".join(TG.hasil(ev, it, syms) for ev, it in events))
    if alarm:
        blocks.append(f"{GARIS}\n🥇 <b>ALARM ZONA EMAS UNTUK ENTRY MANUAL</b>\n"
                      "Cek chart dan tunggu candle konfirmasi searah\n\n" + "\n\n".join(alarm))
    prospek = [(r, x) for r, x in baru if x.get("golden") or _konfluensi(r, x["arah"], x.get("zona_emas"))[0] >= 3
               or x["mutu"] == "A"]
    if prospek:
        # disematkan sampai ada laporan 4 jam bersaran baru, atau sampai semua sarannya tidak berlaku lagi
        _pin(TG.send([f"🎯 <b>QSE v150 | SINYAL PROSPEK 4 JAM</b>\n{jam}\nSinyal baru di tengah candle dengan mutu A, "
                      f"GOLDEN, atau konfluensi tinggi."] +
                     [_blok(i, r, x, f"{x['mutu']} EKSEKUSI, SINYAL BARU", led) for i, (r, x) in enumerate(prospek, 1)])
             or [], "prospek", [(r["symbol"], x["arah"]) for r, x in prospek])
    if paksa:
        _SCAN["4j"] = dict(blocks=blocks, results=results, sel=sel, baru=baru, masih=masih, cad=cad, sik=sik,
                           fib=fib, cad2=cad2, alarm=alarm, ctx=ctx, b1=b1, led=led)
    else:
        TG.send(blocks)
    for b in blocks:
        print(b, "\n")
    print(f"Cek per jam selesai {time.time() - t0:.0f}s")


def pantau(now):
    """Run tiap jam di antara candle 4J: pantau trade kamu, perbarui catatan saran tanpa pesan."""
    trade_saya()
    if not _listener_hidup():          # cadangan bila listener mati: alarm harga dicek tiap jam
        try:
            kena = AL.cek()
            if kena:
                TG.send(["🔔 <b>QSE v150 | ALARM HARGA</b>\n\n" + "\n\n".join(kena)])
        except Exception as ex:
            print("[WARN] alarm:", ex)
    led = FX.load()
    FX.antrian_terapkan(led)
    for s in sorted({v["sym"] for v in led["open"].values()}):
        try:
            FX.update(led, s, B.get_klines(s, "60", 300))
        except Exception as ex:
            print(f"[ERROR] pantau {s}: {ex}")
    FX.antrian_terapkan(led)
    FX.save(led)


def _ringkas_open(led):
    return TG.ringkas_open(led)


def scan(now, run4, tfs):
    t0 = time.time()
    import qse_engine
    if not qse_engine.NUMBA_OK:
        print("[PERINGATAN] numba tidak terpasang, engine jalan sekitar 50x lebih lambat. "
              "Jalankan: $HOME/qse_state/venv/bin/pip install numba")
    syms = B.get_symbols()
    tickers = B.get_tickers()
    if ONLY_SYMBOLS:
        syms = {s: syms[s] for s in ONLY_SYMBOLS if s in syms}
    elif SCAN_MIN_TURNOVER > 0 and tickers:
        syms = {s: t for s, t in syms.items()
                if tickers.get(s, {}).get("turnover", 0) >= SCAN_MIN_TURNOVER or s in _open_syms()}
    order = sorted(syms, key=lambda s: -tickers.get(s, {}).get("turnover", 0))
    print(f"Simbol dihitung {len(order)} | TF {tfs}")
    b4 = B.get_klines("BTCUSDT", "240", TV_BARS, closed_only=False)
    b1 = B.get_klines("BTCUSDT", "60", TV_BARS, closed_only=True)
    btc = dict(h4=b4, h4c=_split(b4, H4).iloc[-(TV_BARS - 1):], h1c=b1)
    _init(btc)
    led = FX.load()
    FX.antrian_terapkan(led)
    results, events, fail, basi = [], [], 0, 0
    exp4 = (int(time.time() * 1000) // H4) * H4 - H4
    workers = PROC_WORKERS or os.cpu_count() or 1
    pool = ProcessPoolExecutor(max_workers=workers, initializer=_init, initargs=(btc,)) if workers > 1 else None
    batas = t0 + MAX_MENIT * 60
    CH = 24
    chunks = [order[i:i + CH] for i in range(0, len(order), CH)]
    with ThreadPoolExecutor(max_workers=FETCH_THREADS) as net:
        nxt = [(s, net.submit(fetch, s, run4)) for s in chunks[0]] if chunks else []
        for ci in range(len(chunks)):
            cur = nxt
            nxt = [(s, net.submit(fetch, s, run4)) for s in chunks[ci + 1]] \
                if ci + 1 < len(chunks) and time.time() < batas else []
            jobs = []
            for s, f in cur:
                try:
                    pk = f.result()
                except Exception as ex:
                    fail += 1
                    print(f"[ERROR] ambil {s}: {ex}")
                    if "403" in str(ex):
                        sys.exit(1)
                    continue
                events += [(ev, dict(it)) for ev, it in FX.update(led, s, pk["h1c"])]
                if "240" in tfs and (len(pk["h4c"]) == 0 or _ms(pk["h4c"].index[-1]) < exp4):
                    basi += 1          # koin berhenti trading atau data belum lengkap
                    continue
                jobs.append((s, pool.submit(_work, s, syms[s], pk, tfs) if pool else _work(s, syms[s], pk, tfs)))
            for s, j in jobs:
                out, err = j.result() if pool else j
                if err:
                    fail += 1
                    print(f"[ERROR] {s}\n{err}")
                results += out
            print(f"  {min((ci + 1) * CH, len(order))}/{len(order)} koin | {time.time() - t0:.0f}s")
            if not nxt:
                if ci + 1 < len(chunks):
                    print(f"[INFO] batas {MAX_MENIT:g} menit tercapai, sisa koin dilewati run ini.")
                break
    if pool:
        pool.shutdown()

    try:
        live = B.get_tickers()
    except Exception:
        live = tickers
    for r in results:
        lp = live.get(r["symbol"], {}).get("last", 0)
        if lp > 0:
            r["live"] = lp
    tickers = live or tickers
    if basi:
        print(f"[INFO] {basi} koin dilewati karena candle terakhir tidak lengkap")
    res_map = {(r["symbol"], r["tf"]): r for r in results}
    trade_saya()
    try:
        waspada = SY.cek_4j(res_map)
    except Exception as ex:
        print("[WARN] cek trade kamu:", ex)
        waspada = []
    ctx = _konteks_berita(btc.get("h1c"))
    for it in SY.lihat()["open"].values():
        if it["sym"] in ctx["delist"]:
            waspada.append(f"⚠️ <b>{TG.e(it['sym'])} {it['arah']}</b>\n↳ Bybit mengumumkan delisting koin ini. "
                           f"Tutup posisi atau batalkan order sebelum tanggal delisting.")
    if ctx["kirim_guncang"]:
        g = ctx["kirim_guncang"]
        waspada.append(f"⚠️ PASAR BERGEJOLAK: BTC {'NAIK' if g['pct'] > 0 else 'TURUN'} tajam, {g['x']:.1f} kali gerak normal, 3 jam terakhir {g['pct']:+.1f}%. "
                       f"Sinyal baru ditahan 3 jam. Posisi jalan: tahan sesuai aturan jalur, SL di Bybit yang melindungi "
                    f"(uji 2021-2026: geser SL ke entry menurunkan profit 18%).")
    if waspada:
        TG.send(["📋 <b>QSE v150 | KABAR POSISI</b> (data untuk kamu nilai, bukan perintah keluar)\n\n" + "\n\n".join(waspada)])
    events += [(ev, dict(it)) for ev, it in FX.recheck(led, res_map, tfs)]
    for r in results:
        r["tk"] = tickers.get(r["symbol"])
    rb = ramal_btc(btc["h4c"]) if "240" in tfs else SY.ramal_btc4()
    sel, drop = FX.select(results, tickers, led)
    for r, x in sel:
        x["skor"] = _skor(r, x, rb)
    sel.sort(key=lambda z: (z[1]["golden"], z[1]["skor"]), reverse=True)
    jalan = _posisi_kamu()
    sel = [(r, x) for r, x in sel if r["symbol"] not in jalan]     # koin yang kamu pegang, cegah entry ganda
    sel = _saring_berita(sel, ctx, led)
    if not SARAN_DASBOR_4J:
        sel = [(r, x) for r, x in sel if r.get("tf", "240") != "240"]
    events += [(ev, dict(it)) for ev, it in FX.ganti(led, sel)]
    tag_of = {id(s): (FX.register(led, r, s) or "sudah dikirim") for r, s in sel}
    d4 = (lambda z: z) if SARAN_DASBOR_4J else (lambda z: [y for y in z if y[0].get("tf", "240") != "240"])
    cad = _catat_jalur(led, d4(_cadangan(results, sel, led, tickers, ctx, rb)), "cad_n")
    sik = _catat_jalur(led, d4(_siklus_saran(results, sel, cad, led, tickers, ctx)), "sik_n")
    sudah = ({r["symbol"] for r, _ in sel} | {r["symbol"] for r, _, _ in cad} | {r["symbol"] for r, _, _ in sik}
             | _posisi_kamu())
    fib = _catat_jalur(led, d4(_fib_saran(results, sudah, led, tickers, ctx)), "fib_n")
    sudah |= {r["symbol"] for r, _, _ in fib}
    cad2 = _catat_jalur(led, d4(_cadangan2(results, sudah, led, tickers, ctx)), "cad2_n")
    if "240" in tfs:
        sudah |= {r["symbol"] for r, _, _ in cad2}
        for r, x in _trendline(results, sudah, led, ctx):
            tg = FX.register(led, r, x)
            if tg:
                cad2.append((r, x, tg))          # ikut saluran cad2 (pin, laporan), jalur dibedakan dengan tanda tt
    for ev, it in events:
        if ev != "SL":
            continue
        try:
            jl = SY._jalur_led(it)
            if SY.boleh_ikut(jl, it.get("arah"), it.get("skor"))[0]:        # hanya saran yang memang dikirim
                import qse_ob as OB
                OB.antri_sl(it["sym"], it["arah"], it["entry"], it["sl"], it.get("fill_ts"), SY.NAMA_JALUR.get(jl, jl))
        except Exception as ex:
            print("[WARN] antri SL saran", ex)
    events = [(ev, it) for ev, it in events if ev == "BATAL"]      # hanya saran yang dibatalkan yang dikabarkan
    for tf in tfs:
        blocks, sinyal, ada = _pesan_tf(tf, results, sel, tag_of, led, events, syms, now, tfs, rb, ctx, cad, sik,
                                        fib, cad2)
        if fail > max(5, 0.05 * len(order)):
            blocks[0] += f"\nData tidak lengkap: {fail} koin gagal diambil atau dihitung"
        isi = [(r["symbol"], x["arah"]) for r, x in sel if r.get("tf", "240") == tf]
        isi += [(r["symbol"], x["arah"]) for lst in (cad, sik, fib, cad2) for r, x, _ in lst if r.get("tf", "240") == tf]
        if ada:
            jenis = ("saran4" if tf == "240" else "prospek") if isi else "lap4"
            _pin(_kirim_sinyal(sinyal), jenis, isi, led)
        ids_lap = TG.send(blocks) or []
        if not ada and tf == "240":
            _pin(ids_lap, "lap4", led=led)     # tanpa saran: pin saran lama yang masih berlaku tetap disematkan
            try:          # v175 QC 73: analisa otak dan saran GZH tetap dikirim walau tidak ada sinyal Kelas Utama
                import qse_radar as RD_o
                TG.send([RD_o.otak_teks([])])
            except Exception as ex:
                print("[WARN] otak 4 jam", ex)
        for b in sinyal + blocks:
            print(b, "\n")
    FX.antrian_terapkan(led)
    FX.save(led)
    _dump(results)
    print(f"Selesai {time.time() - t0:.0f}s | hasil {len(results)} | gagal {fail}")


TEKNIK_AWAL = "🎯 <b>QSE v150 | SINYAL 4 JAM · "


OTAK_AWAL = "🧠 <b>ANALISA OTAK BOT"


def _kirim_sinyal(sinyal):
    """v175 QC 73: bubble terpisah. 1 ringkasan pasar, lalu satu koin satu pesan, lalu sisa daftar, terakhir analisa otak dan saran GZH.
    Return id kartu sinyal pertama (prioritas 1) untuk disematkan, atau id ringkasan kalau tidak ada kartu."""
    if not sinyal:
        return []
    kartu = [b for b in sinyal[1:] if b.startswith(TEKNIK_AWAL)]
    otak = [b for b in sinyal[1:] if b.startswith(OTAK_AWAL)]
    lain = [b for b in sinyal[1:] if not b.startswith(TEKNIK_AWAL) and not b.startswith(OTAK_AWAL)]
    ids = TG.send([sinyal[0]]) or []
    ids_k = []
    for b in kartu:
        try:
            ids_k.append(TG.send([b]) or [])
        except Exception as ex:
            print("[WARN] kirim per koin", ex)
    for grp in ([lain] if lain else []) + [[b] for b in otak]:
        try:
            TG.send(grp)
        except Exception as ex:
            print("[WARN] kirim bubble", ex)
    return next((i for i in ids_k if i and i[0]), ids)


WIB = dt.timezone(dt.timedelta(hours=7))
# Saran dasbor 4J (saran valid, cadangan, fib, siklus, pola rapor A/B, koin unggulan rapor) dimatikan.
# Uji 2018-2020 dan 2021-2026: PF 0.61 sampai 0.84 dengan semua cara keluar, searah jalur terbukti pun 0.66 sampai 0.92.
# Yang tetap: Tembus Trendline SHORT searah tren (PF 1.47) dan semua jalur robot terbukti.
SARAN_DASBOR_4J = False
# Saran 1J dimatikan. Uji 111 koin data 1 jam 2020-2026: 9 jalur terbukti versi 1J PF 1.00 sampai 1.11, tahun 2026 semua di bawah 1.
# Saran dasbor 1J (uji 2 tahun 30 koin) 17 trade -6.8R. Tidak ada aturan 1J yang lolos.
SARAN_DASBOR_1J = False
# v175 QC 73: siaran otomatis 4 jam hanya KELAS UTAMA. Kelas ringan lewat scan 1 jam (qse_radar). QSE_4J_UTAMA=0 mengembalikan semua.
UTAMA_4J = os.environ.get("QSE_4J_UTAMA", "1") != "0"
IKON = {"LONG": "🟢", "SHORT": "🔴"}
GARIS = "━━━━━━━━━━━━"
NAMA = {"240": ("4 JAM", "4J"), "60": ("1 JAM", "1J")}


def _jam(ms):
    return dt.datetime.fromtimestamp(ms / 1000, WIB).strftime("%d/%m %H:%M WIB")


def _tabel(s, t, sym=None, arah=None):
    risk = max(abs(s["entry"] - s["sl"]), t)
    pc = lambda v: abs(v - s["entry"]) / s["entry"] * 100 if s["entry"] else 0
    rows = [("Entry", s["entry"], s["order"]), ("SL", s["sl"], "rugi %.1f%%" % pc(s["sl"])),
            ("TP1", s["tp1"], "untung %.1f%%" % pc(s["tp1"])),
            ("TP2", s["tp2"], "untung %.1f%%" % pc(s["tp2"]))]
    px = [TG.fp(v, t) for _, v, _ in rows]
    w = max(len(p) for p in px)
    w2 = max(len(x) for _, _, x in rows)
    head = f"{sym} {arah or s.get('arah', '')}\n" if sym else ""
    return "<pre>" + head + "\n".join(f"{k:<5} {p:>{w}}  {x:>{w2}}" for (k, _, x), p in zip(rows, px)) + "</pre>"


def _uang(x):
    return f"{x / 1e6:,.1f} jt" if x >= 1e6 else f"{x / 1e3:,.0f} rb"


def _skor(r, s, rb):
    """Skor setup 0-100. Rumus ada di qse_saya.skor_setup supaya /entry dan /status memakai angka yang sama."""
    return SY.skor_setup(r, s, rb["p_up"] if rb else None)


def ramal_btc(btc):
    """Ramalan BTC 4 jam dari candle 4J yang sudah tutup. Rumus dan cache di qse_saya.ramal_btc4,
    jadi gerbang sinyal, /entry, dan /status memakai angka yang sama."""
    return SY.ramal_btc4(btc)


def _blok_ramal(rb):
    if not rb:
        return ""
    p = rb["p_up"]
    ikon, arah = ("📈", "condong naik") if p >= 55 else ("📉", "condong turun") if p <= 45 else ("➖", "seimbang")
    atr = f"{rb['atr']:,.0f}" if rb["atr"] >= 100 else f"{rb['atr']:.4g}"
    return (f"🔮 <b>RAMALAN BTC 4 JAM</b>\n"
            f"Candle berikutnya naik {p:.0f}% ({rb['n']} kondisi mirip)\n"
            f"Gerak khas ±{atr} USDT ({rb['atr_pct']:.1f}%)\n"
            f"Kesimpulan: {arah}. Info saja, tidak dipakai menahan sinyal karena di uji 112 koin malah menurunkan PF")


def _tanda_baris(r, x):
    jl = "saran 1J" if r.get("tf") == "60" else "saran utama"
    ok, tk, ik, lot = SY.boleh_ikut(jl, x["arah"], x.get("skor"))
    rs = SY.risiko_sekarang(x["arah"], bool(x.get("longgar")))
    lot_n = SY.lot_angka(lot) * (0.5 if rs else 1.0)
    return (f"{ik if ok else '⛔'} <b>{'BISA DIIKUTI' if ok else 'TIDAK DISARANKAN'}</b>  ·  {tk}  ·  {MD.teks_kelas(lot_n)}"
            + (f"\n⚠️ {TG.e('; '.join(rs))}" if rs else ""))


def _tanda(r, s):
    """Tanda bukti singkat untuk baris ringkasan."""
    j = "saran 1J" if r.get("tf") == "60" else "saran utama"
    tk, ik, lot = SY.tingkat_bukti(j, s["arah"], s.get("skor"))[:3]
    return f"{ik} {tk} {MD.teks_kelas(lot)}"


def _kelas(r, x, tambahan=None, konteks=True):
    risk = abs(x["entry"] - x["sl"]) or 1e-12
    skor = x.get("skor")
    if skor is None and "win" in x:
        try:
            skor = _skor(r, x, SY.ramal_btc4())
        except Exception:
            skor = None
    jalur = ("saran trendline" if x.get("tt") else "saran cadangan 2" if x.get("cad2") else "saran cadangan" if x.get("cadangan") else "saran fib" if x.get("fib")
             else "saran siklus" if x.get("siklus") else "saran 1J" if r.get("tf") == "60" else "saran utama")
    return SY.baris_kelas(x["arah"], skor=skor, wr=x.get("wr", r.get("wr")), rr2=abs(x["tp2"] - x["entry"]) / risk,
                          rapor=r.get("rapor"), golden=bool(x.get("golden")), longgar=bool(x.get("longgar")),
                          tambahan=tambahan, konteks=konteks, jalur=jalur)


def _sisip_kelas(teks, r, x, tambahan=None):
    """Taruh baris PENILAIAN tepat di bawah judul koin."""
    rows = teks.split("\n")
    i = next((k for k, z in enumerate(rows) if r["symbol"] in z), 0)
    rows.insert(i + 1, _kelas(r, x, tambahan))
    return "\n".join(rows)


def _kartu(no, r, x, jalur, status="", led=None, kenapa=None, cara=None, catatan=None):
    """Kartu sinyal rapi untuk semua jalur. Sinyal yang belum terbukti cukup satu baris (kecuali QSE_TAMPIL_SEMUA=1),
    tetap dicatat robot supaya hasil live-nya terus diukur."""
    t, arah, sym = r["tick"], x["arah"], r["symbol"]
    skor = x.get("skor")
    ok, tk, ik, lot = SY.boleh_ikut(jalur, arah, skor)
    nama = SY.NAMA_JALUR.get(jalur, jalur)
    tf = "1J" if r.get("tf") == "60" else "4J"
    if not ok and not SY.TAMPIL_SEMUA:
        return (f"⛔ {TG.e(sym)} {arah} · {nama} · {tk.lower()}"
                + f"\n   {TG.e(SY.bukti_pendek(jalur, arah, skor))}")
    risiko = SY.risiko_sekarang(arah, bool(x.get("longgar")))
    lot_n = SY.lot_angka(lot) * (0.5 if risiko else 1.0) * MK.kali_lot(arah)
    lot_txt = MD.teks_kelas(lot_n)
    head = "BISA DIIKUTI" if ok else "TIDAK DISARANKAN"
    rows = [SY.GARIS,
            f"{IKON.get(arah, '')} <b>{no}. {TG.e(sym)} {arah}</b>  ·  {nama}" + ("" if nama.endswith("J") else f" {tf}")
            + ("  ·  🌟 GOLDEN" if x.get("golden") else ""),
            f"{ik if ok else '⛔'} <b>{head}</b>  ·  {tk}  ·  <b>{lot_txt}</b> (margin dan leverage di baris bawah)",
            SY.GARIS,
            _tabel(x, t, r['symbol'], x['arah'])]
    k = list(kenapa or [])
    if not kenapa:
        if x.get("win", 0) + x.get("loss", 0) > 0:
            k.append(f"Pola {TG.e(x['pola'])}, di koin ini {x['win']} TP dan {x['loss']} SL (WR {x['wr']:.0f}%)")
        else:
            k.append(f"Pola {TG.e(x['pola'])}")
        k.append(f"Rapor robot {r['rapor']}, WR {r['wr']:.0f}%, PF {r['pf']:.2f}")
        nk, kf = _konfluensi(r, arah, x.get("zona_emas"))
        if nk:
            k.append("Pendukung: " + ", ".join(kf))
    k.append("Bukti: " + TG.e(SY.bukti_pendek(jalur, arah, skor)))
    rows.append("💡 <b>Kenapa</b>\n" + "\n".join(f"• {z}" for z in k))
    if risiko:
        rows.append("⚠️ <b>Waspada</b> (ukuran sudah dipotong setengah)\n" + "\n".join(f"• {TG.e(z)}" for z in risiko))
    if MK.kali_lot(arah) < 1:
        rows.append("⚠️ Tekanan makro AS untuk LONG, ukuran dipotong setengah")
    if cara is None:
        key = "%s|%s|%s|%s" % (sym, r["tf"], x["pola"], arah)
        it = (led or {}).get("open", {}).get(key)
        if x["order"] == "MARKET":
            c1 = "Masuk MARKET sekarang, langsung pasang SL dan TP1"
        else:
            c1 = (f"Pasang {x['order']} di harga entry, batal sendiri "
                  f"{_jam(it['exp_ts']) if it and it.get('exp_ts') else 'kalau 24 jam tidak terisi'}")
        cara = [c1, "Harga sampai TP1: tutup separuh posisi, pindahkan SL ke harga entry", "Sisanya biarkan jalan ke TP2",
                "Jam ke-12 belum kena TP1 dan harga melawan: SL naik ke separuh jarak SL (searah: SL tetap). 30 jam belum kena: tutup market. Robot mengabari kalau trade dicatat "
                "dengan /entry"]
    rows.append("🛠 <b>Cara</b>\n" + "\n".join(f"{i}. {z}" for i, z in enumerate(cara, 1)))
    slp = abs(x["entry"] - x["sl"]) / x["entry"] if x["entry"] > 0 else 1
    lev = max(1, min(FP["lev_cap"], int(1 / (slp * 1.3 + 0.006))))
    info = f"Leverage maks {lev}x isolated  ·  SL {slp * 100:.1f}% dari entry"
    bl = MD.baris_lot(x["entry"], x["sl"], lot_n, lev)
    rows.append("📐 " + info + (f"\n{bl}" if bl else ""))
    if status:
        rows.append(f"ℹ️ {TG.e(status)}")
    for z in catatan or []:
        rows.append(f"ℹ️ {z}")
    rows.append(f'🔗 <a href="https://www.tradingview.com/chart/?symbol=BYBIT:{sym}.P">Chart {TG.e(sym)}.P</a>')
    return "\n".join(rows)


def _blok(no, r, s, status, led=None, tambahan=None):
    jl = "saran 1J" if r["tf"] == "60" else "saran utama"
    if s.get("cad2"):
        jl = "saran cadangan 2"
    return _kartu(no, r, s, jl, status, led, catatan=[TG.e(z) for z in (tambahan or [])])


def _nama_pola(c):
    """QC 157: 'pola' trade bisa list (pola otopsi QC 141). Ambil nama teknik yang bisa di-hash."""
    k = c.get("pola")
    if isinstance(k, (list, tuple, set, dict)) or not k:
        k = c.get("order") if isinstance(c.get("order"), str) and c.get("order") else (c.get("jalur") or "manual")
    return str(k)


def _rekap(led, now, hari=1, judul="REKAP KEMARIN", why_ok=("SL", "BE", "TP2")):
    b = int(dt.datetime(now.year, now.month, now.day, tzinfo=dt.timezone.utc).timestamp() * 1000)
    a = b - hari * 86400000
    cl = [c for c in led["closed"] if c.get("why") in why_ok and a <= c.get("closed_ts", 0) < b]
    if not cl:
        return f"{GARIS}\n🗓️ <b>{judul}</b>\nTidak ada trade yang selesai."
    cl = [dict(c, result_r=float(c.get("result_r") or 0)) for c in cl]
    net = sum(c["result_r"] for c in cl)
    win = sum(1 for c in cl if c["result_r"] > 0)
    rows = [GARIS, f"🗓️ <b>{judul}</b>", f"{'🟩' if net >= 0 else '🟥'} <b>{len(cl)} trade  ·  WR {win / len(cl) * 100:.0f}%  ·  {net:+.2f}R</b>"]
    ik = {"TP2": "🏆", "BE": "⚖️", "SL": "🛑", "TUTUP": "✋"}
    if hari == 1:
        rows += [f"{ik.get(c['why'], '•')} {TG.e(c['sym'])} {c['arah']}  ·  {TG.e(_nama_pola(c))}  ·  "
                 f"{c['why']} {c['result_r']:+.2f}R" for c in cl]
    else:
        per = {}
        for c in cl:
            k = _nama_pola(c)
            per.setdefault(k, [0, 0.0])
            per[k][0] += 1
            per[k][1] += c["result_r"]
        urut = sorted(per.items(), key=lambda z: -z[1][1])
        rows.append("Terbaik: " + ", ".join(f"{TG.e(k)} {v[1]:+.1f}R ({v[0]})" for k, v in urut[:3]))
        rows.append("Terburuk: " + ", ".join(f"{TG.e(k)} {v[1]:+.1f}R ({v[0]})" for k, v in urut[-3:][::-1]))
    return "\n".join(rows)


def _status_dasbor(r):
    """Status saran koin ini di panel DASBOR."""
    xs = [x for x in r["saran"] if not x["sudah_masuk"]]
    if not xs:
        return "posisi robot aktif" if r["saran"] else "tanpa saran"
    x = next((y for y in xs if y["eksekusi"]), xs[0])
    if x["eksekusi"]:
        why = x.get("saring") or x.get("buang") or ("mutu " + x["mutu"])
        return f"saran {x['pola']} EKSEKUSI, ditahan: {why}"
    return f"saran {x['pola']} TAHAN: {x['alasan']}"


def _aplus(r):
    return r["rapor"] == "A" and r["trd"] >= 20 and r["wr"] >= 65 and r["pf"] >= 1.8


def _pantauan(rs, sig, kode):
    """Bagian 3: pasar rapor A/B di luar sinyal valid. Tiap koin tampil sekali dengan label kategorinya."""
    ada = {r["symbol"] for r, _ in sig}
    pool = [r for r in rs if r["rapor"] in ("A", "B") and r["symbol"] not in ada and r.get("pasar")
            and (not r.get("tk") or r["tk"]["turnover"] >= FP["min_turnover"])]
    kat = {}
    for r in pool:
        p = r["pasar"]
        tg = []
        z = p["zona_searah"] and p["btc_ok"]
        m = r["rapor"] == "A" and p["btc_selaras"] and p["bentuk"]
        ap = _aplus(r)
        if z and m and ap:
            tg.append("Lengkap")
        if m:
            tg.append("Momen emas")
        if z:
            tg.append("Zona emas")
        if ap:
            tg.append("A+")
        kat[r["symbol"]] = tg
    pilih = [r for r in pool if kat[r["symbol"]]]
    pilih.sort(key=lambda r: (-len(kat[r["symbol"]]), -SK.konfirmasi(r.get("skill"), r["pasar"]["arah"])[0], -r["wr"]))
    nL = sum(1 for r in pool if r["pasar"]["arah"] == "LONG")
    nOk = sum(1 for r in pool if r["pasar"]["btc_ok"])
    hit = lambda lbl: sum(1 for r in pool if lbl in kat[r["symbol"]])
    head = (f"{GARIS}\n🔭 <b>3. PANTAUAN MANUAL</b> (di luar sinyal valid)\n"
            f"Bias koin: LONG {nL} | SHORT {len(pool) - nL} | diizinkan BTC {nOk}\n"
            f"Lengkap {hit('Lengkap')} | Momen emas {hit('Momen emas')} | Zona emas {hit('Zona emas')} | A+ {hit('A+')}\n"
            "Entry manual hanya bila harga di zona dan ada candle konfirmasi searah")
    out = [head]
    tampil = [r for r in pool if r["rapor"] == "A" or kat[r["symbol"]]]
    tampil.sort(key=lambda r: (r["rapor"] != "A", -len(kat[r["symbol"]]),
                               -SK.konfirmasi(r.get("skill"), r["pasar"]["arah"])[0], -r["wr"]))
    for r in tampil[:20]:
        p = r["pasar"]
        n_k = SK.konfirmasi(r.get("skill"), p["arah"])[0]
        zi = SY.info_zona(r) or {}
        out.append(f"{IKON.get(p['arah'], '')} <b>{TG.e(r['symbol'])} {p['arah']}</b> | rapor {r['rapor']} | "
                   f"WR {r['wr']:.0f}% | PF {r['pf']:.2f} | konf {n_k}/8 | ADX {p['adx']:.0f}\n"
                   + (f"Kategori: {', '.join(kat[r['symbol']])}\n" if kat[r["symbol"]] else "")
                   + (TG.e(zi["teks"]) + "\n" if zi.get("teks") else "")
                   + f"DASBOR: {TG.e(_status_dasbor(r))}")
    pilih = tampil
    if not pilih:
        out.append("Belum ada koin yang masuk kategori. Biasanya karena bias koin ditahan BTC atau harga belum di zona.")
    lain = [r for r in pool if r not in tampil[:20]]
    rA = [r["symbol"] for r in lain if r["rapor"] == "A"]
    rB = [r["symbol"] for r in lain if r["rapor"] == "B"]
    if rA or rB:
        out.append("<b>Rapor A/B lainnya</b>\n" + (f"A: {', '.join(rA)}\n" if rA else "") + (f"B: {', '.join(rB)}" if rB else ""))
    return out


# Sinyal lama boleh diikuti hanya jika umurnya maks 2 candle 4J dan harga sekarang masih dalam 0.5R dari entry robot.
# Uji 111 koin 2020-2026 (entry telat di harga close, SL jalur saat itu, TP asli), PF dev/uji: EMA 1.22/1.24, RSI 1.21/1.39,
# McGinley 1.14/1.27, SnR 1.29/1.46, SMC 1.19/1.12, Ichimoku 1.16/1.23. MSB telat 0.99 di 2020-2023, jadi MSB, Order Block,
# dan GZH hanya sinyal candle ini.
TELAT_OK = {"ema_short", "rsi_vol", "mcginley", "snr_vol", "smc_choch", "ichimoku"}
TELAT_CANDLE, TELAT_R = 2, 0.5


def _tpc_main(it, k="", entry=None, sl=None):
    """Batas entry valid dan rencana TP tebal. entry dan sl = level di blok salin (harga sekarang untuk sinyal lama),
    supaya TP 20% di +0.5R dihitung dari level yang sama dengan yang dipantau robot setelah /entry."""
    try:
        import qse_strat as ST
        it2 = dict(it)
        if entry is not None:
            it2["entry"] = entry
        if sl is not None:
            it2["sl"] = it2["sl0"] = sl
        return ST.batas_masuk_teks(it, k) + ST.tp_cepat_teks(it2, k=k)
    except Exception as _ex:
        __import__("config").diam("main.py:2065", _ex)
        return []


def _baris_level(lv):
    """Satu baris level inti di daftar sinyal valid: entry, SL, TP 20% di +0.5R (tebal), dan TP sisa 80% atau trailing
    (tebal). Level sama dengan blok salin di kartunya."""
    try:
        import qse_strat as ST
        e, sl, t = lv["e"], lv["sl"], lv["t"]
        risk = abs(e - sl)
        if not (e and risk):
            return ""
        pc = lambda x: abs(x - e) / e * 100
        porsi = int(ST.TPS_PORSI * 100)
        tps = ST.tp_sebagian(e, sl, "LONG" if sl < e else "SHORT")
        if lv.get("tp"):
            sisa = f"<b>TP {100 - porsi}% {TG.fp(lv['tp'], t)} (+{pc(lv['tp']):.1f}%)</b>"
        elif lv.get("jr"):
            sisa = f"<b>sisa {100 - porsi}% Trailing {TG.fp(lv['jr'], t)} ({lv['jr'] / e * 100:.1f}%)</b>"
        else:
            sisa = f"<b>sisa {100 - porsi}% ikut SL berjalan</b>"
        return (f"↳ Entry {TG.fp(e, t)}  ·  SL {TG.fp(sl, t)} (-{pc(sl):.1f}%)  ·  "
                f"<b>TP {porsi}% {TG.fp(tps, t)} (+{pc(tps):.1f}%)</b>  ·  {sisa}")
    except Exception as _ex:
        __import__("config").diam("main.py:2089", _ex)
        return ""


def _baru_candle(items, tutup_ms, kunci="", harga=None, pegang=()):
    """Kartu sinyal jalur robot yang bisa diikuti sekarang: sinyal candle ini, atau sinyal lama (jalur TELAT_OK,
    maks 2 candle) yang harganya masih dekat entry robot. Koin yang kamu pegang tidak ditampilkan.
    Return (teks, ringkas, n_lewat)."""
    rows, ring, lewat = [], [], 0
    harga = harga or {}
    for it in sorted(list(items), key=lambda z: -z.get("t", 0)):
        L = it.get("arah", "LONG") == "LONG"
        t = it.get("tick", 0.0001)
        umur = (tutup_ms / 1000 - it.get("t", 0)) / 14400.0
        baru = it.get("t", 0) * 1000 >= tutup_ms - 60000
        px = harga.get(it["sym"])
        risk = it.get("risk") or abs(it["entry"] - it.get("sl0", it["sl"]))
        d = ((px - it["entry"]) * (1 if L else -1) / risk) if (px and risk) else None
        sl_now, sl0 = it.get("sl", it.get("sl0")), it.get("sl0", it.get("sl"))
        masih = (not baru and kunci in TELAT_OK and umur <= __import__('qse_strat').umur_maks(kunci) and d is not None and abs(d) <= TELAT_R
                 and ((px > sl_now) if L else (px < sl_now))
                 and not (it.get("tp") and ((px >= it["tp"]) if L else (px <= it["tp"]))))
        if baru and px and risk and d is not None:
            # sinyal candle ini juga harus masih di rentang 0.5R: kalau harga sudah lari, tidak dikirim
            baru = abs(d) <= TELAT_R and ((px > sl_now) if L else (px < sl_now))
        if it["sym"] in pegang or not (baru or masih):
            lewat += 1
            continue
        if it.get("otak_saring"):
            lewat += 1          # disaring otak robot (peluang rendah atau celah live): dicatat, tidak ditawarkan
            continue
        if not baru and SY.sl_tersentuh(it, sl0):
            lewat += 1          # SL robot sudah tersentuh sejak sinyal: tidak valid lagi walau harga kembali dekat entry
            continue
        jam = dt.datetime.fromtimestamp(it.get("t", 0), WIB).strftime("%d/%m %H:%M")
        jr = 0
        if it.get("tp"):
            tp = None
        else:
            jr = it.get("trail_atr", 3.0) / it.get("sl_atr", 2.0) * risk if risk else 0
            tp = (f"tanpa, Trailing Stop Bybit Retracement {TG.fp(jr, t)}" if jr
                  else "tanpa, pakai SL berjalan")
        e_val = it["entry"] if baru or not px else px
        combo = it.get("combo") or []
        ket = ("🆕 sinyal candle ini" if baru else
               f"sinyal {jam} WIB, harga masih dekat entry robot {TG.fp(it['entry'], t)} ({d * risk / it['entry'] * 100:+.2f}%)")
        if it.get("combo_raja"):
            ket += "\n👑 COMBO RAJA: 6 jalur atau lebih searah (uji PF 3.35, WR 57%, sekitar 2 kali sebulan)"
        if it.get("combo_fix"):
            ket += f"\n💎 COMBO FIX PROFIT dengan {TG.e(' dan '.join(it['combo_fix']))} (3 teknik terbaik, uji 2024-2026 PF 1.75)"
        if it.get("combo_emas"):
            ket += f"\n🏆 COMBO EMAS dengan {TG.e(', '.join(it['combo_emas']))} (pasangan terbaik, uji 2024-2026 PF 1.48)"
        if combo:
            ket += f"\n⭐ COMBO {len(combo) + 1}: juga {TG.e(', '.join(combo))}"
        if it.get("pullback"):
            ket += "\n🔁 Pullback dalam tren besar (McGinley pullback PF 1.43)"
        if len(it.get("mutu_plus") or []) >= 3:
            ket += "\n💎 Mutu tinggi: " + TG.e(", ".join(it["mutu_plus"])) + " (PF 1.37)"
        try:
            import qse_strat as ST_b
            rg = ST_b.batas_masuk(it, kunci)
        except Exception:
            rg = None
        blok = SY.blok_salin(e_val, sl_now, it.get("tp"), it.get("tp"), "MARKET", t, catatan_tp=tp or "",
                             sym=it["sym"], arah="LONG" if L else "SHORT", rentang=rg, sebagian=True)
        rows.append(f"{GARIS}\n{'🟢' if L else '🔴'} <b>{TG.e(it['sym'])} {'LONG' if L else 'SHORT'}</b>  ·  MARKET  ·  {ket}"
                    + f"\n{blok}" + (f"\nSL sudah digeser dari {TG.fp(sl0, t)}" if sl_now != sl0 else "")
                    + "".join("\n" + z for z in _tpc_main(it, kunci, entry=e_val, sl=sl_now)))
        lv = dict(e=e_val, sl=sl_now, tp=it.get("tp"), jr=jr or None, t=t, blok=blok, sudah=SY.baris_sudah_pakai(it["sym"], "LONG" if L else "SHORT", it.get("t")))
        ring.append((it["sym"], "LONG" if L else "SHORT", "baru" if baru else "masih dekat entry", it, rows[-1], lv))
    return (("\n" + "\n".join(rows)) if rows else ""), ring, lewat


def _pesan_tf(tf, results, sel, tag_of, led, events, syms, now, tfs=("240", "60"), rb=None, ctx=None, cad=None, sik=None,
              fib=None, cad2=None):
    judul, kode = NAMA[tf]
    rs = [r for r in results if r["tf"] == tf]
    sig = [(r, s) for r, s in sel if r["tf"] == tf]
    dasbor = tf != "240" or SARAN_DASBOR_4J      # saran dasbor 4J dimatikan, sinyal 4J hanya dari jalur terbukti
    if not dasbor:
        sig = []
    ev = [(e, it) for e, it in events if it.get("tf", "240") == tf
          or (tf == tfs[-1] and it.get("tf", "240") not in tfs)]    # order TF lain yang berubah di run ini
    tahan, buang = [], []
    for r in (rs if dasbor else []):
        if r["rapor"] not in ("A", "B"):
            continue
        for s in r["saran"]:
            if s["eksekusi"] and not s["sudah_masuk"] and s["mutu"] in ("A", "B"):
                if s.get("saring"):
                    tahan.append((r, s, s["saring"]))
                elif s.get("buang"):
                    buang.append((r, s, s["buang"]))
    rA = [r for r in rs if r["rapor"] == "A"]
    rB = [r for r in rs if r["rapor"] == "B"]
    tutup = rs[0]["time"] + rs[0]["tf_ms"] if rs else 0
    baru = sum(1 for r, s in sig if tag_of[id(s)] != "sudah dikirim")
    cad = [z for z in (cad or []) if z[0]["tf"] == tf and dasbor]
    pasar, scan = [], []
    head = [GARIS, f"📊 <b>QSE v150 | LAPORAN {judul}</b>",
            SY.baris_jadwal(rs[0]["tf_ms"], tutup) if tutup else now.astimezone(WIB).strftime("%d/%m %H:%M WIB")]
    if tutup and time.time() * 1000 - tutup > 20 * 60000:
        head.append(f"⏰ Laporan susulan, dibuat {now.astimezone(WIB).strftime('%H:%M WIB')} karena jadwal sempat "
                    f"terlewat. Harga saran sudah dicek ulang ke harga sekarang.")
    bt = next((r for r in results if r["tf"] == "240"), rs[0] if rs else None)
    if bt:
        alt = next((r for r in rs if "BTC" not in r["symbol"]), bt)
        if tf != "240":
            pasar.append(f"{TG.e(bt['btc'])}  ·  peluang naik 24 jam {bt['bProb']:.0f}%")
        if tf == "240":
            try:
                import qse_strat as ST
                b50 = ST.btc_ema50_teks()
                if b50:
                    pasar.append(b50)
            except Exception as ex:
                print("[WARN] btc ema50", ex)
        if tf != "240":
            pasar.append(f"Arah diizinkan: {alt.get('izin', '-')}")
        else:
            try:
                import qse_porto as PO_h
                hh = PO_h.hari()
                if hh == "senin":
                    pasar.append("📅 Senin: hanya sinyal COMBO EMAS, COMBO 3+, atau berlabel BTC.D TURUN yang dikirim sampai "
                                 "Selasa 07:00 WIB (uji: sinyal Senin lain PF 0.89, label BTC.D TURUN PF 2.0 dan 4.5)")
                elif hh == "akhir_pekan":
                    pasar.append("📅 Akhir pekan: sinyal tetap dikirim dengan lot setengah, kecuali berlabel BTC.D TURUN lot penuh "
                                 "(uji 2021-2026 akhir pekan PF 1.18 dan 1.00, BTC.D TURUN 1.75 dan 1.52)")
            except Exception as ex:
                print("[WARN] momen hari", ex)
            try:
                import qse_saya as SY_
                bk = SY_.btc_teknik()
                if bk:
                    pasar.append(bk)
            except Exception as ex:
                print("[WARN] btc teknik", ex)
    scan.append(f"Dipindai {len(rs)} koin")
    if dasbor:
        scan.append(f"Sinyal valid {len(sig)}  ·  baru {baru}  ·  masih valid {len(sig) - baru}" +
                (f"  ·  cadangan {len(cad)}" if cad else "") + (f"  ·  siklus {len(sik)}" if sik else ""))
    sik = [z for z in (sik or []) if z[0]["tf"] == tf and dasbor]
    fib = [z for z in (fib or []) if z[0]["tf"] == tf and dasbor]
    cad2 = [z for z in (cad2 or []) if z[0]["tf"] == tf and (dasbor or z[1].get("tt"))]    # trendline SHORT tetap
    us = SY.daftar_pengguna()
    for u in us:          # dihitung per orang: trade Rifqi dan Adli punya batas masing-masing
        st_open = {}
        for it in SY._baca(SY._path_uid(u))["open"].values():
            st_open[it["status"]] = st_open.get(it["status"], 0) + 1
        if st_open:
            nm = {"MENUNGGU": "menunggu terisi", "TERISI": "posisi jalan", "TP1": "sudah TP1"}
            siapa = TG.e(SY.nama_pengguna(u)) if len(us) > 1 else "kamu"
            scan.append(f"Trade {siapa}: " + ", ".join(f"{v} {nm.get(k, k)}" for k, v in st_open.items()))
    if ctx and tf == "240":
        pasar += _berita_baris(ctx)
        mb = MK.baris()
        if mb:
            pasar.append(TG.e(mb))
    try:
        for nm_m, mst in MD.status_semua():
            if mst["rem"]:
                scan.append(f"⛔ {TG.e(nm_m)}: " + mst["alasan"])
    except Exception as ex:
        print("[WARN] status modal", ex)
    alasan = {}
    for r in rs:
        if r["rapor"] in ("A", "B"):
            for x in r["saran"]:
                if x["mutu"] in ("A", "B") and not x["eksekusi"]:
                    alasan[x["alasan"]] = alasan.get(x["alasan"], 0) + 1
    if alasan and not sig and dasbor:
        top = sorted(alasan.items(), key=lambda z: -z[1])[:3]
        scan.append("Penahan utama: " + ", ".join(f"{TG.e(k)} {v}" for k, v in top))
    eks = [(r, x) for r in rs for x in r["saran"] if x["eksekusi"] and not x["sudah_masuk"]]
    eks_ab = [(r, x) for r, x in eks if x["mutu"] in ("A", "B")]
    eks_rp = [(r, x) for r, x in eks_ab if r["rapor"] in ("A", "B")]
    if dasbor:
        scan.append(f"Corong saran: EKSEKUSI di DASBOR {len({r['symbol'] for r, _ in eks})} koin  ·  mutu A/B "
                f"{len({r['symbol'] for r, _ in eks_ab})}  ·  rapor A/B {len({r['symbol'] for r, _ in eks_rp})}  ·  "
                f"lolos semua {len(sig)}")
    tahan_txt = (f"ditahan jeda berita {TG.e(ctx['jeda']['judul'])}" if ctx and ctx.get("jeda") else
                 f"ditahan karena pasar bergejolak sampai {BR.jam_wib(ctx['tahan'])}" if ctx and ctx.get("tahan") else "")
    ikut_n = sum(1 for r, s in sig if SY.boleh_ikut("saran 1J" if r["tf"] == "60" else "saran utama", s["arah"], s.get("skor"))[0])
    sinyal_rows = [f"Sinyal valid {kode}: {ikut_n}" + (f"  ·  {tahan_txt}" if tahan_txt else
                   ("" if ikut_n else "  ·  belum ada setup yang lolos semua syarat"))] if dasbor else \
                  ([f"Sinyal baru ditahan: {tahan_txt}"] if tahan_txt else [])
    if len(sig) - ikut_n > 0:
        sinyal_rows.append(f"Tidak disarankan: {len(sig) - ikut_n} (belum terbukti, satu baris di bawah)")
    if tf == "240":
        try:
            import qse_porto as PO
            sinyal_rows += [z for z in PO.baris().split("\n") if z]
        except Exception as ex:
            print("[WARN] status strategi", ex)
    head.append(GARIS)
    if sinyal_rows:
        head += ["🎯 <b>SINYAL</b>"] + [f"• {z}" for z in sinyal_rows] + ["", GARIS]
    if pasar:
        head += ["🌐 <b>PASAR</b>"] + [f"• {z}" for z in pasar] + [""]
    head += ["🔎 <b>HASIL SCAN</b>"] + [f"• {z}" for z in scan]
    out = ["\n".join(head)]
    # ramalan BTC 4 jam tidak dikirim lagi: di uji 2021-2026 tidak lebih baik dari acak
    if tf == "240":
        try:
            import qse_altseason as AS
            t_alt = AS.teks()
            if t_alt:
                out.append(f"{GARIS}\n" + t_alt)
        except Exception as ex:
            print("[WARN] altseason", ex)
    tutup_dt = dt.datetime.fromtimestamp(tutup / 1000, dt.timezone.utc) if tutup else now
    if tf == "240" and tutup_dt.hour == 0:
        for u in SY.daftar_pengguna():
            SY.pakai(u)
            try:
                nm = f" · {SY.nama_pengguna(u)}" if len(SY.daftar_pengguna()) > 1 else ""
                out.append(_rekap(SY.lihat(), tutup_dt, 1, "REKAP TRADE KAMU KEMARIN" + nm, ("SL", "BE", "TP2", "TUTUP")))
            finally:
                SY.pakai(None)
        out.append(_evaluasi_saran(led, tutup_dt))
        bk = MK.berita()
        if bk:
            out.append(f"{GARIS}\n📰 <b>BERITA KRIPTO TERBARU</b> (bacaan, bukan sinyal)\n" + "\n".join("• " + TG.e(b) for b in bk)
                       + "\nBerita paling ramai dan berdampak: /viral")
        if tutup_dt.weekday() == 0:
            for u in SY.daftar_pengguna():
                SY.pakai(u)
                try:
                    nm = f" · {SY.nama_pengguna(u)}" if len(SY.daftar_pengguna()) > 1 else ""
                    out.append(_rekap(SY.lihat(), tutup_dt, 7, "REKAP 7 HARI TRADE KAMU" + nm, ("SL", "BE", "TP2", "TUTUP")))
                    if len(SY._selesai()) >= 5:
                        out.append(SY.evaluasi())
                finally:
                    SY.pakai(None)
    so = []
    n_awal = len(out)
    semua = []          # (jalur, r, x, kartu)
    for r, s in sig:
        tg = tag_of[id(s)]
        st = ("sinyal baru" if tg in ("BARU", "UPDATE") else "masih valid dari candle sebelumnya") + \
             (", entry pernah tersentuh" if s.get("tersentuh") else "")
        semua.append(("saran 1J" if r["tf"] == "60" else "saran utama", r, s, st, _blok))
    semua += [("saran cadangan", r, x, tg, _blok_cad) for r, x, tg in cad]
    semua += [("saran siklus", r, x, tg, _blok_sik) for r, x, tg in sik]
    semua += [("saran fib", r, x, tg, _blok_fib) for r, x, tg in fib]
    semua += [("saran trendline", r, x, tg, _blok_tt) if x.get("tt") else ("saran cadangan 2", r, x, tg, _blok_cad2)
              for r, x, tg in cad2]
    ikut = [z for z in semua if SY.boleh_ikut(z[0], z[2]["arah"], z[2].get("skor"))[0]]
    tolak = [z for z in semua if z not in ikut]
    robot_blok, ring_rb, kartu_rb = [], [], []          # jalur robot terbukti: hanya sinyal yang bisa diikuti sekarang
    if tf == "240":
        harga = {r["symbol"]: r.get("live") or r.get("close") for r in rs}
        pegang = _posisi_kamu()

        sepi = []
        try:
            import qse_porto as PO
            rem_p = PO.rem()
        except Exception as ex:
            print("[WARN] rem portofolio", ex)
            rem_p = ""

        n_ringan = [0]

        def _jalur_robot(kunci, nama, ik, tk, lot, n, maks, cek, items, pendek):
            if rem_p:
                lot = f"{SY.lot_angka(lot) / 2:g}x (rem)"
            try:
                import qse_porto as PO_h
                lot2, _ = PO_h.lot_hari(lot.split(" ")[0])
                if lot2 != lot.split(" ")[0]:
                    lot = f"{lot2} (akhir pekan)"
            except Exception as _ex:
                __import__("config").diam("main.py:2362", _ex)
            items = [x_ for x_ in items if not x_.get("batal") and not x_.get("uji_live")]          # QC 72 batal, QC 74 uji live: tidak ditawarkan
            if UTAMA_4J:          # v175 QC 73: siaran 4 jam hanya KELAS UTAMA. Kelas ringan dikirim lewat scan 1 jam
                try:
                    import qse_ditahan as DT_
                    n0_ = len(items)
                    items = [x_ for x_ in items if DT_.kelas(kunci, x_)[0] == "UTAMA"]
                    n_ringan[0] += n0_ - len(items)
                except Exception as ex_:
                    print("[WARN] kelas 4 jam", kunci, ex_)
            teks, ring, lewat = _baru_candle(items, tutup, kunci, harga, pegang)
            if not teks:
                sepi.append(pendek)
                return
            import qse_strat as ST_
            for sym, arah, ket, it_, kartu_, lv in ring:
                pr = ST_.prioritas(kunci, it_)
                try:          # QC 157: tiap kartu di daftar prioritas wajib memperlihatkan LAPIS. Koin liar tidak disiarkan (QC 155)
                    import qse_elit as QE_m
                    import qse_liar as LI_m
                    if QE_m.aktif() and os.environ.get("QSE_SIAR_LIAR", "0") != "1" and LI_m.liar(sym)[0]:
                        continue
                    kartu_ = QE_m.tandai(kartu_, sym, arah, kunci, it_)
                    lv = dict(lv, lapis=QE_m.rank(kartu_), lapis_t=kartu_.split("\n")[0] if QE_m.rank(kartu_) or "PANTAU SAJA" in kartu_.split("\n")[0] else "")
                except Exception as _ex:
                    __import__("config").diam("main.py:lapis", _ex)
                try:          # QC 98: satu label kelas saja, dari keputusan per sinyal (sama dengan saringan siaran)
                    import qse_ditahan as DT_k
                    kl_ = DT_k.kelas(kunci, it_)[0]
                except Exception:
                    kl_ = MD.kelas_dari(SY.lot_angka(lot))
                ring_rb.append((sym, arah, pendek, ik, "1x" if kl_ == "UTAMA" else "0.2x", ket, pr, ST_.label_nama(it_), lv))
                kartu_rb.append((pr, f"{GARIS}\n🔹 <b>{nama}</b>  ·  {MD.IKON_KELAS[kl_]} KELAS {kl_}  ·  "
                                 + f"{ik} {tk}  ·  PF jalur {pr[1]:.2f}\n" + kartu_))
        try:
            import qse_ichimoku as IC
            d_ = IC.lihat()["open"]
            _jalur_robot("ichimoku", "ICHIMOKU", "✅", "TERBUKTI", "1x", len(d_), IC.MAKS_BUKA, IC.baris_cek(), d_.values(), "Ichimoku")
        except Exception as ex:
            print("[WARN] status ichimoku", ex)
        try:
            import qse_ob as OB
            d_ = OB.lihat()["open"]
            _jalur_robot("orderblock", "ORDER BLOCK + VOLUME (LONG)", "✅", "TERBUKTI", "1x", len(d_), OB.MAKS_BUKA,
                         OB.baris_cek(), d_.values(), "Order Block")
        except Exception as ex:
            print("[WARN] status orderblock", ex)
        try:
            import qse_strat as ST
            for k, cfg in ST.STRAT.items():
                ok_s, tk_s, ik_s, lot_s = SY.boleh_ikut("saran " + k if k != "GZH" else "saran GZH")
                d_ = ST.lihat(k)["open"]
                _jalur_robot(k, cfg["nama"].upper(), ik_s, tk_s, lot_s, len(d_), ST.MAKS_BUKA, ST.baris_cek(k), d_.values(), cfg["nama"])
        except Exception as ex:
            print("[WARN] status strategi", ex)
        # urut prioritas: jumlah label terbukti dulu, lalu PF jalur. Sinyal paling bagus paling atas
        import qse_elit as QE_p
        kartu_rb.sort(key=lambda z: (QE_p.rank(z[1]), z[0]), reverse=True)          # QC 157: LAPIS 1 dulu, lalu 2, 3, PANTAU
        ring_rb.sort(key=lambda z: ((z[8] or {}).get("lapis", 0), z[6]), reverse=True)
        import qse_strat as ST_p
        n_sembunyi = len([1 for z in kartu_rb if not (ST_p.lolos_mode(z[0]) or QE_p.rank(z[1]))])
        kartu_rb = [z for z in kartu_rb if ST_p.lolos_mode(z[0]) or QE_p.rank(z[1])]          # sinyal LAPIS tidak pernah disembunyikan
        ring_rb = [z for z in ring_rb if ST_p.lolos_mode(z[6]) or (z[8] or {}).get("lapis", 0)]
        if n_sembunyi:
            sepi.append(f"{n_sembunyi} sinyal nilai di bawah 8 disembunyikan otomatis")
        for no_, (pr, kt) in enumerate(kartu_rb, 1):
            robot_blok.append(f"{GARIS}\n{ST_p.medali(no_)} <b>PRIORITAS {no_}</b>  ·  {ST_p.label_prioritas(pr)}{kt[len(GARIS):]}")
        if not kartu_rb:
            try:
                import qse_kandidat as KD          # 10 Nov: 8 teknik kosong -> 2 kandidat terdekat ke garis pemicu
                kd = KD.teks(harga, rs)
                if kd:
                    robot_blok.append(f"{GARIS}\n{kd}")
            except Exception as ex:
                print("[WARN] kandidat terdekat", ex)
        if n_ringan[0]:
            sepi.append(f"{n_ringan[0]} sinyal kelas ringan tidak disiarkan di sini, ikut scan 1 jam")
        if sepi:
            robot_blok.append(f"{GARIS}\n⚪ Teknik indikator tanpa sinyal di candle ini: {TG.e(', '.join(sepi))}")
    prio = ""
    if ikut or ring_rb:
        import qse_strat as ST_m
        rows = [GARIS, (f"🏆 <b>SINYAL VALID SEKARANG ({len(ring_rb) + len(ikut)})</b>  ·  ambil dari nomor 1, semua masih valid "
                        "di harga sekarang") if ring_rb else "📋 <b>RINGKAS YANG BISA DIIKUTI</b>"]
        for no_, (sym, arah, nama, ik, lot, ket, pr, lb, lv) in enumerate(ring_rb, 1):
            rows.append(f"{ST_m.medali(no_)} <b>{no_}. {TG.e(sym)} {arah}</b>  ·  " + (f"{lv['lapis_t']}  ·  " if lv.get("lapis_t") else "")
                        + (f"<b>{ST_m.kelas(pr[0]).split(' (')[0]}</b>  ·  " if ST_m.kelas(pr[0]) else "") + f"{TG.e(nama)}  ·  "
                        f"{('⭐ ' + ' + '.join(lb)) if lb else 'tanpa label'}  ·  PF jalur {pr[1]:.2f}  ·  {MD.teks_kelas(lot)}")
            lvl = lv.get("blok") or _baris_level(lv)          # blok sama dengan kartu: tekan lama untuk salin, tempel setelah /entry
            if lvl:
                rows.append(lvl)
            rows += lv.get("sudah") or []
        for jl, r, x, _, _ in ikut:
            ok, tk, ik, lot = SY.boleh_ikut(jl, x["arah"], x.get("skor"))
            rows.append(f"{IKON.get(x['arah'], '')} {TG.e(r['symbol'])} {x['arah']}  ·  {SY.NAMA_JALUR.get(jl, jl)}  ·  "
                        f"{x['order']}  ·  {ik} {MD.teks_kelas(lot)}")
        try:
            rows += MD.baris_slot()          # batas 5 posisi dan risiko SL dihitung per orang dari entry masing-masing
        except Exception as ex:
            print("[WARN] slot posisi", ex)
        if ring_rb:
            rows.append("Urutan: COMBO RAJA, COMBO FIX PROFIT, COMBO EMAS, lalu label lain, lalu PF jalur. "
                        "Tanda: 👑 NILAI 10 (PF uji 2.2), 🔥 NILAI 9 (PF 1.7), ✅ NILAI 8 (PF 1.3)")
        prio = "\n".join(rows)
    # dipisah menurut sumber: DASBOR (mesin QSE, sama dengan TradingView) dan robot Telegram
    BAGIAN = [("🎯", "KARTU SINYAL YANG BISA DIIKUTI", [
        ("saran utama", "SARAN VALID 4J", "saran EKSEKUSI di DASBOR yang lolos semua saringan robot"),
        ("saran 1J", "SARAN VALID 1J", "saran EKSEKUSI di chart 1 jam, searah bias 4J"),
        ("saran cadangan", "SARAN CADANGAN", "zona emas searah bias, skill tambahan minimal 5 dari 8"),
        ("saran fib", "GOLDEN ZONE (fib 0.618-0.65)", "harga di golden pocket, skill dan candle konfirmasi searah"),
        ("saran trendline", "TEMBUS TRENDLINE SEARAH TREN", "pola Tembus Trendline di DASBOR, SHORT, harga di bawah EMA 200, skor dari uji ulang 30 koin dan arah BTC"),
        ("saran cadangan 2", "POLA RAPOR A/B, DIPILIHKAN ROBOT", "pola mutu A/B yang di DASBOR masih TAHAN, entry dipilih robot"),
        ("saran siklus", "SIKLUS POLA KEMBAR", "pola harga mirip di sejarah koin")])]
    if not dasbor:
        BAGIAN = [("🎯", "KARTU SINYAL YANG BISA DIIKUTI", [z for z in BAGIAN[0][2] if z[0] == "saran trendline"])]
    kosong = []
    for ikon_b, judul_b, isi_b in BAGIAN:
        blok = [f"{GARIS}\n{ikon_b} <b>{judul_b}</b>"]
        for jl, nama_j, ket in isi_b:
            if (tf == "60") != (jl == "saran 1J"):
                continue          # saran 1J punya pesan sendiri tiap jam
            item = [z for z in semua if z[0] == jl]
            if not item:
                kosong.append(SY.NAMA_JALUR.get(jl, jl))
                continue
            ok_n = sum(1 for z in item if z in ikut)
            blok.append(f"{GARIS}\n🔹 <b>{nama_j} ({len(item)})</b>  ·  bisa diikuti {ok_n}\n<i>{ket}</i>")
            blok += [f(i, r, x, st, led) for i, (j_, r, x, st, f) in enumerate(item, 1)]
        per_teknik = []
        if judul_b == "KARTU SINYAL YANG BISA DIIKUTI":
            # v173 QC 71: kartu 8 teknik tidak lagi digabung di satu pesan panjang. Tiap teknik jadi pesan sendiri (lihat _kirim_sinyal).
            import re as _re
            lain_rb = []
            for b_ in robot_blok:          # v175 QC 73: satu koin satu bubble, urut prioritas
                m_ = _re.search(r"USDT (?:LONG|SHORT)</b>\s+·\s+(.+?) 4J", b_)
                if m_ and "PRIORITAS" in b_.split("\n", 2)[1]:
                    per_teknik.append(TEKNIK_AWAL + f"{TG.e(m_.group(1).strip().upper())}</b>\n" + b_[len(GARIS) + 1:])
                else:
                    lain_rb.append(b_)
            blok += lain_rb
        if len(blok) > 1:
            so.append("\n".join(blok))
        so += per_teknik
    if kosong:
        so.append(f"{GARIS}\n⚪ Kosong di candle ini: {', '.join(kosong)}")
    if not semua and not ring_rb:
        why = ("Sinyal baru ditahan sementara: jeda berita " + TG.e(ctx["jeda"]["judul"])) if ctx and ctx.get("jeda") else \
              ("Sinyal baru ditahan sementara: pasar bergejolak") if ctx and ctx.get("tahan") else \
              ("Belum ada setup yang lolos semua syarat di candle ini." if dasbor else
               "Belum ada sinyal jalur terbukti yang bisa diikuti sekarang. Tunggu candle 4J berikutnya.")
        so.append(f"{GARIS}\n{why}")
    pos = [it for it in SY.lihat()["open"].values() if it["status"] in ("TERISI", "TP1")]
    if pos and tf == "240":
        peta = {r["symbol"]: r for r in rs}
        out.append(f"{GARIS}\n👤 <b>ANALISA POSISI KAMU ({len(pos)})</b>\n\n" + "\n┈┈┈┈┈┈┈┈┈┈┈┈┈┈\n".join(_blok_posisi_analisa(it, peta.get(it["sym"]) or SY.hasil_robot(it["sym"]))
                                               for it in pos))
    if ev:
        out.append(f"{GARIS}\n❌ <b>2. SARAN DIBATALKAN ({len(ev)})</b>\n" + "\n".join(TG.hasil(e, it, syms) for e, it in ev))
    fl = [r for r in rs if dasbor and (r.get("pasar") or {}).get("in_gp") and r["rapor"] != "D buruk"
          and (not r.get("tk") or r["tk"]["turnover"] >= FP["min_turnover"])]
    if fl:
        fl.sort(key=lambda r: (r["rapor"] not in ("A", "B"), -SK.konfirmasi(r.get("skill"), r["pasar"]["arah"])[0]))
        rows = [f"{GARIS}\n📐 <b>KOIN DI FIB 0.618-0.65 ({len(fl)})</b>"]
        for r in fl[:10]:
            p = r["pasar"]
            searah = "searah bias" if p["zona_searah"] else "melawan bias"
            rows.append(f"{IKON.get(p['arah'], '')} <b>{TG.e(r['symbol'])}</b> rapor {r['rapor']} | bias {p['arah']}, {searah} | "
                        f"konf {SK.konfirmasi(r.get('skill'), p['arah'])[0]}/8\n↳ {TG.e(SY.fib_teks(r))}")
        out.append("\n".join(rows))
    if tf == "240":
        ung = _unggulan(rs, {r["symbol"] for r, _ in sig}, maks=8) if dasbor else []
        try:
            import qse_ob as OB
            ung = OB.baris_unggulan({r["symbol"]: r.get("live") or r.get("close") for r in rs if r.get("tf", "240") == "240"} or None) + ung
        except Exception as ex:
            print("[WARN] unggulan order block", ex)
        if ung:
            out.append(f"{GARIS}\n⭐ <b>KOIN UNGGULAN ({len(ung)})</b>\nOrder Block + Volume (TERBUKTI) dari candle 4J sebelumnya, "
                       "harga masih dekat entry. Uji 2020-2026: entry telat 1 candle PF 1.49/1.21.\n\n" + "\n\n".join(ung))
    if dasbor:
        out += _pantauan(rs, sig + [(r, x) for r, x, _ in cad] + [(r, x) for r, x, _ in sik], kode)
        try:
            import qse_lalat as LT          # v150: ringkasan lalat bionik di laporan 4 jam
            if not LT.siar():
                raise RuntimeError("lalat uji live")          # QC 76: tidak ditampilkan di laporan
            _lt = LT.state()
            out.append(f"{GARIS}\n🪰 <b>LALAT ABDUL</b>: {LT.mood(_lt)}  ·  lapar {_lt['lapar']:.0f}%  ·  DA {_lt['DA']:.0f}  ·  "
                       f"5-HT {_lt['SER']:.0f}  ·  GABA {_lt['GABA']:.0f}  ·  posisi {len(_lt['open'])}/2. Detail di tombol 🪰 Lalat Abdul."
                       + ("\n\n" + LT.pilihan_teks() if _lt["open"] else ""))
        except Exception as ex:
            print("[WARN] lalat laporan", ex)
    rendah = {}
    for r, x in (eks_ab if dasbor else []):
        if r["rapor"] not in ("A", "B") and r["symbol"] not in rendah:
            rendah[r["symbol"]] = (r, x)
    if rendah:
        rows = [f"{GARIS}\n⚪ <b>EKSEKUSI DI DASBOR, RAPOR ROBOT RENDAH ({len(rendah)})</b>\n"
                "Bukan saran. Polanya bagus, tapi robot sering rugi di koin ini dalam backtest."]
        urut = sorted(rendah.values(), key=lambda z: (z[1]["mutu"] != "A", -z[0]["wr"]))
        for r, x in urut[:8]:
            rows.append(f"{IKON.get(x['arah'], '')} {TG.e(r['symbol'])} {x['arah']} | mutu {x['mutu']} | "
                        f"{TG.e(x['pola'])}\n↳ rapor robot {r['rapor']} ({r['trd']} trade, WR {r['wr']:.0f}%, PF {r['pf']:.2f})")
        out.append("\n".join(rows))
    if tahan or buang:
        rows = [f"{GARIS}\n⏳ <b>4. HAMPIR, BELUM VALID ({len(tahan) + len(buang)})</b>"]
        for r, s, why in (tahan[:10] + buang[:15]):
            rows.append(f"{IKON.get(s['arah'], '')} {TG.e(r['symbol'])} {s['arah']} | {TG.e(s['pola'])}\n↳ {TG.e(why)}")
        out.append("\n".join(rows))
    out.append(_wr_baris(led))
    ada = bool(ikut) or bool(ring_rb)
    if ada:
        try:
            ktx = SY.baris_konteks()
        except Exception:
            ktx = ""
        if tf == "240":
            # 4J: hanya patokan BTC EMA50 dan berita besar terdekat. BTC 1J, altcoin, arah berita, dan siklus tidak
            # terbukti memilah sinyal, jadi tidak ditampilkan di pesan sinyal
            ktx = ""
            try:
                import qse_strat as ST
                ktx = ST.btc_ema50_teks() or ""
            except Exception as ex:
                print("[WARN] btc ema50", ex)
            try:
                bd = SY.berita_depan(3)
                if bd:
                    ktx += (f"\n📅 Berita besar USD {TG.e(bd['judul'])} {BR.jam_wib(bd['ts'])}. Sinyal jalur tetap boleh diikuti. "
                            "CPI/FOMC: robot kirim SIAGA 1 jam sebelum")
            except Exception as _ex:
                __import__("config").diam("main.py:2582", _ex)
        if tf == "240":          # v175 QC 73: bubble 1 hanya ringkasan pasar. Tiap koin di pesan sendiri, analisa otak di pesan terakhir
            try:
                import qse_strat as ST_h
                import qse_radar as RD_h
                st_btc = ST_h.status_btc()
                nama_s = ", ".join(f"{z[0].replace('USDT', '')} {z[1]}" for z in ring_rb[:8]) or ", ".join(
                    f"{z[1]['symbol'].replace('USDT', '')} {z[2]['arah']}" for z in ikut[:8])
                slot_ = []
                try:
                    slot_ = MD.baris_slot()
                except Exception as _ex:
                    __import__("config").diam("main.py:2594", _ex)
                so.insert(0, f"🎯 <b>QSE v150 | SINYAL {judul}</b>\n{SY.baris_jadwal(rs[0]['tf_ms'] if rs else 4 * 3600000, tutup)}\n{st_btc}\n"
                             f"🟦 <b>{len(ring_rb) + len(ikut)} sinyal KELAS UTAMA</b>: {TG.e(nama_s)}\nTiap koin satu pesan di bawah, urut prioritas."
                             + ("\n" + "\n".join(slot_) if slot_ else "")
                             + "".join("\n" + z for z in ktx.split("\n") if z.startswith("📅")))
                so.append(RD_h.otak_teks([dict(sym=z[0], arah=z[1], nama=z[2], ringan=False) for z in ring_rb]
                                         + [dict(sym=z[1]["symbol"], arah=z[2]["arah"], nama=SY.NAMA_JALUR.get(z[0], z[0]), ringan=False) for z in ikut]))
                return out, so, True
            except Exception as ex:
                print("[WARN] bubble 4 jam", ex)
        so.insert(0, f"🎯 <b>QSE v150 | SINYAL {judul}</b>\n{SY.baris_jadwal(rs[0]['tf_ms'] if rs else 4 * 3600000, tutup)}\n"
                     + (prio + "\n" if prio else "") + f"{SY.GARIS}\n" + (f"{ktx}\n" if ktx.strip() else "")
                     + "Detail tiap sinyal di bawah. Laporan lengkap ada di pesan 📊 berikutnya.")
        return out, so, True
    return out[:n_awal] + so + out[n_awal:], [], False


def _dump(results):
    rows = []
    for r in results:
        base = {k: r[k] for k in ("symbol", "tf", "rapor", "trd", "wr", "pf", "net_r", "bias", "regime", "golden",
                                  "lolos", "close")}
        if not r["saran"]:
            rows.append(base)
        for s in r["saran"]:
            rows.append({**base, **{k: s.get(k) for k in ("slot", "pola", "arah", "eksekusi", "alasan", "mutu", "order",
                                                         "entry", "sl", "tp1", "tp2", "rr1", "rr2", "p_isi", "ev")}})
    if not rows:
        return
    keys = list(dict.fromkeys(k for x in rows for k in x))
    with open(os.path.join(STATE_DIR, "screening_terbaru.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(STATE_DIR, "screening_terbaru.json"), "w") as f:
        json.dump(results, f, default=float)


if __name__ == "__main__":
    _kode = 0
    try:
        main()
    except SystemExit as _e:
        _kode = _e.code if isinstance(_e.code, int) else (0 if _e.code is None else 1)
    except BaseException:
        traceback.print_exc()
        _kode = 1
    finally:
        # keluar tegas: jangan menunggu thread jaringan atau pool yang macet saat Python menutup diri
        try:
            import multiprocessing as _mp
            for _c in _mp.active_children():
                _c.kill()
        except Exception as _ex:
            __import__("config").diam("main.py:2648", _ex)
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(_kode)
