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
| `rescuer/<id>/gps` | rescuer device | central | `{id, x, y, lat, lon, ts}` (x,y normalized 0..1 box pos; lat/lon mirror y/x for contract compat) |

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
  - **Rescuers** join via QR → ids `R1, R2…`. Each is its own MQTT client
    (`rescuer-<id>`) that publishes `rescuer/<id>/gps` on every walk step. Central
    receives on `rescuer/+/gps`, owns the coverage grid + cones, and pushes map
    state to all screens over SSE.

## Rescuer searched-area map (Task 13)
A stylized 0..1 × 0..1 box = "the affected hill" (config in `mqttutil.py`:
`GRID_N`, `LIFT_POS`, `SLOPE_FALLLINE`, `RESCUER_STEP`, `RESCUER_RADIUS`,
`CONE_BASE_LEN`, `CONE_RISK_FACTOR`, `CONE_HALF_ANGLE_DEG`, `RESCUER_COLORS`;
helpers `cone_runout(risk)`, `rescuer_color(i)`, `rescuer_client_id(id)`).
- **Coverage** is a coarse `GRID_N`×`GRID_N` swept grid; cells within
  `RESCUER_RADIUS` of any rescuer flip to searched. Central-owned; gaps stay blank.
- **Burial cone** per possibly-caught skier: a FIRST-ORDER likely-area estimate
  (NOT physics). Apex = skier's last-known lift position; direction = the slope's
  fixed `SLOPE_FALLLINE`; length = `CONE_BASE_LEN + risk*CONE_RISK_FACTOR` (longer
  with higher weather risk); half-angle = `CONE_HALF_ANGLE_DEG`.
- Coverage + rescuer trails reset on each new incident.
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
| `GET /` | `dashboard.html` | `weather` `{risk_level,wind,snow_cm}`; `passes_sold` (int); `active_now` (int); `skiers` (list of `{pass,name,last_lift,last_scan_age,active,status,lost_contact}`); `incident` (None or `{incident,slope,lifts}`); `possibly_caught` (int); `breakdown` `{HELP,SENT,DELIVERED,SAFE,FOUND}`; `caught_list` (list of `{pass,name,state,last_lift,last_scan_age}` sorted HELP→SENT→DELIVERED); `join_url` (str, LAN URL); `rescuer_join_url` (str, LAN URL); `map` (see map snapshot below) |
| `POST /trigger` | — (publishes `resort/sensor/avalanche`) | form: `slope` |
| `GET /patrol` | `patrol.html` | `incident`; `caught_list`; `lifts` (serving lifts). Live map drawn from the SSE `map` field (read-only; auto-pops on incident) |
| `POST /found` | — (publishes `patrol/found`) | form: `pass` |
| `GET /112` | `112.html` | `report` `{text, counts:{exposed,safe,possibly_caught,needs_help}}`; `incident` |
| `GET /events` | — (SSE stream of dashboard state as JSON) | — |
| `GET /join` | — (mint `P01…`, spawn phone, first scan, redirect to `/phone/<pass>`) | optional `?name=` |
| `GET /qr` | — (PNG QR pointing at the LAN `/join` URL) | — |
| `GET /phone/<pass>` | `phone.html` | `skier` `{pass,name,last_lift}`; `alert` (None or `{incident,slope,text}`); `state`; `reception` (bool); `no_app` (bool) |
| `POST /phone/<pass>/reply` | — (publishes `skier/<pass>/reply`) | form: `type` ∈ `safe\|help` |
| `POST /phone/<pass>/reception` | — (toggle; disconnect/reconnect client) | form: `on` ∈ `0\|1` |
| `GET /rescuer/join` | — (mint `R1…`, spawn rescuer MQTT client, publish first gps, redirect to `/rescuer/<id>`) | — |
| `GET /rescuer/qr` | — (PNG QR pointing at the LAN `/rescuer/join` URL) | — |
| `GET /rescuer/<id>` | `rescuer.html` | `rescuer_id`; map + D-pad + possibly-caught list drawn live from the SSE `map` field |
| `POST /rescuer/<id>/walk` | — (step the rescuer, **publish** `rescuer/<id>/gps`; central updates on receive) | form: `dir` ∈ `up\|down\|left\|right` |

### SSE `map` snapshot (Task 13) — in `/events` dashboard state
```
map = {
  grid_n:   int,                                  # coverage grid resolution
  lifts:    [{lift, x, y}],                        # fixed lift positions on the box
  slope:    "A".."D" | null,                       # affected slope (None if no incident)
  rescuers: [{id, color, x, y, trail:[{x,y}]}],    # live rescuers + their trails
  covered:  [[gx, gy], ...],                        # searched grid cells
  pins:     [{pass, name, state, x, y, found}],    # possibly-caught skiers' last-known pos
  cones:    [{pass, apex:{x,y}, dir:{x,y}, length, half_angle_deg}]  # likely-burial wedges
}
```
Coords are normalized 0..1 (`(0,0)` top-left, `+y` = downhill). Clients only DRAW
this — coverage and cones are computed in central (single source of truth).

### phones.py — port 8001 (optional split-ownership build; same routes/variables)
The split build keeps join + phone routes on `phones.py` (`:8001`) instead of
central. `GET /` → `overview.html` with `skiers` (list of `{pass,name,has_app,last_lift}`).
Join mints `P01…`. QR points at the LAN `:8001/join` URL.

> SSE: the dashboard uses `/events`. Phone pages currently use a light auto-reload;
> a per-phone `/phone/<pass>/events` SSE stream is a TODO for the full Task 6.
