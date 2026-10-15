"""Lavinville — all-in-one demo server.

One program, one port (:8000). Starting it brings up EVERYTHING:
  - the safety-center logic (ingest scans, incidents, roll call, alerts)
  - the dashboard (/), patrol (/patrol), 112 (/112)
  - the join flow (/join) + per-skier phone UIs (/phone/<pass>) + QR (/qr)
  - the simulated world, in background threads:
      * 3 no-app skiers (N01-N03) fixed on lifts with recent scans (unreachable,
        exposable -> they stay SENT when their slope is hit)
      * SIM_APP_SKIERS simulated app skiers (S01..) that scan every 20-45s and
        answer alerts automatically (random safe/help) so the demo is lively
  - real people / jury join from their phones by scanning the QR (pass P01, P02..),
    each joined phone auto-scans lifts so it can be exposed and alerted.

All components still talk ONLY through LavinMQ. The simulated skiers and the
real joined phones are ordinary MQTT clients; central has no privileged channel.

Run:  python central.py      (or ./run.sh, which also starts the broker)
"""
import json
import queue
import random
import threading
import time

from flask import (Flask, Response, redirect, render_template, request,
                   url_for)

import mqttutil as m

# ---------------------------------------------------------------------------
# Safety-center state (keyed by pass id). Nothing here assumes a fixed roster.
# ---------------------------------------------------------------------------
LOCK = threading.RLock()
SEED = m.seed_by_pass()          # the 3 no-app skiers

skiers = {}      # pass -> {name, has_app, last_lift, last_scan_ts, status}
incident = None  # None or {incident, slope, lifts, ts}
rollcall = {}    # pass -> SENT/DELIVERED/HELP/SAFE/FOUND
weather = dict(m.WEATHER)

STATE_ORDER = {"HELP": 0, "SENT": 1, "DELIVERED": 2}
_sse_subs = set()
_pub = None       # central's publisher client


def _skier(pass_id):
    s = skiers.get(pass_id)
    if s is None:
        seed = SEED.get(pass_id, {})
        s = {
            "name": seed.get("name", pass_id),
            "has_app": seed.get("has_app", True),
            "last_lift": None,
            "last_scan_ts": None,
            "status": "unknown",
        }
        skiers[pass_id] = s
    return s


def is_active(s, now):
    return s["last_scan_ts"] is not None and (now - s["last_scan_ts"]) <= m.ACTIVE_WINDOW


def _notify():
    data = json.dumps(dashboard_state())
    for q in list(_sse_subs):
        try:
            q.put_nowait(data)
        except Exception:
            pass


# ---------------------------------------------------------------------------
# MQTT ingest (central's subscriptions)
# ---------------------------------------------------------------------------
def on_scan(pass_id, data):
    if not pass_id:
        return
    with LOCK:
        s = _skier(pass_id)
        s["last_lift"] = data.get("lift")
        s["last_scan_ts"] = data.get("ts", m.now_ts())
        if s["status"] == "unknown":
            s["status"] = "online"
    _notify()


def on_weather(data):
    with LOCK:
        weather.update(data)
    _notify()


def on_sensor(data):
    slope = data.get("slope")
    if not slope:
        return
    with LOCK:
        _create_incident(slope, data.get("ts", m.now_ts()))
    _notify()


def on_reply(pass_id, data):
    rtype = data.get("type")
    with LOCK:
        if pass_id not in rollcall:
            return
        if rtype == "delivered":
            if rollcall[pass_id] == "SENT":
                rollcall[pass_id] = "DELIVERED"
        elif rtype == "safe":
            rollcall[pass_id] = "SAFE"
        elif rtype == "help":
            rollcall[pass_id] = "HELP"
    _publish_112()
    _notify()


def on_status(pass_id, data):
    with LOCK:
        _skier(pass_id)["status"] = data.get("state")
    _notify()


def on_found(data):
    pass_id = data.get("pass")
    with LOCK:
        if pass_id in rollcall:
            rollcall[pass_id] = "FOUND"
    _publish_112()
    _notify()


# ---------------------------------------------------------------------------
# Incident logic
# ---------------------------------------------------------------------------
def _create_incident(slope, ts):
    global incident
    lifts = m.lifts_serving(slope)
    inc_id = f"INC-{int(ts)}"
    incident = {"incident": inc_id, "slope": slope, "lifts": lifts, "ts": ts}
    now = m.now_ts()

    exposed = [
        pid for pid, s in skiers.items()
        if is_active(s, now) and s["last_lift"] in lifts
        and (now - s["last_scan_ts"]) <= m.EXPOSURE_WINDOW
    ]

    rollcall.clear()
    for pid in exposed:
        rollcall[pid] = "SENT"
        m.publish_json(_pub, m.alert_topic(pid),
                       {"incident": inc_id, "slope": slope,
                        "text": f"Avalanche on slope {slope}. Are you safe?"},
                       qos=1)
    print(f"[central] incident {inc_id} slope {slope} lifts {lifts} -> exposed {exposed}", flush=True)

    m.publish_json(_pub, m.T_PATROL_INCIDENT,
                   {"incident": inc_id, "slope": slope, "lifts": lifts, "missing": exposed})
    _publish_112()


def _counts():
    c = {"HELP": 0, "SENT": 0, "DELIVERED": 0, "SAFE": 0, "FOUND": 0}
    for st in rollcall.values():
        c[st] = c.get(st, 0) + 1
    return c


def _publish_112():
    if not incident:
        return
    c = _counts()
    exposed = len(rollcall)
    possibly = c["HELP"] + c["SENT"] + c["DELIVERED"]
    counts = {"exposed": exposed, "safe": c["SAFE"],
              "possibly_caught": possibly, "needs_help": c["HELP"]}
    text = (f"Avalanche slope {incident['slope']}. Exposed {exposed}, "
            f"safe {c['SAFE']}, possibly caught {possibly}, need help {c['HELP']}.")
    m.publish_json(_pub, m.T_EMS_REPORT, {"text": text, "counts": counts})


# ---------------------------------------------------------------------------
# Snapshots for templates (names per contract.md)
# ---------------------------------------------------------------------------
def dashboard_state():
    now = m.now_ts()
    all_ids = sorted(set(list(SEED.keys()) + list(skiers.keys())))
    rows, active_now = [], 0
    for pid in all_ids:
        s = _skier(pid)
        active = is_active(s, now)
        if active:
            active_now += 1
        age = None if s["last_scan_ts"] is None else int(now - s["last_scan_ts"])
        rows.append({
            "pass": pid, "name": s["name"], "last_lift": s["last_lift"],
            "last_scan_age": age, "active": active, "status": s["status"],
            "lost_contact": s["status"] == "offline", "state": rollcall.get(pid),
        })
    c = _counts()
    caught = [r for r in rows if r["state"] in STATE_ORDER]
    caught.sort(key=lambda r: (STATE_ORDER[r["state"]], r["pass"]))
    return {
        "weather": dict(weather),
        "passes_sold": len(all_ids),
        "active_now": active_now,
        "skiers": rows,
        "incident": incident,
        "possibly_caught": c["HELP"] + c["SENT"] + c["DELIVERED"],
        "breakdown": c,
        "caught_list": caught,
        "join_url": f"http://{m.lan_ip()}:8000/join",
    }


# ---------------------------------------------------------------------------
# MQTT wiring for central
# ---------------------------------------------------------------------------
def _on_message(_c, _u, msg):
    try:
        data = m.decode_json(msg.payload)
    except Exception:
        return
    topic = msg.topic
    if topic.startswith("resort/lift/"):
        on_scan(data.get("pass"), data)
    elif topic == m.T_WEATHER:
        on_weather(data)
    elif topic == m.T_SENSOR_AVALANCHE:
        on_sensor(data)
    elif topic.endswith("/reply"):
        on_reply(m.pass_from_topic(topic), data)
    elif topic.endswith("/status"):
        on_status(m.pass_from_topic(topic), data)
    elif topic == m.T_PATROL_FOUND:
        on_found(data)


def start_mqtt():
    global _pub
    client = m.make_client("central")
    client.on_message = _on_message
    m.connect(client)
    client.subscribe([(m.T_LIFT_SCAN_SUB, 0), (m.T_WEATHER, 0),
                      (m.T_SENSOR_AVALANCHE, 0), (m.T_REPLY_SUB, 1),
                      (m.T_STATUS_SUB, 1), (m.T_PATROL_FOUND, 0)])
    _pub = client
    print("[central] subscribed; listening on LavinMQ", flush=True)


# ===========================================================================
# Simulated world + joined phones. Each is an ordinary MQTT client; they talk
# to central only through the broker, exactly like a real phone would.
# ===========================================================================
class Phone:
    """A phone client: subscribes to its alert topic, auto-ACKs, has a Last Will,
    and can toggle reception. Used for BOTH simulated app skiers and real joins.
    `auto_answer` makes simulated skiers reply safe/help on their own."""

    def __init__(self, pass_id, name, auto_answer=False):
        self.pass_id = pass_id
        self.name = name
        self.auto_answer = auto_answer
        self.alert = None
        self.state = None
        self.reception = True
        self.client = None
        self._connect()

    def _connect(self):
        c = m.make_client(
            f"phone-{self.pass_id}",
            clean_session=False,
            will_topic=m.status_topic(self.pass_id),
            will_payload={"pass": self.pass_id, "state": "offline"},
        )
        c.on_connect = self._on_connect
        c.on_message = self._on_message
        m.connect(c)
        self.client = c

    def _on_connect(self, client, _u, _flags, _rc, _props=None):
        client.subscribe(m.alert_topic(self.pass_id), qos=1)
        m.publish_json(client, m.status_topic(self.pass_id),
                       {"pass": self.pass_id, "state": "online"}, qos=1)

    def _on_message(self, client, _u, msg):
        try:
            data = m.decode_json(msg.payload)
        except Exception:
            return
        self.alert = {"incident": data.get("incident"),
                      "slope": data.get("slope"), "text": data.get("text")}
        self.state = "delivered"
        m.publish_json(client, m.reply_topic(self.pass_id),
                       {"pass": self.pass_id, "incident": data.get("incident"),
                        "type": "delivered"}, qos=1)
        if self.auto_answer:
            # Simulated skier answers after a short, human-ish delay.
            delay = random.uniform(2, 8)
            choice = random.choices(["safe", "help"], weights=[0.8, 0.2])[0]
            threading.Timer(delay, lambda: self.reply(choice)).start()

    def reply(self, rtype):
        self.state = rtype
        if self.client and self.reception:
            inc = self.alert["incident"] if self.alert else None
            m.publish_json(self.client, m.reply_topic(self.pass_id),
                           {"pass": self.pass_id, "incident": inc, "type": rtype}, qos=1)

    def set_reception(self, on):
        if on and not self.reception:
            self.reception = True
            self._connect()
        elif not on and self.reception:
            self.reception = False
            try:
                self.client.loop_stop()
                sock = self.client.socket()
                if sock:
                    sock.close()
            except Exception:
                pass


phones = {}            # pass -> Phone  (sim app skiers + real joins)
_scan_pub = None
_next_join = [1]


def _scan(pass_id, lift):
    m.publish_json(_scan_pub, m.lift_scan_topic(lift),
                   {"pass": pass_id, "lift": lift, "ts": m.now_ts()})


def _sim_world():
    """Background world generator. Runs forever once started."""
    global _scan_pub
    _scan_pub = m.make_client("sim-scanner")
    m.connect(_scan_pub)

    # Static weather, republished so late subscribers see it.
    def weather_loop():
        while True:
            m.publish_json(_scan_pub, m.T_WEATHER, dict(m.WEATHER), retain=True)
            time.sleep(5)
    threading.Thread(target=weather_loop, daemon=True).start()

    # 3 no-app skiers: fixed lift, re-scanned every ~30s so they stay active and
    # exposable (they have no phone, so an incident leaves them SENT).
    def noapp_loop():
        while True:
            for pid, s in SEED.items():
                _scan(pid, s["fixed_lift"])
            time.sleep(30)
    threading.Thread(target=noapp_loop, daemon=True).start()

    # Simulated app skiers: a phone each (auto-answers) + a scan loop.
    for i in range(1, m.SIM_APP_SKIERS + 1):
        pid = f"{m.SIM_PREFIX}{i:02d}"
        phones[pid] = Phone(pid, m.sim_name(i), auto_answer=True)

    def sim_scan_loop():
        while True:
            for pid in [p for p in phones if p.startswith(m.SIM_PREFIX)]:
                _scan(pid, random.choice(m.LIFTS))
            # Also keep joined phones scanning.
            for pid in [p for p in phones if p.startswith(m.JOIN_PREFIX)]:
                _scan(pid, random.choice(m.LIFTS))
            time.sleep(random.uniform(m.SCAN_INTERVAL_MIN, m.SCAN_INTERVAL_MAX))
    threading.Thread(target=sim_scan_loop, daemon=True).start()
    print(f"[central] simulated world: {m.SIM_APP_SKIERS} app skiers + "
          f"{len(SEED)} no-app skiers scanning", flush=True)


# ---------------------------------------------------------------------------
# Flask app (dashboard + patrol + 112 + join + phones, all on :8000)
# ---------------------------------------------------------------------------
app = Flask(__name__)


@app.route("/")
def dashboard():
    with LOCK:
        return render_template("dashboard.html", **dashboard_state())


@app.route("/trigger", methods=["POST"])
def trigger():
    slope = request.form.get("slope")
    if slope:
        m.publish_json(_pub, m.T_SENSOR_AVALANCHE, {"slope": slope, "ts": m.now_ts()})
    return redirect("/")


@app.route("/patrol")
def patrol():
    with LOCK:
        st = dashboard_state()
    return render_template("patrol.html", incident=st["incident"],
                           caught_list=st["caught_list"],
                           lifts=st["incident"]["lifts"] if st["incident"] else [])


@app.route("/found", methods=["POST"])
def found():
    pass_id = request.form.get("pass")
    if pass_id:
        m.publish_json(_pub, m.T_PATROL_FOUND, {"pass": pass_id})
    return redirect("/patrol")


@app.route("/112")
def ems():
    with LOCK:
        c = _counts()
        report = {
            "text": (f"Avalanche slope {incident['slope']}." if incident else "No active incident."),
            "counts": {"exposed": len(rollcall), "safe": c["SAFE"],
                       "possibly_caught": c["HELP"] + c["SENT"] + c["DELIVERED"],
                       "needs_help": c["HELP"]},
        }
        inc = incident
    return render_template("112.html", report=report, incident=inc)


@app.route("/events")
def events():
    def stream():
        q = queue.Queue()
        _sse_subs.add(q)
        try:
            yield f"data: {json.dumps(dashboard_state())}\n\n"
            while True:
                try:
                    yield f"data: {q.get(timeout=15)}\n\n"
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            _sse_subs.discard(q)
    return Response(stream(), mimetype="text/event-stream")


# ---- join + phones ----
@app.route("/join")
def join():
    with LOCK:
        pid = f"{m.JOIN_PREFIX}{_next_join[0]:02d}"
        _next_join[0] += 1
        name = request.args.get("name") or f"Skier {pid}"
        phones[pid] = Phone(pid, name, auto_answer=False)
        # Immediate first scan so they show up as active right away.
        if _scan_pub is not None:
            _scan(pid, random.choice(m.LIFTS))
    print(f"[central] joined: {pid} ({name})", flush=True)
    return redirect(url_for("phone", pass_id=pid))


@app.route("/qr")
def qr():
    import io
    import qrcode
    url = f"http://{m.lan_ip()}:8000/join"
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), mimetype="image/png")


@app.route("/phone/<pass_id>")
def phone(pass_id):
    with LOCK:
        p = phones.get(pass_id)
        if not p:
            name = SEED.get(pass_id, {}).get("name", pass_id)
            return render_template("phone.html",
                                   skier={"pass": pass_id, "name": name, "last_lift": None},
                                   alert=None, state=None, reception=False, no_app=True)
        last_lift = skiers.get(pass_id, {}).get("last_lift")
        return render_template("phone.html",
                               skier={"pass": pass_id, "name": p.name, "last_lift": last_lift},
                               alert=p.alert, state=p.state, reception=p.reception, no_app=False)


@app.route("/phone/<pass_id>/reply", methods=["POST"])
def phone_reply(pass_id):
    rtype = request.form.get("type")
    with LOCK:
        p = phones.get(pass_id)
    if p and rtype in ("safe", "help"):
        p.reply(rtype)
    return redirect(url_for("phone", pass_id=pass_id))


@app.route("/phone/<pass_id>/reception", methods=["POST"])
def phone_reception(pass_id):
    on = request.form.get("on") == "1"
    with LOCK:
        p = phones.get(pass_id)
    if p:
        p.set_reception(on)
    return redirect(url_for("phone", pass_id=pass_id))


if __name__ == "__main__":
    start_mqtt()
    _sim_world()
    ip = m.lan_ip()
    print(f"[central] ALL-IN-ONE on http://localhost:8000  (LAN: http://{ip}:8000)", flush=True)
    print(f"[central] skiers join at  http://{ip}:8000/join   (QR at /qr)", flush=True)
    app.run(host="0.0.0.0", port=8000, threaded=True, use_reloader=False)
