# Audi Connect → Domoticz bridge (EV SOC / range / charging state)

Hi all,

I'd like to share a small bridge I built for my Audi Q4 e-tron: it polls the
Audi Connect cloud for the battery state of charge and pushes it into
Domoticz, so my "charge the car cheaply" dzVents script can plan charging
windows based on the *actual* SOC instead of a manually entered value.

**Repo:** <your-github-url-here>

## What it does

- One poll of the Audi CARIAD BFF (`selectivestatus`, charging job) every
  15 minutes — deliberately rate-limit friendly.
- Writes three Domoticz user variables:
  - `EV_SOC` (integer, %)
  - `EV_RANGE_KM` (integer, km)
  - `EV_LAADSTATUS` (string: `readyForCharging` / `charging` /
    `notReadyForCharging` ...)
- Optionally mirrors the same values onto virtual devices (custom sensor /
  text) for dashboard widgets.
- Stdlib-only Python 3 — no pip, works on a bare Raspberry Pi.

## Auth in one paragraph

Audi uses a Volkswagen-group OAuth2 (Auth0) flow with PKCE. The bridge does a
one-time browser-assisted login: it prints an authorize URL, you sign in with
your myAudi account, you land on a `localhost` callback URL that does not
load (expected!), you paste that URL back, and the script exchanges the code
for a refresh token. From then on it refreshes tokens silently — your
password is only used inside that one browser session and is never stored or
typed into the script.

## Install (short version)

```bash
mkdir -p ~/audi-bridge && cd ~/audi-bridge
cp config.json.example config.json      # set your VIN
chmod 600 config.json
python3 audi_domoticz_bridge.py --setup # one-time browser login
python3 audi_domoticz_bridge.py         # test run
sudo cp audi-bridge.service /etc/systemd/system/
sudo systemctl enable --now audi-bridge
```

The README in the repo has the full walkthrough (config table, virtual-device
setup, troubleshooting table with the usual suspects: stale cloud data,
HTTP 400 on first write because the variable doesn't exist yet, etc.).

## Credits

This would not have been possible without:

- **[audiconnect/audi_connect_ha](https://github.com/audiconnect/audi_connect_ha)** (MIT) —
  the auth flow, endpoints and app headers this bridge is based on.
- **Prash Balan ([@its-me-prash](https://github.com/its-me-prash))**, vwgroup-connect-ha
  (AGPL-3.0) — the original headless sign-in approach.

Huge thanks to both!

## Notes

- The refresh token lives in `~/.audi-bridge/state.json` (chmod 600). One
  consumer per token — don't run two bridges on the same state file.
- Audi cloud data can lag 15–30 min behind the car itself.
- If Audi rotates their client id, the bridge re-fetches it from the public
  market-config endpoint automatically (pinned fallback included).

Questions and feedback welcome!
