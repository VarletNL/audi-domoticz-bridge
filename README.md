# Audi-Domoticz Bridge

A self-contained (stdlib-only, Python 3, no pip) bridge that polls the Audi
Connect cloud (CARIAD BFF) for your Audi's battery state of charge and writes
it to Domoticz user variables and virtual devices — so home-automation
scripts (e.g. a smart EV charging planner) can work with live SOC data
instead of manual input.

Auth flow based on [audiconnect/audi_connect_ha](https://github.com/audiconnect/audi_connect_ha)
(MIT); the headless sign-in approach was originally published by
[Prash Balan (@its-me-prash)](https://github.com/its-me-prash) in
vwgroup-connect-ha (AGPL-3.0). Many thanks to both!

## Features

- **OAuth2 (PKCE) authorization-code flow** with the Volkswagen ID tenant —
  browser-assisted one-time setup, refresh token kept locally afterwards.
- Polls `selectivestatus` (charging job) once per cycle (default 15 min) —
  rate-limit friendly.
- Writes to Domoticz:
  - user variables `EV_SOC`, `EV_RANGE_KM`, `EV_LAADSTATUS`
  - optional virtual devices (custom sensors / text) via `idx_soc`,
    `idx_range`, `idx_status`
- Stdlib only: works on a bare Raspberry Pi with Python 3.

## Requirements

- Any Python 3.7+ (tested on Raspberry Pi OS).
- An Audi with an active Audi Connect / myAudi account.
- Domoticz with the JSON API reachable (locally, optional basic auth).

## Installation

On the machine that runs Domoticz (or any box that can reach it):

```bash
mkdir -p ~/audi-bridge && cd ~/audi-bridge
# copy audi_domoticz_bridge.py and config.json.example here
cp config.json.example config.json
nano config.json              # set your VIN (see below)
chmod 600 config.json

# One-time setup (needs a browser on ANY machine — the printed URL
# also works on your phone/laptop):
python3 audi_domoticz_bridge.py --setup
```

The setup prints an authorization URL. Open it in a browser, sign in with
your myAudi account, and after consent you land on a URL that does **not
load** (`http://localhost:8080/myaudi-callback?code=...&state=...`) — that is
expected. Copy the **full URL** from the address bar, paste it back at the
prompt, and the bridge exchanges it for a refresh token stored in
`~/.audi-bridge/state.json` (chmod 600). Your password is used only inside
that one browser sign-in; it is never stored, and it is not entered into the
script at all.

```bash
# Test run (one cycle, then Ctrl+C):
python3 audi_domoticz_bridge.py

# Install as a systemd service:
sudo cp audi-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now audi-bridge
journalctl -u audi-bridge -f
```

The unit assumes the `pi` user with the bridge in `~/audi-bridge/`. Running
under another user? Change `User=` and `ExecStart=` in the unit file
(`%h` expands to that user's home).

## Configuration (config.json)

| Key | Default | Meaning |
|---|---|---|
| `vin` | — | Your vehicle's VIN (myAudi app, registration papers, or the car itself). |
| `country` / `language` | `NL` / `nl` | Market/locale used for the client-id discovery and the login page language. |
| `interval_min` | `15` | Poll interval. 15 min is friendly to Audi's cloud rate limits. |
| `domoticz_url` | `http://127.0.0.1:8080` | Base URL of your Domoticz JSON API. |
| `domoticz_user` / `domoticz_pass` | empty | Only needed when Domoticz requires basic auth on the JSON API. |
| `idx_soc` / `idx_range` / `idx_status` | `0` | Optional virtual-device idx's to mirror the values as dashboard widgets (0 or absent = disabled — user variables are always written). |

## What it writes

| Name | Type | Meaning |
|---|---|---|
| `EV_SOC` | Integer user variable / custom sensor | Current battery state of charge (%). |
| `EV_RANGE_KM` | Integer user variable / custom sensor | Electric cruising range (km). |
| `EV_LAADSTATUS` | String user variable / text sensor | `chargingState` — e.g. `readyForCharging`, `charging`, `notReadyForCharging`. |

Example: create three virtual devices in Domoticz (Hardware "Dummy"), note
their idx's, put them in `config.json` (e.g. `"idx_soc": 1438`), and you get
dashboard widgets beside the variables.

## Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| `no refresh token - run --setup first` | `state.json` missing/empty — run `--setup` again. |
| `invalid callback URL (state mismatch)` | You pasted a URL from an older login attempt. Redo `--setup` and paste the fresh callback URL. |
| `selectivestatus HTTP 401/403` | Access token expired / refresh rejected — usually fixed by a fresh `--setup`; if it recurs, check whether Audi changed the app-version headers. |
| `selectivestatus HTTP 4xx (other)` | Audi sometimes changes BFF endpoints/headers. Check the upstream repo for known changes, or compare with a recent myAudi app version. |
| SOC stays stale | Audi cloud data can lag 15–30 min behind the car; also check `journalctl -u audi-bridge` for `cycle error` lines. |
| `Domoticz ... HTTP 400 (!)` | User variable/device does not exist yet (create it), or wrong `vtype`/idx in the config. |

## Notes

- Token cache lives in `~/.audi-bridge/state.json` (chmod 600). The refresh
  token is rotated automatically; nothing sensitive ever lands in `config.json`.
- One consumer per refresh token — don't run two bridges with the same
  `state.json`.
- The client id is fetched from the public myAudi market-config endpoint at
  runtime (with a pinned fallback), so Audi-side app-id rotations are picked
  up automatically.

## Credits

- [audiconnect/audi_connect_ha](https://github.com/audiconnect/audi_connect_ha)
  (MIT) — the auth flow, endpoints and headers this bridge is based on.
- [Prash Balan (@its-me-prash)](https://github.com/its-me-prash),
  vwgroup-connect-ha (AGPL-3.0) — the original headless sign-in approach.

## License

MIT
