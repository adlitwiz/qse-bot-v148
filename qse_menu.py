"""QSE v150 - menu tombol Telegram. Tombol tetap di bawah kolom ketik (reply keyboard) dan tombol di dalam pesan (inline).
Tombol mengirim teks biasa, listener menerjemahkannya ke perintah lama, jadi semua fungsi tetap sama.
Semua isi per orang: posisi, status, modal, dan catatan milik orang yang menekan tombol (Rifqi atau Adli).
Keyboard bawah ikut di setiap pesan bot (telegram_notify.send), jadi tidak perlu dipanggil ulang."""
import html
import json
import os
import re
import time
import requests
from config import STATE_DIR

PATH = os.path.join(STATE_DIR, "menu.json")
VERSI = 14                 # QC 133 menu selalu tampil di laptop. naikkan kalau tata letak berubah, keyboard dikirim ulang sekali otomatis

UTAMA = [["📊 Status", "📝 Entry", "📡 Sinyal 4J"],          # QC 107: yang dipakai tiap hari tampil di depan, sekali tekan
         ["🎯 Kelola Posisi", "🧭 Arah Pasar", "₿ Cek BTC"],
         ["🐙 Otak Gurita", "🧩 Jalur Sinyal", "🔎 Cek Koin"],
         ["🧭 Himbauan BTC", "🔬 Otopsi Rugi", "💼 Modal"],
         ["🌐 Spot dan CFD", "📈 Laporan", "📰 Berita"],
         ["🪰 Lalat Abdul", "😴 Mode Tidur", "📚 Menu Lain"],
         ["🤖 Auto Entry", "💎 Sinyal Elit", "🐦 Share X"]]          # QC 158b: baris sendiri supaya tiap baris tetap maks 3 tombol
# label -> perintah. None = buka sub menu inline. Alarm dan Info tidak lagi di menu bawah (ada di Menu Lain), labelnya tetap dikenali.
LABEL = {"📊 Status": "/status", "📡 Sinyal 4J": "/sinyal4j", "₿ Cek BTC": "/cek BTC", "💼 Modal": None, "📝 Entry": None,
         "🎯 Kelola Posisi": None, "🔔 Alarm": None, "🧩 Jalur Sinyal": None, "🔎 Cek Koin": None,
         "📰 Berita": "/berita", "📈 Laporan": None, "🪰 Lalat Abdul": "/lalat", "🐙 Otak Gurita": "/gurita", "😴 Mode Tidur": "/tidur", "❓ Info": "/bantuan",
         "🌐 Spot dan CFD": None, "📚 Menu Lain": None,
         "🧭 Arah Pasar": "/pasar", "🤖 Auto Entry": "/auto", "💎 Sinyal Elit": "/elit", "🧭 Himbauan BTC": "/himbauan", "🔬 Otopsi Rugi": "/otopsi", "🐦 Share X": "/x"}
# label lama v150 awal, tetap dikenali kalau keyboard lama masih tampil
LAMA = {"🧠 Otak Lalat": "🪰 Lalat Abdul", "🪰 Otak Lalat": "🪰 Lalat Abdul", "Cek BTC": "₿ Cek BTC", "📚 Semua Fitur": "📚 Menu Lain"}

# sub menu inline: (teks tombol, data maks 64 byte). "c:/perintah" = jalankan, "t:/perintah" = minta ketik (petunjuk di TANYA),
# "m:nama" = sub menu, "y:/perintah" = konfirmasi dulu
SUB = {
    "📝 Entry": ("📝 <b>CATAT ENTRY</b>\nPilih cara catat. Catatan masuk ke milik kamu sendiri.", [
        [("📋 Tempel blok sinyal", "t:/entry")],
        [("🟢 LONG market", "t:/entry LONG MARKET"), ("🔴 SHORT market", "t:/entry SHORT MARKET")],
        [("⏳ LONG limit", "t:/entry LONG LIMIT"), ("⏳ SHORT limit", "t:/entry SHORT LIMIT")]]),
    "🔔 Alarm": ("🔔 <b>ALARM HARGA</b>", [
        [("🔔 Harga sentuh", "t:/alert"), ("⏳ Candle tutup", "t:/tunggu")],
        [("📋 Daftar alarm", "c:/alert"), ("📋 Daftar tunggu", "c:/tunggu")],
        [("🗑️ Hapus semua alarm", "y:/alert HAPUS SEMUA")]]),
    "🧩 Jalur Sinyal": ("🧩 <b>JALUR SINYAL</b>\nPosisi dan hasil tiap jalur.", [
        [("🧩 Pelengkap Sektor", "c:/pelengkap"), ("📈 Ichimoku", "c:/ichimoku")],
        [("⭐ Order Block", "c:/ob"), ("📈 EMA/RSI/SMC", "c:/strategi")],
        [("📒 Jalur live", "c:/jalur"), ("🌈 Altseason", "c:/altseason")],
        [("🧪 Papan Lab", "c:/lab"), ("📡 Sinyal 1J", "c:/sinyal1j")],
        [("🎯 Rencana Sniper S/R", "c:/rencana"), ("🎚️ Mode sinyal", "c:/mode")],
        [("👑 Daftar Koin Jagoan", "c:/jagoan")]]),
    "🔎 Cek Koin": ("🔎 <b>CEK KOIN</b>", [
        [("₿ BTC", "c:/cek BTC"), ("Ξ ETH", "c:/cek ETH"), ("◎ SOL", "c:/cek SOL")],
        [("🧐 Koin lain", "t:/cek"), ("🧭 Arah dan pola", "t:/arah")],
        [("🧪 Kalibrasi DASBOR", "t:/kalibrasi")]]),
    "🌐 Spot dan CFD": ("🌐 <b>SPOT DAN CFD</b>\nJalur terpisah dari sinyal futures kripto, buku dan rapor sendiri.", [
        [("🪰⚡ Kebelet Spot (ACM, BAR, PSG)", "c:/kebelet")],
        [("📊 CFD Harian + catat 4J emas", "c:/cfd")]]),
    # QC 107: tidak mengulang tombol menu bawah. Hanya utilitas yang tidak ada di menu bawah.
    "📚 Menu Lain": ("📚 <b>MENU LAIN</b>\nUtilitas yang tidak ada di menu bawah.", [
        [("🔔 Alarm", "m:🔔 Alarm"), ("🛡️ SL sudah di entry", "t:/slok")],
        [("🗑️ Hapus catatan salah", "t:/hapus"), ("🔀 Pindah posisi ke orang lain", "t:/pindah")],
        [("⚡ Uji momentum", "c:/ujimomentum"), ("❤️ Nyawa / proteksi", "c:/nyawa")],
        [("🧠 Jalur ICT", "c:/ict"), ("🐹 Koin Liar", "c:/liar")],
        [("🩺 Kesehatan Kode", "c:/diam")],
        [("🤔 Tanya Otak Umum", "t:/pikir"), ("🖼 Tes Gambar Chart", "c:/tesgambar")],
        [("🪣 Serok (tambah entry)", "t:/serok"), ("📊 Sinyal 1 Jam", "c:/sinyal1j")],
        [("🤖 Menu untuk laptop", "c:/menu"), ("❓ Info lengkap", "c:/bantuan")]]),
    "📈 Laporan": ("📈 <b>LAPORAN</b>", [
        [("📅 Mingguan", "c:/mingguan"), ("📚 Evaluasi trade", "c:/evaluasi")],
        [("🧪 Uji mundur", "c:/uji"), ("📊 Laporan 4J", "c:/laporan4j")],
        [("👤 Catatan milikku", "c:/milikku"), ("📌 Tes pin", "c:/tespin")]]),
}

TANYA = {
    "/entry": "Tempel blok sinyal dari kartu robot (Entry, SL, TP1, TP2), lalu kirim.",
    "/pikir": "ketik pertanyaanmu tentang pasar atau posisi, contoh: BTC lanjut turun?",
    "/serok": "ketik koin dan USDT tambahan, contoh: SOL 50",
    "/auto modal": "ketik batas modal bot dalam USDT, contoh: 40. Ketik SALDO supaya modal ikut seluruh saldo Bybit.",
    "/entry LONG MARKET": "Ketik nama koin, contoh: SOL",
    "/entry SHORT MARKET": "Ketik nama koin, contoh: SOL",
    "/entry LONG LIMIT": "Ketik koin dan harga limit, contoh: SOL 150.2",
    "/entry SHORT LIMIT": "Ketik koin dan harga limit, contoh: SOL 160.5",
    "/alert": "Ketik koin dan harga, contoh: BTC 60000",
    "/tunggu": "Ketik koin, atas/bawah, harga, TF. Contoh: SOL atas 150 4j",
    "/cek": "Ketik nama koin, contoh: SOL",
    "/arah": "Ketik nama koin, contoh: SOL",
    "/kalibrasi": "Ketik nama koin, contoh: ETHFI",
    "/modal": "Ketik modal dalam dolar, contoh: 155",
    "/slok": "Ketik koin yang SL-nya sudah kamu pindah ke entry di Bybit, contoh: SOL",
    "/hapus": "Ketik koin catatan selesai yang salah, contoh: PENDLE atau PENDLE short",
    "/pindah": "Ketik koin dan nama pemilik, contoh: BCH ADLI",
    "/modal ENTRY": "Ketik entry per koin dalam dolar, contoh: 150",
    "/modal LEV": "Ketik leverage, contoh: 10",
    "/modal RISIKO": "Ketik risiko persen modal per trade, contoh: 1",
}


def _st(upd=None):
    try:
        with open(PATH) as f:
            d = json.load(f)
    except Exception:
        d = {}
    if upd is not None:
        d.update(upd)
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(PATH + ".tmp", "w") as f:
            json.dump(d, f)
        os.replace(PATH + ".tmp", PATH)
    return d


def _api(metode, **data):
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat:
        return {}
    data.setdefault("chat_id", chat)
    data = {k: v for k, v in data.items() if v is not None}
    if data.get("parse_mode") == "HTML" and "text" in data:          # QC 128: '<' bukan tag tidak memotong pesan
        import telegram_notify as _TG
        data["text"] = _TG.aman_html(data["text"])
    for k, v in list(data.items()):
        if isinstance(v, (dict, list)):
            data[k] = json.dumps(v, ensure_ascii=False)
    try:
        js = requests.post(f"https://api.telegram.org/bot{token}/{metode}", data=data, timeout=15).json()
        if not js.get("ok") and "reply_markup" in data and metode in ("sendMessage", "editMessageText"):
            print("[WARN] menu", metode, js.get("description"))
            d2 = dict(data); d2["reply_markup"] = json.dumps(_tanpa_salin(json.loads(data["reply_markup"])))
            js = requests.post(f"https://api.telegram.org/bot{token}/{metode}", data=d2, timeout=15).json()
        return js
    except Exception as ex:
        print("[WARN] menu", metode, ex)
        return {}


def keyboard():
    """QC 80: menu bawah tidak lagi memaksa terbuka. is_persistent mati supaya bisa dilipat lewat ikon kotak di kolom ketik, dan
    menu hanya dikirim sekali per versi atau saat /menu (bukan di setiap pesan robot). QSE_MENU_TETAP=1 mengembalikan cara lama."""
    # QC 103: one_time_keyboard (QC 100b) dicabut. Di grup, Telegram iPhone membuang menu bawah seluruhnya sesudah satu tombol ditekan.
    # QC 133: is_persistent hidup lagi (bawaan) supaya menu bawah selalu tampil di Telegram laptop seperti di HP, tanpa harus mengetik /.
    # Menu tetap hanya dikirim sekali per versi atau saat /menu (tidak ditempel di setiap pesan). QSE_MENU_PERSIST=0 cara QC 80.
    return {"keyboard": [[{"text": t} for t in r] for r in UTAMA], "resize_keyboard": True,
            "is_persistent": MENU_TETAP() or os.environ.get("QSE_MENU_PERSIST", "1") != "0",
            "input_field_placeholder": "Menu QSE: ikon kotak di kanan"}


def MENU_TETAP():
    return os.environ.get("QSE_MENU_TETAP", "0") == "1"


def _inline(rows):
    out = []
    for r in rows:
        b = []
        for t, d in r:
            if d.startswith("s:"):
                b.append({"text": t, "copy_text": {"text": d[2:][:256]}})
            else:
                b.append({"text": t, "callback_data": d.encode()[:64].decode(errors="ignore")})
        out.append(b)
    return {"inline_keyboard": out}


def _tanpa_salin(mk):
    """Cadangan kalau Telegram lama menolak tombol salin: buang tombol copy_text."""
    rows = [[b for b in r if "copy_text" not in b] for r in mk.get("inline_keyboard", [])]
    rows = [r for r in rows if r]
    return {"inline_keyboard": rows} if rows else keyboard()


def kirim_menu(teks="🤖 <b>QSE v150 | MENU</b>\nMenu bawah dipasang lagi. Lipat dan buka lewat ikon kotak di kanan kolom ketik. "
                     "Kalau menu hilang, ketik /menu."):
    js = _api("sendMessage", text=teks, parse_mode="HTML", reply_markup=keyboard())
    if js.get("ok"):
        _st({"versi": VERSI})
    return js.get("ok", False)


# QC 105 menu untuk laptop. Telegram Desktop sering tidak menampilkan menu bawah (reply keyboard) di grup, jadi ada dua jalan lain yang
# tampil di semua perangkat: (1) pesan MENU bertombol (inline) yang isinya sama dengan menu bawah, (2) tombol "/" atau "Menu" bawaan
# Telegram di samping kolom ketik, berisi daftar perintah utama (setMyCommands). Menu bawah di HP tidak berubah.
VERSI_INLINE = 2
PERINTAH_TELEGRAM = [          # QC 161: semua fitur utama ada di sini dan di tombol menu, alias tidak diulang
    ("menu", "Buka menu tombol"), ("status", "Posisi, slot, dan hasil kamu"), ("auto", "Entry otomatis Bybit: nyala, profil risiko, live"),
    ("elit", "Sinyal terkuat yang masih valid: LEGEND, IMORTAL, LAPIS 1-3"), ("sinyal4j", "Pindai sinyal 4 jam sekarang"),
    ("sinyal1j", "Pindai sinyal 1 jam"), ("pasar", "Vonis arah semua altcoin detik ini"), ("cek", "Cek koin, contoh: /cek BTC"),
    ("entry", "Catat posisi, tempel blok sinyal"), ("modal", "Modal, leverage, dan saran entry USDT"), ("tp", "Ambil untung sebagian, contoh: /tp SOL 25%"),
    ("sl", "Tutup sebagian di SL, contoh: /sl SOL 50%"), ("tutup", "Tutup posisi, contoh: /tutup SOL"), ("ubah", "Ubah SL, TP, atau entry catatan"),
    ("tambah", "Tambah posisi jalan dalam USDT"), ("alert", "Alarm harga sentuh"), ("tunggu", "Alarm candle tutup"),
    ("berita", "Berita terbaru dan yang viral"), ("himbauan", "Himbauan BTC rawan dump atau pump"), ("otopsi", "Evaluasi rugi dan prompt Fable"),
    ("gurita", "Otak Gurita"), ("lalat", "Lalat Abdul"), ("tidur", "Mode tidur, posisi dijaga otomatis"), ("laporan4j", "Laporan sinyal 4 jam"),
    ("mingguan", "Laporan mingguan"), ("evaluasi", "Evaluasi trade kamu"), ("uji", "Uji mundur"), ("jalur", "Rekap tiap jalur sinyal"),
    ("strategi", "Jalur EMA, RSI, McGinley, SnR, MSB, SMC"), ("ichimoku", "Jalur Ichimoku"), ("ob", "Jalur Order Block"), ("ict", "Jalur ICT"),
    ("pelengkap", "Pelengkap sektor"), ("jagoan", "Daftar koin jagoan"), ("altseason", "Altseason"), ("liar", "Daftar koin liar"),
    ("rencana", "Rencana Sniper S/R"), ("kebelet", "Kebelet Spot"), ("cfd", "CFD harian emas, perak, indeks"), ("arah", "Arah dan pola satu koin"),
    ("pikir", "Tanya otak umum"), ("nyawa", "Nyawa dan proteksi"), ("ujimomentum", "Uji momentum"), ("lab", "Papan lab"),
    ("mode", "Mode sinyal"), ("pindah", "Pindah posisi ke orang lain"), ("hapus", "Hapus catatan salah"), ("milikku", "Catatan milikku"),
    ("diam", "Kesehatan kode"), ("tesgambar", "Tes kirim gambar chart"), ("bantuan", "Daftar semua perintah")]



def inline_utama():
    """Menu utama sebagai tombol di dalam pesan. u:<label> diperlakukan sama dengan menekan tombol menu bawah."""
    return {"inline_keyboard": [[{"text": t, "callback_data": "u:" + t} for t in r] for r in UTAMA]}


def kirim_menu_inline():
    js = _api("sendMessage", parse_mode="HTML", reply_markup=inline_utama(),
              text="🤖 <b>QSE v150 | MENU</b> (untuk laptop dan HP)\nTekan tombol di bawah. Isinya sama dengan menu bawah di HP. "
                   "Sematkan pesan ini supaya gampang dicari, atau ketik /menu kapan saja.")
    if js.get("ok"):
        _st({"versi_inline": VERSI_INLINE})
    return js.get("ok", False)


def pasang_perintah():
    """Daftar perintah di tombol / atau Menu bawaan Telegram (semua perangkat). Aman dipanggil berulang."""
    cm = [{"command": c, "description": d} for c, d in PERINTAH_TELEGRAM]
    ok = False
    for scope in ({"type": "all_group_chats"}, {"type": "default"}):
        ok = bool(_api("setMyCommands", chat_id=None, commands=cm, scope=scope).get("ok")) or ok
    return ok


def pastikan_menu():
    """Dipanggil saat listener mulai: kirim keyboard sekali per versi tata letak."""
    if _st().get("versi") != VERSI:
        kirim_menu()
    try:
        pasang_perintah()
        if _st().get("versi_inline") != VERSI_INLINE:
            kirim_menu_inline()
    except Exception as ex:
        print("[WARN] menu laptop", ex)


# ---------- per orang ----------
def _nama(uid, nama=""):
    if nama:
        return nama
    try:
        import qse_saya as SY
        return str(SY.nama_pengguna(uid))
    except Exception as _ex:
        __import__("config").diam("qse_menu.py:224", _ex)
        return ""


def _posisi(uid, nama=""):
    """Posisi milik uid. Return list item open."""
    import qse_saya as SY
    try:
        if uid is not None:
            SY.pakai(str(uid), nama)
        return list(SY.lihat()["open"].values())
    except Exception as _ex:
        __import__("config").diam("qse_menu.py:235", _ex)
        return []
    finally:
        SY.pakai(None)


def _posisi_rows(uid, nama=""):
    """Satu posisi = dua baris: judul (cek koin) lalu 3 tombol aksi. Tidak terpotong di layar HP."""
    rows = []
    for v in _posisi(uid, nama)[:6]:
        s = v.get("sym", "?"); a = str(v.get("arah", "")).upper(); k = s.replace("USDT", "")
        st = {"MENUNGGU": "⏳ antre", "TERISI": "jalan", "TP1": "✅ TP awal kena"}.get(v.get("status"), v.get("status", ""))
        ent = v.get("entry")
        us = v.get("usdt"); ss = v.get("sisa", 1.0) if v.get("status") != "MENUNGGU" else 1.0
        rows.append([(f"{'🟢' if a.startswith('L') else '🔴'} {k} {a} · {st}" + (f" · {ent:g}" if isinstance(ent, (int, float)) else "")
                      + (f" · {float(us) * float(ss):,.0f} USDT" if us else ""), f"c:/cek {k}")])
        if v.get("status") == "MENUNGGU":
            rows.append([("❌ Batal order", f"y:/batal {k}"), ("✏️ Ubah", f"t:/ubah {k}")])
        else:
            # QC 71: empat pilihan TP. Persen dihitung dari SISA posisi (sama dengan Close By Proportion di Bybit)
            rows.append([("💰 TP 25%", f"c:/tp {k} 25%"), ("💰 TP 50%", f"c:/tp {k} 50%")])
            rows.append([("💰 TP 75%", f"c:/tp {k} 75%"), ("🏆 TP penuh", f"y:/tp {k} 100%")])
            rows.append([("🛡️ SL ke entry", f"c:/modify {k} SL ENTRY"), ("✋ Tutup", f"y:/tutup {k}")])
            rows.append([("🫁 SL napas -0.25R (sesudah TP 20%)", f"c:/slnapas {k}")])          # QC 115
            rows.append([("✏️ Koreksi SL", f"t:/modify {k} {a} SL"), ("✏️ Koreksi modal", f"t:/modify {k} USDT")])          # QC 80, 102
            rows.append([("✏️ Koreksi TP1", f"t:/modify {k} {a} TP1"), ("✏️ Koreksi TP2", f"t:/modify {k} {a} TP2")])          # QC 102
            rows.append([("✏️ Koreksi entry", f"t:/modify {k} {a} ENTRY")])          # QC 104
            rows.append([(f"➕ Tambah / serok {a}", f"t:/tambah {k} {a}"), ("🗑️ Salah catat", f"y:/salah {k} {a}")])          # QC 101
    try:          # QC 197: posisi robot di luar buku catatan (SHORT saat BTC crash) ikut terlihat
        import qse_auto as AU_
        luar = [p for p in (AU_._akun(AU_._baca(), str(uid)).get("posisi") or {}).values() if not p.get("ledger")] if uid else []
    except Exception as ex:
        __import__("config").diam("qse_menu.py:posisi_robot", ex)
        luar = []
    rb_ = [[(f"🤖 {p['sym'].replace('USDT', '')} {p['arah']} · dijaga robot", "c:/auto")] for p in luar[:6]]
    if not rows and rb_:
        rows = rb_
    elif not rows:
        rows.append([("📭 Belum ada posisi. Lihat sinyal", "c:/sinyal4j")])
    else:
        rows.append([("💰 TP semua", "y:/tpall"), ("🛑 Cut semua", "y:/slall")])
        rows += rb_
    rows.append([("🔄 Segarkan", "m:🎯 Kelola Posisi"), ("📊 Status", "c:/status")])
    return rows


def _modal_rows():
    return [[("✏️ Isi / ganti modal", "t:/modal")],
            [("⚙️ 3x", "c:/modal LEV 3"), ("5x", "c:/modal LEV 5"), ("10x", "c:/modal LEV 10"), ("20x", "c:/modal LEV 20")],
            [("💵 $50", "c:/modal ENTRY 50"), ("$100", "c:/modal ENTRY 100"), ("$150", "c:/modal ENTRY 150"), ("$200", "c:/modal ENTRY 200")],
            [("🟨 Ringan $50", "c:/modal RINGAN 50"), ("$75", "c:/modal RINGAN 75"), ("$100", "c:/modal RINGAN 100")],
            [("✍️ Ringan lain", "t:/modal RINGAN"), ("✍️ Entry lain", "t:/modal ENTRY")],
            [("✍️ Leverage lain", "t:/modal LEV"), ("🤖 Entry otomatis", "c:/modal ENTRY 0")],
            [("🎚️ Risiko 0.5%", "c:/modal RISIKO 0.5"), ("1%", "c:/modal RISIKO 1"), ("2%", "c:/modal RISIKO 2")],
            [("📋 Detail slot dan rem", "c:/modal"), ("🔄 Segarkan", "m:💼 Modal")]]


def _modal_teks(uid, nama=""):
    import qse_saya as SY
    import qse_modal as MD
    try:
        if uid is not None:
            SY.pakai(str(uid), nama)
        prof = MD.baris_profil(None)
    except Exception as ex:
        prof = f"Profil tidak terbaca: {ex}"
    finally:
        SY.pakai(None)
    return (f"💼 <b>MODAL · {html.escape(_nama(uid, nama))}</b>\n{prof}\n\n"
            "Leverage dan entry per koin: tekan angka di bawah. Contoh leverage 10 dan entry $150, margin terpakai $15 per koin.\n"
            "🤖 Entry otomatis = besar posisi dihitung dari risiko persen supaya rugi tetap sama.")


def buka_sub(nama, mid=None, uid=None, nm=""):
    nama = LAMA.get(nama, nama)
    if nama == "🎯 Kelola Posisi":
        teks = (f"🎯 <b>KELOLA POSISI · {html.escape(_nama(uid, nm))}</b>\nPosisi milik kamu saja. Tutup dan semua posisi minta konfirmasi.")
        rows = _posisi_rows(uid, nm)
    elif nama == "💼 Modal":
        teks, rows = _modal_teks(uid, nm), _modal_rows()
    elif nama in SUB:
        teks, rows = SUB[nama]
    else:
        return
    pribadi = nama in ("🎯 Kelola Posisi", "💼 Modal")
    if pribadi and uid:
        teks = f"👤 <b>Menu milik {html.escape(_nama(uid, nm))}</b>\n" + teks
    if mid and not (pribadi and not pemilik(mid)):          # menu pribadi tidak menimpa pesan bersama, dikirim sebagai pesan sendiri
        js = _api("editMessageText", message_id=mid, text=teks, parse_mode="HTML", reply_markup=_inline(rows))
        if js.get("ok") or "not modified" in str(js.get("description", "")):
            if pribadi:
                jadwal_bersih([mid], "hapus")          # disegarkan: hitung 60 detik dari awal lagi
            return
    if pribadi and uid:
        _kirim_milik(uid, nm, text=teks, parse_mode="HTML", reply_markup=_inline(rows))
    else:
        _api("sendMessage", text=teks, parse_mode="HTML", reply_markup=_inline(rows))


# ---------- tombol di bawah balasan perintah ----------
_RX_PRE = re.compile(r"<pre>(.*?)</pre>", re.S)
_RX_JUDUL = re.compile(r"^\s*([A-Z0-9]{2,20}USDT)\s+(LONG|SHORT)", re.M)


def baris_salin(teks, maks=8):
    """Tombol 📋 Salin Setup untuk tiap blok <pre> berjudul 'KOINUSDT LONG/SHORT'. Sekali tekan, teks setup tersalin."""
    rows, sudah = [], set()
    for blk in _RX_PRE.findall(teks or ""):
        isi = html.unescape(re.sub(r"<[^>]+>", "", blk)).strip()
        m = _RX_JUDUL.match(isi)
        if not m or isi in sudah:
            continue
        sudah.add(isi)
        rows.append([(f"📋 Salin Setup {m.group(1).replace('USDT', '')} {m.group(2)}", "s:" + isi)])
        if len(rows) >= maks:
            break
    return rows


_RX_AKSI = re.compile(r"(TP SEBAGIAN KENA|PENGINGAT SL|SL KE ENTRY|HARGA MENYENTUH ENTRY)\s+·\s+([A-Z0-9]{2,20})USDT")


def baris_aksi(teks, maks=6):
    """QC 108: tombol 1 klik di bawah pesan posisi. TP 20%, pengingat SL, dan SL ke entry: konfirmasi SL sudah dipindah di Bybit.
    Harga menyentuh entry: pilih sudah tertutup impas atau masih jalan, supaya catatan robot sama dengan Bybit."""
    rows, sudah = [], set()
    for jenis, kd in _RX_AKSI.findall(re.sub(r"<[^>]+>", "", teks or "")):
        if (jenis, kd) in sudah:
            continue
        sudah.add((jenis, kd))
        if jenis == "HARGA MENYENTUH ENTRY":
            rows.append([(f"🛑 {kd}: Sudah Kena SL Entry (Tutup Impas)", f"c:/slkena {kd}")])
            rows.append([(f"▶️ {kd}: Masih Jalan (SL Belum di Entry)", f"c:/sljalan {kd}")])
        else:
            rows.append([(f"✅ {kd}: Sudah Pindah SL di Bybit", f"c:/slok {kd}")])
        if len(rows) >= maks:
            break
    return rows


def tombol_untuk(cmd, args, isi, uid=None, nama=""):
    """Inline keyboard untuk balasan perintah. None = pakai keyboard menu bawah."""
    k = (args[0] if args else "").replace("USDT", "")
    extra = []          # tombol 📋 Salin Setup ditambah otomatis oleh telegram_notify.send per potongan pesan
    if cmd in ("/status", "/milikku", "/punyaku"):
        extra = _posisi_rows(uid, nama)
        if cmd == "/status":
            extra.append([("🤖 Auto Entry", "c:/auto"), ("🩺 Detail robot", "c:/status robot")])
    elif cmd in ("/sinyal4j", "/sinyal4", "/sinyal", "/scan", "/rencana"):
        extra = [[("🔄 Pindai ulang", f"c:{cmd}"), ("📝 Catat entry", "m:📝 Entry")], [("🪰 Pilihan lalat", "c:/lalat"), ("📊 Status", "c:/status")]]
    elif cmd in ("/cek", "/cekdetail", "/arah") and k:
        extra = [[("🔄 Segarkan", f"c:/cek {k}"), ("🧐 Detail", f"c:/cekdetail {k}")], [("🧭 Arah", f"c:/arah {k}"), ("📡 Sinyal 4J", "c:/sinyal4j")]]
    elif cmd in ("/auto", "/otomatis"):          # QC 158b: semua pengaturan auto entry lewat tombol, tanpa ketik
        sub_ = (args[0] if args else "").upper()
        try:          # QC 195: tombol Ya hanya muncul kalau ada yang menunggu konfirmasi
            import qse_auto as AU_
            kf_ = (AU_._akun(AU_._baca(), str(uid)).get("konfirm") or {}) if uid else {}
            tunggu_ = uid is None or time.time() - float(kf_.get("t", 0)) <= 30
        except Exception:
            tunggu_ = True
        ya_ = [[("✅ Ya, konfirmasi", "c:/auto ya")]] if tunggu_ else []
        if sub_ in ("ATUR", "PENGATURAN", "DETAIL", "LEV", "MINGGU", "PANTUL", "VONIS", "COBA", "LIVE"):
            extra = ya_ + [[("🧪 Simulasi", "c:/auto coba"), ("🟢 Live (uang asli)", "c:/auto live")],
                           [("🪂 SHORT crash: nyala", "c:/auto pantul nyala"), ("🪂 SHORT crash: mati", "c:/auto pantul mati")],
                           [("🔻 Vonis baru: nyala", "c:/auto vonis nyala"), ("🔻 Vonis baru: mati", "c:/auto vonis mati")],
                           [("🗓 LONG Minggu: tahan", "c:/auto minggu tahan"), ("🗓 LONG Minggu: ambil", "c:/auto minggu ambil")],
                           [("⚙️ Lev 5x", "c:/auto lev 5"), ("⚙️ Lev 10x", "c:/auto lev 10"), ("⚙️ Lev 20x", "c:/auto lev 20")],
                           [("⬅️ Kembali", "c:/auto")]]
        else:
            extra = ya_ + [[("🔄 Segarkan", "c:/auto"), ("🔍 Kenapa belum entry", "c:/auto kenapa")],
                           [("🛡 Pro Aman", "c:/auto risiko proaman"), ("⚖️ Pro Sedang", "c:/auto risiko prosedang"), ("🚀 Max Pro", "c:/auto risiko maxpro")],
                           [("▶️ Nyalakan", "c:/auto on"), ("⏸ Pause", "c:/auto pause"), ("⏹ Stop", "c:/auto stop")],
                           [("📜 Riwayat", "c:/auto riwayat 10"), ("⚙️ Pengaturan", "c:/auto atur")]]
    elif cmd in ("/x", "/sharex"):          # QC 179 Share X lewat tombol
        extra = [[("❓ Tanya dulu", "c:/x tanya"), ("⚡ Otomatis", "c:/x otomatis"), ("⏹ Mati", "c:/x mati")],
                 [("🧪 Simulasi", "c:/x simulasi"), ("🟢 Live (posting asli)", "y:/x live")],
                 [("⏸ Pause darurat", "c:/x pause"), ("▶️ Lanjut", "c:/x lanjut")],
                 [("🔌 Cek koneksi", "c:/x cek"), ("📜 Antrean", "c:/x antre"), ("🔄 Segarkan", "c:/x")],
                 [("🎯 Hasil TP dan SL", "c:/x hasil")]]
    elif cmd == "/modal":
        extra = _modal_rows()
    elif cmd in ("/berita", "/kabar", "/viral", "/news"):
        extra = [[("🔄 Segarkan", "c:/berita"), ("📰 Uji berita ke trade", "c:/beritauji")]]
    elif cmd == "/lalat":
        extra = [[("🔄 Segarkan", "c:/lalat"), ("🧬 Sinapsis lengkap", "c:/lalat SINAPSIS")], [("🍽️ Paksa cari makan", "c:/lalat BURU")],
                 [("⚡ Refleks masuk", "y:/lalat REFLEKS MASUK"), ("⚡ Refleks keluar", "y:/lalat REFLEKS KELUAR")],
                 [("🍽️ Lapar bertingkat nyala/mati", "y:/lalat LAPAR")]]
    elif cmd == "/entry" and "ARAH BERLAWANAN" in (isi or ""):          # QC 101 salah tekan arah: tawarkan tambah posisi lama
        import re
        g = re.search(r"punya <b>([A-Z0-9]+)USDT (LONG|SHORT)</b>", isi)
        if g:
            kd, lama = g.group(1), g.group(2)
            baru = "SHORT" if lama == "LONG" else "LONG"
            extra = [[(f"➕ Tambah {lama} (serok)", f"t:/tambah {kd} {lama}")],
                     [(f"{'🟢' if baru == 'LONG' else '🔴'} Tetap catat {baru} baru", f"y:/entry {kd} {baru} MARKET PAKSA")],
                     [("🎯 Kelola Posisi", "m:🎯 Kelola Posisi")]]
    elif cmd == "/entry" and "TERCATAT" in (isi or ""):
        import re
        g = re.search(r"([A-Z0-9]+)USDT (LONG|SHORT)", isi)
        try:
            import qse_modal as MD
            p = MD.profil(uid) or {}
        except Exception:
            p = {}
        if g:
            kd, ar = g.group(1), g.group(2)
            u1, u2 = int(p.get("entry") or 150), int(p.get("ringan") or 100)
            extra = [[(f"🟦 Utama {u1} USDT", f"c:/ubah {kd} {ar} USDT {u1}"), (f"🟨 Ringan {u2} USDT", f"c:/ubah {kd} {ar} USDT {u2}")],
                     [("✍️ Isi USDT sendiri", f"t:/ubah {kd} {ar} USDT"), ("⚙️ Leverage", f"t:/ubah {kd} {ar} LEV")],
                     [("🎯 Kelola Posisi", "m:🎯 Kelola Posisi"), ("📊 Status", "c:/status")]]
    elif cmd in ("/tp", "/tutup", "/modify", "/modif", "/sl", "/batal", "/entry", "/ubah", "/serok", "/tpall", "/slall"):
        extra = [[("🎯 Kelola Posisi", "m:🎯 Kelola Posisi"), ("📊 Status", "c:/status")]]
    return _inline(extra) if extra else None


# ---------- terjemah pesan dan tombol ----------
def _cmd(teks):
    p = teks.split()
    return p[0].lower(), p[1:]


def dari_pesan(txt, uid, nama=""):
    """Teks biasa dari grup -> (perintah, argumen) atau None. Tombol tetap, atau jawaban atas permintaan ketik."""
    txt = (txt or "").strip()
    txt = LAMA.get(txt, txt)
    if txt in LABEL:
        _st({"tunggu": {k: v for k, v in _st().get("tunggu", {}).items() if k != str(uid)}})
        if LABEL[txt]:
            return _cmd(LABEL[txt])
        buka_sub(txt, uid=uid, nm=nama)
        return None
    tg = _st().get("tunggu", {}).get(str(uid))
    if tg and time.time() - tg["t"] < 600 and txt and not txt.startswith("/"):
        d = _st(); d["tunggu"].pop(str(uid), None); _st(d)
        c, a = _cmd(tg["cmd"])
        return c, a + txt.split()
    return None


# ---------- v172 QC 70: tombol milik masing-masing orang ----------
# Pesan balasan perintah dan menu pribadi dicatat pemiliknya. Tombol di pesan itu hanya bisa ditekan pemiliknya.
# Kartu siaran robot (sinyal, refleks lalat, laporan) tidak punya pemilik: siapa pun boleh menekan, hasilnya untuk yang menekan.
def catat_pemilik(ids, uid, nama=""):
    ids = [str(i) for i in (ids or []) if i]
    if not ids or not uid:
        return
    d = _st(); pm = d.setdefault("pemilik", {})
    now = time.time()
    for i in ids:
        pm[i] = [str(uid), nama or "", now]
    d["pemilik"] = {k: v for k, v in pm.items() if now - v[2] < 3 * 86400}
    _st(d)


# ---------- v173 QC 71: pesan menu pribadi dibersihkan otomatis supaya grup tidak penuh tombol orang lain ----------
# Telegram tidak bisa menampilkan pesan grup hanya untuk satu orang. Jadi: menu tombol pribadi (Kelola Posisi, Modal, konfirmasi)
# DIHAPUS setelah BERSIH_DETIK, dan balasan perintah pribadi (status, tp, entry) DILEPAS tombolnya (teks laporan tetap).
BERSIH_DETIK = int(os.environ.get("QSE_MENU_HAPUS", "180") or 0)          # QC 80: 60 -> 180 detik, tombol TP sering hilang sebelum ditekan


def jadwal_bersih(ids, mode="hapus", detik=None):
    """mode 'hapus' = hapus pesan, 'tombol' = lepas tombol saja."""
    ids = [str(i) for i in (ids or []) if i]
    dt = BERSIH_DETIK if detik is None else detik
    if not ids or dt <= 0:
        return
    d = _st(); b = d.setdefault("bersih", {})
    for i in ids:
        b[i] = [time.time() + dt, mode]
    _st(d)


def sapu(now=None):
    """Dipanggil pekerja tiap 5 detik. Return jumlah pesan yang dibersihkan."""
    now = now or time.time()
    b = _st().get("bersih") or {}
    due = [(i, v) for i, v in b.items() if v[0] <= now]
    if not due:
        return 0
    for i, v in due:
        try:
            if v[1] == "hapus":
                _api("deleteMessage", message_id=int(i))
            else:
                _api("editMessageReplyMarkup", message_id=int(i), reply_markup=json.dumps({"inline_keyboard": []}))
        except Exception as ex:
            print("[WARN] sapu menu", ex)
    d = _st(); bb = d.get("bersih") or {}
    for i, _ in due:
        bb.pop(i, None)
    d["bersih"] = bb
    _st(d)
    return len(due)


def pemilik(mid):
    v = (_st().get("pemilik") or {}).get(str(mid))
    return (v[0], v[1]) if v else None


def _kirim_milik(uid, nm, **data):
    """sendMessage lalu catat pemilik pesan."""
    js = _api("sendMessage", **data)
    try:
        catat_pemilik([(js.get("result") or {}).get("message_id")], uid, nm)
        jadwal_bersih([(js.get("result") or {}).get("message_id")], "hapus")
    except Exception as _ex:
        __import__("config").diam("qse_menu.py:502", _ex)
    return js


def dari_tombol(cq):
    """callback_query -> (perintah, argumen) atau None. Jawab tombol supaya jam pasir di Telegram hilang."""
    data = cq.get("data") or ""
    fr = cq.get("from") or {}
    uid = str(fr.get("id", ""))
    nm = " ".join(x for x in (fr.get("first_name"), fr.get("last_name")) if x) or fr.get("username") or ""
    mid = (cq.get("message") or {}).get("message_id")
    own = pemilik(mid) if mid else None
    if own and own[0] != uid:
        _api("answerCallbackQuery", callback_query_id=cq.get("id"), chat_id=None, show_alert=True,
             text=f"Ini menu milik {own[1] or 'orang lain'}. Buka menu kamu sendiri dari tombol bawah.")
        return None
    _api("answerCallbackQuery", callback_query_id=cq.get("id"), chat_id=None)
    jenis, isi = data[:1], data[2:]
    if jenis == "c":
        if mid and isi.split(" ")[0] in ("/tutup", "/tp", "/sl", "/batal", "/tpall", "/slall") and "Yakin" in str((cq.get("message") or {}).get("text", "")):
            _api("deleteMessage", message_id=mid)          # hapus pesan konfirmasi, status dikirim ulang oleh perintah
        return _cmd(isi)
    if jenis == "u":          # QC 105 tombol menu utama di dalam pesan (laptop)
        isi = LAMA.get(isi, isi)
        if isi not in LABEL:
            return None
        if LABEL[isi]:
            return _cmd(LABEL[isi])
        buka_sub(isi, uid=uid, nm=nm)
        return None
    if jenis == "m":
        buka_sub(isi, mid, uid, nm)
        return None
    if jenis == "t":
        cmd, petunjuk = isi, TANYA.get(isi, "Ketik isinya")
        if isi.startswith("/modify ") and isi.endswith(" ENTRY"):          # QC 104 koreksi harga entry
            petunjuk = "ketik harga entry yang benar sesuai Avg Entry di Bybit, contoh: 68.87"
        if isi.startswith("/modify ") and isi.split()[-1] in ("SL", "TP1", "TP2"):          # QC 102 koreksi level
            lv = isi.split()[-1]
            petunjuk = f"ketik harga {lv} baru sesuai yang terpasang di Bybit, contoh: 72.5" + (". Ketik ENTRY untuk SL ke harga entry" if lv == "SL" else "")
        if isi.startswith("/tambah "):          # QC 101 tambah posisi jalan
            petunjuk = "ketik USDT tambahan yang baru kamu masukkan di Bybit, contoh: 100. Kalau harganya beda, ketik 100 68.95"
        if isi.startswith("/modify ") and isi.endswith(" USDT"):          # QC 80 koreksi modal
            petunjuk = "ketik nilai posisi yang masih jalan di Bybit dalam USDT, contoh: 398"
        d = _st(); d.setdefault("tunggu", {})[uid] = {"cmd": cmd, "t": time.time()}; _st(d)
        # tanpa force_reply: force_reply menyembunyikan keyboard menu bawah
        _api("sendMessage", text=f"✍️ <b>{html.escape(nm)}</b>, {petunjuk}\nCukup ketik biasa lalu kirim (berlaku 10 menit). "
                                 f"Hanya ketikan {html.escape(nm)} yang dipakai.",
             parse_mode="HTML", **({"reply_markup": keyboard()} if MENU_TETAP() else {}))
        return None
    if jenis == "y":
        _kirim_milik(uid, nm, text=f"👤 <b>{html.escape(nm)}</b>, yakin jalankan <b>{html.escape(isi.replace('/', '').upper())}</b> di harga sekarang?",
                     parse_mode="HTML", reply_markup=_inline([[("✅ Ya, jalankan", f"c:{isi}"), ("❌ Batal", "x:")]]))
        return None
    if jenis == "x" and mid:
        _api("deleteMessage", message_id=mid)
    return None
