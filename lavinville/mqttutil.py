"""Shared LavinMQ MQTT helpers and resort config for the Lavinville demo.

SHARED FILE — owned by the team. Change only by agreement (see .kiro/steering).
Every Lavinville service connects through here so config and topic names live
in one place. All services talk ONLY through LavinMQ (MQTT 3.1.1, port 1883).

Follows the paho 2.x pattern from examples/mqtt_demo.py:
  mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=...)
"""
import json
import os
import time

import paho.mqtt.client as mqtt

# ---------------------------------------------------------------------------
# Broker connection (local ./opt LavinMQ, guest/guest only works locally)
# ---------------------------------------------------------------------------
MQTT_HOST = os.getenv("MQTT_HOST", "localhost")
MQTT_PORT = int(os.getenv("MQTT_PORT", "1883"))
MQTT_USER = os.getenv("MQTT_USER", "guest")
MQTT_PASS = os.getenv("MQTT_PASS", "guest")

# ---------------------------------------------------------------------------
# Topic templates. Use the helpers below to fill in the <pass>/<lift>/<id>.
# Keep these in sync with contract.md — it is the source of truth.
# ---------------------------------------------------------------------------
T_LIFT_SCAN = "resort/lift/{lift}/scan"        # resort -> central   {pass, lift, ts}
T_LIFT_SCAN_SUB = "resort/lift/+/scan"         # central subscribes
T_SENSOR_AVALANCHE = "resort/sensor/avalanche"  # dashboard/resort -> central {slope, ts}
T_WEATHER = "resort/weather"                    # resort -> central   {risk_level, wind, snow_cm}

T_ALERT = "skier/{pass_id}/alert"               # central -> phone, QoS 1 {incident, slope, text}
T_ALERT_SUB = "skier/+/alert"
T_REPLY = "skier/{pass_id}/reply"               # phone -> central    {pass, incident, type}
T_REPLY_SUB = "skier/+/reply"
T_STATUS = "skier/{pass_id}/status"             # phone -> central, also Last Will {pass, state}
T_STATUS_SUB = "skier/+/status"

T_PATROL_INCIDENT = "patrol/incident"           # central -> patrol   {incident, slope, lifts, missing}
T_PATROL_FOUND = "patrol/found"                 # patrol -> central   {pass}

T_EMS_REPORT = "ems/112/report"                 # central -> 112      {text, counts}

T_RESCUER_GPS = "rescuer/{rescuer_id}/gps"      # rescuer sim -> central {id, lat, lon, ts}
T_RESCUER_GPS_SUB = "rescuer/+/gps"


def lift_scan_topic(lift):
    return T_LIFT_SCAN.format(lift=lift)


def alert_topic(pass_id):
    return T_ALERT.format(pass_id=pass_id)


def reply_topic(pass_id):
    return T_REPLY.format(pass_id=pass_id)


def status_topic(pass_id):
    return T_STATUS.format(pass_id=pass_id)


def rescuer_gps_topic(rescuer_id):
    return T_RESCUER_GPS.format(rescuer_id=rescuer_id)


def rescuer_client_id(rescuer_id):
    return f"rescuer-{rescuer_id}"


def pass_from_topic(topic):
    """Extract the <pass> from skier/<pass>/<something> topics."""
    parts = topic.split("/")
    if len(parts) >= 3 and parts[0] == "skier":
        return parts[1]
    return None


def lift_from_scan_topic(topic):
    """Extract the <lift> from resort/lift/<lift>/scan topics."""
    parts = topic.split("/")
    if len(parts) == 4 and parts[0] == "resort" and parts[1] == "lift":
        return parts[2]
    return None


# ---------------------------------------------------------------------------
# Resort layout and timing windows
# ---------------------------------------------------------------------------
# Which slopes each lift serves.
LIFT_SLOPES = {
    "L1": ["A", "B"],
    "L2": ["B", "C"],
    "L3": ["C", "D"],
    "L4": ["D"],
}
SLOPES = ["A", "B", "C", "D"]
LIFTS = list(LIFT_SLOPES.keys())

ACTIVE_WINDOW = 600   # seconds (10 min): scanned within this => ACTIVE
EXPOSURE_WINDOW = 120  # seconds (2 min): last scan this recent on a serving lift => EXPOSED

# Scan cadence for active skiers (seconds, inclusive range).
SCAN_INTERVAL_MIN = 20
SCAN_INTERVAL_MAX = 45


def lifts_serving(slope):
    """Return the list of lifts that serve a given slope."""
    return [lift for lift, slopes in LIFT_SLOPES.items() if slope in slopes]


# ---------------------------------------------------------------------------
# Seed roster: 20 skiers P01-P20.
#   - has_app=False  -> actively skiing but no phone app (can never ACK an alert).
#     These 3 sit on a fixed lift with a recent scan, so an incident on their
#     slope leaves them SENT (unreachable, possibly caught).
#
# These are the ONLY seed skiers. Everyone else is simulated at runtime by
# central (sim app-skiers, prefix "S") or joins live via phone (prefix "P").
# Central keys state off whatever pass IDs appear, so none of this is fixed-size.
# ---------------------------------------------------------------------------
SEED_SKIERS = [
    {"pass": "N01", "name": "Henrik (no app)", "has_app": False, "fixed_lift": "L2"},
    {"pass": "N02", "name": "Olga (no app)",   "has_app": False, "fixed_lift": "L3"},
    {"pass": "N03", "name": "Rune (no app)",   "has_app": False, "fixed_lift": "L1"},
]

# How many simulated app-skiers central spawns on startup (scan + can be alerted).
SIM_APP_SKIERS = 12
SIM_PREFIX = "S"   # simulated app skiers:  S01, S02, ...
JOIN_PREFIX = "P"  # real people / jury who join via phone: P01, P02, ...

# Simulated-skier display names (cycled; index-based fallback if exhausted).
SIM_NAMES = [
    "Astrid", "Bjorn", "Celine", "Dag", "Elin", "Frode", "Gunn", "Ida",
    "Jonas", "Kari", "Lars", "Mia", "Nils", "Pia", "Sofie", "Tobias",
]


def seed_by_pass():
    """Seed roster (the 3 no-app skiers) as a dict keyed by pass id."""
    return {s["pass"]: dict(s) for s in SEED_SKIERS}


def sim_name(i):
    """Display name for the i-th (1-based) simulated app skier."""
    return SIM_NAMES[(i - 1) % len(SIM_NAMES)]


# Static weather for the dashboard (not actively simulated).
WEATHER = {"risk_level": 4, "wind": 12, "snow_cm": 30}


# ---------------------------------------------------------------------------
# Task 13 — rescuer searched-area map config
# ---------------------------------------------------------------------------
# The "affected hill" is a normalized 0..1 x 0..1 box. All map positions
# (lifts, skier pins, rescuers, cones) live in this box; clients draw it into
# whatever pixel size they like. (0,0) is top-left, (1,1) is bottom-right, so
# "downhill" (toward the valley) means +y (growing y).
#
# This is a STYLIZED slope, not real geodata — no map tiles, no GPS fix. The
# D-pad walk is the only movement; coverage/cones are first-order visual
# estimates computed in central and shared over the broker + SSE.

# Coarse coverage grid overlaid on the box (GRID_N x GRID_N cells).
GRID_N = 24

# Fixed position of each lift on the box. Lifts sit high (small y = uphill);
# their served slopes run downhill from there. Hand-placed for a legible layout.
LIFT_POS = {
    "L1": {"x": 0.22, "y": 0.20},
    "L2": {"x": 0.45, "y": 0.16},
    "L3": {"x": 0.68, "y": 0.22},
    "L4": {"x": 0.84, "y": 0.30},
}

# Per-slope fall-line (downhill) unit vectors on the box. All point generally
# downhill (+y) with a sideways lean so slopes fan out across the face. These
# are rough demo directions, NOT surveyed aspects.
import math as _math

def _unit(dx, dy):
    n = _math.hypot(dx, dy) or 1.0
    return {"x": dx / n, "y": dy / n}

SLOPE_FALLLINE = {
    "A": _unit(-0.35, 1.0),
    "B": _unit(-0.12, 1.0),
    "C": _unit(0.12, 1.0),
    "D": _unit(0.35, 1.0),
}

# Likely-burial cone geometry (a first-order likely-area estimate, not physics).
# Runout length scales with weather risk 1..5: length = BASE + risk * FACTOR.
CONE_BASE_LEN = 0.10        # normalized box units
CONE_RISK_FACTOR = 0.06     # per risk level (risk 5 -> 0.10 + 0.30 = 0.40)
CONE_HALF_ANGLE_DEG = 28.0  # uncertainty half-angle of the wedge

# Rescuer walk + coverage.
RESCUER_STEP = 0.05         # box units moved per D-pad press
RESCUER_RADIUS = 0.08       # cells within this radius of a rescuer are searched
RESCUER_COLORS = ["#4ea3ff", "#ffb02e", "#37d67a", "#c77dff", "#ff5a5f"]


def cone_runout(risk_level):
    """Runout length for a given weather risk (1..5). Higher risk = longer."""
    try:
        risk = float(risk_level)
    except (TypeError, ValueError):
        risk = 3.0
    return CONE_BASE_LEN + risk * CONE_RISK_FACTOR


def rescuer_color(index):
    """Distinct color for the index-th (0-based) rescuer."""
    return RESCUER_COLORS[index % len(RESCUER_COLORS)]


# ---------------------------------------------------------------------------
# Connection + JSON pub/sub helpers
# ---------------------------------------------------------------------------
def make_client(client_id, clean_session=True, will_topic=None, will_payload=None, will_qos=1):
    """Create and configure a paho 2.x MQTT client (not yet connected).

    - clean_session=False keeps a persistent session so QoS-1 messages queue
      while the client is offline (used by phones for F7).
    - will_topic/will_payload register an MQTT Last Will (used by phones for F8).
    """
    client = mqtt.Client(
        mqtt.CallbackAPIVersion.VERSION2,
        client_id=client_id,
        clean_session=clean_session,
    )
    client.username_pw_set(MQTT_USER, MQTT_PASS)
    if will_topic is not None:
        payload = will_payload
        if not isinstance(payload, (str, bytes)) and payload is not None:
            payload = json.dumps(payload)
        client.will_set(will_topic, payload=payload, qos=will_qos, retain=False)
    return client


def connect(client, start_loop=True):
    """Connect a client to the broker and (optionally) start its network loop."""
    client.connect(MQTT_HOST, MQTT_PORT)
    if start_loop:
        client.loop_start()
    return client


def publish_json(client, topic, data, qos=0, retain=False):
    """Publish a dict as a JSON message. Returns the paho MQTTMessageInfo."""
    return client.publish(topic, json.dumps(data), qos=qos, retain=retain)


def decode_json(payload):
    """Decode an MQTT payload (bytes/str) into a Python object."""
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    return json.loads(payload)


def now_ts():
    """Current unix time in seconds (float), the `ts` used across the contract."""
    return time.time()


def lan_ip():
    """Best-effort LAN IP of this machine, so a phone on the same wifi can reach
    the server. Falls back to 127.0.0.1. (No packets are actually sent.)"""
    import socket

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


# ---------------------------------------------------------------------------
# Self-test: python mqttutil.py --selftest
# Publishes a message and receives it back through the live broker.
# ---------------------------------------------------------------------------
def _selftest():
    import sys

    topic = "lavinville/selftest"
    got = []

    def on_message(_c, _u, msg):
        got.append(decode_json(msg.payload))

    sub = make_client("lavinville-selftest-sub")
    sub.on_message = on_message
    connect(sub)
    sub.subscribe(topic, qos=1)
    time.sleep(0.5)

    pub = make_client("lavinville-selftest-pub")
    connect(pub)
    sent = {"hello": "lavinville", "ts": now_ts()}
    publish_json(pub, topic, sent, qos=1).wait_for_publish()

    deadline = time.time() + 5
    while not got and time.time() < deadline:
        time.sleep(0.1)

    sub.loop_stop(); sub.disconnect()
    pub.loop_stop(); pub.disconnect()

    if got and got[0].get("hello") == "lavinville":
        print("SELFTEST OK: round-trip through LavinMQ succeeded")
        return 0
    print("SELFTEST FAILED: no message received")
    return 1


if __name__ == "__main__":
    import sys

    if "--selftest" in sys.argv:
        raise SystemExit(_selftest())
    print("mqttutil: shared Lavinville MQTT helpers. Run with --selftest to check the broker.")
