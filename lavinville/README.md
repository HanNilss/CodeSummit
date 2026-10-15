# Lavinville Avalanche Safety

A real-time avalanche safety demo for the fictional ski resort **Lavinville**, built
entirely on LavinMQ (MQTT 3.1.1). When an avalanche sensor fires, the system finds
likely-exposed skiers, alerts their phones, runs a digital roll call, and gives the
safety center, ski patrol, and 112 a live "possibly caught" list. Everything is
simulated, but every message flow is real and live over the broker.

## Architecture

```
resort.py  ──scans / sensor / weather──▶  [ LavinMQ MQTT :1883 ]  ──▶  central.py  (dashboard :8000)
phones.py  ──replies / status──────────▶  [ LavinMQ ]            ◀──alerts──
```

Three programs, talking ONLY through LavinMQ:
- `central.py` — safety-center logic + dashboard / patrol / 112 (port 8000)
- `resort.py` — lift gates, ski-pass scans, avalanche sensor, weather (publishers)
- `phones.py` — per-skier phone sims + phone UIs + QR join (port 8001)

Shared: `mqttutil.py` (connect helper, topics, config) and `contract.md` (the agreement).

## Run

```bash
# 1. Start the broker (from the LavinMQ root, one level above CodeSummit)
../../start.sh

# 2. Install deps into the venv that has paho-mqtt
source /home/henrique/LavinMQ/.venv/bin/activate
pip install -r requirements.txt

# 3. Smoke-test the broker round-trip
python mqttutil.py --selftest        # expect: SELFTEST OK

# 4. Run each program in its own terminal (from this lavinville/ folder)
python central.py        # dashboard  http://localhost:8000
python resort.py         # world sim (publishes scans/weather)
python phones.py         # phones     http://localhost:8001
```

Open:
- Dashboard: http://localhost:8000  (also `/patrol`, `/112`)
- Phones: http://localhost:8001  (overview; `/phone/P05`, …; `/join`, `/qr`)

## Demo script (core)
1. Dashboard shows passes sold vs active now, weather strip, scans ticking live.
2. Click "Simulate avalanche: slope C" → incident appears, exposed skiers alerted.
3. Open a skier phone, see the alert banner; it auto-ACKs (DELIVERED).
4. Tap "I'm safe" / "I need help" → watch the possibly-caught count move live.
5. (stretch) QR join a jury phone, patrol "Found" buttons, 112 report, rescuer GPS map.

See `contract.md` for the full MQTT + UI contract.
