# Lavinville message + UI contract

**Source of truth for the team.** Agree before changing; tell everyone when you do.
All services talk ONLY through LavinMQ (MQTT 3.1.1, `localhost:1883`, guest/guest).
Payloads are JSON and always carry `ts` (unix seconds) where a time makes sense.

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
- 20 seed skiers P01–P20: 4 inactive (old scan only), 2 active without an app.
- Roster is **seed data**; central keys state off whatever pass IDs appear, so
  jury skiers (P21+) via QR join need no central changes.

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

### central.py — port 8000
| Route | Template | Variables |
|-------|----------|-----------|
| `GET /` | `dashboard.html` | `weather` `{risk_level,wind,snow_cm}`; `passes_sold` (int); `active_now` (int); `skiers` (list of `{pass,name,last_lift,last_scan_age,active,status,lost_contact}`); `incident` (None or `{incident,slope,lifts}`); `possibly_caught` (int); `breakdown` `{HELP,SENT,DELIVERED,SAFE,FOUND}`; `caught_list` (list of `{pass,name,state,last_lift,last_scan_age}` sorted HELP→SENT→DELIVERED) |
| `POST /trigger` | — (publishes `resort/sensor/avalanche`) | form: `slope` |
| `GET /patrol` | `patrol.html` | `incident`; `caught_list`; `lifts` (serving lifts); `rescuers` (list of `{id,lat,lon}`); `search_trail` (list of `{lat,lon,ts}`) |
| `POST /found` | — (publishes `patrol/found`) | form: `pass` |
| `GET /112` | `112.html` | `report` `{text, counts:{exposed,safe,possibly_caught,needs_help}}`; `incident` |
| `GET /events` | — (SSE stream of dashboard state as JSON) | — |

### phones.py — port 8001
| Route | Template | Variables |
|-------|----------|-----------|
| `GET /` | `overview.html` | `skiers` (list of `{pass,name,has_app,last_lift}`) |
| `GET /phone/<pass>` | `phone.html` | `skier` `{pass,name,last_lift}`; `alert` (None or `{incident,slope,text}`); `state` (current reply state); `reception` (bool) |
| `POST /phone/<pass>/reply` | — (publishes `skier/<pass>/reply`) | form: `type` ∈ `safe\|help` |
| `POST /phone/<pass>/reception` | — (toggle; disconnect/reconnect client) | form: `on` ∈ `0\|1` |
| `GET /join` | — (mint P21+, spawn phone, redirect to `/phone/<pass>`) | — |
| `GET /qr` | — (PNG QR pointing at `/join`) | — |
| `GET /phone/<pass>/events` | — (SSE: alert banner + state) | — |

> SSE: both apps expose an `/events` stream so pages update live without polling.
