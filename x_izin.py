"""QC 179: izin akun X sekali jalan (OAuth 2.0 PKCE) untuk mendapat access token dan refresh token dengan scope
tweet.read tweet.write users.read offline.access media.write. Hasil ditulis ke ~/qse_state/.env_x (chmod 600).

Pakai di VPS:  python3 x_izin.py
1. Isi dulu di ~/qse_state/.env_x: X_CLIENT_ID, X_CLIENT_SECRET, X_REDIRECT_URI (harus sama persis dengan Callback URI di console X).
2. Buka link yang dicetak, login akun X bot, tekan Authorize.
3. Browser pindah ke Callback URI (halaman boleh error). Salin SELURUH alamat di address bar, tempel ke sini.
Token tidak pernah dicetak."""
import base64
import hashlib
import os
import secrets
import sys
import time
import urllib.parse

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("QSE_STATE_DIR", os.path.expanduser("~/qse_state"))
import qse_x as X  # noqa: E402

SCOPE = "tweet.read tweet.write users.read offline.access media.write"


def main():
    e = X._baca_env()
    cid, sec, red = e.get("X_CLIENT_ID"), e.get("X_CLIENT_SECRET"), e.get("X_REDIRECT_URI")
    if not cid or not red:
        print(f"Isi dulu X_CLIENT_ID, X_CLIENT_SECRET, X_REDIRECT_URI di {X._p_env()}")
        return 1
    ver = secrets.token_urlsafe(64)[:96]
    chal = base64.urlsafe_b64encode(hashlib.sha256(ver.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(16)
    url = "https://x.com/i/oauth2/authorize?" + urllib.parse.urlencode(dict(
        response_type="code", client_id=cid, redirect_uri=red, scope=SCOPE, state=state,
        code_challenge=chal, code_challenge_method="S256"))
    print("Buka link ini, login akun X bot, tekan Authorize:\n\n" + url + "\n")
    balik = input("Tempel alamat lengkap sesudah Authorize: ").strip()
    q = urllib.parse.parse_qs(urllib.parse.urlparse(balik).query)
    if q.get("state", [""])[0] != state or not q.get("code"):
        print("Alamat tidak cocok (state atau code tidak ada). Ulangi.")
        return 1
    r = requests.post(X.TOKEN_URL, data=dict(grant_type="authorization_code", code=q["code"][0], redirect_uri=red,
                                             code_verifier=ver, client_id=cid),
                      auth=(cid, sec) if sec else None, timeout=20)
    if r.status_code != 200:
        print(f"Gagal tukar kode: HTTP {r.status_code} {X._aman(r.text)[:200]}")
        return 1
    js = r.json()
    with X._kunci():
        X._tulis_env({"X_ACCESS_TOKEN": js["access_token"], "X_REFRESH_TOKEN": js.get("refresh_token"),
                      "X_ACCESS_EXP": int(time.time() + int(js.get("expires_in") or 7200)), "X_SCOPE": js.get("scope")})
    print(f"Berhasil. Token tersimpan di {X._p_env()} (chmod 600). Scope: {js.get('scope')}")
    if "media.write" not in (js.get("scope") or ""):
        print("PERINGATAN: scope media.write tidak diberikan. Tweet tetap jalan, tapi tanpa gambar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
