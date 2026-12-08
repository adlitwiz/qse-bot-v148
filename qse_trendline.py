"""QSE v150 QC 180 TEMBUS TRENDLINE 4J untuk auto entry (riset/upgrade/run_v165.py, run_v349_uji.py, run_v350_trend.py).
Aturan sama persis dengan juara v165 yang dipilih HANYA dari latih 2023-2024:
  1. Pivot high fractal K=5 (high tertinggi 5 candle kiri dan kanan). Garis resistance turun dari dua pivot high terakhir yang sudah
     terkonfirmasi (pivot <= candle sekarang - 5), jarak antar pivot minimal 5 candle, keduanya dalam 150 candle terakhir, pivot kedua lebih rendah.
  2. Candle 4J tutup DI ATAS garis, candle sebelumnya belum (tembus pertama).
  3. Saringan: kemiringan garis per candle >= 0.1 ATR(14), volume >= 1.5x rata 20 candle sebelumnya, jarak tutup di atas garis >= 30%
     rentang candle, harga tutup di atas EMA 200.
  4. LONG MARKET di harga tutup. SL 1.5 ATR. Keluar memakai aturan v150 robot (TP 20% di +0.5R lalu SL ke entry, jam 12, 30 jam).
Hasil uji ada di docstring fungsi kandidat() dan di riset/v150/QC_v150.txt (QC 180)."""
import numpy as np
import pandas as pd

K, S, MAKS_JARAK, SLOPE_MIN, VOL_MIN, BODY_MIN, SL_ATR = 5, 5, 150, 0.1, 1.5, 0.3, 1.5


def atr(h, l, c, n=14):
    pc = np.r_[c[0], c[:-1]]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    o = np.empty(len(tr))
    o[0] = tr[0]
    for i in range(1, len(tr)):
        o[i] = o[i - 1] + (tr[i] - o[i - 1]) / n
    return o


def pivot_high(h, k=K):
    n = len(h)
    ph = np.zeros(n, bool)
    for i in range(k, n - k):
        ph[i] = h[i] == h[i - k:i + k + 1].max()
    return ph


def kejadian(h, l, c, v, mulai=250, hanya=None, arah=1, slope_min=None, vol_min=None, body_min=None, ema=True):
    """Semua tembus trendline yang lolos saringan. arah=1 LONG (garis resistance turun dari pivot high, tutup di atas, di atas EMA 200).
    arah=-1 SHORT, cermin (garis support naik dari pivot low, tutup di bawah, di bawah EMA 200). hanya = indeks candle tertentu (live).
    Parameter saringan None = nilai juara v165. Return list dict(i, slope, garis, body, vol, atr)."""
    slope_min = SLOPE_MIN if slope_min is None else slope_min
    vol_min = VOL_MIN if vol_min is None else vol_min
    body_min = BODY_MIN if body_min is None else body_min
    h, l, c, v = (np.asarray(x, float) for x in (h, l, c, v))
    if arah == -1:          # cermin: harga dibalik, LOW jadi HIGH
        h, l, c = -l, -h, -c
    n = len(c)
    if n < mulai + 1:
        return []
    a = atr(h, l, c)
    e200 = pd.Series(c).ewm(span=200, adjust=False).mean().values
    va = pd.Series(v).shift(1).rolling(20).mean().values
    piv = np.nonzero(pivot_high(h))[0]
    out = []
    rentang = range(mulai, n) if hanya is None else [hanya]
    for i in rentang:
        if i < mulai or i >= n:
            continue
        j2 = np.searchsorted(piv, i - K, side="right") - 1
        if j2 < 1:
            continue
        p2 = piv[j2]
        if p2 < i - MAKS_JARAK:
            continue
        j1 = j2 - 1
        while j1 >= 0 and p2 - piv[j1] < S:
            j1 -= 1
        if j1 < 0 or piv[j1] < i - MAKS_JARAK:
            continue
        p1 = piv[j1]
        if not h[p2] < h[p1]:
            continue
        m = (h[p2] - h[p1]) / (p2 - p1)
        ln, lp = h[p2] + m * (i - p2), h[p2] + m * (i - 1 - p2)
        if not (c[i] > ln and c[i - 1] <= lp):
            continue
        slope = abs(m) / max(a[i], 1e-12)
        rng = max(h[i] - l[i], 1e-12)
        body = (c[i] - ln) / rng
        vol = v[i] / va[i] if va[i] and np.isfinite(va[i]) and va[i] > 0 else 0.0
        if slope >= slope_min and vol >= vol_min and body >= body_min and (c[i] > e200[i] or not ema):
            out.append(dict(i=i, slope=float(slope), garis=float(ln * arah), body=float(body), vol=float(vol), atr=float(a[i])))
    return out


def kandidat(df):
    """Live: df candle 4J yang SUDAH TUTUP (open, high, low, close, volume), minimal 260 candle, sebaiknya 500 (EMA 200 dan ATR stabil).
    Return dict(entry, sl, atr, ...) kalau candle terakhir tembus trendline, else None.
    Uji (run_v350_trend.py, data Binance 152 koin, biaya dipotong, keluar aturan v150): lihat riset/v150/QC_v150.txt QC 180."""
    if df is None or len(df) < 260:
        return None
    h, l, c, v = (df[k].values.astype(float) for k in ("high", "low", "close", "volume"))
    ev = kejadian(h, l, c, v, hanya=len(c) - 1)
    if not ev:
        return None
    e = ev[0]
    sl = c[-1] - SL_ATR * e["atr"]
    if sl <= 0 or (c[-1] - sl) / c[-1] > 0.15:
        return None
    return dict(entry=float(c[-1]), sl=float(sl), **e)
