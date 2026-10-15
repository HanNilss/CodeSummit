# Lavinville tasks

Shared board for humans and AIs. Format: `- [ ] task (owner)`. Tick `[x]` when done,
in the same commit as the work. Build order: core (F1–F6)+weather → SHOULD (F7–F10)
→ QR join + rescuer GPS map.

## Ownership
| Area | Owner | Files |
|------|-------|-------|
| Central dashboard / safety logic (the brain) | Person 1 | `central.py` |
| Skiers / world (gates, sensor, weather, phones, QR) | Person 2 | `resort.py`, `phones.py` |
| Graphical profile (the polish) | Person 3 | `templates/`, `static/` |
| Shared — change only by team agreement | all | `mqttutil.py`, `contract.md` |

## Core (build first)
- [x] T1 Project skeleton, shared config, contract, steering — pushed to main (all / together)
- [ ] T2 (F1) Lift gate + ski-pass simulation → `resort/lift/<lift>/scan` (Person 2)
- [ ] T3 (F1+F2+weather) Central ingest + active set + dashboard with weather strip
      (Person 1 logic · Person 2 weather publish · Person 3 `dashboard.html`)
- [ ] T4 (F3) Avalanche trigger end to end via broker (Person 1 logic · Person 2 publish)
- [ ] T5 (F4) Exposed-skier selection + QoS-1 alert fan-out (Person 1)
- [ ] T6 (F5) Phone UIs + auto-ACK + reception switch (Person 2 logic · Person 3 `phone.html`/`overview.html`)
- [ ] T7 (F6) Roll call + "possibly caught" list — CORE DEMO COMPLETE (Person 1 logic · Person 3 template)

## Should (stretch)
- [ ] T8 (F7) Offline queueing + re-send fallback (Person 2)
- [ ] T9 (F8) Last Will lost-contact detection (Person 2 phone · Person 1 central)
- [ ] T10 (F9) Patrol view + Found buttons (Person 1 logic · Person 3 `patrol.html`)
- [ ] T11 (F10) 112 view + live report (Person 1 logic · Person 3 `112.html`)

## Top stretch
- [ ] T12 QR join: jury becomes a live skier (Person 2 · Person 3 template)
- [ ] T13 Rescuer GPS searched-area map on /patrol (Person 2 sim · Person 3 map)

## Team notes
- Broker is the local ./opt LavinMQ (no Docker). Start with `../../start.sh`.
- Run from the `lavinville/` folder so `mqttutil` imports cleanly.
- Use the venv at `/home/henrique/LavinMQ/.venv` (has paho-mqtt 2.1.0); `pip install -r requirements.txt` adds Flask + qrcode.
