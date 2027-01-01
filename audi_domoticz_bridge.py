#!/usr/bin/env python3
"""Audi Connect <-> Domoticz bridge v1.0 (self-contained, stdlib-only).

Runs on the Domoticz Raspberry Pi. Polls the Audi Connect cloud (CARIAD BFF)
for the battery state of charge and writes it to Domoticz user variables, so
dzVents scripts (Auto Goedkoop Laden v2.7) can plan charging without manual
SOC input.

One-time setup needs a browser: run `python3 audi_domoticz_bridge.py --setup`,
open the printed URL, sign in at myAudi, and the localhost callback URL (that
fails to load) carries the authorization code. Paste that full URL back and
the bridge stores a refresh token in state.json. From then on the bridge
refreshes tokens silently (Auth0 grant, no password in memory at runtime).

Auth flow credited to audiconnect/audi_connect_ha (MIT) — headless sign-in
originally by Prash Balan (@its-me-prash, vwgroup-connect-ha, AGPL-3.0).

Per poll cycle:
  1. Refresh the access token when it expires within 10 minutes.
  2. GET selectivestatus (jobs: charging) from the CARIAD BFF.
  3. Extract currentSOC_pct, cruisingRangeElectric_km, chargingState.
  4. Update Domoticz user variables EV_SOC / EV_RANGE_KM / EV_LAADSTATUS.

Rate-limit friendly: one vehicle-status request per cycle (default 15 min).
"""
import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

CONFIG_PATH = os.path.expanduser("~/.audi-bridge/config.json")
STATE_PATH = os.path.expanduser("~/.audi-bridge/state.json")

AUTH0_AUTHORIZE = "https://group.identity.vwgroup.io/authorize"
AUTH0_TOKEN = "https://group.identity.vwgroup.io/oauth/token"
AUTH0_AUDIENCE = "https://api.cariad.com"
AUTH0_SCOPE = "openid profile offline_access"
REDIRECT_URI = "http://localhost:8080/myaudi-callback"
DEFAULT_CLIENT_ID = "09b6cbec-cd19-4589-82fd-363dfa8c24da@apps_vw-dilab_com"
MARKETCFG_URL = ("https://content.app.my.audi.com/service/mobileapp/configurations"
                 "/market/{country}/{lang}?v=4.23.1")
CARIAD_BASE = "https://emea.bff.cariad.digital"
HDR_UA = "Android/4.31.0 (Build 800341641.root project 'myaudi_android'.ext.buildTime) Android/13"
HDR_LOGIN_UA = "Android/5.10.1 (Build 800345183.2611170047) Android/13"


def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def http_req(url, data=None, headers=None, opener=None, method=None):
    """One request; returns (status, headers-dict, body). Never follows redirects
    for the auth session (opener built with a no-redirect handler)."""
    req = urllib.request.Request(url, data=data, headers=headers or {}, method=method)
    try:
        with (opener or urllib.request.build_opener()).open(req, timeout=30) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def form_encode(d):
    return urllib.parse.urlencode(d, encoding="utf-8").replace("+", "%20").encode()


# ---------------------------------------------------------------- discovery
def discover(cfg):
    """Market config -> client id (fallback: pinned default)."""
    url = MARKETCFG_URL.format(country=cfg.get("country", "NL"),
                               lang=cfg.get("language", "nl"))
    st, _, body = http_req(url)
    if st == 200:
        try:
            js = json.loads(body)
            cid = js.get("idkClientIDAndroidLive")
            if cid:
                return cid
        except Exception:
            pass
    return DEFAULT_CLIENT_ID


def auth0_token_request(client_id, data, log):
    st, _, body = http_req(AUTH0_TOKEN, data=form_encode(data),
                           headers={"Content-Type": "application/x-www-form-urlencoded",
                                    "User-Agent": HDR_LOGIN_UA})
    try:
        js = json.loads(body)
    except Exception:
        raise RuntimeError(f"token endpoint returned non-JSON (HTTP {st})")
    if "access_token" not in js:
        raise RuntimeError("token exchange rejected: " + str(js.get("error", body[:200])))
    return js


# ----------------------------------------------------------------- Domoticz
def dz_update_vars(cfg, updates, log=print):
    """Write user variables via the Domoticz JSON API (optional basic auth)."""
    base = cfg.get("domoticz_url", "http://127.0.0.1:8080").rstrip("/")
    auth = None
    if cfg.get("domoticz_user"):
        import base64 as b64
        raw = f"{cfg['domoticz_user']}:{cfg.get('domoticz_pass','')}".encode()
        auth = "Basic " + b64.b64encode(raw).decode()
    for name, value, vtype in updates:
        url = (base + "/json.htm?type=command&param=updateuservariable"
               f"&vname={urllib.parse.quote(name)}&vtype={vtype}"
               f"&vvalue={urllib.parse.quote(str(value))}")
        headers = {}
        if auth:
            headers["Authorization"] = auth
        try:
            st, _, body = http_req(url, headers=headers)
            ok = '"status" : "OK"' in body or '"status":"OK"' in body
            log(f"  Domoticz {name}={value}: HTTP {st} {'OK' if ok else '(!)' }")
        except Exception as e:
            log(f"  Domoticz {name}: ERROR {e}")


# -------------------------------------------------------------------- poll
def fetch_vehicle_data(cfg, token, log):
    vin = cfg["vin"].upper()
    url = (CARIAD_BASE + f"/vehicle/v1/vehicles/{vin}"
           "/selectivestatus?jobs=charging")
    headers = {"Accept": "application/json", "X-App-Version": "4.31.0",
               "X-App-Name": "myAudi", "User-Agent": HDR_UA,
               "Authorization": "Bearer " + token}
    st, _, body = http_req(url, headers=headers)
    if st not in (200, 207):
        raise RuntimeError(f"selectivestatus HTTP {st}")
    data = json.loads(body)
    ch = data.get("charging") or {}
    soc = rng = None
    cstate = None
    batt = (ch.get("batteryStatus") or {}).get("value") or {}
    soc = batt.get("currentSOC_pct")
    rng = batt.get("cruisingRangeElectric_km")
    stat = (ch.get("chargingStatus") or {}).get("value") or {}
    cstate = stat.get("chargingState")
    return soc, rng, cstate


def one_cycle(cfg, state, log):
    state.setdefault("refresh_token", None)
    state.setdefault("access_token", None)
    state.setdefault("expires_at", 0)
    state.setdefault("client_id", None)

    if not state["refresh_token"]:
        raise RuntimeError("no refresh token - run --setup first")

    nu = time.time()
    if not state["access_token"] or nu > state["expires_at"] - 600:
        log("refreshing token...")
        cid = state["client_id"] or discover(cfg)
        js = auth0_token_request(cid, {
            "client_id": cid, "grant_type": "refresh_token",
            "refresh_token": state["refresh_token"],
            "audience": AUTH0_AUDIENCE, "scope": AUTH0_SCOPE}, log)
        state["access_token"] = js["access_token"]
        state["expires_at"] = nu + int(js.get("expires_in", 3600))
        if js.get("refresh_token"):
            state["refresh_token"] = js["refresh_token"]
        state["client_id"] = cid
        save_json(STATE_PATH, state)

    soc, rng, cstate = fetch_vehicle_data(cfg, state["access_token"], log)
    log(f"SOC={soc}% range={rng}km state={cstate}")
    if soc is not None:
        updates = [("EV_SOC", int(soc), 0)]
        if rng is not None:
            updates.append(("EV_RANGE_KM", int(rng), 0))
        if cstate is not None:
            updates.append(("EV_LAADSTATUS", str(cstate), 2))
        dz_update_vars(cfg, updates, log)
        # virtual Audi sensors (separate dashboard devices; 0 or absent = disabled)
        if soc is not None and int(cfg.get("idx_soc", 0)) > 0:
            dz_update_device(cfg, int(cfg.get("idx_soc", 0)), int(soc), log)
        if rng is not None and int(cfg.get("idx_range", 0)) > 0:
            dz_update_device(cfg, int(cfg.get("idx_range", 0)), int(rng), log)
        if cstate is not None and int(cfg.get("idx_status", 0)) > 0:
            dz_update_device(cfg, int(cfg.get("idx_status", 0)), str(cstate), log)


def dz_update_device(cfg, idx, svalue, log=print):
    """Update a virtual device (sValue) via the JSON API."""
    base = cfg.get("domoticz_url", "http://127.0.0.1:8080").rstrip("/")
    auth = None
    if cfg.get("domoticz_user"):
        import base64 as b64
        raw = f"{cfg['domoticz_user']}:{cfg.get('domoticz_pass','')}".encode()
        auth = "Basic " + b64.b64encode(raw).decode()
    url = (base + f"/json.htm?type=command&param=udevice&idx={idx}"
           f"&nvalue=0&svalue={urllib.parse.quote(str(svalue))}")
    headers = {}
    if auth:
        headers["Authorization"] = auth
    try:
        st, _, body = http_req(url, headers=headers)
        ok = '"status" : "OK"' in body or '"status":"OK"' in body
        log(f"  Domoticz device idx={idx}={svalue}: HTTP {st} {'OK' if ok else '(!)'}")
    except Exception as e:
        log(f"  Domoticz device idx={idx}: ERROR {e}")


# ------------------------------------------------------------------- setup


def do_setup(cfg, log):
    client_id = discover(cfg)
    log(f"client_id: {client_id[:12]}... (from market config)")
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = secrets.token_urlsafe(24)
    authorize = AUTH0_AUTHORIZE + "?" + urllib.parse.urlencode({
        "client_id": client_id, "audience": AUTH0_AUDIENCE,
        "redirect_uri": REDIRECT_URI, "response_type": "code",
        "scope": AUTH0_SCOPE, "code_challenge": challenge,
        "code_challenge_method": "S256", "state": state,
        "ui_locales": f"{cfg.get('country', 'NL')}-{cfg.get('language', 'nl').upper()}"})
    print()
    print("OPEN this URL in a browser and sign in at myAudi:")
    print()
    print(authorize)
    print()
    print("After signing in you land on a URL that does NOT load")
    print("(http://localhost:8080/myaudi-callback?code=...&state=...).")
    print("Copy that FULL URL and paste it here:")
    callback = input("> ").strip()
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(callback).query)
    code = (q.get("code") or [None])[0]
    got_state = (q.get("state") or [""])[0]
    if not code or got_state != state:
        raise SystemExit("invalid callback URL (state mismatch)")
    js = auth0_token_request(client_id, {
        "client_id": client_id, "grant_type": "authorization_code",
        "code": code, "code_verifier": verifier,
        "redirect_uri": REDIRECT_URI}, log)
    if "refresh_token" not in js:
        raise SystemExit("no refresh token received")
    st = load_json(STATE_PATH, {})
    st["refresh_token"] = js["refresh_token"]
    st["access_token"] = js["access_token"]
    st["expires_at"] = time.time() + int(js.get("expires_in", 3600))
    st["client_id"] = client_id
    save_json(STATE_PATH, st)
    log("refresh token saved to state.json - setup complete")


def main():
    cfg = load_json(CONFIG_PATH, {})
    log = lambda m: print(time.strftime("%Y-%m-%d %H:%M:%S"), m, flush=True)
    if "--setup" in sys.argv:
        do_setup(cfg, log)
        return
    interval = int(cfg.get("interval_min", 15)) * 60
    log("Audi-Domoticz bridge started (interval %d min)" % (interval // 60))
    while True:
        try:
            one_cycle(cfg, load_json(STATE_PATH, {}), log)
        except Exception as e:
            log("cycle error: " + str(e))
        time.sleep(interval)


if __name__ == "__main__":
    main()
