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

# ---- Task 13: rescuer searched-area map state ----
# Rescuers are ordinary MQTT clients (one per rescuer). The Flask walk route
# PUBLISHES rescuer/<id>/gps; central learns the new position only by RECEIVING
# that message on rescuer/+/gps (exactly like a real field device). Coverage and
# cones are owned by central and pushed to every screen over the existing SSE.
rescuers = {}       # id -> {id, color, x, y, trail:[{x,y}], client}
covered = set()     # set of (gx, gy) grid cells that have been searched
_next_rescuer = [1]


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


def on_rescuer_gps(rescuer_id, data):
    """A rescuer walked a step. We only ever update position here, on RECEIVING
    the gps message off the broker — never directly from the Flask route — so
    the broker genuinely carries the rescuer telemetry. We then flip the swept
    grid cells and push the new map state to every screen."""
    if not rescuer_id:
        return
    x = data.get("x")
    y = data.get("y")
    if x is None or y is None:
        return
    with LOCK:
        r = rescuers.get(rescuer_id)
        if r is None:
            # Rescuer may have been minted on another instance; track it anyway.
            r = {"id": rescuer_id, "color": m.rescuer_color(len(rescuers)),
                 "x": x, "y": y, "trail": [], "client": None}
            rescuers[rescuer_id] = r
        r["x"] = x
        r["y"] = y
        r["trail"].append({"x": x, "y": y})
        if len(r["trail"]) > 400:  # keep the trail bounded for the demo
            r["trail"] = r["trail"][-400:]
        _mark_searched(x, y)
    _notify()


def _mark_searched(x, y):
    """Flip every grid cell whose centre is within RESCUER_RADIUS of (x, y)."""
    n = m.GRID_N
    rad = m.RESCUER_RADIUS
    # Only scan the band of cells near the rescuer, not the whole grid.
    lo_i = max(0, int((x - rad) * n))
    hi_i = min(n - 1, int((x + rad) * n))
    lo_j = max(0, int((y - rad) * n))
    hi_j = min(n - 1, int((y + rad) * n))
    for gx in range(lo_i, hi_i + 1):
        for gy in range(lo_j, hi_j + 1):
            cx = (gx + 0.5) / n
            cy = (gy + 0.5) / n
            if (cx - x) ** 2 + (cy - y) ** 2 <= rad * rad:
                covered.add((gx, gy))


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

    # Fresh search for the new incident: clear coverage + rescuer trails.
    covered.clear()
    for r in rescuers.values():
        r["trail"] = [{"x": r["x"], "y": r["y"]}]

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
def _skier_box_pos(pass_id):
    """Last-known map position of a skier = the box position of their last lift.
    Falls back to the slope's lift if we somehow have no lift on file."""
    lift = skiers.get(pass_id, {}).get("last_lift")
    if lift is None and incident:
        serving = incident.get("lifts") or []
        lift = serving[0] if serving else None
    pos = m.LIFT_POS.get(lift)
    if pos is None:
        return None
    return {"x": pos["x"], "y": pos["y"]}


def _cone_for(pass_id):
    """Likely-burial cone for one possibly-caught skier.

    A FIRST-ORDER likely-area estimate (NOT real avalanche physics): apex at the
    skier's last-known position, pointing down the slope's fixed fall line, with
    runout length scaled by weather risk and a fixed uncertainty half-angle."""
    if not incident:
        return None
    apex = _skier_box_pos(pass_id)
    if apex is None:
        return None
    slope = incident.get("slope")
    direction = m.SLOPE_FALLLINE.get(slope)
    if direction is None:
        return None
    length = m.cone_runout(weather.get("risk_level", 3))
    return {
        "pass": pass_id,
        "apex": apex,
        "dir": direction,
        "length": length,
        "half_angle_deg": m.CONE_HALF_ANGLE_DEG,
    }


def map_state():
    """Searched-area map snapshot (Task 13), shared with every screen over SSE.
    Central is the single source of truth; clients only draw what is here."""
    rlist = [{"id": r["id"], "color": r["color"], "x": r["x"], "y": r["y"],
              "trail": list(r["trail"])}
             for r in sorted(rescuers.values(), key=lambda r: r["id"])]

    pins, cones = [], []
    if incident:
        for pid, st in rollcall.items():
            pos = _skier_box_pos(pid)
            if pos is None:
                continue
            on_list = st in STATE_ORDER   # SENT/DELIVERED/HELP = still caught
            pins.append({"pass": pid, "name": _skier(pid)["name"], "state": st,
                         "x": pos["x"], "y": pos["y"], "found": not on_list})
            if on_list:
                cone = _cone_for(pid)
                if cone:
                    cones.append(cone)

    return {
        "grid_n": m.GRID_N,
        "lifts": [{"lift": k, "x": v["x"], "y": v["y"]}
                  for k, v in m.LIFT_POS.items()],
        "slope": incident["slope"] if incident else None,
        "rescuers": rlist,
        "covered": [[gx, gy] for (gx, gy) in sorted(covered)],
        "pins": pins,
        "cones": cones,
    }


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
        "rescuer_join_url": f"http://{m.lan_ip()}:8000/rescuer/join",
        "map": map_state(),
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
    elif topic.startswith("rescuer/") and topic.endswith("/gps"):
        on_rescuer_gps(_rescuer_from_topic(topic), data)


def _rescuer_from_topic(topic):
    """Extract <id> from rescuer/<id>/gps."""
    parts = topic.split("/")
    if len(parts) == 3 and parts[0] == "rescuer" and parts[2] == "gps":
        return parts[1]
    return None


def start_mqtt():
    global _pub
    client = m.make_client("central")
    client.on_message = _on_message
    m.connect(client)
    client.subscribe([(m.T_LIFT_SCAN_SUB, 0), (m.T_WEATHER, 0),
                      (m.T_SENSOR_AVALANCHE, 0), (m.T_REPLY_SUB, 1),
                      (m.T_STATUS_SUB, 1), (m.T_PATROL_FOUND, 0),
                      (m.T_RESCUER_GPS_SUB, 0)])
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


class Rescuer:
    """A rescuer's field device: an ordinary MQTT client that publishes its
    position on rescuer/<id>/gps every time the rescuer walks a step. Central has
    no privileged channel to it — it learns new positions only by subscribing to
    rescuer/+/gps, exactly like a real GPS tracker in the field."""

    def __init__(self, rescuer_id, color, x=0.5, y=0.5):
        self.id = rescuer_id
        self.color = color
        self.x = x
        self.y = y
        self.client = m.make_client(m.rescuer_client_id(rescuer_id))
        m.connect(self.client)

    def publish_gps(self):
        """Publish the current position to the broker (central receives it)."""
        m.publish_json(self.client, m.rescuer_gps_topic(self.id),
                       {"id": self.id, "x": self.x, "y": self.y,
                        # lat/lon kept for contract compatibility (box as geo).
                        "lat": self.y, "lon": self.x, "ts": m.now_ts()})


def _clamp01(v):
    return 0.0 if v < 0.0 else (1.0 if v > 1.0 else v)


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


# ---- rescuer searched-area map (Task 13) ----
@app.route("/rescuer/join")
def rescuer_join():
    with LOCK:
        rid = f"R{_next_rescuer[0]}"
        _next_rescuer[0] += 1
        color = m.rescuer_color(len(rescuers))
        r = Rescuer(rid, color)
        rescuers[rid] = {"id": rid, "color": color, "x": r.x, "y": r.y,
                         "trail": [{"x": r.x, "y": r.y}], "client": r}
        # Announce the starting position through the broker right away.
        r.publish_gps()
    print(f"[central] rescuer joined: {rid}", flush=True)
    return redirect(url_for("rescuer_page", rescuer_id=rid))


@app.route("/rescuer/qr")
def rescuer_qr():
    import io
    import qrcode
    url = f"http://{m.lan_ip()}:8000/rescuer/join"
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), mimetype="image/png")


@app.route("/rescuer/<rescuer_id>")
def rescuer_page(rescuer_id):
    with LOCK:
        r = rescuers.get(rescuer_id)
        name = rescuer_id if r else None
    if r is None:
        # Unknown id (e.g. after restart) — send them back to join a fresh one.
        return redirect(url_for("rescuer_join"))
    return render_template("rescuer.html", rescuer_id=rescuer_id)


@app.route("/rescuer/<rescuer_id>/walk", methods=["POST"])
def rescuer_walk(rescuer_id):
    direction = request.form.get("dir")
    step = m.RESCUER_STEP
    deltas = {"up": (0, -step), "down": (0, step),
              "left": (-step, 0), "right": (step, 0)}
    with LOCK:
        r = rescuers.get(rescuer_id)
        if r and direction in deltas:
            dx, dy = deltas[direction]
            dev = r["client"]
            dev.x = _clamp01(dev.x + dx)
            dev.y = _clamp01(dev.y + dy)
            # Only PUBLISH here; central updates its own state on RECEIVE.
            dev.publish_gps()
    return ("", 204)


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
