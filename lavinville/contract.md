# Lavinville message + UI contract

**Source of truth for the team.** Agree before changing; tell everyone when you do.
All services talk ONLY through LavinMQ (MQTT 3.1.1, `localhost:1883`, guest/guest).
Payloads are JSON and always carry `ts` (unix seconds) where a time makes sense.

> **Demo note:** the working demo runs as ONE program — `central.py` on `:8000` —
> which serves every UI (dashboard, patrol, 112, join, phones) and spawns the
> simulated world internally. Start it with `./run.sh`. `resort.py` / `phones.py`
> remain as the team's optional split-ownership build (separate world + phones on
> `:8001`); the MQTT contract below is identical either way.

Topic constants and config live in `mqttutil.py` — use the helpers there, do not
hard-code topic strings.

## MQTT topics

| Topic | Published by | Consumed by | Payload |
|-------|--------------|-------------|---------|
| `resort/lift/<lift>/scan` | resort | central | `{pass, lift, ts}` |
| `resort/sensor/avalanche` | dashboard/resort | central | `{slope, ts}` |
| `resort/weather` | resort | central | `{risk_level, wind, snow_cm}` (static) |
| `skier/<pass>/alert` | central | phone (QoS 1) | `{incident, slope, text}` |
| `skier/<pass>/reply` | phone | central | `{pass, incident, type}` where type ∈ `delivered\|safe\|help` |
| `skier/<pass>/status` | phone (also Last Will) | central | `{pass, state}` where state ∈ `online\|offline` |
| `patrol/incident` | central | patrol | `{incident, slope, lifts, missing:[pass,...]}` |
| `patrol/found` | patrol | central | `{pass}` |
| `ems/112/report` | central | 112 | `{text, counts}` |
| `rescuer/<id>/gps` | rescuer sim | central | `{id, lat, lon, ts}` |

### QoS / session notes
- `skier/<pass>/alert` is published at **QoS 1**.
- Phones use **persistent sessions** (`clean_session=False`) with a fixed
  `client_id = phone-<pass>` so alerts queue in LavinMQ while a phone is offline (F7).
- Phones register a **Last Will** on `skier/<pass>/status` = `{pass, state: "offline"}`
  and publish `{pass, state: "online"}` on connect (F8).

## Resort config (in `mqttutil.py`, do not duplicate)
- Lifts → slopes: `L1→A,B  L2→B,C  L3→C,D  L4→D`
- `ACTIVE_WINDOW = 600s` (scanned within → ACTIVE)
- `EXPOSURE_WINDOW = 120s` (last scan this recent on a serving lift → EXPOSED)
- **Population model (demo):**
  - 3 **no-app** seed skiers `N01–N03` fixed on lifts (L2/L3/L1), re-scanned so
    they stay active+exposable. No phone → an incident leaves them **SENT**
    (unreachable, possibly caught).
  - `SIM_APP_SKIERS` (12) **simulated** app skiers `S01…` that scan every 20–45s
    and auto-answer alerts (mostly safe, some help) so the demo is lively.
  - Real people / jury **join via phone** → passes `P01…` (prefix `P`), each
    auto-scans so it is active and alertable.
- Roster is **seed data only** (the 3 no-app skiers); central keys state off
  whatever pass IDs appear, so sim skiers and joins need no central changes.

## Roll-call state machine (per exposed skier)
```
start → SENT
SENT → DELIVERED (phone ACK) | HELP (I need help) | SAFE (I'm safe)
any  → FOUND (patrol)
```
- ON the "possibly caught" list: **SENT, DELIVERED, HELP**
- OFF the list: **SAFE, FOUND**
- No ACK stays SENT (counts as possibly caught).
- List sorted **HELP → SENT → DELIVERED**.

## Route → template variables (the central/phones ↔ templates contract)

Flask routes (Person 1 central, Person 2 phones) render these templates and pass
these variables. Person 3 owns the templates and relies on exactly these names.

### central.py — port 8000 (all-in-one in the demo)
| Route | Template | Variables |
|-------|----------|-----------|
| `GET /` | `dashboard.html` | `weather` `{risk_level,wind,snow_cm}`; `passes_sold` (int); `active_now` (int); `skiers` (list of `{pass,name,last_lift,last_scan_age,active,status,lost_contact}`); `incident` (None or `{incident,slope,lifts}`); `possibly_caught` (int); `breakdown` `{HELP,SENT,DELIVERED,SAFE,FOUND}`; `caught_list` (list of `{pass,name,state,last_lift,last_scan_age}` sorted HELP→SENT→DELIVERED); `join_url` (str, LAN URL) |
| `POST /trigger` | — (publishes `resort/sensor/avalanche`) | form: `slope` |
| `GET /patrol` | `patrol.html` | `incident`; `caught_list`; `lifts` (serving lifts); _(stretch: `rescuers`, `search_trail` for the GPS map)_ |
| `POST /found` | — (publishes `patrol/found`) | form: `pass` |
| `GET /112` | `112.html` | `report` `{text, counts:{exposed,safe,possibly_caught,needs_help}}`; `incident` |
| `GET /events` | — (SSE stream of dashboard state as JSON) | — |
| `GET /join` | — (mint `P01…`, spawn phone, first scan, redirect to `/phone/<pass>`) | optional `?name=` |
| `GET /qr` | — (PNG QR pointing at the LAN `/join` URL) | — |
| `GET /phone/<pass>` | `phone.html` | `skier` `{pass,name,last_lift}`; `alert` (None or `{incident,slope,text}`); `state`; `reception` (bool); `no_app` (bool) |
| `POST /phone/<pass>/reply` | — (publishes `skier/<pass>/reply`) | form: `type` ∈ `safe\|help` |
| `POST /phone/<pass>/reception` | — (toggle; disconnect/reconnect client) | form: `on` ∈ `0\|1` |

### phones.py — port 8001 (optional split-ownership build; same routes/variables)
The split build keeps join + phone routes on `phones.py` (`:8001`) instead of
central. `GET /` → `overview.html` with `skiers` (list of `{pass,name,has_app,last_lift}`).
Join mints `P01…`. QR points at the LAN `:8001/join` URL.

> SSE: the dashboard uses `/events`. Phone pages currently use a light auto-reload;
> a per-phone `/phone/<pass>/events` SSE stream is a TODO for the full Task 6.
