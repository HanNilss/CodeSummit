"""Lavinville phones (Person 2's people).

One MQTT client per skier that has an app (client_id phone-<pass>):
  - subscribes to skier/<pass>/alert (QoS 1)
  - on alert, auto-publishes reply {type: delivered}
  - "I'm safe"/"I need help" buttons publish reply {type: safe|help}
  - registers a Last Will on skier/<pass>/status = offline (F8)
  - publishes {state: online} on connect
  - reception switch: OFF disconnects, ON reconnects
QR join: /join mints a fresh pass (P21+), spawns a phone, redirects to it.

Serves phone UIs on :8001.  Run:  python phones.py
"""
import io
import threading

import qrcode
from flask import Flask, Response, redirect, render_template, request, url_for

import mqttutil as m

LOCK = threading.RLock()
phones = {}   # pass -> Phone
SEED = m.seed_by_pass()
_next_jury = [1]


class Phone:
    def __init__(self, pass_id, name):
        self.pass_id = pass_id
        self.name = name
        self.alert = None        # None or {incident, slope, text}
        self.state = None        # last reply type sent: delivered|safe|help
        self.reception = True
        self.client = None
        self._connect()

    def _connect(self):
        c = m.make_client(
            f"phone-{self.pass_id}",
            clean_session=False,  # persistent: queue QoS-1 alerts while offline (F7)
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
        with LOCK:
            self.alert = {"incident": data.get("incident"),
                          "slope": data.get("slope"), "text": data.get("text")}
            self.state = "delivered"
        # Auto delivery ACK
        m.publish_json(client, m.reply_topic(self.pass_id),
                       {"pass": self.pass_id, "incident": data.get("incident"),
                        "type": "delivered"}, qos=1)
        print(f"[phone {self.pass_id}] alert -> auto delivered", flush=True)

    def reply(self, rtype):
        with LOCK:
            self.state = rtype
        if self.client and self.reception:
            inc = self.alert["incident"] if self.alert else None
            m.publish_json(self.client, m.reply_topic(self.pass_id),
                           {"pass": self.pass_id, "incident": inc, "type": rtype}, qos=1)
            print(f"[phone {self.pass_id}] reply {rtype}", flush=True)

    def set_reception(self, on):
        with LOCK:
            if on and not self.reception:
                self.reception = True
                self._connect()
                print(f"[phone {self.pass_id}] reception ON (reconnect)", flush=True)
            elif not on and self.reception:
                self.reception = False
                # Abrupt drop: no clean disconnect, so the Last Will fires.
                try:
                    self.client.loop_stop()
                    sock = self.client.socket()
                    if sock:
                        sock.close()
                except Exception:
                    pass
                print(f"[phone {self.pass_id}] reception OFF (dropped)", flush=True)


def spawn_phones():
    """Spawn a phone client per simulated app skier (S01..). The 3 no-app skiers
    (N01-N03) have no phone. Real people/jury get a phone via /join (P01..)."""
    with LOCK:
        for i in range(1, m.SIM_APP_SKIERS + 1):
            pid = f"{m.SIM_PREFIX}{i:02d}"
            if pid not in phones:
                phones[pid] = Phone(pid, m.sim_name(i))
    print(f"[phones] spawned {len(phones)} phones", flush=True)


app = Flask(__name__)


@app.route("/")
def overview():
    with LOCK:
        rows = []
        for pass_id, s in sorted(SEED.items()):   # the 3 no-app skiers
            rows.append({"pass": pass_id, "name": s["name"],
                         "has_app": s["has_app"], "last_lift": None})
        for pass_id, p in sorted(phones.items()):  # sim app skiers + joins
            rows.append({"pass": pass_id, "name": p.name, "has_app": True, "last_lift": None})
    return render_template("overview.html", skiers=rows)


@app.route("/phone/<pass_id>")
def phone(pass_id):
    with LOCK:
        p = phones.get(pass_id)
        if not p:
            seed = SEED.get(pass_id)
            name = seed["name"] if seed else pass_id
            return render_template("phone.html",
                                   skier={"pass": pass_id, "name": name, "last_lift": None},
                                   alert=None, state=None, reception=False, no_app=True)
        return render_template("phone.html",
                               skier={"pass": pass_id, "name": p.name, "last_lift": None},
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


@app.route("/join")
def join():
    with LOCK:
        pass_id = f"{m.JOIN_PREFIX}{_next_jury[0]:02d}"
        _next_jury[0] += 1
        name = request.args.get("name") or f"Skier {pass_id}"
        phones[pass_id] = Phone(pass_id, name)
    print(f"[phones] joined as {pass_id}", flush=True)
    return redirect(url_for("phone", pass_id=pass_id))


@app.route("/qr")
def qr():
    # Build from the LAN IP so a phone on the same wifi can actually reach us.
    url = f"http://{m.lan_ip()}:8001/join"
    img = qrcode.make(url)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), mimetype="image/png")


# Jury skiers also need to scan lifts so they can be exposed. Give each new
# jury phone a lightweight scan loop (seed skiers are scanned by resort.py).
_jury_scan_pub = None


def _jury_scanner():
    import random
    import time
    global _jury_scan_pub
    _jury_scan_pub = m.make_client("phones-jury-scanner")
    m.connect(_jury_scan_pub)
    while True:
        with LOCK:
            jury = [pid for pid in phones if pid not in SEED]
        for pid in jury:
            lift = random.choice(m.LIFTS)
            m.publish_json(_jury_scan_pub, m.lift_scan_topic(lift),
                           {"pass": pid, "lift": lift, "ts": m.now_ts()})
        time.sleep(random.uniform(m.SCAN_INTERVAL_MIN, m.SCAN_INTERVAL_MAX))


if __name__ == "__main__":
    spawn_phones()
    threading.Thread(target=_jury_scanner, daemon=True).start()
    print("[phones] UI on http://localhost:8001  (/ , /phone/<pass>, /join, /qr)", flush=True)
    app.run(host="0.0.0.0", port=8001, threaded=True, use_reloader=False)
