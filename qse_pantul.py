"""QC 193 PANTULAN CRASH: SHORT koin yang naik berlebihan (RSI 14 candle 4J > 75) saat BTC 30 hari di bawah -15%.
Aturan keluar sendiri (bukan aturan robot v150): SL 2.5x dan TP penuh 5x rata rentang candle 4J (42 candle), batas 7 hari.
Riset: riset_qc193 (data 1 jam Jun 2022 - 26 Des 2026, biaya 0.25%). RSI > 75 dipilih dari data latih. Per trade: latih +0.32R (41), uji +0.40R (164),
data 10-26 Des 2026 yang belum pernah dipakai +0.05R (54). Tembus bawah, pantul EMA50, dan LONG koin jatuh GAGAL.
Hanya koin yang ada di uji. Saham tokenisasi dibuang."""
import re
import time

RSI_MIN, SL_X, TP_X, HARI, TURNOVER = 75.0, 2.5, 5.0, 7, 5e6
KOIN = set("""CHEEMS AAVE ACT ADA AERO AGLD AIGENSYN ALGO ALLO ALT APE API3 APT ARB AR ASTER ATOM AUDIO AVAX BABY BANANAS31 BB BCH BEAMX BIO BMT BNB
BNX BOME BONK BTC CAKE CHIP CHZ CKB COMP CRV DASH DODO DOGE DOT EDEN EIGEN ENA EOS ESP ETC ETHFI ETH EUL FET FF FIDA FIL FTM GALA GNS GRAM HBAR HEI
HOME ICP INIT INJ IOTA IO JOE JST JTO KAITO KAT KITE LA LDO LINK LOKA LTC LUNC MEGA MEME MET MMT MORPHO MOVR MUBARAK NEAR NEXO NIGHT NIL NMR NOM
OMNI ONDO ONE ONG OPG OP ORCA ORDI PENDLE PENGU PEPE PLUME POL PORTAL PORTO PROM PUMP PYTH QNT RENDER RE REZ RIF RLC ROBO SAGA SAPIEN SEI SENT SHELL
SHIB SKY SOL SOMI SOPH SPK STRK STX SUI S SUSHI SXT SYN TAO TIA TREE TRUMP TRX UMA UNI U VANA VIRTUAL WAXP WIF WLD WLFI WOO W XLM XPL XRP XVG YB
ZAMA ZEC ZEN ZK ZRO""".split())


def dasar(sym):
    """Nama koin tanpa USDT dan pengali: 1000PEPEUSDT -> PEPE, SHIB1000USDT -> SHIB. API3 dan BANANAS31 tetap."""
    b = sym[:-4] if sym.endswith("USDT") else sym
    return re.sub(r"^10+(?=[A-Z])|(?<=[A-Z])1000+$", "", b)


def nilai(df):
    """df candle 4J yang SUDAH tutup. Return dict(entry, sl, tp, rsi) atau None."""
    if df is None or len(df) < 120:
        return None
    c, h, l = df["close"].astype(float), df["high"].astype(float), df["low"].astype(float)
    x = float(c.iloc[-1])
    if not x > 0:
        return None
    d = c.diff()
    up, dn = d.clip(lower=0).ewm(alpha=1 / 14).mean().iloc[-1], (-d.clip(upper=0)).ewm(alpha=1 / 14).mean().iloc[-1]
    rsi = 100.0 if dn <= 0 else float(100 - 100 / (1 + up / dn))
    atr = float(((h - l) / c).iloc[-42:].mean())
    if not rsi > RSI_MIN or not 0.01 < atr < 0.2 or TP_X * atr >= 0.9:
        return None
    if float((h > l).iloc[-42:].mean()) <= 0.97 or float((c * df["volume"].astype(float)).iloc[-42:].mean()) * 6 < TURNOVER:
        return None
    return dict(entry=x, sl=x * (1 + SL_X * atr), tp=x * (1 - TP_X * atr), rsi=rsi)


def scan(now=None):
    """Semua koin uji yang ada di Bybit, candle 4J yang baru tutup. Urut RSI tertinggi."""
    import bybit_fetch as B
    from concurrent.futures import ThreadPoolExecutor
    now = now or time.time()
    t_tutup = int(now // 14400) * 14400 * 1000
    syms = [s for s in (B.get_tickers() or {}) if s.endswith("USDT") and dasar(s) in KOIN]

    def satu(s):
        try:
            df = B._raw(s, "240", 400)
            if df is None or not len(df):
                return None
            df = df[df.index.values + 14400000 <= t_tutup]
            if not len(df) or int(df.index[-1]) + 14400000 != t_tutup:
                return None
            k = nilai(df)
            return dict(sym=s, **k) if k else None
        except Exception as ex:
            __import__("config").diam("qse_pantul.py:scan", ex)
            return None
    with ThreadPoolExecutor(6) as ex:
        return sorted([x for x in ex.map(satu, syms) if x], key=lambda x: -x["rsi"])
