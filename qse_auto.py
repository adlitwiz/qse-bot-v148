"""QSE v150 QC 158 - 🤖 ENTRY OTOMATIS BYBIT (permintaan user 30 Nov 2026). Robot lama tidak diubah: sinyal tetap dikirim seperti biasa.
Tambahan: kartu 💎 LAPIS 1, 🔷 LAPIS 2, 🟢 LAPIS 3 (sinyal teruji) bisa langsung di-entry di akun Bybit pemiliknya.

Riset dasar (riset/upgrade/run_v287_batas_auto.py, saldo 150 USDT, biaya 0.15% ikut, keluar QC 127):
  dipakai  : risiko per lapis 2% / 1% / 0.5% (lot kartu x 1%), maks 6 posisi, satu koin satu posisi.
  ditolak  : risiko 1% rata (uji 914 jadi 608 USDT), maks 3 posisi (914 jadi 439), jeda sesudah 3 atau 5 rugi beruntun (turun),
             batas rugi harian 3% (uji turun). Batas rugi harian 8% dan rem drawdown 25% tidak pernah aktif di sejarah, jadi dipasang
             hanya sebagai PENGAMAN BENCANA (bug, berita besar), bukan aturan untung.
  slippage : tiap 0.05% slippage tambahan per sisi menurunkan saldo uji 914 jadi 636. Jadi entry memakai order LIMIT IOC dengan batas
             harga 0.15% dari harga sekarang (tidak pernah mengejar harga), bukan MARKET bebas.
Keluar posisi memakai aturan robot yang sudah teruji (qse_saya.pantau: TP 20% di +0.5R, SL napas -0.25R, SL ke entry di +1R, SL berjalan
jalur, jam ke-12, batas 30 jam). Modul ini hanya MENYALIN keputusan catatan robot ke Bybit tiap menit: SL hanya digeser ke arah aman,
sisa posisi di Bybit mengikuti sisa di catatan, posisi ditutup di Bybit saat catatan menutupnya.

Keamanan:
  * Kunci API hanya dari file .env di VPS: BYBIT_KEY_<uid> dan BYBIT_SECRET_<uid> (uid Telegram pemilik). Tidak pernah ditulis ke log atau Telegram.
  * Default MODE SIMULASI (tanpa order). Order sungguhan hanya sesudah pemilik mengetik /auto live lalu /auto ya.
  * SL dipasang di Bybit bersama order entry. Kalau SL gagal dipasang: posisi langsung ditutup dan dilaporkan.
  * Hanya pemilik akun yang bisa mengatur akunnya sendiri lewat /auto.
Perintah: /auto (status), /auto modal 100, /auto lev 10, /auto on, /auto pause, /auto stop, /auto live, /auto coba, /auto riwayat 10, /auto ya.
"""
import fcntl
import hashlib
import hmac
import json
import math
import os
import threading
import time
import urllib.parse

import requests

STATE_DIR = os.environ.get("QSE_STATE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "state"))
PATH = os.path.join(STATE_DIR, "auto.json")
URL = os.environ.get("BYBIT_URL", "https://api.bybit.com")

# ---------- batas keras (pengaman, bukan perintah) ----------
BATAS = dict(
    risiko_per_lot=1.0,       # % modal per 1x lot kartu: LAPIS 1 lot 2x = 2%, LAPIS 2 1x = 1%, LAPIS 3 0.5x = 0.5% (run_v287)
    risiko_maks=3.0,          # % modal maksimum satu posisi walau lot kartu lebih besar (andalan, wangi, breakout)
    maks_posisi=6,            # run_v267/v287: 6 slot lebih baik dari 3
    iq_maks=9.0,
    susul_kali=0.5,
    btc30_lawan=15.0,         # QC 174 (run_v339/v340): sinyal yang melawan gerak BTC 30 hari lebih dari 15% tidak di-entry
    slot_telat=2,             # QC 171: slot khusus TELAT PULLBACK (run_v323)
    slot_trend=5,             # QC 182 (run_v357): slot khusus TEMBUS TRENDLINE 4J (QC 180: 3), hanya profil yang diuji (ALPHARD + LOW)
    trend_risiko=1.0,         # QC 180: risiko % per trade TEMBUS TRENDLINE (pilihan uji: 1% slot 3)
    pantul_risiko=1.0,        # QC 193: risiko % per trade PANTULAN CRASH
    pantul_maks=3,            # QC 193: jumlah posisi PANTULAN CRASH sekaligus
    telat_maks=2.0,           # QC 171: risiko maksimum TELAT PULLBACK (diuji 2%)           # QC 169: pengali risiko entry susulan (sinyal PANTAU yang berubah jadi LAPIS di daftar per jam)              # QC 166: risiko maksimum satu posisi setelah pengali OTAK IQ x1.5
    slot_atas=2,              # QC 161 run_v297: +2 slot khusus 👑 LEGEND dan 🏎 IMORTAL saat 6 slot penuh (12 bulan 583 jadi 636, DD 29% jadi 31%)
    rugi_harian=8.0,          # % ekuitas awal hari (WIB). Pengaman bencana: tidak membuka posisi baru sampai besok. QC 177: per profil
                              # (PROFIL "harian"), karena 8% terpicu satu SL ALPHARD 20% dan memotong HIGH (12 bln 762 ke 596).
    rem_dd=70.0,              # QC 177 (run_v345/v346): % drawdown dari puncak: risiko separuh. 25% dulu ternyata aktif di profil besar dan
                              # memotong saldo (ALPHARD+LOW 12 bln 1.199 ke 579, uji 70.836 ke 24.165). 70% tidak pernah aktif di sejarah.
    order_per_jam=6,
    jeda_koin_jam=4,          # koin yang sama tidak dibuka lagi dalam 4 jam
    slip_maks=0.15,           # % batas harga order LIMIT IOC dari harga sekarang
    lev_maks_mutlak=25,       # /auto lev tidak bisa di atas ini
    saldo_kecil=67.0,         # QC 196: di bawah ini ukuran order boleh dinaikkan ke minimal Bybit (profil naik_min)
    umur_sinyal_menit=30,     # kartu lebih tua dari ini tidak di-entry
)
LOG_MAKS = 300
# QC 158c profil risiko (riset/upgrade/run_v288_profil_risiko.py, saldo dari 150 USDT, uji / 12 bulan / 6 bulan, DD maks):
#   AMAN    1% / 0.5% / 0.25%  : 412 / 231 / 192, DD 13%
#   SEDANG  2% / 1% / 0.5%     : 914 / 325 / 232, DD 24%   (bawaan)
#   AGRESIF 4% / 1% / 0.5%     : 2008 / 521 / 317, DD 39%  (risiko besar hanya di LAPIS 1 = sinyal paling bagus)
#   pembanding 3%/1.5%/0.75% : 1715 / 424 / 267, DD 34%, dan 4%/2%/1%: 2810 / 522 / 295, DD 44%. Menaikkan semua lapis rata
#   menambah DD lebih cepat dari tambahan saldo, jadi AGRESIF hanya menaikkan LAPIS 1.
# QC 159 👑 LEGEND (run_v294): risiko LEGEND per profil 3% / 6% / 8%. HIGH + LEGEND 8%: 12 bulan 521 jadi 825, 6 bulan 317 jadi 472, DD 39% jadi 40%.
# QC 160 🏎 IMORTAL LAMBO (run_v296): di profil lain risiko IMORTAL 1.5% / 3% / 6%. MEDIUM + IMORTAL 3%: 12 bulan +13.4%/bln (dulu 11.5%).
# Profil IMORTAL: HANYA entry kartu IMORTAL, risiko 4%: 12 bulan +10.6%/bln, DD 22%, bulan terburuk -9.7%, 2025 +15.1%/bln, 2026 +11.9%/bln.
PROFIL = {"AMAN": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 3.0, "imortal": 1.5, "maks": 1.5, "nama": "🛡 AMAN (low risk)"},
          "SEDANG": {1: 2.0, 2: 1.0, 3: 0.5, "legend": 6.0, "imortal": 3.0, "maks": 3.0, "nama": "⚖️ SEDANG (medium risk)"},
          "AGRESIF": {1: 4.0, 2: 1.0, 3: 0.5, "legend": 8.0, "imortal": 6.0, "maks": 5.0, "nama": "🔥 AGRESIF (high risk di sinyal terbaik)"},
          "IMORTAL": {1: 0.0, 2: 0.0, 3: 0.0, "legend": 4.0, "imortal": 4.0, "maks": 4.0, "hanya_imortal": True,
                      "nama": "🏎 IMORTAL LAMBO (hanya sinyal paling stabil)"},
          # QC 173 🚐 ALPHARD (run_v330, permintaan user): maks 2 posisi besar, hanya 👑 LEGEND dan 🏎 IMORTAL, risiko 20% saldo per posisi.
          # Dari 150: latih 1,19 M / uji 40.801 / 12 bln 810 / 6 bln 528, DD 46/63/61/45%, bulan terburuk -45%.
          # HIGH: 350 jt / 13.303 / 627 / 395, DD 34/64/64/44%. Digabung dengan HIGH: uji DD 77-100% (bangkrut di 20%), jadi profil terpisah.
          "ALPHARD": {1: 0.0, 2: 0.0, 3: 0.0, "legend": 20.0, "imortal": 20.0, "maks": 20.0, "hanya_atas": True, "posisi": 2,
                      "nama": "🚐 ALPHARD (2 posisi besar, hanya LEGEND dan IMORTAL)"},
          # QC 175 🚐 ALPHARD + LOW (run_v342/v343, pilihan user): LEGEND/IMORTAL 20% di 2 slot besar sendiri, LAPIS 1/2/3 risiko LOW
          # (1 / 0.5 / 0.25%) di 6 slot biasa sendiri. Tanpa IQ dan tanpa TELAT seperti diuji. Frekuensi sama HIGH (~10 trade/minggu).
          # Dari 150: latih 12,8 M / uji 48.647 / 12 bln 895 / 6 bln 485, DD 44/63/48/48%. HIGH: 393 jt / 15.705 / 740 / 435, DD 34/59/59/41%.
          # QC 176 (run_v344): + OTAK IQ di LAPIS biasa + TELAT PULLBACK 2% (2 slot sendiri). 12 bln 895 ke 1.199, uji 48.647 ke 70.836,
          # 6 bln 485 ke 522, latih 12,8 M ke 21,1 M, DD 44/63/48/48 ke 44/63/46/46. IQ di slot besar gagal (uji turun ke 40.058).
          # QC 180 (run_v349/v350): + 📐 TEMBUS TRENDLINE 4J 1%, 3 slot sendiri, keluar aturan v150. 12 bln 1.199 ke 1.511, uji 70.836 ke 89.616,
          # 6 bln 522 ke 640, latih 21,1 M ke 21,6 M, DD 44/63/46/46 ke 44/64/47/47. Hari ada entry (12 bln) 54% ke 63%.
          # WHIP-FADE (6 bln turun), SEKTOR 4J (latih rugi), IQ per jalur (AUC 0.45-0.55) GAGAL, tidak dipasang.
          # QC 181 (run_v355/v356): slot biasa 6 ke 8 dan SHORT istirahat saat BTC 30 hari < -15% (crash; SHORT LAPIS historis PF 0.66-0.82,
          # PANTAU SHORT 0.24-0.84). 12 bln 1.511 ke 1.671, uji 89.616 ke 104.043, 6 bln 640 ke 665, latih 21,6 M ke 27,4 M, DD +0-1 poin.
          # QC 182 (run_v357/v357b): slot biasa 12, slot TREND 5, slot TELAT 3 (pilihan latih di antara yang lolos; slot tak terbatas
          # tidak dipakai karena margin live terbatas). 12 bln 1.671 ke 1.813, uji 104.043 ke 115.309, 6 bln 665 ke 750, latih 27,4 M ke
          # 59,2 M, trade 12 bln 699 ke 757, DD 44/65/47/47 ke 44/65/43/43.
          # QC 183 (run_v359): slot TELAT 3 ke 5. 12 bln 1.813 ke 1.974, uji 115.309 ke 125.852, latih 59,2 M ke 62,7 M, 6 bln tetap 750,
          # DD tetap. Gagal: slot besar 3-4 (DD 12 bln 59-69%), slot biasa 16-20 (6 bln turun), TREND 7 (tidak berubah).
          "ALPHARD_LOW": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 20.0, "imortal": 20.0, "maks": 1.5, "slot_besar": 2, "slot_biasa": 12, "slot_telat": 5, "crash_short": True,
                          "iq_besar_mati": True, "telat_risiko": 2.0, "trend": True, "nama": "🚐 ALPHARD + LOW (sinyal besar 20%, LAPIS biasa risiko kecil)"},
          # QC 184 🚀 ALPHARD MAX (run_v360, pilihan user): sama dengan ALPHARD + LOW tapi TANPA batas slot, entry terus sampai margin habis,
          # leverage 20x. Uji dengan model margin (margin = nilai posisi / 20, total <= saldo), dari 150, dibanding ALPHARD + LOW di 20x:
          # 12 bln 2.084 lawan 1.962, 6 bln 1.303 lawan 731, uji 244.671 lawan 63.863, latih 386 M lawan 40 M. Trade 12 bln 790 lawan 751.
          # DD 48/68/59/46 lawan 44/71/43/43. TIDAK lolos aturan (DD 12 bln +16 poin), dipasang sebagai profil pilihan atas permintaan user.
          "ALPHARD_MAX": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 20.0, "imortal": 20.0, "maks": 1.5, "slot_besar": 999, "slot_biasa": 999, "slot_telat": 999,
                          "slot_trend": 999, "max_margin": True, "lev_paksa": 20, "crash_short": True, "iq_besar_mati": True, "telat_risiko": 2.0,
                          "trend": True, "nama": "🚀 ALPHARD MAX (tanpa batas slot, entry sampai margin habis, 20x)"},
          # QC 186 🧠 ALPHARD + LOW IQ (run_v374-v376, pilihan user): sama dengan ALPHARD + LOW, tapi LEGEND/IMORTAL turun ke 10% kalau OTAK IQ
          # menilai RENDAH (tidak pernah dinaikkan). Bedah v371: tahun buruk Nov25-Okt26 = LEGEND/IMORTAL menang 27% (tahun lain 48-56%).
          # Dari 150 (data bangun ulang 192 koin): tahun seperti 2026 168 ke 222, seperti 2025 2.384 ke 1.930 (DD 47 ke 40%),
          # jalan terus Jan25 1.394 ke 1.527 (DD 71 ke 66%). Dari 1.000: 2026 1.067 ke 1.507, 2025 17.077 ke 12.688, Jan25 9.301 ke 9.126 (DD 74 ke 65%).
          # Varian 15% tanggung (Jan25 1.300). TIDAK lolos aturan 4 periode (latih turun), dipasang sebagai profil pilihan atas permintaan user.
          "ALPHARD_IQ": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 20.0, "imortal": 20.0, "maks": 1.5, "slot_besar": 2, "slot_biasa": 12, "slot_telat": 5, "crash_short": True,
                         "iq_besar_mati": False, "iq_besar_rem": 0.5, "telat_risiko": 2.0, "trend": True,
                         "nama": "🧠 ALPHARD + LOW IQ (sinyal besar 20%, turun ke 10% kalau OTAK IQ menilai lemah)"},
          # QC 187 🚀🧠 ALPHARD MAX IQ (run_v380, permintaan user): ALPHARD MAX, tapi LEGEND/IMORTAL turun ke 5% kalau OTAK IQ RENDAH.
          # Dari 150 lawan MAX: tahun buruk Th4 119 ke 200 (DD 76 ke 71%), 12 bln 87 ke 141, tahun bagus Th3 27.558 ke 27.551 (DD 48 ke 37%),
          # Th2 131.664 ke 127.013, mulai Jan25 3.773 ke 4.425 (DD 77 ke 68%), 6 bln 186 ke 175, Th1 212.602 ke 142.437.
          # Rem 10% lebih lemah di tahun buruk (Th4 159). TIDAK lolos aturan 4 periode (Th1 dan 6 bln turun), profil pilihan user.
          "ALPHARD_MAX_IQ": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 20.0, "imortal": 20.0, "maks": 1.5, "slot_besar": 999, "slot_biasa": 999, "slot_telat": 999,
                             "slot_trend": 999, "max_margin": True, "lev_paksa": 20, "crash_short": True, "iq_besar_mati": False, "iq_besar_rem": 0.25,
                             "telat_risiko": 2.0, "trend": True, "nama": "🚀🧠 ALPHARD MAX IQ (tanpa batas slot, 20x, sinyal besar turun ke 5% kalau IQ lemah)"},
          # QC 188 🛡🚀 MAX AMAN (run_v380/v382, pilihan user): ALPHARD MAX IQ (rem IQ 5%) tapi LEGEND/IMORTAL maksimal 2 posisi.
          # Dari 150, 1 Des 2025 - 9 Des 2026: 251 (+67%) lawan ALPHARD + LOW IQ 197, MAX IQ 140, MAX 86, ALPHARD + LOW 133, DD 55%.
          # Modal 1.000: 1.680 (+68%). Th4 344 (LOW IQ 271), Th3 tahun bagus 5.185 (LOW IQ 5.278, MAX IQ 27.551), Jan25 1.905 (LOW IQ 1.527).
          # QC 189 (run_v386-v388, pilihan user): IMORTAL di MAX AMAN turun 20% ke 10% (LEGEND tetap 20%). IMORTAL selalu lebih lemah
          # dari LEGEND (rata R live: latih 0,87 lawan 1,57, 2025 0,66 lawan 1,14, tahun buruk 0,53 lawan 0,84). Modal 100, mesin keluar live:
          # tahun buruk Des25-Des26 192 jadi 272 (DD 56% jadi 46%), Des24-Des25 1.586 jadi 2.147 (DD 36% jadi 25%), Jan25-skrg 1.551 jadi 3.064
          # (DD 65% jadi 54%), 6 bln 124 jadi 186. Latih turun (67.770 jadi 18.406, 48.488 jadi 11.446, DD sama atau lebih kecil).
          "ALPHARD_MAX_AMAN": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 20.0, "imortal": 10.0, "maks": 1.5, "slot_besar": 2, "slot_biasa": 999, "slot_telat": 999,
                               "slot_trend": 999, "max_margin": True, "lev_paksa": 20, "crash_short": True, "iq_besar_mati": False, "iq_besar_rem": 0.25,
                               "telat_risiko": 2.0, "trend": True, "nama": "🛡🚀 MAX AMAN (MAX, 2 posisi besar, LEGEND 20% IMORTAL 10%, turun 4x kalau IQ lemah)"},
          # QC 190 🚀💎 MAX PRO (riset_qc190, pilihan user 22 Des 2026): LEGEND datang bergerombol, yang pertama paling lemah (uji +0,32R) dan yang
          # ke-9 ke atas paling kuat (+1,79R). Batas 2 posisi menghabiskan slot di yang lemah. Jadi: tanpa batas posisi besar, LEGEND 10%,
          # IMORTAL 5%, total risiko awal semua posisi terbuka maks 40% modal (tanpa ini pernah menumpuk 89%), 20 order per jam.
          # Modal 100, batas order live ikut dihitung, lawan MAX AMAN (6 order per jam): Jan25-skrg 5.864 DD 38% lawan 1.776 DD 64%,
          # 12 bln 320 DD 38% lawan 177 DD 55%, 6 bln 244 DD 33% lawan 164 DD 44%, Th3 4.756 DD 18% lawan 3.783 DD 29%.
          # Latih: Th1 12.051 lawan 14.049, Th2 5.092 lawan 11.275 (saldo turun, DD 13/16% lawan 22/27%).
          "ALPHARD_MAX_PRO": {1: 1.0, 2: 0.5, 3: 0.25, "legend": 10.0, "imortal": 5.0, "maks": 1.5, "slot_besar": 999, "slot_biasa": 999, "slot_telat": 999,
                              "slot_trend": 999, "max_margin": True, "lev_paksa": 20, "crash_short": True, "iq_besar_mati": False, "iq_besar_rem": 0.25,
                              "telat_risiko": 2.0, "trend": True, "risiko_total": 40.0, "order_jam": 20,
                              # QC 191 (tunggal395/tunggal2): LEGEND/IMORTAL LONG yang sudah +1R (TP 20% kena, SL di entry) ditambah 0.5x lot awal.
                              # Jan25-skrg 5.864 jadi 9.613 (DD 38 jadi 41%), Th3 4.756 jadi 9.906 (18%), Th1 12.051 jadi 18.475 (13%), Th2 5.092
                              # jadi 7.710 (16%), 12 bln 320 jadi 334 (DD 38 jadi 40%), 6 bln 244 jadi 260 (33 jadi 38%). Mulai 14 bulan berbeda
                              # jalan 12 bulan: saldo lebih besar di 14 dari 14, median 912 jadi 1.263. Lot 1x ditolak (DD 44%).
                              "tambah_lot": 0.5,
                              # QC 193 (riset_qc193): tambah lot juga di LAPIS dan TELAT (R saat ditambah, x lot awal), plus SHORT PANTULAN CRASH 1% maks 3
                              # posisi. Modal 100, funding dihitung: 12 bln 311 jadi 423 (DD 41 tetap), Jan25-skrg 8.799 jadi 11.168 (42 jadi 41%),
                              # 6 bln 253 jadi 257 (38%), Th1 17.749 jadi 25.288, Th2 7.235 jadi 9.868 (17 jadi 19%), Th3 9.433 jadi 9.059 (18 jadi 22%).
                              "tambah_lain": {("LAPIS", "LONG"): (1.0, 1.0), ("LAPIS", "SHORT"): (2.0, 0.5), ("TELAT", "LONG"): (1.0, 0.5), ("TELAT", "SHORT"): (1.0, 0.5)},
                              "pantul": True,
                              # QC 196 (riset_qc196): SHORT kartu PANTAU (skor < 70) searah vonis SHORT yang baru <= 12 jam, 0,25%, diganti kalau sinyal kelas
                              # atas datang di koin yang sama. Hari BTC rawan naik (qse_pagi.arah_hari) dilewati. Modal 100: 12 bln 433 jadi 454 (DD 41),
                              # Jan25+ 8.606 jadi 13.048 (41), 2021 140 jadi 162 (35), 6 bln 253 jadi 249 (40), trade 12 bln 695 jadi 1.029, 21 dari 22 bulan mulai.
                              # naik_min: akun < 67 USDT, ukuran di bawah minimal order dinaikkan ke minimal, risiko maks 3x rencana. Modal 33 dengan
                              # keduanya: 12 bln 363 jadi 501% (DD 43), 2021 110 jadi 209%, 6 bln 377 jadi 255%, 22 dari 22 bulan mulai.
                              "vonis_risiko": 0.25, "naik_min": 3.0,
                              "nama": "🚀💎 MAX PRO (tanpa batas posisi, LEGEND 10% IMORTAL 5%, total risiko maks 40%, tambah lot saat untung, SHORT pantulan crash)"}}



def _pro(k, nama):
    """QC 195: aturan MAX PRO persis sama, semua risiko dikali k."""
    m = PROFIL["ALPHARD_MAX_PRO"]
    x = lambda v: round(v * k, 3)
    return {**m, 1: x(m[1]), 2: x(m[2]), 3: x(m[3]), "legend": x(m["legend"]), "imortal": x(m["imortal"]), "maks": x(m["maks"]),
            "telat_risiko": x(m["telat_risiko"]), "trend_risiko": x(BATAS["trend_risiko"]), "pantul_risiko": x(BATAS["pantul_risiko"]),
            "vonis_risiko": x(m["vonis_risiko"]), "risiko_total": x(m["risiko_total"]), "nama": nama}


# QC 195 (riset_qc195, permintaan user: cukup 3 profil terbaik). 11 profil lama dan MAX PRO skala 0,25-1,5 diuji di data yang sama, modal 100, order minimal
# 5 USDT, fee dan funding dihitung. Saldo/DD 12 bln | sejak Jan25 | 2021: MAX PRO 433/41 8.823/40 141/36, x0,5 254/21 1.580/22 111/22,
# x0,33 222/18 743/15 107/17. Lama: AMAN 181/30 635/28 116/11, SEDANG 205/51 1.494/49 136/18, AGRESIF 152/70 1.550/66 163/25,
# MAX AMAN 191/53 2.422/64 125/52. Skala 1,5 ditolak (12 bln 167 DD 69%). Profil lama tidak dihapus: akun yang memakainya tetap jalan sama.
PROFIL["PRO_AMAN"] = _pro(1 / 3, "🛡 PRO AMAN")
PROFIL["PRO_SEDANG"] = _pro(0.5, "⚖️ PRO SEDANG")
PILIHAN = {"PRO_AMAN": ("proaman", "🛡 PRO AMAN", "sepertiga MAX PRO", "222", "18%", "743", "107", "17%"),
           "PRO_SEDANG": ("prosedang", "⚖️ PRO SEDANG", "setengah MAX PRO", "254", "21%", "1.580", "111", "22%"),
           "ALPHARD_MAX_PRO": ("maxpro", "🚀💎 MAX PRO", "penuh, untung dan turunnya paling besar", "454", "41%", "13.048", "162", "35%")}


HARIAN = {"PRO_AMAN": 17.0, "PRO_SEDANG": 25.0, "AMAN": 8.0, "SEDANG": 15.0, "AGRESIF": 25.0, "IMORTAL": 15.0, "ALPHARD": 45.0, "ALPHARD_LOW": 45.0, "ALPHARD_MAX": 45.0, "ALPHARD_IQ": 45.0, "ALPHARD_MAX_IQ": 45.0, "ALPHARD_MAX_AMAN": 45.0, "ALPHARD_MAX_PRO": 45.0}
# QC 177 (run_v346): batas rugi harian per profil yang tidak pernah aktif di sejarah 2022-2026 (pengaman bencana murni).


def harian(a):
    """QC 177: % rugi harian pengaman untuk profil akun ini."""
    pf = profil(a)
    for k, v in PROFIL.items():
        if v is pf:
            return HARIAN.get(k, BATAS["rugi_harian"])
    return BATAS["rugi_harian"]


def profil(a):
    return PROFIL.get(str(a.get("profil") or "SEDANG").upper(), PROFIL["SEDANG"])


class BybitError(Exception):
    def __init__(self, kode, pesan):
        super().__init__(f"{kode} {pesan}")
        self.kode = kode
        self.pesan = pesan


# ---------- state ----------
def _baca():
    try:
        with open(PATH) as f:
            return json.load(f)
    except Exception:
        return {}


def ubah(fn):
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(PATH + ".lock", "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        d = _baca()
        hasil = fn(d)
        tmp = PATH + ".tmp"
        with open(tmp, "w") as f:
            json.dump(d, f)
        os.replace(tmp, PATH)
        return hasil


def _akun(d, uid):
    a = d.setdefault(str(uid), {})
    a.setdefault("aktif", False); a.setdefault("live", False); a.setdefault("modal", 0.0); a.setdefault("lev", 10)
    a.setdefault("posisi", {}); a.setdefault("kunci", []); a.setdefault("log", []); a.setdefault("order_t", [])
    a.setdefault("koin_t", {}); a.setdefault("hari", {}); a.setdefault("puncak", 0.0)
    return a


def _catat(a, teks):
    a["log"] = (a.get("log", []) + [[int(time.time()), teks]])[-LOG_MAKS:]


# ---------- klien Bybit v5 (HMAC) ----------
def kunci(uid):
    k = os.environ.get(f"BYBIT_KEY_{uid}") or ""
    s = os.environ.get(f"BYBIT_SECRET_{uid}") or ""
    return (k, s) if k and s else None


class Klien:
    def __init__(self, uid, sesi=None):
        ks = kunci(uid)
        if not ks:
            raise BybitError("KUNCI", f"kunci API belum diisi di .env (BYBIT_KEY_{uid} dan BYBIT_SECRET_{uid})")
        self._k, self._s = ks
        self.S = sesi or requests.Session()
        self.offset = 0
        self.idx_mode = None          # 0 one-way, 1/2 hedge

    def _ts(self):
        return str(int(time.time() * 1000) + self.offset)

    def _sinkron_waktu(self):
        try:
            r = self.S.get(URL + "/v5/market/time", timeout=10).json()
            self.offset = int(int(r["result"]["timeNano"]) / 1e6 - time.time() * 1000)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:waktu", ex)

    def panggil(self, metode, path, params=None, coba=3):
        params = params or {}
        for i in range(coba):
            ts = self._ts(); rw = "10000"
            if metode == "GET":
                qs = urllib.parse.urlencode(params)
                isi = ts + self._k + rw + qs
            else:
                qs = json.dumps(params, separators=(",", ":"))
                isi = ts + self._k + rw + qs
            sig = hmac.new(self._s.encode(), isi.encode(), hashlib.sha256).hexdigest()
            h = {"X-BAPI-API-KEY": self._k, "X-BAPI-TIMESTAMP": ts, "X-BAPI-SIGN": sig, "X-BAPI-RECV-WINDOW": rw,
                 "Content-Type": "application/json"}
            try:
                if metode == "GET":
                    r = self.S.get(URL + path + ("?" + qs if qs else ""), headers=h, timeout=15)
                else:
                    r = self.S.post(URL + path, data=qs, headers=h, timeout=15)
            except Exception as ex:
                if i == coba - 1:
                    raise BybitError("JARINGAN", type(ex).__name__)
                time.sleep(1.5 * (i + 1))
                continue
            if r.status_code in (403, 429) or r.status_code >= 500:
                if i == coba - 1:
                    raise BybitError(f"HTTP{r.status_code}", "server Bybit menolak atau sibuk")
                time.sleep(2.0 * (i + 1))
                continue
            try:
                js = r.json()
            except Exception:
                raise BybitError(f"HTTP{r.status_code}", "jawaban bukan JSON")
            kode = js.get("retCode")
            if kode == 0:
                return js.get("result") or {}
            if kode == 10002 and i < coba - 1:          # jam VPS beda dengan server
                self._sinkron_waktu()
                continue
            if kode in (10006, 10016) and i < coba - 1:  # batas permintaan atau server sibuk
                time.sleep(2.0 * (i + 1))
                continue
            raise BybitError(kode, str(js.get("retMsg"))[:160])
        raise BybitError("GAGAL", "tidak ada jawaban")

    # --- data akun ---
    def ekuitas(self):
        """(ekuitas USDT, saldo bisa dipakai). Akun UTA dulu, akun klasik hanya kalau UTA ditolak.
        QC 158b: akun UTA tanpa baris koin USDT (kasus Adli) dulu jatuh ke akun klasik dan muncul error 10001."""
        try:
            res = self.panggil("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
            jenis = "UNIFIED"
        except BybitError as ex_uta:
            try:
                res = self.panggil("GET", "/v5/account/wallet-balance", {"accountType": "CONTRACT"})
                jenis = "CONTRACT"
            except BybitError:
                raise ex_uta
        for akun in res.get("list") or []:
            usdt = next((c for c in akun.get("coin") or [] if c.get("coin") == "USDT"), None)
            ang = lambda v: float(v) if v not in (None, "") else 0.0
            if jenis == "UNIFIED":
                eq = ang(usdt.get("equity")) if usdt else ang(akun.get("totalEquity"))
                av = ang(akun.get("totalAvailableBalance")) if akun.get("totalAvailableBalance") not in (None, "") else eq
                return eq, min(av, eq) if eq > 0 else av
            if usdt:
                eq = ang(usdt.get("equity") or usdt.get("walletBalance"))
                av = ang(usdt.get("availableToWithdraw")) or eq
                return eq, av
        return 0.0, 0.0

    def posisi(self, sym=None):
        p = {"category": "linear", "settleCoin": "USDT"} if not sym else {"category": "linear", "symbol": sym}
        out = []
        cur = None
        for _ in range(5):
            q = dict(p, limit=200, **({"cursor": cur} if cur else {}))
            res = self.panggil("GET", "/v5/position/list", q)
            out += [x for x in res.get("list") or [] if float(x.get("size") or 0) > 0]
            cur = res.get("nextPageCursor")
            if not cur:
                break
        return out

    def info(self, sym):
        return info_koin(sym, self.S)

    def set_lev(self, sym, lev):
        try:
            self.panggil("POST", "/v5/position/set-leverage", {"category": "linear", "symbol": sym,
                                                                  "buyLeverage": str(lev), "sellLeverage": str(lev)})
        except BybitError as ex:
            if str(ex.kode) != "110043":          # leverage sudah sama
                raise

    def order(self, **p):
        """Order dengan positionIdx yang cocok. Mode posisi akun (one-way atau hedge) dikenali dari penolakan pertama Bybit."""
        sisi_posisi = p["side"] if not p.get("reduceOnly") else ("Sell" if p["side"] == "Buy" else "Buy")
        idx = 0 if self.idx_mode != "hedge" else (1 if sisi_posisi == "Buy" else 2)
        body = dict(category="linear", positionIdx=idx, **p)
        try:
            return self.panggil("POST", "/v5/order/create", body, coba=1)
        except BybitError as ex:
            if str(ex.kode) == "10001" and "position idx" in ex.pesan.lower() and self.idx_mode is None:
                self.idx_mode = "hedge"
                body["positionIdx"] = 1 if sisi_posisi == "Buy" else 2
                return self.panggil("POST", "/v5/order/create", body, coba=1)
            raise

    def pasang_sl(self, sym, sl, idx):
        self.panggil("POST", "/v5/position/trading-stop", {"category": "linear", "symbol": sym, "tpslMode": "Full",
                                                           "stopLoss": str(sl), "slTriggerBy": "MarkPrice", "positionIdx": idx})

    def pasang_tp(self, sym, tp, idx):          # QC 193
        self.panggil("POST", "/v5/position/trading-stop", {"category": "linear", "symbol": sym, "tpslMode": "Full", "takeProfit": str(tp), "positionIdx": idx})

    def batal_semua(self, sym):
        try:
            self.panggil("POST", "/v5/order/cancel-all", {"category": "linear", "symbol": sym})
        except BybitError as ex:
            __import__("config").diam("qse_auto.py:batal", ex)

    def pnl_tutup(self, n=20, sym=None, sejak=None, sampai=None):
        """Trade yang sudah ditutup di Bybit. sejak, sampai = ms (jendela maksimal 7 hari menurut Bybit)."""
        p = {"category": "linear", "limit": min(max(int(n), 1), 100)}
        p.update({k_: v_ for k_, v_ in (("symbol", sym), ("startTime", sejak and int(sejak)), ("endTime", sampai and int(sampai))) if v_})
        out = []
        for _ in range(5):
            res = self.panggil("GET", "/v5/position/closed-pnl", p)
            out += res.get("list") or []
            if not sejak or not res.get("nextPageCursor"):
                break
            p["cursor"] = res["nextPageCursor"]
        return out


def _publik(path, params, sesi=None):
    r = (sesi or requests).get(URL + path, params=params, timeout=15).json()
    if r.get("retCode") != 0:
        raise BybitError(r.get("retCode"), str(r.get("retMsg"))[:120])
    return r.get("result") or {}


def info_koin(sym, sesi=None):
    """Aturan koin di Bybit: langkah qty, qty minimal, nilai minimal, tick harga, leverage maksimal, status."""
    res = _publik("/v5/market/instruments-info", {"category": "linear", "symbol": sym}, sesi)
    x = (res.get("list") or [{}])[0]
    lf, pf, lv = x.get("lotSizeFilter", {}), x.get("priceFilter", {}), x.get("leverageFilter", {})
    return dict(step=float(lf.get("qtyStep") or 0), qmin=float(lf.get("minOrderQty") or 0),
                nmin=float(lf.get("minNotionalValue") or 5), tick=float(pf.get("tickSize") or 0),
                lev_maks=float(lv.get("maxLeverage") or 1), status=x.get("status"))


def harga_bybit(sym, sesi=None):
    lst = _publik("/v5/market/tickers", {"category": "linear", "symbol": sym}, sesi).get("list") or []
    return float(lst[0].get("lastPrice") or 0) if lst else 0.0


def _bulat_bawah(x, step):
    if step <= 0:
        return x
    return math.floor(x / step + 1e-9) * step


def _fmt(x, step):
    d = max(0, -int(math.floor(math.log10(step)))) if step and step < 1 else 0
    return f"{_bulat_bawah(x, step):.{d}f}" if step else f"{x:g}"


def _fmt_px(x, tick):
    if not tick:
        return f"{x:g}"
    d = max(0, -int(math.floor(math.log10(tick)))) if tick < 1 else 0
    return f"{round(x / tick) * tick:.{d}f}"


# ---------- membaca kartu ----------
def baca_kartu(teks):
    """dict(sym, arah, lapis, lot, entry, sl, tps, a, b) dari kartu LAPIS, atau None."""
    import re
    import qse_elit as QE
    rk = QE.rank(teks)
    if not rk:
        return None
    sym, arah = QE._sym_arah(teks)
    if not sym:
        return None
    import qse_btcmap as BM
    lv = BM.level_dari_kartu(teks)
    m = re.search(r"AMBIL lot ([\d.]+)x", teks)
    lot = float(m.group(1)) if m else {5: QE.LOT_LEGEND, 4: QE.LOT_IMORTAL, 3: QE.LOT_ELIT, 2: QE.LOT_LAPIS2, 1: QE.LOT_LAPIS3}[rk]
    rg = re.search(r"Range\s+([\d.,]+)\s+sampai\s+([\d.,]+)", teks)
    a_b = (float(rg.group(1).replace(",", "")), float(rg.group(2).replace(",", ""))) if rg else (None, None)
    if not lv.get("entry") or not lv.get("sl"):
        return None
    return dict(sym=sym, arah=arah, lapis={5: 1, 4: 1, 3: 1, 2: 2, 1: 3}[rk], legend=rk == 5, imortal=rk == 4 or "IMORTAL LAMBO" in teks, lot=lot, entry=lv["entry"], sl=lv["sl"], tps=lv.get("tps"),
                a=a_b[0], b=a_b[1])


# ---------- keputusan entry ----------
def _hari_wib(t=None):
    return time.strftime("%Y-%m-%d", time.gmtime((t or time.time()) + 7 * 3600))


def risiko_terbuka(a):
    """QC 190: jumlah risiko awal (USDT) semua posisi auto yang masih terbuka. Posisi lama tanpa risk0 dihitung dari qty0 x jarak SL awal."""
    return sum(float(p.get("risk0") or float(p.get("qty0") or 0) * abs(float(p.get("entry") or 0) - float(p.get("sl") or p.get("entry") or 0)))
               for p in (a.get("posisi") or {}).values())


def rencana(a, s, px, eq, info):
    """Ukuran order dari modal, risiko lapis, jarak SL, dan batas leverage. Return (dict rencana, None) atau (None, alasan)."""
    L = s["arah"] == "LONG"
    if px <= 0:
        return None, "harga Bybit tidak terbaca"
    if (L and px <= s["sl"]) or ((not L) and px >= s["sl"]):
        return None, "harga sudah melewati SL"
    r0 = abs(s["entry"] - s["sl"])
    if s.get("a") and s.get("b"):
        if not (min(s["a"], s["b"]) <= px <= max(s["a"], s["b"])):
            return None, f"harga {px:g} di luar range entry kartu"
    elif abs(px - s["entry"]) > 0.3 * r0:
        return None, "harga sudah lari lebih dari 0.3R dari entry kartu"
    jarak = abs(px - s["sl"])
    if jarak / px < 0.003:
        return None, "SL terlalu dekat (di bawah 0.3%)"
    cap = float(a.get("modal") or 0)          # QC 158b: 0 = ikut saldo Bybit (dibaca robot), angka = batas atas modal bot
    modal = (min(cap, eq) if cap > 0 else eq) if eq > 0 else cap
    if modal < 5:
        return None, "modal bot di bawah 5 USDT (saldo Bybit atau batas modal terlalu kecil)"
    pf = profil(a)
    try:          # pengali kartu (koin andalan x1.25, pasangan wangi x1.5, breakout x1.25) dari lot kartu dibanding lot dasar lapisnya
        import qse_elit as QE
        dasar = {1: QE.LOT_ELIT, 2: QE.LOT_LAPIS2, 3: QE.LOT_LAPIS3}[s.get("lapis", 1)]
        kali = max(1.0, float(s["lot"]) / dasar) if dasar else 1.0
    except Exception:
        kali = 1.0
    rp = min(pf[s.get("lapis", 1)] * kali, pf["maks"])
    if s.get("imortal"):          # QC 160
        rp = pf["imortal"]
    if s.get("legend"):          # QC 159: LEGEND memakai risiko LEGEND profil, tanpa pengali lain
        rp = max(pf["legend"], pf["imortal"] if s.get("imortal") else 0)
    if rp <= 0 or (pf.get("hanya_imortal") and not s.get("imortal")):
        return None, "profil 🏎 IMORTAL hanya entry kartu IMORTAL LAMBO"
    if pf.get("hanya_atas") and not (s.get("legend") or s.get("imortal")):
        return None, "profil 🚐 ALPHARD hanya entry kartu LEGEND dan IMORTAL"
    pk = max(float(a.get("puncak") or 0), eq)
    if s.get("telat"):          # QC 171 TELAT PULLBACK: risiko LAPIS 1 profil, paling besar 2% seperti uji v323, tanpa pengali IQ
        rp = min(pf.get("telat_risiko") or pf[1], BATAS["telat_maks"])
    if s.get("trend"):          # QC 180 TEMBUS TRENDLINE: risiko tetap 1% seperti uji run_v350, tanpa IQ
        rp = pf.get("trend_risiko", BATAS["trend_risiko"])
    if s.get("pantul"):          # QC 193 PANTULAN CRASH: risiko tetap, tanpa IQ
        rp = pf.get("pantul_risiko", BATAS["pantul_risiko"])
    if s.get("vb"):          # QC 196 SHORT VONIS BARU: risiko kecil tetap, tanpa IQ
        rp = pf.get("vonis_risiko") or 0
        if rp <= 0:
            return None, "profil ini tidak memakai SHORT VONIS BARU"
    if s.get("susulan"):          # QC 169: entry susulan PANTAU jadi LAPIS, belum teruji, lot setengah
        rp *= BATAS["susul_kali"]
    iq_nm, iq_k = iq_lot(s) if not (s.get("telat") or s.get("trend") or s.get("pantul") or s.get("vb")) else ("", 1.0)
    brem = bool(pf.get("iq_besar_rem")) and bool(s.get("legend") or s.get("imortal"))
    if brem:          # QC 186: OTAK IQ di slot besar hanya boleh MENGECILKAN (RENDAH: 20% jadi 10%), tidak pernah x1.5
        iq_nm, iq_k = ("RENDAH", 1.0) if iq_k < 1.0 else ("", 1.0)
        if iq_nm:
            rp *= pf["iq_besar_rem"]
    if pf.get("hanya_atas") or pf.get("tanpa_iq") or (pf.get("iq_besar_mati") and (s.get("legend") or s.get("imortal"))):          # QC 173/176
        iq_nm, iq_k = "", 1.0
    if iq_k != 1.0:          # QC 166 OTAK IQ (run_v310): x1.5 peluang menang tinggi, x0.5 rendah, jumlah sinyal sama
        rp = min(rp * iq_k, BATAS["iq_maks"])
    if pk > 0 and eq > 0 and (1 - eq / pk) * 100 > pf.get("rem", BATAS["rem_dd"]):
        rp *= 0.5
    rp_asli, sisa, naik = rp, 100.0, False
    if pf.get("risiko_total"):          # QC 190: total risiko awal semua posisi terbuka dibatasi, sisa jatah kecil = lot dikecilkan
        sisa = pf["risiko_total"] - risiko_terbuka(a) / modal * 100
        if sisa < 0.05:
            return None, f"total risiko posisi terbuka sudah {pf['risiko_total']:g}% modal, tunggu ada posisi tutup"
        rp = min(rp, sisa)
    risiko_usd = modal * rp / 100
    qty = risiko_usd / jarak
    lev_user = min(int(a.get("lev") or 1), int(info["lev_maks"]), BATAS["lev_maks_mutlak"])
    if pf.get("lev_paksa"):          # QC 184 ALPHARD MAX: leverage tetap seperti uji (20x), dibatasi maks koin
        lev_user = min(int(pf["lev_paksa"]), int(info["lev_maks"]), BATAS["lev_maks_mutlak"])
    if s.get("pantul"):          # QC 193: SL lebar, leverage kecil supaya harga likuidasi selalu di luar SL
        lev_user = max(1, min(lev_user, int(0.6 * px / jarak)))
    jatah_margin = modal / (pf.get("posisi") or (BATAS["maks_posisi"] + BATAS["slot_atas"]))          # 8 slot total (ALPHARD 2), margin tidak pernah melebihi modal
    if pf.get("max_margin"):          # QC 184 ALPHARD MAX: tanpa jatah per slot, satu posisi boleh memakai sampai seluruh saldo sebagai margin
        jatah_margin = modal
    elif pf.get("slot_besar"):          # QC 175: 2 slot besar 40% modal, 6 slot biasa 1/30 modal (total <= modal)
        jatah_margin = modal * 0.4 if (s.get("legend") or s.get("imortal")) else (modal / 20 if s.get("trend") else modal / 30)          # QC 180
    if qty * px > jatah_margin * lev_user:          # leverage tidak cukup: posisi diperkecil, risiko ikut turun
        qty = jatah_margin * lev_user / px
    qty = _bulat_bawah(qty, info["step"])
    if pf.get("naik_min") and modal < BATAS["saldo_kecil"] and (qty < info["qmin"] or qty * px < max(info["nmin"], 5.0)):          # QC 196
        perlu = math.ceil(max(info["qmin"], max(info["nmin"], 5.0) * 1.005 / px) / info["step"] - 1e-9) * info["step"]
        if perlu * jarak / modal * 100 <= min(pf["naik_min"] * rp_asli, sisa) and perlu * px <= jatah_margin * lev_user:
            qty, naik = perlu, True
    if qty < info["qmin"] or qty * px < max(info["nmin"], 5.0):
        return None, f"ukuran terlalu kecil ({qty * px:.2f} USDT, minimal {max(info['nmin'], 5.0):g}). Naikkan /auto modal"
    lev = max(1, min(lev_user, math.ceil(qty * px / jatah_margin)))
    if pf.get("max_margin"):          # QC 184: margin kecil per posisi (nilai / leverage), batasnya total margin <= saldo
        lev = lev_user
    return dict(qty=qty, lev=lev, risiko=qty * jarak, rp=qty * jarak / modal * 100, modal=modal, notional=qty * px, iq=iq_nm, iq_k=iq_k, naik=naik), None


def iq_lot(s):
    """QC 166: (kelas, kali) OTAK IQ untuk sinyal kartu ini. Tanpa data IQ: ('', 1.0), lot tidak berubah."""
    try:
        import qse_skor as SKR
        if s.get("iq_nilai") is not None:
            return SKR.iq_kelas(s["iq_nilai"])
        return SKR.iq_kelas(SKR.iq_terakhir(s["sym"], s["arah"]))
    except Exception as ex:
        __import__("config").diam("qse_auto.py:iq", ex)
        return "", 1.0


def balik_rugi(uid, s, now=None):
    """QC 162 (run_v299): True kalau di koin ini ada trade yang selesai RUGI dalam 24 jam terakhir dengan arah BERLAWANAN.
    Sinyal balik arah seperti ini PF 0.38 / 0.24 / 0.35 (uji, 12 bulan, 6 bulan). Tanpa entry ini: 12 bulan 636 jadi 698, bulan terburuk -20% jadi -15%."""
    if os.environ.get("QSE_AUTO_BALIK", "1") == "0":
        return False
    now = now or time.time()
    vb_ = set(_akun(_baca(), uid).get("vb_led") or [])
    try:
        led = _ledger(uid)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:balik", ex)
        return False
    for c in reversed(led.get("closed", [])[-300:]):
        try:
            if c.get("sym") != s["sym"]:
                continue
            ts = float(c.get("closed_ts") or 0) / 1000
            if now - ts > 24 * 3600 or ts > now or c.get("id") in vb_ or c.get("jalur") == "pantulan crash":          # QC 196: SHORT VONIS BARU yang kecil tidak menahan sinyal besar
                continue
            return float(c.get("result_r") or 0) < 0 and c.get("arah") != s["arah"]
        except Exception as ex:
            __import__("config").diam("qse_auto.py:balik2", ex)
    return False


def _boleh_buka(a, s, now):
    if not a.get("aktif"):
        return "bot belum dinyalakan (/auto on)"
    if a.get("pause"):
        return "bot di-pause"
    atas = bool(s.get("legend") or s.get("imortal"))
    if s.get("pantul"):          # QC 193
        if not pantul_nyala(a):
            return "PANTULAN CRASH mati untuk akun ini"
        if sum(1 for p in a.get("posisi", {}).values() if p.get("pantul")) >= BATAS["pantul_maks"]:
            return f"slot PANTULAN CRASH sudah {BATAS['pantul_maks']}"
    if s.get("vb") and not vonis_nyala(a):          # QC 196
        return "SHORT VONIS BARU mati untuk akun ini"
    if profil(a).get("posisi") and len(a.get("posisi", {})) >= profil(a)["posisi"]:          # QC 173 ALPHARD
        return f"profil {profil(a)['nama']}: sudah {profil(a)['posisi']} posisi"
    pf_ = profil(a)
    if pf_.get("slot_besar"):          # QC 175 ALPHARD + LOW: dua kolam slot terpisah
        nb = sum(1 for p in a.get("posisi", {}).values() if p.get("besar"))
        nt = sum(1 for p in a.get("posisi", {}).values() if p.get("telat"))
        ntr = sum(1 for p in a.get("posisi", {}).values() if p.get("trend"))
        nt += ntr
        if s.get("trend"):          # QC 180: TEMBUS TRENDLINE punya 3 slot sendiri
            if ntr >= pf_.get("slot_trend", BATAS["slot_trend"]):
                return f"slot TEMBUS TRENDLINE sudah {pf_.get('slot_trend', BATAS['slot_trend'])}"
        elif s.get("pantul"):
            pass
        elif s.get("telat"):          # QC 176: TELAT punya 2 slot sendiri
            if nt - ntr >= pf_.get("slot_telat", BATAS["slot_telat"]):
                return f"slot TELAT PULLBACK sudah {pf_.get('slot_telat', BATAS['slot_telat'])}"
        elif atas:
            if nb >= pf_["slot_besar"]:
                return f"slot besar ALPHARD sudah {pf_['slot_besar']}"
        elif len(a.get("posisi", {})) - nb - nt >= pf_["slot_biasa"]:
            return f"slot biasa sudah {pf_['slot_biasa']}"
        # QC 177: lanjut ke cek koin dobel, jeda koin, batas order, dan rugi harian (dulu langsung lolos)
    elif s.get("trend"):
        return "profil ini tidak memakai TEMBUS TRENDLINE (hanya ALPHARD + LOW yang diuji)"
    batas_ = BATAS["maks_posisi"] + (BATAS["slot_atas"] if atas else 0)
    n_tel = sum(1 for p in a.get("posisi", {}).values() if p.get("telat"))
    if pf_.get("slot_besar"):
        pass
    elif s.get("telat"):          # QC 171 TELAT PULLBACK: slot sendiri, tidak merebut slot LAPIS
        if n_tel >= BATAS["slot_telat"]:
            return f"slot TELAT PULLBACK sudah {BATAS['slot_telat']}"
    elif len(a.get("posisi", {})) - n_tel >= batas_:
        return (f"sudah {batas_} posisi otomatis (termasuk {BATAS['slot_atas']} slot cadangan LEGEND dan IMORTAL)" if atas
                else f"sudah {BATAS['maks_posisi']} posisi otomatis. 2 slot sisa dicadangkan untuk 👑 LEGEND dan 🏎 IMORTAL")
    if any(p["sym"] == s["sym"] for p in a.get("posisi", {}).values()):
        return "koin ini sudah dipegang bot"
    if now - float(a.get("koin_t", {}).get(s["sym"], 0)) < BATAS["jeda_koin_jam"] * 3600:
        return f"koin ini baru dibuka kurang dari {BATAS['jeda_koin_jam']} jam lalu"
    if len([t for t in a.get("order_t", []) if now - t < 3600]) >= pf_.get("order_jam", BATAS["order_per_jam"]):
        return "batas order per jam"
    h = a.get("hari", {})
    if h.get("tgl") == _hari_wib(now) and h.get("stop"):
        return f"rugi hari ini sudah {harian(a):g}% (pengaman), lanjut besok"
    return None


def _kirim(teks):
    try:
        import telegram_notify as TG
        TG.send([teks])
    except Exception as ex:
        print("[WARN] auto kirim", ex)


def _nama(uid):
    try:
        import qse_saya as SY
        return SY.nama_pengguna(uid)
    except Exception:
        return str(uid)


def pengguna_auto():
    return [u for u, a in _baca().items() if isinstance(a, dict) and a.get("aktif")]


def vonis_nyala(a):
    """QC 196: SHORT VONIS BARU aktif untuk akun ini? Hanya keluarga PRO. /auto vonis mati | nyala, saklar QSE_VB=0."""
    return bool(profil(a).get("vonis_risiko")) and not a.get("vonis_mati") and os.environ.get("QSE_VB", "1") != "0"


def baca_vonis_baru(teks, now=None):
    """QC 196: sinyal dari kartu 4J PANTAU SAJA yang alasannya skor di bawah 70, SHORT, searah vonis SHORT yang baru <= 12 jam, bukan koin liar,
    dan hari ini BTC tidak rawan naik. Data yang tidak terbaca = tidak entry. Return dict seperti baca_kartu, atau None."""
    import re
    import qse_elit as QE
    import qse_vonis as QV
    now = now or time.time()
    if now % 14400 > 45 * 60 or QE.rank(teks) or not re.search(r"PANTAU SAJA</b> \(skor \d+ di bawah 70\)", teks or ""):
        return None
    sym, arah = QE._sym_arah(teks)
    if not sym or arah != "SHORT" or QE.koin_liar(teks) or QV.lot_vonis_baru("SHORT", now)[0] <= 1:
        return None
    import qse_pagi as PG
    hr = PG.arah_hari(now)
    if not hr or hr.get("naik"):
        return None
    import qse_btcmap as BM
    lv = BM.level_dari_kartu(teks)
    if not lv.get("entry") or not lv.get("sl"):
        return None
    return dict(sym=sym, arah=arah, lapis=3, vb=True, legend=False, imortal=False, lot=0.25, entry=lv["entry"], sl=lv["sl"], tps=lv.get("tps"), a=None, b=None)


def sinyal(teks, t_kartu=None, klien=None, susulan=False, kartu4j=False):
    """Dipanggil sesudah kartu sinyal disiarkan. Kartu LAPIS di-entry untuk tiap akun yang /auto on. Return daftar laporan.
    susulan=True (QC 169, pilihan user): sinyal di daftar per jam yang SEKARANG berlabel LAPIS (dulu PANTAU), masih valid di harga
    sekarang. QC 170 run_v319: PF susulan 0.91 / 1.44 / 1.11 / 1.29 lawan LAPIS 5.44 / 2.35 / 1.71 / 1.93,
    saldo turun di semua lot (x0.5, x1, x1.5). Mati bawaan, QSE_AUTO_SUSUL=1 untuk menyalakan."""
    try:
        s = baca_kartu(teks)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:baca", ex)
        return []
    if not s and kartu4j and not susulan:          # QC 196
        try:
            s = baca_vonis_baru(teks)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:vonis_baru", ex)
    if not s:
        if not susulan:
            _catat_diam(teks, t_kartu)
        return []
    if susulan:
        if os.environ.get("QSE_AUTO_SUSUL", "0") != "1":          # QC 170 (run_v319): susulan GAGAL uji, mati bawaan
            return []
        s["susulan"] = True
    now = time.time()
    if t_kartu and now - t_kartu > BATAS["umur_sinyal_menit"] * 60:
        return []
    out = []
    for uid in pengguna_auto():
        if s.get("vb") and not vonis_nyala(_akun(_baca(), uid)):
            continue
        try:
            out.append(_entry_satu(uid, s, now, klien))
        except Exception as ex:
            __import__("config").diam("qse_auto.py:entry", ex)
            out.append(f"🤖 <b>AUTO {_nama(uid)}</b>: {s['sym']} {s['arah']} gagal diproses ({type(ex).__name__}). Tidak ada order.")
    out = [x for x in out if x and not (s.get("vb") and "dilewati" in x)]          # QC 196: sinyal kecil yang dilewati cukup dicatat di Riwayat
    for x in out:
        _kirim(x)
    return out


def _lepas_vb(uid, link, ps, k):
    """QC 196: tutup posisi SHORT VONIS BARU yang kecil karena sinyal kelas atas datang di koin yang sama. Return '' kalau beres, atau alasan gagal."""
    try:
        k.batal_semua(ps["sym"])
        for p in [p for p in k.posisi(ps["sym"]) if p.get("side") == ps["side"]]:
            k.order(symbol=ps["sym"], side="Sell" if ps["side"] == "Buy" else "Buy", orderType="Market", qty=_fmt(float(p["size"]), ps["step"]), reduceOnly=True)
        time.sleep(1.0)
        if k.posisi(ps["sym"]):
            return "posisi kecil di koin ini belum tertutup"
    except BybitError as ex:
        return f"posisi kecil di koin ini gagal ditutup ({ex.kode})"
    if ps.get("ledger"):
        _tutup_ledger(uid, ps["sym"])
    ubah(lambda d: (_akun(d, uid)["posisi"].pop(link, None), _catat(_akun(d, uid), f"{ps['sym']} vonis baru ditutup, diganti sinyal kelas atas")))
    return ""


_BTC30 = {}


def btc30():
    """QC 174: gerak BTC 30 hari (%) dari candle 4J Bybit yang sudah tutup, memo 30 menit. None kalau data gagal."""
    now = time.time()
    m = _BTC30.get("v")
    if m and now - m[0] < 1800:
        return m[1]
    v = None
    try:
        import bybit_fetch as B
        df = B._raw("BTCUSDT", "240", 200)
        if df is not None and len(df):
            c = df["close"].values[(df.index.values + 14400000) <= now * 1000].astype(float)
            if len(c) >= 181 and c[-181] > 0:
                v = float((c[-1] / c[-181] - 1) * 100)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:btc30", ex)
    _BTC30["v"] = (now, v)
    return v


def crash_short(a, arah):
    """QC 181 (run_v356): profil dengan crash_short (ALPHARD + LOW) tidak membuka SHORT saat BTC 30 hari turun lebih dari 15%.
    Di crash, SHORT biasanya masuk di harga bawah lalu kena pantulan. Saklar QSE_CRASH_SHORT=0 (SHORT tetap diambil)."""
    if arah != "SHORT" or not profil(a).get("crash_short") or os.environ.get("QSE_CRASH_SHORT", "1") == "0":
        return None
    v = btc30()
    if v is not None and v < -BATAS["btc30_lawan"]:
        return f"BTC 30 hari {v:+.1f}%, SHORT istirahat saat crash (uji: SHORT di crash lebih sering kena pantulan)"
    return None


def minggu_long(arah, now=None, a=None):
    """QC 185 BELAJAR DARI KESALAHAN (riset/upgrade/ajar, 24.221 sinyal 89 koin 2021 - Nov 2026, dipilih dari data latih saja).
    LONG yang masuk hari Minggu WIB rugi di 6 dari 6 tahun (2021-2026), rata -0.087R latih dan -0.065R uji per sinyal.
    Dibuang (filter QC 174/181 sudah aktif): R rata latih +0.066 ke +0.073 (PF 1.26 ke 1.29), uji +0.080 ke +0.085 (PF 1.29 ke 1.31),
    12 bln -83R ke -78R, 6 bln -11R ke -4R. DD semua sinyal risiko 0.25%: latih 28.9 ke 26.5%, uji 50.1 ke 48.7%. Sinyal berkurang 3.6%. SHORT hari Minggu tetap jalan.
    Portofolio ALPHARD + LOW 20x dari 150 (run_v368, bangun ulang 192 koin): mulai Jan 2025 755 ke 1.394 (DD 76 ke 71%), 12 bln 113 ke 135
    (DD 59 ke 56%), 6 bln 130 sama, Th1-Th4 semua sama atau naik, DD tidak pernah naik. Saklar QSE_MINGGU_LONG=0."""
    if arah != "LONG" or os.environ.get("QSE_MINGGU_LONG", "1") == "0" or (a or {}).get("minggu_ambil"):
        return None          # saklar per akun: tombol 🗓 di menu Auto Entry (/auto minggu ambil | tahan)
    if time.gmtime((now or time.time()) + 7 * 3600).tm_wday != 6:
        return None
    return "LONG hari Minggu WIB, di uji 2021-2026 rugi tiap tahun (pasar akhir pekan sepi, breakout sering palsu)"


def _bayangan_minggu(uid, s, now):
    """Catat LONG Minggu yang dilewati supaya hasil seandainya diambil bisa dinilai di live (lihat rapor_minggu)."""
    def f(d):
        a = _akun(d, uid)
        a.setdefault("bayangan_minggu", []).append(dict(t=int(now), sym=s["sym"], entry=float(s["entry"]), sl=float(s["sl"])))
        a["bayangan_minggu"] = a["bayangan_minggu"][-300:]
    ubah(f)


def nilai_bayangan(x, now=None):
    """Hasil R seandainya LONG Minggu diambil: SL kena dulu = -1R, selain itu harga tutup candle 1 jam ke-30 (batas robot 30 jam).
    None kalau belum 30 jam atau data gagal."""
    now = now or time.time()
    if now - x["t"] < 30 * 3600:
        return None
    r = x["entry"] - x["sl"]
    if r <= 0:
        return None
    try:
        import bybit_fetch as B
        df = B._raw(x["sym"], "60", 200)
        if df is None or not len(df):
            return None
        g = df[df.index.values >= x["t"] * 1000 - 3600000].iloc[:30]
        if len(g) < 30:
            return None
        for lo, cl in zip(g["low"].values.astype(float), g["close"].values.astype(float)):
            if lo <= x["sl"]:
                return -1.0
        return float((cl - x["entry"]) / r)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:nilai_bayangan", ex)
        return None


def rapor_minggu(uid, now=None):
    """Satu baris rapor QC 185 untuk menu Kenapa: berapa LONG Minggu dilewati dan hasil bayangannya."""
    xs = _akun(_baca(), uid).get("bayangan_minggu") or []
    if not xs:
        return None
    nilai = [v for v in (nilai_bayangan(x, now) for x in xs[-40:]) if v is not None]
    t = f"🗓 LONG hari Minggu dilewati (QC 185): {len(xs)} sinyal"
    if nilai:
        t += f". Seandainya diambil, {len(nilai)} yang sudah selesai: total {sum(nilai):+.1f}R ({'aturan menyelamatkan saldo' if sum(nilai) < 0 else 'aturan merugikan, cek lagi'})"
    return t + "."


def lawan_btc30(arah):
    """QC 174 POLA BULAN RUGI (run_v337-v340): bulan rugi terjadi saat sinyal melawan arah BTC. Sinyal yang melawan gerak BTC 30 hari
    terakhir lebih dari 15% dibuang. Semua profil lolos 4 periode (saldo naik atau sama, DD turun atau sama). Contoh 12 bln dari 150:
    MEDIUM 534 ke 589, HIGH 627 ke 740 (DD 64 ke 59%), ALPHARD 810 ke 1083 (DD 61 ke 48%), IMORTAL 444 ke 467, LOW 328 ke 345.
    Return teks alasan atau None. Saklar QSE_BTC30=0."""
    if os.environ.get("QSE_BTC30", "1") == "0":
        return None
    v = btc30()
    if v is None:
        return None
    d = 1 if arah == "LONG" else -1
    if v * d < -BATAS["btc30_lawan"]:
        return f"melawan tren BTC 30 hari ({v:+.1f}%), sinyal seperti ini penyebab bulan rugi"
    return None


def baris_robot(sym, arah, now=None):
    """QC 192: satu baris status robot untuk kartu di menu /elit dan daftar sinyal, supaya 'AMBIL' di kartu tidak dikira robot sudah masuk.
    Return '' kalau tidak ada akun auto yang aktif."""
    now = now or time.time()
    ak = {u: a for u, a in _baca().items() if isinstance(a, dict) and a.get("aktif")}
    if not ak:
        return ""
    buka = [_nama(u) for u, a in ak.items() if any(p.get("sym") == sym and p.get("arah") == arah for p in (a.get("posisi") or {}).values())]
    if buka:
        return f"🤖 <b>Robot SUDAH ENTRY</b> ({', '.join(buka)})"
    al = lawan_btc30(arah)
    if not al:
        c = [crash_short(a, arah) for a in ak.values()]
        al = c[0] if all(c) else None
    if al:
        t = f"🤖 <b>Robot MENAHAN</b>, tidak entry otomatis: {al}."
        r = __import__("qse_sesi").ringkas_buka(now) if (btc30() or 0) < 0 else None
        if r:
            t += f" Terbuka kalau BTC ke {r[0]:,.0f}".replace(",", ".") + f", atau sekitar {r[1]} kalau BTC bertahan."
        if arah == "LONG":
            t += " Uji: LONG saat BTC turun lebih dari 20% rata -0,73R (8 trade)." if (btc30() or 0) < -20 else ""
        return t
    for a in ak.values():          # alasan terakhir dari catatan robot, maksimal 8 jam
        for t0, x in reversed(a.get("log") or []):
            if now - float(t0) > 8 * 3600:
                break
            if str(x).startswith((f"lewati {sym} {arah}", f"dilihat {sym} {arah}")):
                return "🤖 <b>Robot MELEWATKAN</b>: " + str(x).split(": ", 1)[-1]
    return "🤖 Robot hanya entry saat kartu baru keluar di awal candle 4J. Sinyal di daftar ini tidak dibuka ulang."


def telat_cocok(skor, geser, m72):
    """QC 171 TELAT PULLBACK (riset/upgrade/run_v321-v323). Sinyal 1-2 candle 4J lalu, masih valid di harga sekarang, skor dihitung
    ulang sekarang >= 70, harga turun dari entry sinyal lebih dari 0.2R (dip), dan koin bergerak melawan sinyal 72 jam terakhir.
    PF 2.03 / 2.95 / 3.65 / 2.07 (latih, uji, 12 bln, 6 bln), n 131 / 80 / 47 / 22. Dipilih dari 13.500 kombinasi, 11 lolos 4 periode."""
    return skor is not None and skor >= 70 and geser is not None and geser < -0.2 and m72 is not None and m72 < 0


def telat(sym, arah, px, sl, jalur, now=None):
    """QC 171: entry TELAT PULLBACK untuk tiap akun auto. Slot sendiri 2, risiko LAPIS 1 profil maks 2%. Dilewati tanpa pesan grup.
    Uji saldo MEDIUM dari 150 (6+2 slot LAPIS + 2 slot TELAT, risiko 2%): latih 3,87jt ke 4,64jt, uji 6188 ke 8799, 12 bln 534 ke 698,
    6 bln 370 ke 388. DD 22/41/41/28 ke 25/34/34/28. Saklar QSE_AUTO_TELAT=0."""
    if os.environ.get("QSE_AUTO_TELAT", "1") == "0":
        return []
    now = now or time.time()
    d = 1 if arah == "LONG" else -1
    r = abs(px - sl)
    if r <= 0 or (px - sl) * d <= 0:
        return []
    s = dict(sym=sym, arah=arah, lapis=1, telat=True, lot=1.0, entry=px, sl=sl, tps=None if jalur == "ema_short" else px + d * 0.5 * r,
             a=None, b=None, iq_nilai=None)
    out = []
    for uid in pengguna_auto():
        try:
            pf_t = profil(_akun(_baca(), uid))
            if pf_t.get("hanya_imortal") or pf_t.get("hanya_atas") or pf_t.get("tanpa_telat"):
                continue
            x = _entry_satu(uid, s, now)
            if x and "dilewati" not in x:
                out.append(x)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:telat", ex)
    for x in out:
        _kirim(x)
    return out


TREND_FILE = os.path.join(STATE_DIR, "auto_trend.json")
_TREND_LOCK = threading.Lock()


def trend_scan(now=None, koin=150):
    """QC 180: cari TEMBUS TRENDLINE 4J (qse_trendline, aturan juara v165) di candle 4J yang BARU tutup, top 150 koin menurut turnover.
    Return list dict(sym, entry, sl, ...)."""
    import bybit_fetch as B
    import qse_trendline as TL
    from concurrent.futures import ThreadPoolExecutor
    now = now or time.time()
    t_tutup = int(now // 14400) * 14400 * 1000          # awal candle yang sedang jalan = waktu tutup candle terakhir
    tk = B.get_tickers() or {}
    syms = [s_ for s_ in sorted(tk, key=lambda s_: -float(tk[s_].get("turnover") or 0)) if s_.endswith("USDT")][:koin]

    def satu(s_):
        try:
            df = B._raw(s_, "240", 1000)
            if df is None or len(df) < 260:
                return None
            df = df[df.index.values + 14400000 <= t_tutup]
            if not len(df) or int(df.index[-1]) + 14400000 != t_tutup:
                return None
            k_ = TL.kandidat(df)
            return dict(sym=s_, **k_) if k_ else None
        except Exception as ex:
            __import__("config").diam("qse_auto.py:trend_scan", ex)
            return None
    with ThreadPoolExecutor(6) as ex:
        return [x for x in ex.map(satu, syms) if x]


def trend_entry(kand, now=None):
    """QC 180: entry TEMBUS TRENDLINE untuk tiap akun auto yang profilnya memakai TREND (ALPHARD + LOW). LONG MARKET, SL 1.5 ATR,
    TP 20% di +0.5R lalu aturan keluar robot v150 (sama dengan uji run_v350). Dilewati tanpa pesan grup (alasan di Riwayat)."""
    now = now or time.time()
    out = []
    for k_ in kand:
        r = k_["entry"] - k_["sl"]
        if r <= 0:
            continue
        s = dict(sym=k_["sym"], arah="LONG", lapis=1, trend=True, lot=1.0, entry=k_["entry"], sl=k_["sl"], tps=k_["entry"] + 0.5 * r,
                 a=None, b=None, iq_nilai=None)
        for uid in pengguna_auto():
            try:
                if not profil(_akun(_baca(), uid)).get("trend"):
                    continue
                x = _entry_satu(uid, s, now)
                if x and "dilewati" not in x:
                    out.append(x)
            except Exception as ex:
                __import__("config").diam("qse_auto.py:trend_entry", ex)
    for x in out:
        _kirim(x)
    return out


def pantul_nyala(a):
    """QC 193: SHORT PANTULAN CRASH aktif untuk akun ini? Hanya profil yang diuji (keluarga PRO). /auto pantul mati | nyala, saklar QSE_PANTUL=0."""
    return bool(profil(a).get("pantul")) and not a.get("pantul_mati") and os.environ.get("QSE_PANTUL", "1") != "0"


def akun_lain():
    """Semua akun yang pernah memakai auto entry dan punya kunci Bybit atau sedang nyala."""
    return [u for u, a in _baca().items() if isinstance(a, dict) and (a.get("aktif") or kunci(u))]


def tidak_ikut_pantul(a):
    """QC 195: alasan akun ini tidak ikut SHORT PANTULAN CRASH, '' kalau memenuhi syarat."""
    if not a.get("aktif"):
        return "auto entry belum nyala, tekan ▶️ Nyalakan di menu 🤖 Auto Entry"
    if a.get("pause"):
        return "auto entry sedang pause"
    if not profil(a).get("pantul"):
        return f"profilnya {profil(a)['nama'].split(' (')[0]}, sedangkan SHORT saat BTC crash hanya ada di 3 profil PRO"
    if a.get("pantul_mati"):
        return "SHORT crash dimatikan di akun ini"
    return ""


def pantul_entry(now=None):
    """QC 193: sekali per candle 4J, hanya saat BTC 30 hari < -15%. SHORT koin dengan RSI 4J tertinggi sampai slot penuh."""
    now = now or time.time()
    ak = [u for u in pengguna_auto() if pantul_nyala(_akun(_baca(), u))]
    if not ak:
        return []
    sebab = {}          # QC 195: uid -> alasan tidak ikut, ditampilkan di bawah kabar entry
    _BTC30.pop("v", None)          # baca ulang, candle 4J baru saja tutup
    v = btc30()
    if v is None or v >= -BATAS["btc30_lawan"]:
        return []
    import qse_pantul as QPT
    out = []
    kand = QPT.scan(now)
    for uid in ak:
        for k_ in kand:
            try:
                a = _akun(_baca(), uid)
                if sum(1 for p in a.get("posisi", {}).values() if p.get("pantul")) >= BATAS["pantul_maks"]:
                    break
                s = dict(sym=k_["sym"], arah="SHORT", lapis=1, pantul=True, lot=1.0, entry=k_["entry"], sl=k_["sl"], tp=k_["tp"], tps=None,
                         a=None, b=None, iq_nilai=None)
                x = _entry_satu(uid, s, now)
                if x and "dilewati" not in x:
                    out.append(x)
                    if "ENTRY" in x and "✅" in x:
                        sebab[uid] = None
                elif x:
                    sebab.setdefault(uid, x.split("dilewati:", 1)[-1].strip())
            except Exception as ex:
                sebab.setdefault(uid, "akun Bybit gagal dihubungi" if isinstance(ex, (BybitError, requests.RequestException)) else "galat di robot")
                ubah(lambda d, e=type(ex).__name__: _catat(_akun(d, uid), f"lewati {k_['sym']} SHORT: gagal diproses ({e})"))
                __import__("config").diam("qse_auto.py:pantul_entry", ex)
    if out:
        for uid in akun_lain():
            al = sebab.get(uid) if uid in sebab else tidak_ikut_pantul(_akun(_baca(), uid))
            if al:
                out[-1] += f"\n👤 {html_aman(_nama(uid))} tidak ikut: {al if al.endswith('.') else al + '.'}"
    for x in out:
        _kirim(x)
    return out


def trend_tik(now=None, mulai_thread=True):
    """QC 180: dipanggil tiap menit. Sekali per candle 4J (1-30 menit sesudah tutup) jalankan scan + entry di thread terpisah.
    Hanya kalau ada akun auto aktif dengan profil TREND. Saklar QSE_AUTO_TREND=0."""
    if os.environ.get("QSE_AUTO_TREND", "1") == "0":
        return False
    now = now or time.time()
    lewat = now % 14400
    if not (60 <= lewat <= 1800):
        return False
    if not any(profil(a).get("trend") for u, a in _baca().items() if isinstance(a, dict) and a.get("aktif")):
        return False
    q = int(now // 14400)
    with _TREND_LOCK:
        try:
            with open(TREND_FILE) as f:
                st = json.load(f)
        except Exception:
            st = {}
        if st.get("q") == q:
            return False
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(TREND_FILE + ".tmp", "w") as f:
            json.dump(dict(q=q, t=now), f)
        os.replace(TREND_FILE + ".tmp", TREND_FILE)

    def kerja():
        try:
            trend_entry(trend_scan(now), now)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:trend_kerja", ex)
        try:
            pantul_entry(now)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:pantul_kerja", ex)
    if mulai_thread:
        threading.Thread(target=kerja, daemon=True, name="qse-trend").start()
    else:
        kerja()
    return True


SEBAB = [          # QC 196: (potongan alasan di Riwayat, kalimat sederhana)
    ("ukuran terlalu kecil", "saldo terlalu kecil untuk minimal order Bybit (5 USDT)"),
    ("bukan LAPIS", "kualitas sinyal belum cukup, robot memang tidak mengambil"),
    ("melawan tren BTC", "arahnya melawan BTC yang sedang crash atau naik tajam"),
    ("SHORT istirahat", "SHORT ditahan karena BTC sedang crash"),
    ("LONG hari Minggu", "LONG di hari Minggu ditahan"),
    ("baru rugi dengan arah", "koin itu baru saja rugi di arah sebaliknya"),
    ("sudah dipegang bot", "koin itu sudah dipegang robot"),
    ("baru dibuka kurang dari", "koin itu baru saja dibuka robot"),
    ("harga sudah lari", "harga sudah lari jauh dari harga sinyal"),
    ("harga sudah melewati SL", "harga sudah melewati SL"),
    ("di luar range entry", "harga sudah di luar area entry"),
    ("total risiko posisi", "total risiko semua posisi sudah penuh"),
    ("slot ", "jumlah posisi sudah penuh"),
    ("batas order per jam", "terlalu banyak order dalam satu jam"),
    ("rugi hari ini", "rugi hari itu sudah kena batas pengaman"),
    ("di-pause", "auto entry sedang pause"),
    ("gagal diproses", "akun Bybit gagal dihubungi"),
]


def kenapa(uid, hari=7, now=None):
    """QC 180, dirapikan QC 196: keadaan sekarang, apa yang perlu dilakukan pengguna, lalu alasan sinyal dilewati dalam kalimat sederhana."""
    import re
    now = now or time.time()
    a = _akun(_baca(), uid); pf = profil(a)
    hit, masuk = {}, 0
    for t_, teks in a.get("log") or []:
        if now - t_ > hari * 86400:
            continue
        if teks.startswith("ENTRY") or teks.startswith("SIMULASI entry"):
            masuk += 1
            continue
        m = re.match(r"(lewati|dilihat) [^:]*: (.*)", teks)
        if m:
            al = next((k_ for pola, k_ in SEBAB if pola in m.group(2)), re.sub(r"\([^)]*\)", "", m.group(2)).strip())
            hit[al] = hit.get(al, 0) + 1
    rows = [f"🔍 <b>KENAPA BELUM ENTRY · {_nama(uid)}</b>", f"7 hari terakhir: <b>{masuk} entry</b>" if hari == 7 else f"{hari} hari terakhir: <b>{masuk} entry</b>", "",
            "<b>Keadaan sekarang</b>"]
    perlu = []
    if not a.get("aktif"):
        rows.append("⏹ Auto entry mati"); perlu.append("Tekan ▶️ Nyalakan.")
    elif a.get("pause"):
        rows.append("⏸ Auto entry sedang pause"); perlu.append("Tekan ▶️ Nyalakan untuk melanjutkan.")
    elif not a.get("live"):
        rows.append("🧪 Masih mode simulasi, tidak ada order sungguhan")
    v = btc30()
    if v is not None and v < -BATAS["btc30_lawan"]:
        rows.append(f"🔴 BTC turun {abs(v):.0f}% dalam 30 hari (crash)")
        rows.append("• " + ("LONG dan SHORT biasa ditahan, karena di uji keduanya rugi saat crash" if pf.get("crash_short") and os.environ.get("QSE_CRASH_SHORT", "1") != "0"
                            else "Semua LONG ditahan. SHORT biasa masih boleh"))
        tp_ = tidak_ikut_pantul(a)
        rows.append("• Yang jalan: 🪂 SHORT PANTULAN CRASH, kalau ada koin yang naik berlebihan" if pantul_nyala(a) else f"• Tidak ikut SHORT crash: {tp_ or 'fitur mati'}")
        try:
            import qse_sesi as SS
            rb = SS.ringkas_buka(now)
            if rb:
                rows.append(f"• Normal lagi sekitar {rb[1]}, atau kalau BTC naik ke {rb[0]:,.0f}".replace(",", ".").replace(". atau", ", atau"))
        except Exception as ex:
            __import__("config").diam("qse_auto.py:kenapa_buka", ex)
    elif v is not None and v > BATAS["btc30_lawan"]:
        rows.append(f"🟢 BTC naik {v:.0f}% dalam 30 hari. SHORT ditahan, hanya LONG yang boleh masuk")
    elif a.get("aktif") and not a.get("pause"):
        rows.append("🟢 Pasar normal, robot siap entry begitu ada sinyal bagus")
    kecil = hit.get(SEBAB[0][1], 0)
    if kecil:
        perlu.append(f"Kalau bisa, tambah saldo ke {BATAS['saldo_kecil']:.0f} USDT supaya lebih sedikit yang terlewat."
                     + ("" if pf.get("naik_min") else " Atau pilih MAX PRO."))
        if pf.get("naik_min"):
            perlu.append("Robot sudah bisa menaikkan order kecil ke 5 USDT.")
    rows += ["", "<b>Yang perlu kamu lakukan</b>"] + ([f"👉 {x}" for x in perlu] or ["✅ Tidak ada, tunggu saja"])
    if hit:
        rows += ["", f"<b>{sum(hit.values())} sinyal dilewati</b>"]
        rows += [f"• {n}x {html_aman(al)}" for al, n in sorted(hit.items(), key=lambda z: -z[1])[:5]]
    elif not masuk:
        rows += ["", "Belum ada sinyal yang sampai ke robot dalam masa ini."]
    rm = rapor_minggu(uid, now)
    if rm:
        rows += ["", rm]
    return "\n".join(rows)


def html_aman(t):
    return str(t).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _catat_diam(teks, t_kartu=None):
    """QC 168: kartu sinyal yang sampai ke auto tapi tidak diambil (bukan LAPIS, atau level tidak terbaca) dicatat di Riwayat
    supaya alasan tidak ada entry selalu kelihatan. Sekali per koin, arah, dan candle 4J. Tanpa pesan grup."""
    try:
        import re
        import qse_elit as QE
        sym, arah = QE._sym_arah(teks)
        if not sym or not re.search(r"Entry\s", teks):
            return
        alasan = "kartu LAPIS, tapi entry atau SL tidak terbaca" if QE.rank(teks) else "bukan LAPIS (PANTAU) saat kartu keluar"
        now = t_kartu or time.time()
        kk = f"{sym}|{arah}|{int(now // 14400)}|lihat"
        uids = pengguna_auto()
        if not uids:
            return

        def f0(d):
            for uid in uids:
                a = _akun(d, uid)
                if kk not in a.get("kunci", []):
                    a["kunci"] = (a.get("kunci", []) + [kk])[-200:]
                    _catat(a, f"dilihat {sym} {arah}: {alasan}, tidak diambil")
        ubah(f0)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:catat_diam", ex)


def _entry_satu(uid, s, now, klien=None):
    kk = f"{s['sym']}|{s['arah']}|{int(now // 14400)}" + ("|P" if s.get("pantul") else "|V" if s.get("vb") else "")
    a0 = _akun(_baca(), uid)
    ganti = None if s.get("vb") else next(((l_, p_) for l_, p_ in a0["posisi"].items() if p_.get("vb") and p_["sym"] == s["sym"]), None)
    if ganti:          # QC 196: posisi kecil di koin ini dianggap tidak ada, ditutup tepat sebelum order baru
        a0["posisi"].pop(ganti[0]); a0["koin_t"].pop(s["sym"], None)
    if kk in a0.get("kunci", []):
        return ""
    if profil(a0).get("hanya_imortal") and not s.get("imortal"):          # QC 160: profil IMORTAL diam untuk kartu lain (tanpa pesan)
        return ""
    if profil(a0).get("hanya_atas") and not (s.get("legend") or s.get("imortal")):          # QC 173: ALPHARD diam untuk kartu lain
        return ""
    if s.get("susulan") and now - float((a0.get("koin_t") or {}).get(s["sym"], 0)) < 12 * 3600:
        return ""          # QC 169: koin ini sudah pernah dibuka auto 12 jam terakhir, sinyal yang sama tidak diulang lewat susulan
    mg = minggu_long(s["arah"], now, a0)
    alasan = _boleh_buka(a0, s, now) if s.get("pantul") else (_boleh_buka(a0, s, now) or lawan_btc30(s["arah"]) or crash_short(a0, s["arah"])) if s.get("vb") else _boleh_buka(a0, s, now) or lawan_btc30(s["arah"]) or crash_short(a0, s["arah"]) or mg or (f"koin ini baru rugi dengan arah {'SHORT' if s['arah'] == 'LONG' else 'LONG'} dalam 24 jam, "
                                         "sinyal balik arah seperti ini sering terombang-ambing (uji PF 0.24-0.38)" if balik_rugi(uid, s, now) else None)
    nm = _nama(uid)
    lp = "👑 LEGEND" if s.get("legend") else "🏎 IMORTAL LAMBO" if s.get("imortal") else {1: "💎 LAPIS 1", 2: "🔷 LAPIS 2", 3: "🟢 LAPIS 3"}[s["lapis"]]
    if s.get("telat"):
        lp = "🪝 TELAT PULLBACK"
    if s.get("trend"):
        lp = "📐 TEMBUS TRENDLINE"
    if s.get("pantul"):
        lp = "🪂 PANTULAN CRASH"
    if s.get("vb"):
        lp = "🔻 VONIS BARU"
    if s.get("susulan"):
        lp += " SUSULAN (dulu PANTAU, lot x0.5)"
    if alasan:
        if mg and alasan == mg:
            _bayangan_minggu(uid, s, now)
        def f0(d):
            a = _akun(d, uid); a["kunci"] = (a["kunci"] + [kk])[-200:]; _catat(a, f"lewati {s['sym']} {s['arah']}{' susulan' if s.get('susulan') else ''}: {alasan}")
        ubah(f0)
        if s.get("susulan"):
            return ""
        return f"🤖 <b>AUTO {nm}</b> · {lp} {s['sym']} {s['arah']} dilewati: {alasan}."
    live = bool(a0.get("live"))
    k = klien
    if k is None and (live or kunci(uid)):
        k = Klien(uid)
    sesi = getattr(k, "S", None)
    px = harga_bybit(s["sym"], sesi)
    info = info_koin(s["sym"], sesi)
    if info.get("status") not in (None, "Trading"):
        return f"🤖 <b>AUTO {nm}</b> · {s['sym']} tidak bisa ditransaksikan di Bybit ({info.get('status')})."
    eq, av = k.ekuitas() if k else (float(a0.get("modal") or 0), float(a0.get("modal") or 0))
    rc, alasan = rencana(a0, s, px, eq, info)
    if not rc:
        def f1(d):
            a = _akun(d, uid); a["kunci"] = (a["kunci"] + [kk])[-200:]; _catat(a, f"lewati {s['sym']}: {alasan}")
        ubah(f1)
        if s.get("susulan"):
            return ""
        return f"🤖 <b>AUTO {nm}</b> · {lp} {s['sym']} {s['arah']} dilewati: {alasan}."
    if profil(a0).get("max_margin"):          # QC 184: entry terus sampai margin habis (juga di simulasi)
        dipakai = sum(float(p.get("mg") or p.get("qty0", 0) * p.get("entry", 0) / 20) for p in a0.get("posisi", {}).values())
        if dipakai + rc["notional"] / rc["lev"] > rc["modal"]:
            return (f"🤖 <b>AUTO {nm}</b> · {s['sym']} dilewati: margin penuh ({dipakai:.2f} dari {rc['modal']:.2f} USDT terpakai), "
                    "tunggu ada posisi tutup.")
    if live and rc["notional"] / rc["lev"] > av * 0.95:
        return f"🤖 <b>AUTO {nm}</b> · {s['sym']} dilewati: saldo bebas Bybit {av:.2f} USDT tidak cukup untuk margin {rc['notional'] / rc['lev']:.2f}."
    side = "Buy" if s["arah"] == "LONG" else "Sell"
    batas = px * (1 + BATAS["slip_maks"] / 100) if side == "Buy" else px * (1 - BATAS["slip_maks"] / 100)
    teks_rc = (f"{lp} <b>{s['sym']} {s['arah']}</b> qty {_fmt(rc['qty'], info['step'])} (~{rc['notional']:.1f} USDT), leverage {rc['lev']}x, "
               f"SL {_fmt_px(s['sl'], info['tick'])}, risiko {rc['risiko']:.2f} USDT ({rc['rp']:.2f}% dari modal bot {rc['modal']:.0f})"
               + (f", TP 20% di {_fmt_px(s['tps'], info['tick'])}" if s.get("tps") else "")
               + (f", TP penuh di {_fmt_px(s['tp'], info['tick'])}, batas 7 hari" if s.get("pantul") else "")
               + ({"TINGGI": ". 🧠 IQ TINGGI, lot x1.5", "RENDAH": ". 🧠 IQ RENDAH, lot x0.5", "NORMAL": ". 🧠 IQ normal"}.get(rc.get("iq"), "")))
    if not live:
        def f2(d):
            a = _akun(d, uid); a["kunci"] = (a["kunci"] + [kk])[-200:]; a["koin_t"][s["sym"]] = now
            a["order_t"] = [t for t in a["order_t"] if now - t < 3600] + [now]
            a.setdefault("bayangan", []).append(dict(t=int(now), sym=s["sym"], arah=s["arah"], lapis=s["lapis"], px=px, sl=s["sl"],
                                                     qty=rc["qty"], risiko=round(rc["risiko"], 4)))
            a["bayangan"] = a["bayangan"][-200:]
            _catat(a, f"SIMULASI entry {s['sym']} {s['arah']} di {px:g}")
        ubah(f2)
        return f"🧪 <b>AUTO {nm} (SIMULASI, tanpa order)</b>\nAkan entry: " + teks_rc + f"\nHarga sekarang {px:g}. Ketik /auto live untuk order sungguhan."
    # ---------- order sungguhan ----------
    link = ("q" + hashlib.sha1(f"{uid}|{kk}".encode()).hexdigest())[:30]
    def f3(d):
        a = _akun(d, uid); a["kunci"] = (a["kunci"] + [kk])[-200:]; a["koin_t"][s["sym"]] = now
        a["order_t"] = [t for t in a["order_t"] if now - t < 3600] + [now]
    ubah(f3)
    if ganti:
        gg = _lepas_vb(uid, ganti[0], ganti[1], k)
        if gg:
            return f"🤖 <b>AUTO {nm}</b> · {lp} {s['sym']} {s['arah']} dilewati: {gg}."
    if k.posisi(s["sym"]):
        return f"🤖 <b>AUTO {nm}</b> · {s['sym']} dilewati: sudah ada posisi di Bybit untuk koin ini (manual). Tidak ditumpuk."
    k.set_lev(s["sym"], rc["lev"])
    sl_t = _fmt_px(s["sl"], info["tick"])
    try:
        k.order(symbol=s["sym"], side=side, orderType="Limit", qty=_fmt(rc["qty"], info["step"]), price=_fmt_px(batas, info["tick"]),
                timeInForce="IOC", orderLinkId=link, stopLoss=sl_t, slTriggerBy="MarkPrice", tpslMode="Full",
                **(dict(takeProfit=_fmt_px(s["tp"], info["tick"])) if s.get("pantul") else {}))
    except BybitError as ex:
        ubah(lambda d, kd=ex.kode: _catat(_akun(d, uid), f"order {s['sym']} ditolak {kd}"))
        return f"🤖 <b>AUTO {nm}</b> · {s['sym']} order ditolak Bybit ({ex.kode}: {ex.pesan}). Tidak ada posisi."
    time.sleep(1.0)
    ps = [p for p in k.posisi(s["sym"]) if p.get("side") == side]
    if not ps:
        return f"🤖 <b>AUTO {nm}</b> · {s['sym']} tidak terisi (harga lari lebih dari {BATAS['slip_maks']:g}%). Tidak ada posisi, tidak dikejar."
    p = ps[0]; qty = float(p["size"]); avg = float(p.get("avgPrice") or px); idx = int(p.get("positionIdx") or 0)
    if not float(p.get("stopLoss") or 0):
        try:
            k.pasang_sl(s["sym"], sl_t, idx)
        except BybitError as ex:
            try:
                k.order(symbol=s["sym"], side="Sell" if side == "Buy" else "Buy", orderType="Market", qty=_fmt(qty, info["step"]),
                        reduceOnly=True)
            except BybitError:
                return (f"🚨 <b>AUTO {nm}: {s['sym']} TERBUKA TANPA SL</b> dan gagal ditutup otomatis ({ex.kode}). "
                        f"BUKA BYBIT SEKARANG, pasang SL {sl_t} atau tutup posisi.")
            return f"🚨 <b>AUTO {nm}</b> · SL {s['sym']} gagal dipasang ({ex.kode}), posisi langsung ditutup. Cek Bybit."
    tp_id = None
    if s.get("tps"):
        try:          # TP sebagian 20% sebagai order LIMIT reduce-only, sama dengan aturan robot (TP 20% di +0.5R)
            q20 = _bulat_bawah(qty * 0.2, info["step"])
            if q20 >= info["qmin"]:
                r_ = k.order(symbol=s["sym"], side="Sell" if side == "Buy" else "Buy", orderType="Limit", qty=_fmt(q20, info["step"]),
                             price=_fmt_px(s["tps"], info["tick"]), reduceOnly=True, timeInForce="GTC")
                tp_id = (r_ or {}).get("orderId")
        except BybitError as ex:
            __import__("config").diam("qse_auto.py:tp20", ex)
    lid = None if s.get("pantul") else _catat_robot(uid, s, avg, qty, rc["lev"])          # QC 193: PANTULAN punya aturan keluar sendiri
    catatan_lid = "" if lid or s.get("pantul") else ("\n⚠️ Posisi ini gagal dicatat di buku robot (mungkin ada catatan arah lawan). Hanya SL Bybit yang menjaga, "
                                  "kelola TP dan geser SL manual.")
    def f4(d):
        a = _akun(d, uid)
        a["posisi"][link] = dict(sym=s["sym"], arah=s["arah"], side=side, qty0=qty, entry=avg, sl=float(sl_t), idx=idx, t=int(now),
                                 lapis=s["lapis"], telat=bool(s.get("telat")), trend=bool(s.get("trend")), **(dict(pantul=True, tp=float(_fmt_px(s["tp"], info["tick"]))) if s.get("pantul") else dict(vb=True) if s.get("vb") else {}), besar=bool(s.get("legend") or s.get("imortal")), mg=round(qty * avg / max(rc["lev"], 1), 4), risk0=round(qty * abs(avg - float(sl_t)), 6), ledger=lid, tp_id=tp_id, step=info["step"], tick=info["tick"])
        if s.get("vb") and lid:
            a["vb_led"] = (a.get("vb_led", []) + [lid])[-300:]
        _catat(a, f"ENTRY {s['sym']} {s['arah']} qty {qty:g} di {avg:g}" + (" (vonis baru)" if s.get("vb") else ""))
    ubah(f4)
    pp = dict(p, symbol=s["sym"], side=side, avgPrice=avg, size=qty, stopLoss=sl_t, takeProfit=_fmt_px(s["tp"], info["tick"]) if s.get("pantul") else 0,
              leverage=rc["lev"], markPrice=0, unrealisedPnl=0)          # QC 195: kabar entry memakai bentuk yang sama dengan status
    isi = [x for x in baris_posisi(pp, _akun(_baca(), uid)).split("\n") if "sementara" not in x]
    isi[0] = f"{'🟢' if side == 'Buy' else '🔴'} <b>{s['sym'].replace('USDT', '')} {s['arah']}</b> · {lp}"
    iq_ = {"TINGGI": "🧠 IQ TINGGI, lot x1.5", "RENDAH": "🧠 IQ RENDAH, lot diperkecil"}.get(rc.get("iq"))
    if s.get("vb"):
        isi.append("Trade kecil khusus robot. Kartunya tetap PANTAU, jangan ditiru manual.")
    if rc["rp"] > 0 and rc.get("naik"):
        isi.append(f"Ukuran dinaikkan ke minimal order Bybit, risiko {rc['rp']:.1f}% saldo.")
    if ganti:
        isi.append("Posisi kecil sebelumnya di koin ini sudah ditutup dan diganti sinyal ini.")
    return (f"🤖 <b>AUTO ENTRY {nm}</b> ✅ terisi di {avg:g}\n" + "\n".join(isi + ([iq_] if iq_ else []))
            + ("\nSL dan TP sudah terpasang di Bybit. Robot menutup posisi kalau 7 hari belum kena SL atau TP." if s.get("pantul") else
               "\nSL terpasang di Bybit. Robot mengawal: TP 20%, SL ke entry, SL berjalan, batas waktu.") + catatan_lid)


def _catat_robot(uid, s, avg, qty, lev):
    """Catat ke buku trade robot milik uid supaya aturan keluar teruji (pantau) jalan. Return id catatan."""
    try:
        import qse_saya as SY
        SY.pakai(uid)
        try:
            SY.entry([s["arah"], "MARKET", s["sym"], f"{avg:.10g}", "SL", f"{s['sl']:.10g}", "USDT", f"{avg * qty:.2f}", "LEV", str(lev)])
            d = SY._baca(SY._path_uid(str(uid)))
            ok = [v for v in d.get("open", {}).values() if v["sym"] == s["sym"] and v["arah"] == s["arah"]]
            if not ok:
                return None
            lid = max(ok, key=lambda v: v.get("created_ts", 0))["id"]
            try:          # QC 178: tandai catatan robot, semua langkah di Bybit dikerjakan robot (tanpa pengingat manual)
                SY.tandai_robot(str(uid), lid)
            except Exception as ex:
                __import__("config").diam("qse_auto.py:tandai_robot", ex)
            return lid
        finally:
            SY.pakai(None)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:catat_robot", ex)
        return None


# ---------- kawal posisi tiap menit ----------
def tik(klien_dari=None):
    """Salin keputusan catatan robot ke Bybit untuk tiap akun live. Aman dipanggil tiap menit. Return daftar laporan."""
    out = []
    for uid, a in list(_baca().items()):
        if not isinstance(a, dict) or not a.get("live") or not (a.get("posisi") or a.get("aktif")):
            continue
        try:
            k = klien_dari(uid) if klien_dari else Klien(uid)
            out += _kawal(uid, k)
        except BybitError as ex:
            if str(ex.kode) == "KUNCI":
                continue
            __import__("config").diam("qse_auto.py:tik", ex)
        except Exception as ex:
            __import__("config").diam("qse_auto.py:tik", ex)
    for x in out:
        _kirim(x)
    return out


# ---------- QC 197: hasil dan posisi asli dari Bybit untuk menu Status ----------
_HASIL = {}


def _wkt(x):
    return int(x.get("updatedTime") or x.get("createdTime") or 0)


def _arah_tutup(x):
    """Arah posisi dari catatan closed-pnl: dicek dari nilai masuk, nilai keluar, dan hasilnya, cadangan dari side order penutup."""
    try:
        beda, u = float(x["cumExitValue"]) - float(x["cumEntryValue"]), float(x["closedPnl"])
        if abs(abs(u - beda) - abs(u + beda)) > 1e-9:
            return "LONG" if abs(u - beda) < abs(u + beda) else "SHORT"
    except (KeyError, TypeError, ValueError):
        pass
    return "LONG" if x.get("side") == "Sell" else "SHORT"


def hasil_bybit(uid, hari=30, now=None):
    """Trade selesai N hari terakhir langsung dari Bybit [(waktu ms, simbol, arah, USDT bersih sesudah fee)], memo 3 menit. Penutupan bertahap
    dari posisi yang sama (harga masuk sama) dihitung satu trade. BybitError diteruskan ke pemanggil."""
    now = now or time.time()
    m = _HASIL.get(str(uid))
    if m and 0 <= now - m[0] < 180:
        return m[1]
    k = Klien(uid); ak = int(now * 1000); aw = ak - hari * 86400000; g, lihat = {}, set()
    while ak > aw:
        a = max(aw, ak - 7 * 86400000 + 1000)
        for x in k.pnl_tutup(100, sejak=a, sampai=ak):
            id_ = (x.get("orderId"), x.get("symbol"), _wkt(x), x.get("closedPnl"))
            if id_ in lihat:
                continue
            lihat.add(id_)
            q = g.setdefault((x.get("symbol"), _arah_tutup(x), x.get("avgEntryPrice")), [0, 0.0])
            q[0] = max(q[0], _wkt(x)); q[1] += float(x.get("closedPnl") or 0)
        ak = a - 1
    out = sorted((t, s_, sd, u) for (s_, sd, _), (t, u) in g.items())
    _HASIL[str(uid)] = (now, out)
    return out


def teks_hasil_bybit(uid, now=None):
    now = now or time.time()
    d = hasil_bybit(uid, now=now)
    awal = (int(now) + 7 * 3600) // 86400 * 86400 - 7 * 3600
    rows = ["📈 <b>HASIL TRADE SELESAI</b> (dari Bybit, sesudah fee)"]
    for nm, a in (("Hari ini", awal), ("7 hari", now - 7 * 86400), ("30 hari", now - 30 * 86400)):
        z = [u for t, _, _, u in d if t >= a * 1000]
        w = sum(u > 0 for u in z)
        rows.append(f"{'🟩' if sum(z) > 0 else '🟥' if sum(z) < 0 else '⬜'} <b>{nm}</b>: " + (f"{sum(z):+.2f} USDT · {len(z)} trade, {w} untung ({w / len(z) * 100:.0f}%)" if z else "belum ada trade selesai"))
    if d:
        rows += ["", "Terakhir selesai:"] + [f"{'✅' if u > 0 else '❌'} {s_.replace('USDT', '')} {ar} {u:+.2f} USDT · {time.strftime('%d/%m %H:%M', time.gmtime(t / 1000 + 7 * 3600))}"
                                             for t, s_, ar, u in d[-3:][::-1]]
    return "\n".join(rows)


def pakai_bybit(uid):
    """Akun ini punya kunci dan auto entry LIVE: Status dibaca langsung dari Bybit."""
    a = _baca().get(str(uid)) if uid else None
    return bool(isinstance(a, dict) and a.get("live") and kunci(uid))


def posisi_bybit(uid):
    """(ekuitas, saldo bebas, [posisi Bybit]) untuk menu Status."""
    k = Klien(uid); eq, av = k.ekuitas()
    return eq, av, k.posisi()


def tanpa_buku():
    """Baris singkat posisi robot yang tidak ada di buku catatan (SHORT saat BTC crash), dipakai menu lain supaya tidak menulis 'tidak ada posisi'."""
    n = [p["sym"].replace("USDT", "") for a in _baca().values() if isinstance(a, dict) for p in (a.get("posisi") or {}).values() if not p.get("ledger")]
    return f"🤖 Posisi robot {', '.join(sorted(set(n)))} tetap jalan, SL dan TP ada di Bybit." if n else ""


def _hasil_tutup(k, ps):
    """Hasil asli posisi yang baru selesai: dict(usd, keluar, t) dari Bybit, None kalau belum tersedia."""
    try:
        aw = int(float(ps.get("t") or 0) * 1000) - 5000; ak = int(time.time() * 1000) + 60000
        xs = []
        while aw < ak:          # posisi bisa berumur lebih dari 7 hari, jendela Bybit maksimal 7 hari
            xs += k.pnl_tutup(100, sym=ps["sym"], sejak=aw, sampai=min(ak, aw + 7 * 86400000 - 1000)); aw += 7 * 86400000 - 999
        xs = [x for x in xs if x.get("symbol") == ps["sym"] and _arah_tutup(x) == ps["arah"]]
        if not xs:
            return None
        z = max(xs, key=_wkt)
        return dict(usd=sum(float(x.get("closedPnl") or 0) for x in xs), keluar=float(z.get("avgExitPrice") or 0), t=_wkt(z) or int(time.time() * 1000))
    except Exception as ex:
        __import__("config").diam("qse_auto.py:hasil_tutup", ex)
        return None


def _catat_pantul(uid, ps, h):
    """QC 197: PANTULAN CRASH yang selesai masuk buku trade sebagai trade selesai, supaya rekap harian dan mingguan ikut menghitungnya."""
    import qse_saya as SY
    e, sl = float(ps["entry"]), float(ps["sl"]); rk = float(ps.get("risk0") or 0) or float(ps["qty0"]) * abs(e - sl)
    tp = float(ps.get("tp") or 0); d_ = 1 if ps["side"] == "Buy" else -1
    kena = "TP2" if tp and (h["keluar"] - tp) * d_ >= -0.003 * e else "SL" if (h["keluar"] - sl) * d_ <= 0.003 * e else "TUTUP"
    it = dict(id=f"{ps['sym']}#P{int(ps['t'])}", no=0, sym=ps["sym"], arah=ps["arah"], order="MARKET", entry=e, sl=sl, tp1=tp, tp2=tp, atr=abs(e - sl) / 2.5,
              tick=ps["tick"], sumber="kamu", nilai="ROBOT", created_ts=int(ps["t"] * 1000), last_ts=h["t"], fill_ts=int(ps["t"] * 1000), status="SELESAI", alert=[],
              lev=round(float(ps["qty0"]) * e / float(ps["mg"]), 1) if ps.get("mg") else None, usdt=round(float(ps["qty0"]) * e, 4), kelas="UTAMA", risk0=abs(e - sl),
              sisa=0.0, real=h["usd"] / rk if rk else 0.0, jalur="pantulan crash", pola="pantulan crash", skor=None, puncak=0.0, why=kena,
              result_r=round(h["usd"] / rk, 3) if rk else 0.0, exit=h["keluar"], closed_ts=h["t"], robot=True, sl_ok=True, otopsi=True)

    def f(d):
        if not any(c.get("id") == it["id"] for c in d.setdefault("closed", [])):
            d["closed"].append(it)
    lama = SY.uid_aktif()
    SY.pakai(str(uid))
    try:
        SY.ubah(f)
    finally:
        SY.pakai(lama)


def _teks_selesai(nm, ps, h):
    return (f"{'✅' if h['usd'] > 0 else '❌'} <b>AUTO {nm}</b> · {ps['sym'].replace('USDT', '')} {ps['arah']} selesai: <b>{h['usd']:+.2f} USDT</b>\n"
            f"Masuk {_hr(ps['entry'])}, keluar {_hr(h['keluar'])}. Sudah dipotong fee.")


def _susul_catat(uid, k, nm):
    """Hasil Bybit kadang terlambat beberapa detik sampai menit: dicoba lagi tiap menit, dilepas sesudah 2 hari."""
    out = []
    for ps in list(_akun(_baca(), uid).get("belum_catat") or []):
        h = _hasil_tutup(k, ps)
        if not h and time.time() - float(ps.get("selesai_t") or 0) < 2 * 86400:
            continue
        if h:
            _catat_pantul(uid, ps, h)
            out.append(_teks_selesai(nm, ps, h))
        ubah(lambda d: _akun(d, uid).update(belum_catat=[x for x in _akun(d, uid).get("belum_catat") or [] if (x["sym"], x["t"]) != (ps["sym"], ps["t"])]))
    return out


def _selesai_pantul(uid, k, ps, nm):
    """Posisi PANTULAN selesai: catat dengan hasil asli, atau masukkan antrean kalau Bybit belum memberi hasil. Return teks atau ''."""
    h = _hasil_tutup(k, ps)
    if h:
        _catat_pantul(uid, ps, h)
        return _teks_selesai(nm, ps, h)
    ubah(lambda d: _akun(d, uid).setdefault("belum_catat", []).append(dict(ps, selesai_t=int(time.time()))))
    return ""


def _ledger(uid):
    import qse_saya as SY
    return SY._baca(SY._path_uid(str(uid)))


TAMBAH = dict(min_r=0.85, maks_r=1.5, jam=4, coba=3)          # QC 191: jendela harga (R dari entry), umur sejak +1R, jumlah percobaan


def _aturan_tambah(a, ps):
    """QC 191/193: (R saat ditambah, x lot awal) untuk posisi ini, None kalau tidak ditambah. Saklar QSE_TAMBAH_LAIN=0 mematikan bagian QC 193."""
    pf = profil(a)
    if ps.get("trend") or ps.get("pantul") or ps.get("vb"):
        return None
    if ps.get("besar"):
        w = float(pf.get("tambah_lot") or 0)
        return (1.0, w) if w and ps.get("side") == "Buy" else None
    if os.environ.get("QSE_TAMBAH_LAIN", "1") == "0":
        return None
    return (pf.get("tambah_lain") or {}).get(("TELAT" if ps.get("telat") else "LAPIS", "LONG" if ps.get("side") == "Buy" else "SHORT"))


def _tambah_lot(uid, a, link, ps, p, it, k, now, av):
    """QC 191: LEGEND/IMORTAL LONG yang TP 20%-nya sudah kena dan SL Bybit sudah di entry ditambah lot (profil tambah_lot x lot awal), sekali saja.
    QC 193: juga LAPIS dan TELAT (tambah_lain), LONG dan SHORT. SL wajib sudah di entry, jendela 4 jam sejak harga pertama kali sampai.
    Kalau pencatatan gagal, _kawal menjual kelebihan lot di menit berikutnya, jadi posisi tidak pernah membesar diam-diam. Return teks atau ''."""
    at = _aturan_tambah(a, ps)
    if not at or ps.get("tq") or int(ps.get("tcoba") or 0) >= TAMBAH["coba"]:
        return ""
    if not a.get("aktif") or a.get("pause") or a.get("hari", {}).get("stop"):
        return ""
    hr, w = at
    L = ps["side"] == "Buy"; d_ = 1 if L else -1; lawan = "Sell" if L else "Buy"
    if ps.get("besar"):
        tts = float(it.get("tps_ts") or 0); tts = tts / 1000 if tts > 1e11 else tts
        if not tts or now - tts > TAMBAH["jam"] * 3600:
            return ""
    e, sl0, sl_ex = float(ps["entry"]), float(ps["sl"]), float(p.get("stopLoss") or 0)
    rk = (e - sl0) * d_
    if rk <= 0 or sl_ex <= 0 or (sl_ex - e) * d_ < -max(ps["tick"], 0.05 * rk):          # SL Bybit belum di entry: tunggu
        return ""
    px = float(p.get("markPrice") or 0) or harga_bybit(ps["sym"], getattr(k, "S", None))
    if not (hr - 1 + TAMBAH["min_r"] <= (px - e) * d_ / rk <= hr - 1 + TAMBAH["maks_r"]):
        return ""
    if not ps.get("besar"):          # jendela waktu sejak pertama kali harga sampai di R ini
        t1 = float(ps.get("tl_t") or 0)
        if not t1:
            ubah(lambda d: _akun(d, uid)["posisi"][link].update(tl_t=int(now)))
        elif now - t1 > TAMBAH["jam"] * 3600:
            return ""
    info = info_koin(ps["sym"], getattr(k, "S", None))
    q = _bulat_bawah(ps["qty0"] * w, ps["step"])
    lev = max(float(p.get("leverage") or 20), 1)
    if q < info["qmin"] or q * px < max(info["nmin"], 5.0) or q * px / lev > av * 0.95:
        return ""
    n = int(ps.get("tcoba") or 0) + 1
    ubah(lambda d: _akun(d, uid)["posisi"][link].update(tcoba=n))          # dicatat SEBELUM order supaya tidak pernah dobel
    lama = float(p["size"])
    k.order(symbol=ps["sym"], side=ps["side"], orderType="Limit", qty=_fmt(q, ps["step"]), price=_fmt_px(px * (1 + d_ * BATAS["slip_maks"] / 100), ps["tick"]),
            timeInForce="IOC", orderLinkId=f"{link}t{n}")
    time.sleep(1.0)
    baru = next((x for x in k.posisi(ps["sym"]) if x.get("side") == ps["side"]), None)
    tq = round(float(baru["size"]) - lama, 10) if baru else 0.0
    if tq < ps["step"] * 0.5:
        return ""
    if float(baru.get("stopLoss") or 0) <= 0:          # SL wajib menjaga seluruh lot
        try:
            k.pasang_sl(ps["sym"], _fmt_px(max(sl_ex, e) if L else min(sl_ex, e), ps["tick"]), int(baru.get("positionIdx") or ps["idx"]))
        except BybitError as ex:
            k.order(symbol=ps["sym"], side=lawan, orderType="Market", qty=_fmt(tq, ps["step"]), reduceOnly=True)
            return f"⚠️ <b>AUTO {_nama(uid)}</b> · lot tambahan {ps['sym']} dibatalkan karena SL gagal dipasang ({ex.kode})."
    def ft(d):
        z = _akun(d, uid)
        z["posisi"][link].update(tq=tq, tsisa=float(it.get("sisa", 1.0)) or 1.0, mg=round(float(z["posisi"][link].get("mg") or 0) + tq * px / lev, 4))
        _catat(z, f"TAMBAH {ps['sym']} {ps['arah']} qty {tq:g} di {px:g}")
    ubah(ft)
    ps.update(tq=tq, tsisa=float(it.get("sisa", 1.0)) or 1.0)
    return (f"➕ <b>AUTO {_nama(uid)}</b> · {ps['sym']} {ps['arah']} sudah +{(px - e) * d_ / rk:.1f}R, lot ditambah {tq:g} di {px:g}. SL semua lot tetap di harga entry awal.")


def _kawal(uid, k):
    out = []
    nm = _nama(uid)
    now = time.time()
    eq, av_ = k.ekuitas()
    def fh(d):
        a = _akun(d, uid); h = a["hari"]; tg = _hari_wib(now)
        if h.get("tgl") != tg:
            a["hari"] = h = dict(tgl=tg, eq0=eq, stop=False)
        a["puncak"] = max(float(a.get("puncak") or 0), eq)
        if not h.get("stop") and h.get("eq0") and eq <= h["eq0"] * (1 - harian(a) / 100):
            h["stop"] = True
            return True
        return False
    if ubah(fh):
        out.append(f"🛑 <b>AUTO {nm}</b>: ekuitas turun {harian(_akun(_baca(), uid)):g}% hari ini (pengaman bencana). "
                   "Tidak membuka posisi baru sampai besok 00:00 WIB. Posisi yang jalan tetap dikawal SL.")
    a = _akun(_baca(), uid)
    if a.get("belum_catat"):
        out += _susul_catat(uid, k, nm)
    if not a.get("posisi"):
        return out
    nyata = {(p["symbol"], p["side"]): p for p in k.posisi()}
    try:
        led = _ledger(uid)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:ledger", ex)
        return out
    buka_led = led.get("open", {})
    selesai = []
    for link, ps in list(a["posisi"].items()):
        p = nyata.get((ps["sym"], ps["side"]))
        it = buka_led.get(ps.get("ledger") or "")
        lawan = "Sell" if ps["side"] == "Buy" else "Buy"
        if not p:          # posisi sudah tidak ada di Bybit (SL, TP, atau ditutup manual)
            k.batal_semua(ps["sym"])
            selesai.append(link); _HASIL.pop(str(uid), None)
            if ps.get("pantul"):
                teks_ = _selesai_pantul(uid, k, ps, nm)
            else:
                h_ = _hasil_tutup(k, ps)
                if it:
                    _tutup_ledger(uid, ps["sym"], h_ and h_["keluar"])          # QC 197: buku robot memakai harga keluar asli, bukan harga sekarang
                teks_ = _teks_selesai(nm, ps, h_) if h_ else ""
            out.append(teks_ or f"🤖 <b>AUTO {nm}</b> · {ps['sym']} {ps['arah']} sudah selesai di Bybit. Hasilnya ada di menu 📊 Status.")
            continue
        size = float(p["size"])
        if not ps.get("ledger"):          # tidak tercatat di buku robot: hanya dijaga SL Bybit, tidak ditutup otomatis
            if not float(p.get("stopLoss") or 0):
                try:
                    k.pasang_sl(ps["sym"], _fmt_px(ps["sl"], ps["tick"]), int(p.get("positionIdx") or ps["idx"]))
                    out.append(f"🤖 <b>AUTO {nm}</b> · SL {ps['sym']} hilang di Bybit, dipasang lagi di {_fmt_px(ps['sl'], ps['tick'])}.")
                except BybitError as ex:
                    out.append(f"🚨 <b>AUTO {nm}: {ps['sym']} TANPA SL</b> di Bybit dan gagal dipasang ({ex.kode}). Pasang SL sekarang.")
            if ps.get("pantul"):          # QC 193: TP dijaga, tutup sesudah 7 hari
                try:
                    if now - float(ps.get("t") or now) >= 7 * 86400:
                        k.batal_semua(ps["sym"])
                        k.order(symbol=ps["sym"], side=lawan, orderType="Market", qty=_fmt(size, ps["step"]), reduceOnly=True)
                        selesai.append(link)
                        out.append(f"🤖 <b>AUTO {nm}</b> · {ps['sym']} PANTULAN CRASH ditutup, sudah 7 hari.")
                        _HASIL.pop(str(uid), None)
                        t7 = _selesai_pantul(uid, k, ps, nm)
                        if t7:
                            out.append(t7)
                    elif ps.get("tp") and not float(p.get("takeProfit") or 0):
                        k.pasang_tp(ps["sym"], _fmt_px(ps["tp"], ps["tick"]), int(p.get("positionIdx") or ps["idx"]))
                except BybitError as ex:
                    __import__("config").diam("qse_auto.py:pantul_kawal", ex)
            continue
        if not it:          # catatan robot menutup posisi ini (batas waktu, jam ke-12, sinyal batal, TP jalur)
            try:
                k.batal_semua(ps["sym"])
                k.order(symbol=ps["sym"], side=lawan, orderType="Market", qty=_fmt(size, ps["step"]), reduceOnly=True)
                selesai.append(link)
                out.append(f"🤖 <b>AUTO {nm}</b> · {ps['sym']} {ps['arah']} DITUTUP di Bybit mengikuti keputusan robot.")
            except BybitError as ex:
                out.append(f"⚠️ <b>AUTO {nm}</b> · gagal menutup {ps['sym']} ({ex.kode}). Akan dicoba lagi menit berikutnya.")
            continue
        # sisa posisi mengikuti catatan (TP sebagian dari robot)
        sisa_ = float(it.get("sisa", 1.0))
        target = ps["qty0"] * sisa_ + float(ps.get("tq") or 0) * min(1.0, sisa_ / float(ps.get("tsisa") or 1.0))          # QC 191: lot tambahan ikut porsi
        lebih = _bulat_bawah(size - target, ps["step"])
        if lebih >= ps["step"] and lebih > 0 and size - lebih > 0:
            try:
                k.order(symbol=ps["sym"], side=lawan, orderType="Market", qty=_fmt(lebih, ps["step"]), reduceOnly=True)
                out.append(f"🤖 <b>AUTO {nm}</b> · {ps['sym']} ambil untung sebagian {lebih:g} mengikuti robot.")
            except BybitError as ex:
                __import__("config").diam("qse_auto.py:sebagian", ex)
        # SL hanya digeser ke arah aman
        sl_led = float(it.get("sl") or 0); sl_ex = float(p.get("stopLoss") or 0)
        L = ps["side"] == "Buy"
        if sl_led > 0:
            lebih_aman = (sl_ex <= 0) or (sl_led > sl_ex if L else sl_led < sl_ex)
            if lebih_aman and abs(sl_led - sl_ex) >= ps["tick"]:
                try:
                    k.pasang_sl(ps["sym"], _fmt_px(sl_led, ps["tick"]), int(p.get("positionIdx") or ps["idx"]))
                    out.append(f"🤖 <b>AUTO {nm}</b> · SL {ps['sym']} digeser ke {_fmt_px(sl_led, ps['tick'])} di Bybit.")
                except BybitError as ex:
                    if sl_ex <= 0:
                        out.append(f"🚨 <b>AUTO {nm}: {ps['sym']} TANPA SL</b> di Bybit dan gagal dipasang ({ex.kode}). Cek Bybit sekarang.")
                    else:
                        __import__("config").diam("qse_auto.py:geser_sl", ex)
        if lebih < ps["step"]:          # QC 191: hanya kalau TP 20% sudah benar-benar terisi
            try:
                t_ = _tambah_lot(uid, a, link, ps, p, it, k, now, av_)
                if t_:
                    out.append(t_)
            except Exception as ex:
                __import__("config").diam("qse_auto.py:tambah_lot", ex)
    if selesai:
        def fs(d):
            a2 = _akun(d, uid)
            for l_ in selesai:
                ps_ = a2["posisi"].pop(l_, None)
                if ps_:
                    _catat(a2, f"SELESAI {ps_['sym']} {ps_['arah']}")
        ubah(fs)
    return out


def _tutup_ledger(uid, sym, harga=None):
    try:
        import qse_saya as SY
        SY.pakai(uid)
        try:
            if harga:
                SY.tutup([sym, f"{harga:.10g}"])
            if not harga or any(v["sym"] == sym for v in SY._load()["open"].values()):          # harga asli ditolak buku: pakai harga sekarang
                SY.tutup([sym])
        finally:
            SY.pakai(None)
    except Exception as ex:
        __import__("config").diam("qse_auto.py:tutup_ledger", ex)


# ---------- perintah /auto ----------
def _hr(x):
    """Harga ringkas 4-5 angka penting, tanpa notasi ilmiah."""
    x = float(x or 0)
    if x >= 1000:
        return f"{x:,.1f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if not x:
        return "-"
    return f"{x:.{max(0, 3 - int(math.floor(math.log10(abs(x)))))}f}".rstrip("0").rstrip(".") if x < 1 else f"{x:.4g}"


def _jalur(x):
    if x.get("pantul"):
        return "SHORT saat BTC crash"
    if x.get("vb"):
        return "SHORT vonis baru (kecil)"
    if x.get("telat"):
        return "TELAT PULLBACK"
    if x.get("trend"):
        return "TEMBUS TRENDLINE"
    return "LEGEND / IMORTAL" if x.get("besar") else f"LAPIS {x.get('lapis') or '-'}"


def baris_posisi(p, a):
    """QC 195: satu posisi Bybit dalam bahasa sederhana. p = baris /v5/position/list."""
    L = p.get("side") == "Buy"; d_ = 1 if L else -1
    q, e = float(p.get("size") or 0), float(p.get("avgPrice") or 0)
    now_ = float(p.get("markPrice") or 0); pnl = float(p.get("unrealisedPnl") or 0)
    sl, tp = float(p.get("stopLoss") or 0), float(p.get("takeProfit") or 0)
    x = next((z for z in a.get("posisi", {}).values() if z["sym"] == p["symbol"]), None)
    hasil = lambda h: (h - e) * d_ * q
    pct = lambda h: abs(h / e - 1) * 100 if e else 0
    rows = [f"{'🟢' if L else '🔴'} <b>{p['symbol'].replace('USDT', '')} {'LONG' if L else 'SHORT'}</b> · {('🤖 ' + _jalur(x)) if x else '✋ entry manual'}",
            f"Untung kalau harga {'NAIK' if L else 'TURUN'}",
            f"Ukuran: {q * e:.2f} USDT" + (f", leverage {float(p['leverage']):g}x" if p.get("leverage") else ""),
            f"Harga masuk: {_hr(e)}" + (f" → sekarang {_hr(now_)}" if now_ else ""),
            f"{'✅ Untung' if pnl >= 0 else '🔻 Rugi'} sementara: <b>{pnl:+.2f} USDT</b>"]
    if sl:
        h = hasil(sl)
        rows.append(f"🛑 SL {_hr(sl)} ({pct(sl):.1f}% dari harga masuk): " + (f"rugi {-h:.2f} USDT" if h < -0.005 else f"aman, sisa untung {h:.2f} USDT" if h > 0.005 else "impas"))
    else:
        rows.append("🛑 <b>BELUM ADA SL</b>, pasang di Bybit sekarang")
    if tp:
        rows.append(f"🎯 TP {_hr(tp)} ({pct(tp):.1f}% dari harga masuk): untung {hasil(tp):.2f} USDT")
    elif x:
        rows.append("🎯 TP: diatur robot (TP sebagian, lalu SL digeser mengikuti untung)")
    if x and x.get("pantul") and x.get("t"):
        rows.append("⏳ Ditutup paling lambat " + time.strftime("%d/%m %H:%M WIB", time.gmtime(x["t"] + 7 * 86400 + 7 * 3600)))
    return "\n".join(rows)


def _ringkas(uid, a):
    """QC 195: status auto entry: saldo, posisi per koin, lalu apa yang sedang ditunggu robot. Rincian lain di /auto atur."""
    pf = profil(a)
    st = "⏸ PAUSE" if a.get("pause") else "nyala" if a.get("aktif") else "⏹ MATI"
    rows = [f"🤖 <b>AUTO ENTRY · {_nama(uid)}</b>",
            f"{'🟢 LIVE' if a.get('live') else '🧪 SIMULASI (tanpa order)'} · <b>{st}</b> · {pf['nama'].split(' (')[0]}"]
    ps = []
    if kunci(uid):
        try:
            k = Klien(uid); eq, av = k.ekuitas()
            ps = k.posisi()
            rows.append(f"💰 Saldo {eq:.2f} USDT, bebas {av:.2f} USDT")
        except BybitError as ex:
            rows.append(f"⚠️ Saldo Bybit gagal dibaca ({ex.kode}: {html_aman(ex.pesan)})")
    else:
        rows.append(f"❌ Kunci API belum ada (isi .env di VPS: BYBIT_KEY_{uid} dan BYBIT_SECRET_{uid})")
    if float(a.get("modal") or 0) > 0:
        rows.append(f"Bot memakai maksimal {float(a['modal']):g} USDT")
    rows += ["", f"📌 <b>POSISI JALAN: {len(ps)}</b>" if ps else "📌 Tidak ada posisi jalan"]
    for p in ps:
        rows += [baris_posisi(p, a), ""]
    if not ps:
        rows.append("")
    v = btc30() if a.get("aktif") else None
    if v is not None and v < -BATAS["btc30_lawan"]:
        rows.append(f"🧭 BTC turun {abs(v):.0f}% dalam 30 hari. " + ("Sinyal biasa ditahan, robot hanya mencari SHORT saat crash (maks "
                    f"{BATAS['pantul_maks']} posisi)." if pantul_nyala(a) else ("Sinyal biasa ditahan. " if pf.get("crash_short") else "LONG ditahan, SHORT biasa masih boleh. ")
                    + f"Akun ini tidak ikut SHORT crash: {tidak_ikut_pantul(a) or 'fitur mati'}."))
    elif v is not None and v > BATAS["btc30_lawan"]:
        rows.append(f"🧭 BTC naik {v:.0f}% dalam 30 hari. SHORT ditahan, robot hanya mengambil LONG.")
    elif v is not None:
        rows.append("🧭 BTC normal, LONG dan SHORT boleh masuk.")
    if not any(v_ is pf for v_ in (PROFIL[n] for n in PILIHAN)):
        rows.append("ℹ️ Kamu memakai profil lama. Tiga profil baru ada di tombol bawah.")
    return "\n".join(rows).strip()


def _atur(uid, a):
    """QC 195: rincian pengaturan yang dulu memenuhi layar status."""
    pf = profil(a)
    f = lambda x: f"{x:.2g}%"
    lev = min(int(pf.get("lev_paksa") or a.get("lev") or 1), BATAS["lev_maks_mutlak"])
    rows = [f"⚙️ <b>PENGATURAN AUTO ENTRY · {_nama(uid)}</b>", f"Profil: <b>{pf['nama'].split(' (')[0]}</b>", "",
            "<b>Rugi per trade kalau kena SL</b> (dari saldo)", f"👑 LEGEND {f(pf['legend'])} · 🏎 IMORTAL {f(pf['imortal'])}",
            f"💎 LAPIS 1 {f(pf[1])} · 🔷 LAPIS 2 {f(pf[2])} · 🟢 LAPIS 3 {f(pf[3])}"]
    if pf.get("pantul"):
        rows.append(f"🪂 SHORT pantulan crash {f(pf.get('pantul_risiko', BATAS['pantul_risiko']))}, maks {BATAS['pantul_maks']} posisi: <b>{'nyala' if pantul_nyala(a) else 'mati'}</b>")
    if pf.get("vonis_risiko"):
        rows.append(f"🔻 SHORT vonis baru {f(pf['vonis_risiko'])}: <b>{'nyala' if vonis_nyala(a) else 'mati'}</b>")
    rows += ["", "<b>Pengaman</b>", (f"Total risiko semua posisi maks {pf['risiko_total']:.0f}% saldo, jumlah posisi tidak dibatasi" if pf.get("risiko_total")
             else "Jumlah posisi dibatasi margin" if pf.get("max_margin") else f"Maks {pf.get('posisi') or BATAS['maks_posisi']} posisi"),
             f"Berhenti entry hari itu kalau rugi {harian(a):g}%", f"Leverage maks {lev}x",
             "🗓 LONG hari Minggu: " + ("<b>diambil</b>" if a.get("minggu_ambil") or os.environ.get("QSE_MINGGU_LONG", "1") == "0" else "<b>ditahan</b> (rugi 6 dari 6 tahun di uji)")]
    return "\n".join(rows)


def _teks_pilihan(n):
    _, nama, uk, b12, d12, j25, t21, d21 = PILIHAN[n]
    pf = PROFIL[n]
    return (f"{nama}: risiko {uk}. LEGEND {pf['legend']:.2g}%, IMORTAL {pf['imortal']:.2g}%, LAPIS 1 {pf[1]:.2g}%, total semua posisi maks {pf['risiko_total']:.0f}% saldo. "
            "Posisi yang sudah untung ditambah (LEGEND dan IMORTAL setengah lot). Aturannya sama untuk ketiga profil PRO, termasuk SHORT pantulan saat BTC crash (QC 193) dan SHORT vonis baru yang kecil (QC 196).\n\n"
            f"Uji modal 100 USDT, sudah dipotong biaya:\n12 bulan terakhir jadi {b12}, turun terdalam {d12}\nJan 2025 sampai Des 2026 jadi {j25}\n"
            f"Tahun sulit 2021 jadi {t21}, turun terdalam {d21}\n\nTekan ✅ Ya dalam 30 detik.")


def perintah(uid, args):
    """/auto ... untuk akun pengirim sendiri. uid = id Telegram pengirim."""
    if not uid:
        return "Perintah /auto harus dikirim dari akun Telegram pribadi (bukan tombol bersama)."
    uid = str(uid)
    args = [x.upper() for x in (args or [])]
    sub = args[0] if args else ""
    angka = None
    if len(args) > 1:
        try:
            angka = float(args[1].replace(",", ".").rstrip("X"))
        except ValueError:
            angka = None
    now = time.time()
    if sub in ("", "STATUS", "SALDO"):
        return _ringkas(uid, _akun(_baca(), uid))
    if sub in ("ATUR", "PENGATURAN", "DETAIL"):
        return _atur(uid, _akun(_baca(), uid))
    if sub == "MODAL" and len(args) > 1 and args[1] in ("SALDO", "OTOMATIS", "AUTO", "BYBIT"):
        ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="MODAL", nilai=0.0, t=now)))
        return "Modal bot ikut SELURUH saldo USDT Bybit kamu (risiko 2%, 1%, 0.5% dihitung dari saldo itu)? Tekan ✅ Ya dalam 30 detik."
    if sub == "MODAL":
        if angka is None or angka < 0 or angka > 1e7:
            return "Format: /auto modal 100 (USDT yang boleh dipakai bot, bot tidak memakai lebih dari ini)."
        a = _akun(_baca(), uid)
        if angka > float(a.get("modal") or 0) and float(a.get("modal") or 0) > 0:
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="MODAL", nilai=angka, t=now)))
            return f"Naikkan modal bot ke {angka:g} USDT? Tekan ✅ Ya (atau ketik /auto ya) dalam 30 detik."
        ubah(lambda d: (_akun(d, uid).update(modal=angka), _catat(_akun(d, uid), f"modal {angka:g}")))
        return f"✅ Modal bot sekarang {angka:g} USDT."
    if sub in ("LEV", "LEVERAGE"):
        if angka is None or not (1 <= angka <= BATAS["lev_maks_mutlak"]):
            return f"Format: /auto lev 10 (1 sampai {BATAS['lev_maks_mutlak']}). Bot boleh memakai lebih rendah, tidak pernah lebih tinggi."
        a = _akun(_baca(), uid)
        if angka > float(a.get("lev") or 0):
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="LEV", nilai=int(angka), t=now)))
            return f"Naikkan leverage maksimal ke {int(angka)}x? Tekan ✅ Ya (atau ketik /auto ya) dalam 30 detik."
        ubah(lambda d: (_akun(d, uid).update(lev=int(angka)), _catat(_akun(d, uid), f"lev {int(angka)}")))
        return f"✅ Leverage maksimal sekarang {int(angka)}x."
    if sub in ("ON", "START", "NYALA"):
        ubah(lambda d: (_akun(d, uid).update(aktif=True, pause=False), _catat(_akun(d, uid), "on")))
        a = _akun(_baca(), uid)
        return ("✅ Auto entry NYALA dalam mode " + ("🟢 LIVE." if a.get("live") else "🧪 SIMULASI (tanpa order). Pantau beberapa hari, lalu /auto live.")
                + ("" if kunci(uid) or float(a.get("modal") or 0) >= 5 else "\n⚠️ Kunci API belum terbaca, simulasi memakai batas modal: isi /auto modal 40"))
    if sub == "MINGGU":          # QC 185: saklar LONG hari Minggu per akun
        ambil = len(args) > 1 and args[1] in ("AMBIL", "ON", "NYALA", "IZIN")
        ubah(lambda d: (_akun(d, uid).update(minggu_ambil=ambil), _catat(_akun(d, uid), f"minggu {'ambil' if ambil else 'tahan'}")))
        return ("🗓 LONG hari Minggu sekarang DIAMBIL. Aturan QC 185 mati untuk akun kamu." if ambil else
                "🗓 LONG hari Minggu sekarang DITAHAN (QC 185). Sinyal yang dilewati tetap dicatat bayangan di menu 🔍 Kenapa belum entry.")
    if sub == "PANTUL":          # QC 193
        mati = len(args) > 1 and args[1] in ("MATI", "OFF", "TAHAN")
        ubah(lambda d: (_akun(d, uid).update(pantul_mati=mati), _catat(_akun(d, uid), f"pantul {'mati' if mati else 'nyala'}")))
        return ("🪂 SHORT PANTULAN CRASH sekarang MATI. Posisi yang sudah jalan tetap dikawal." if mati else
                "🪂 SHORT PANTULAN CRASH sekarang NYALA (risiko 1%, maks 3 posisi, hanya saat BTC crash)."
                + ("" if profil(_akun(_baca(), uid)).get("pantul") else " Fitur ini hanya jalan di profil PRO AMAN, PRO SEDANG, dan MAX PRO."))
    if sub == "VONIS":          # QC 196
        mati = len(args) > 1 and args[1] in ("MATI", "OFF", "TAHAN")
        ubah(lambda d: (_akun(d, uid).update(vonis_mati=mati), _catat(_akun(d, uid), f"vonis {'mati' if mati else 'nyala'}")))
        return ("🔻 SHORT VONIS BARU sekarang MATI. Posisi yang sudah jalan tetap dikawal." if mati else
                "🔻 SHORT VONIS BARU sekarang NYALA (risiko kecil, hanya saat vonis pasar baru berubah ke SHORT)."
                + ("" if profil(_akun(_baca(), uid)).get("vonis_risiko") else " Fitur ini hanya jalan di profil PRO AMAN, PRO SEDANG, dan MAX PRO."))
    if sub == "PAUSE":
        ubah(lambda d: (_akun(d, uid).update(pause=True), _catat(_akun(d, uid), "pause")))
        return "⏸ Auto entry PAUSE: tidak membuka posisi baru. Posisi yang jalan tetap dikawal."
    if sub in ("STOP", "OFF"):
        ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="STOP", t=now)))
        return "Tutup SEMUA posisi otomatis di Bybit lalu matikan bot? Tekan ✅ Ya (atau ketik /auto ya) dalam 30 detik."
    if sub == "LIVE":
        if not kunci(uid):
            return f"Kunci API belum ada. Isi .env di VPS: BYBIT_KEY_{uid}=... dan BYBIT_SECRET_{uid}=..., lalu restart listener."
        ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="LIVE", t=now)))
        return ("⚠️ Mode LIVE memakai uang sungguhan di Bybit. Kartu LAPIS akan langsung di-entry dengan SL di Bybit. "
                "Tekan ✅ Ya (atau ketik /auto ya) dalam 30 detik untuk menyalakan.")
    if sub in ("COBA", "SIMULASI", "DRY"):
        ubah(lambda d: (_akun(d, uid).update(live=False), _catat(_akun(d, uid), "simulasi")))
        return "🧪 Mode SIMULASI: tidak ada order baru. Posisi yang sudah terbuka tidak dikawal otomatis lagi, kawal manual di Bybit."
    if sub == "YA":
        a = _akun(_baca(), uid); kf = a.get("konfirm") or {}
        if not kf or now - float(kf.get("t", 0)) > 30:
            ubah(lambda d: _akun(d, uid).pop("konfirm", None))
            return "Tidak ada yang menunggu konfirmasi, atau sudah lewat 30 detik."
        ubah(lambda d: _akun(d, uid).pop("konfirm", None))
        if kf["aksi"] == "MODAL":
            ubah(lambda d: (_akun(d, uid).update(modal=kf["nilai"]), _catat(_akun(d, uid), f"modal {kf['nilai']:g}")))
            return ("✅ Modal bot sekarang ikut saldo Bybit." if not kf["nilai"] else f"✅ Modal bot sekarang {kf['nilai']:g} USDT.")
        if kf["aksi"] == "LEV":
            ubah(lambda d: (_akun(d, uid).update(lev=kf["nilai"]), _catat(_akun(d, uid), f"lev {kf['nilai']}")))
            return f"✅ Leverage maksimal sekarang {kf['nilai']}x."
        if kf["aksi"] == "PROFIL":
            ubah(lambda d: (_akun(d, uid).update(profil=kf["nilai"]), _catat(_akun(d, uid), f"profil {kf['nilai']}")))
            return f"✅ Profil risiko sekarang {PROFIL[kf['nilai']]['nama']}."
        if kf["aksi"] == "LIVE":
            ubah(lambda d: (_akun(d, uid).update(live=True), _catat(_akun(d, uid), "LIVE")))
            return "🟢 Mode LIVE aktif. Pastikan /auto on dan /auto modal sudah benar."
        if kf["aksi"] == "STOP":
            return _stop(uid)
    if sub in ("RISIKO", "PROFIL"):
        pil = args[1] if len(args) > 1 else ""
        pil = {"LOW": "AMAN", "MEDIUM": "SEDANG", "HIGH": "AGRESIF", "TINGGI": "AGRESIF", "RENDAH": "AMAN", "LAMBO": "IMORTAL", "STABIL": "IMORTAL",
               "ALPHARDLOW": "ALPHARD_LOW", "ALPHARD+": "ALPHARD_LOW", "ALPHARD+LOW": "ALPHARD_LOW", "ALPHARDPLUS": "ALPHARD_LOW",
               "ALPHARDMAX": "ALPHARD_MAX", "MAX": "ALPHARD_MAX", "ALPHARDIQ": "ALPHARD_IQ", "IQ": "ALPHARD_IQ", "ALPHARD+LOWIQ": "ALPHARD_IQ",
               "ALPHARDMAXIQ": "ALPHARD_MAX_IQ", "MAXIQ": "ALPHARD_MAX_IQ", "MAXAMAN": "ALPHARD_MAX_AMAN", "AMANMAX": "ALPHARD_MAX_AMAN",
               "MAXPRO": "ALPHARD_MAX_PRO", "PRO": "ALPHARD_MAX_PRO", "PROAMAN": "PRO_AMAN", "PROSEDANG": "PRO_SEDANG", "QC190": "ALPHARD_MAX_PRO"}.get(pil, pil)
        if pil not in PROFIL:
            return "Pilih: /auto risiko proaman, prosedang, atau maxpro."
        if pil == "ALPHARD_MAX":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🚀 ALPHARD MAX: sama seperti ALPHARD + LOW, tapi TANPA batas slot. Robot entry terus sampai margin habis, leverage 20x "
                    "(rugi per trade tetap sesuai SL). Uji 12 bulan dari 150: jadi 2.084 (ALPHARD + LOW di 20x: 1.962), 6 bulan 1.303 (731), "
                    "sekitar 5% lebih banyak trade. TAPI turun terdalam 12 bulan 59% (ALPHARD + LOW 43%). Tekan ✅ Ya dalam 30 detik.")
        if pil in PILIHAN:          # QC 195
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return _teks_pilihan(pil)
        if pil == "ALPHARD_MAX_AMAN":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🛡🚀 MAX AMAN: slot LAPIS, TELAT dan TRENDLINE tanpa batas (entry sampai margin habis, 20x) seperti ALPHARD MAX, "
                    "tapi LEGEND/IMORTAL maksimal 2 posisi. LEGEND 20%, IMORTAL 10% (QC 189), keduanya turun 4x kalau OTAK IQ menilai lemah. "
                    "Uji modal 100 (mesin keluar live): tahun buruk Des 2025 - Des 2026 jadi 272, turun terdalam 46%. "
                    "Tahun bagus Des 2024 - Des 2025 jadi 2.147, turun terdalam 25%. Tekan ✅ Ya dalam 30 detik.")
        if pil == "ALPHARD_MAX_IQ":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🚀🧠 ALPHARD MAX IQ: sama dengan ALPHARD MAX (tanpa batas slot, entry sampai margin habis, 20x), tapi kalau OTAK IQ menilai "
                    "sinyal besar LEMAH, risikonya turun dari 20% ke 5%. Uji dari 150: tahun buruk Nov25-Okt26 jadi 200 (MAX 119), tahun bagus "
                    "Nov24-Okt25 jadi 27.551 (MAX 27.558), dua tahun Jan 2025 sampai sekarang 4.425 (MAX 3.773) dengan turun terdalam 68% (77%). "
                    "Tekan ✅ Ya dalam 30 detik.")
        if pil == "ALPHARD_IQ":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🧠 ALPHARD + LOW IQ: sama dengan ALPHARD + LOW (LEGEND/IMORTAL 20%, LAPIS 1/0.5/0.25%, TELAT 2%, TRENDLINE 1%), "
                    "tapi kalau OTAK IQ menilai sinyal besar LEMAH, risikonya turun ke 10%. Uji dari 150: tahun buruk seperti 2026 jadi 222 "
                    "(ALPHARD + LOW 168), tahun bagus seperti 2025 jadi 1.930 (2.384), dua tahun Jan 2025 sampai sekarang 1.527 (1.394) "
                    "dengan turun terdalam 66% (71%). Tekan ✅ Ya dalam 30 detik.")
        if pil == "ALPHARD_LOW":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🚐 ALPHARD + LOW: 👑 LEGEND dan 🏎 IMORTAL risiko 20% (2 slot besar), LAPIS 1/2/3 risiko 1% / 0.5% / 0.25% (12 slot biasa). "
                    "Plus OTAK IQ di LAPIS biasa, TELAT PULLBACK 2%, dan 📐 TEMBUS TRENDLINE 1% (5 slot sendiri). Sekitar 15 trade per minggu. Uji 12 bulan dari 150: jadi 1.974 (HIGH 740), turun terdalam 43% (HIGH 59%), "
                    "bulan terburuk di uji -57%. Tekan ✅ Ya dalam 30 detik.")
        if pil == "ALPHARD":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🚐 ALPHARD: maks 2 posisi, HANYA 👑 LEGEND dan 🏎 IMORTAL, risiko 20% saldo per posisi kalau kena SL. "
                    "Uji dari 150 USDT: 12 bulan jadi 810 (HIGH 627), turun terdalam 61% (HIGH 64%), bulan terburuk -45%. "
                    "Sekitar 2-3 entry per minggu. Tekan ✅ Ya dalam 30 detik.")
        if pil == "IMORTAL":
            ubah(lambda d: (_akun(d, uid).update(profil=pil), _catat(_akun(d, uid), f"profil {pil}")))
            return ("✅ Profil 🏎 IMORTAL LAMBO: bot HANYA entry kartu IMORTAL (sekitar 1 per 3 hari), risiko 4% per trade. "
                    "Uji 12 bulan: rata +10.6% per bulan, turun terdalam 22%, bulan terburuk -9.7%.")
        if pil == "AGRESIF":
            ubah(lambda d: _akun(d, uid).update(konfirm=dict(aksi="PROFIL", nilai=pil, t=now)))
            return ("🔥 AGRESIF: LAPIS 1 risiko 4% per trade (LAPIS 2 1%, LAPIS 3 0.5%, LEGEND 8%, IMORTAL 6%). Uji 12 bulan dari 150: "
                    "jadi 627 (sedang 534), tapi turun terdalam 64% (sedang 41%), run_v330. Tekan ✅ Ya dalam 30 detik.")
        ubah(lambda d: (_akun(d, uid).update(profil=pil), _catat(_akun(d, uid), f"profil {pil}")))
        return f"✅ Profil risiko sekarang {PROFIL[pil]['nama']}."
    if sub == "RIWAYAT":
        return riwayat(uid, int(angka or 10))
    if sub in ("KENAPA", "CEK"):          # QC 180
        return kenapa(uid)
    return _ringkas(uid, _akun(_baca(), uid))


def _stop(uid):
    rows = []
    a = _akun(_baca(), uid)
    if a.get("live") and kunci(uid):
        try:
            k = Klien(uid)
            nyata = {(p["symbol"], p["side"]): p for p in k.posisi()}
            for link, ps in a.get("posisi", {}).items():
                p = nyata.get((ps["sym"], ps["side"]))
                k.batal_semua(ps["sym"])
                if p:
                    try:
                        k.order(symbol=ps["sym"], side="Sell" if ps["side"] == "Buy" else "Buy", orderType="Market",
                                qty=_fmt(float(p["size"]), ps["step"]), reduceOnly=True)
                        rows.append(f"• {ps['sym']} ditutup")
                    except BybitError as ex:
                        rows.append(f"• {ps['sym']} GAGAL ditutup ({ex.kode}), tutup manual di Bybit")
                _tutup_ledger(uid, ps["sym"])
        except BybitError as ex:
            rows.append(f"Bybit tidak bisa dihubungi ({ex.kode}). Tutup posisi manual di Bybit.")
    ubah(lambda d: (_akun(d, uid).update(aktif=False, pause=False, posisi={}), _catat(_akun(d, uid), "STOP")))
    return "⏹ Auto entry DIMATIKAN." + ("\n" + "\n".join(rows) if rows else "")


def riwayat(uid, n=10):
    n = max(1, min(int(n), 50))
    a = _akun(_baca(), uid)
    rows = [f"📜 <b>RIWAYAT AUTO · {_nama(uid)}</b>"]
    if a.get("live") and kunci(uid):
        try:
            for x in Klien(uid).pnl_tutup(n):
                rows.append(f"• {x.get('symbol')} {_arah_tutup(x)} qty {x.get('qty')} · "
                            f"masuk {x.get('avgEntryPrice')} keluar {x.get('avgExitPrice')} · <b>{float(x.get('closedPnl') or 0):+.2f} USDT</b>")
        except BybitError as ex:
            rows.append(f"Riwayat Bybit gagal dibaca ({ex.kode}).")
    else:
        for x in (a.get("bayangan") or [])[-n:][::-1]:
            rows.append(f"• 🧪 {time.strftime('%d/%m %H:%M', time.gmtime(x['t'] + 7 * 3600))} {x['sym']} {x['arah']} di {x['px']:g}, SL {x['sl']:g}, "
                        f"risiko {x['risiko']:g} USDT (simulasi)")
    for t_, teks in (a.get("log") or [])[-n:][::-1]:
        rows.append(f"  {time.strftime('%d/%m %H:%M', time.gmtime(t_ + 7 * 3600))} {teks}")
    return "\n".join(rows) if len(rows) > 1 else rows[0] + "\nBelum ada catatan."
