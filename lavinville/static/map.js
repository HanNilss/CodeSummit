/* Lavinville searched-area map renderer + rescuer guidance (Task 13).
 *
 * Central is the single source of truth: it owns coverage + cones and ships
 * them in the SSE snapshot's `map` field. This file only DRAWS what it is
 * given, plus a small read-only analysis (how much of the likely area has been
 * searched, and which unsearched spot is closest for a given rescuer). That
 * analysis never feeds back into central.
 *
 * Map coords are normalized 0..1 ((0,0) top-left, +y = downhill). We draw into
 * a 1000x1000 viewBox and let CSS size the <svg>.
 *
 * Mirrored config (display only — source of truth is mqttutil.py):
 *   LIFT_SLOPES, SLOPE_FALLLINE, RESCUER_STEP
 */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";
  const V = 1000;                       // viewBox size
  const S = (v) => v * V;

  const C = {
    snow: "#F7FAF8", glacier: "#D8EAF0", frozen: "#7CA7B0",
    forest: "#123B35", soft: "#4B6B63", signal: "#FF7A3D", mist: "#EAF0EC",
  };

  // Mirrors of mqttutil.py (display only).
  const LIFT_SLOPES = { L1: ["A", "B"], L2: ["B", "C"], L3: ["C", "D"], L4: ["D"] };
  const unit = (x, y) => { const n = Math.hypot(x, y) || 1; return { x: x / n, y: y / n }; };
  const FALL = { A: unit(-0.35, 1), B: unit(-0.12, 1), C: unit(0.12, 1), D: unit(0.35, 1) };
  const STEP = 0.05;                    // RESCUER_STEP

  function el(name, attrs, text) {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text != null) n.textContent = text;
    return n;
  }

  function slopeLine(slope, lifts) {
    const serving = lifts.filter((l) => (LIFT_SLOPES[l.lift] || []).includes(slope));
    if (!serving.length) return null;
    const sx = serving.reduce((a, l) => a + l.x, 0) / serving.length;
    const sy = serving.reduce((a, l) => a + l.y, 0) / serving.length + 0.04;
    const d = FALL[slope];
    let t = (0.93 - sy) / d.y;
    if (d.x < 0) t = Math.min(t, (sx - 0.07) / -d.x);
    if (d.x > 0) t = Math.min(t, (0.93 - sx) / d.x);
    return { x1: sx, y1: sy, x2: sx + d.x * t, y2: sy + d.y * t };
  }

  function inCone(px, py, c) {
    const vx = px - c.apex.x, vy = py - c.apex.y;
    const d = Math.hypot(vx, vy);
    if (d > c.length) return false;
    if (d < 1e-6) return true;
    const cos = (vx * c.dir.x + vy * c.dir.y) / d;
    return cos >= Math.cos((c.half_angle_deg || 28) * Math.PI / 180);
  }

  /* Read-only analysis for one rescuer.
     Returns { coneCells, openCells, coverage (0..1 | null), me, target, steps, dir, forName } */
  function analyze(map, meId) {
    const out = { coverage: null, me: null, target: null, steps: null, dir: null, forName: null };
    if (!map) return out;
    const n = map.grid_n || 24;
    const covered = new Set((map.covered || []).map(([x, y]) => x + "," + y));
    const cones = map.cones || [];
    const rescuers = map.rescuers || [];
    out.me = rescuers.find((r) => r.id === meId) || null;

    const coneCells = [], open = [];
    if (cones.length) {
      for (let gx = 0; gx < n; gx++) for (let gy = 0; gy < n; gy++) {
        const cx = (gx + 0.5) / n, cy = (gy + 0.5) / n;
        const cone = cones.find((c) => inCone(cx, cy, c));
        if (!cone) continue;
        coneCells.push([gx, gy]);
        if (!covered.has(gx + "," + gy)) open.push({ x: cx, y: cy, pass: cone.pass });
      }
      out.coverage = coneCells.length ? (coneCells.length - open.length) / coneCells.length : null;
    }
    out.coneCells = coneCells.length; out.openCells = open.length;

    if (out.me && open.length) {
      const others = rescuers.filter((r) => r.id !== meId);
      let best = null, bestScore = Infinity;
      for (const c of open) {
        const dMe = Math.abs(c.x - out.me.x) + Math.abs(c.y - out.me.y);
        const dOther = others.reduce((m, r) => Math.min(m, Math.abs(c.x - r.x) + Math.abs(c.y - r.y)), Infinity);
        const score = dMe + (dOther < dMe ? 0.25 : 0);   // leave it to a closer teammate
        if (score < bestScore) { bestScore = score; best = c; }
      }
      out.target = best;
      const dx = Math.round((best.x - out.me.x) / STEP);
      const dy = Math.round((best.y - out.me.y) / STEP);
      out.steps = { dx, dy };
      if (dx === 0 && dy === 0) out.dir = null;
      else if (Math.abs(dy) >= Math.abs(dx)) out.dir = dy > 0 ? "down" : "up";
      else out.dir = dx > 0 ? "right" : "left";
      const pin = (map.pins || []).find((p) => p.pass === best.pass);
      out.forName = pin ? pin.name : best.pass;
      out.forPass = best.pass;
    }
    return out;
  }

  /* drawMap(svg, map, opts)
     opts.me      — rescuer id to highlight as "you"
     opts.target  — {x,y} to mark as the suggested next sweep
     (a 3rd numeric arg is accepted for backwards compatibility and ignored) */
  function drawMap(svg, map, opts) {
    opts = (opts && typeof opts === "object") ? opts : {};
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    svg.setAttribute("viewBox", `0 0 ${V} ${V}`);
    svg.removeAttribute("width"); svg.removeAttribute("height");
    if (!map) return;

    const n = map.grid_n || 24;
    const cell = V / n;
    const lifts = map.lifts || [];
    const slope = map.slope;

    if (!slope) {
      // Idle state: no incident, so there is no affected slope to show.
      svg.setAttribute("viewBox", `0 0 ${V} ${V}`);
      svg.appendChild(el("rect", { x: 0, y: 0, width: V, height: V, fill: C.snow }));
      svg.appendChild(el("text", {
        x: V / 2, y: V / 2 - 10, "text-anchor": "middle", "font-size": 44,
        fill: C.soft, "font-weight": 700,
      }, "No active incident"));
      svg.appendChild(el("text", {
        x: V / 2, y: V / 2 + 40, "text-anchor": "middle", "font-size": 24, fill: C.soft,
      }, "The affected slope appears here when an avalanche is triggered."));
      return;
    }

    // --- Zoom the view to ONLY the affected slope ---
    // Frame the viewBox tightly around the affected slope's run, its pins and
    // cone fan, so the hit slope fills the map and the other runs fall outside
    // the view. Everything (coverage, pins, cones, rescuers) keeps central's
    // real coords; we only change what part of the field is visible.
    const affectedLine = slopeLine(slope, lifts);
    const pts = [];
    if (affectedLine) pts.push({ x: affectedLine.x1, y: affectedLine.y1 }, { x: affectedLine.x2, y: affectedLine.y2 });
    (map.pins || []).forEach((p) => pts.push({ x: p.x, y: p.y }));
    (map.cones || []).forEach((c) => {
      const base = Math.atan2(c.dir.y, c.dir.x);
      const half = (c.half_angle_deg || 28) * Math.PI / 180;
      pts.push({ x: c.apex.x, y: c.apex.y });
      pts.push({ x: c.apex.x + Math.cos(base - half) * c.length, y: c.apex.y + Math.sin(base - half) * c.length });
      pts.push({ x: c.apex.x + Math.cos(base + half) * c.length, y: c.apex.y + Math.sin(base + half) * c.length });
    });
    (map.rescuers || []).forEach((r) => pts.push({ x: r.x, y: r.y }));

    let minX = 0.15, minY = 0.05, maxX = 0.85, maxY = 0.95;   // fallback box
    if (pts.length) {
      minX = Math.min(...pts.map((p) => p.x)); maxX = Math.max(...pts.map((p) => p.x));
      minY = Math.min(...pts.map((p) => p.y)); maxY = Math.max(...pts.map((p) => p.y));
    }
    // Pad and keep a square aspect so the slope isn't stretched.
    const padX = Math.max(0.12, (maxX - minX) * 0.3);
    const padY = Math.max(0.12, (maxY - minY) * 0.3);
    minX -= padX; maxX += padX; minY -= padY; maxY += padY;
    const side = Math.max(maxX - minX, maxY - minY);
    const cx0 = (minX + maxX) / 2, cy0 = (minY + maxY) / 2;
    minX = cx0 - side / 2; minY = cy0 - side / 2;
    const vb = { x: S(minX), y: S(minY), s: S(side) };
    svg.setAttribute("viewBox", `${vb.x} ${vb.y} ${vb.s} ${vb.s}`);

    // Field (cover the zoomed region generously).
    svg.appendChild(el("rect", { x: vb.x - V, y: vb.y - V, width: vb.s + 2 * V, height: vb.s + 2 * V, fill: C.snow }));
    const grid = el("g", { stroke: C.frozen, "stroke-opacity": 0.16, "stroke-width": 1 });
    for (let i = 1; i < n; i++) {
      grid.appendChild(el("line", { x1: i * cell, y1: 0, x2: i * cell, y2: V }));
      grid.appendChild(el("line", { x1: 0, y1: i * cell, x2: V, y2: i * cell }));
    }
    svg.appendChild(grid);

    // The affected slope run only — big and highlighted.
    if (affectedLine) {
      const ln = affectedLine;
      svg.appendChild(el("line", {
        x1: S(ln.x1), y1: S(ln.y1), x2: S(ln.x2), y2: S(ln.y2),
        stroke: C.signal, "stroke-opacity": 0.18, "stroke-width": 150, "stroke-linecap": "round",
      }));
      svg.appendChild(el("line", {
        x1: S(ln.x1), y1: S(ln.y1), x2: S(ln.x2), y2: S(ln.y2),
        stroke: C.signal, "stroke-width": 4, "stroke-dasharray": "12 12",
      }));
      svg.appendChild(el("circle", { cx: S(ln.x1), cy: S(ln.y1) - 6, r: 44, fill: C.signal }));
      svg.appendChild(el("text", {
        x: S(ln.x1), y: S(ln.y1) + 12, "text-anchor": "middle", class: "t-slope",
        "font-size": 54, "font-weight": 800, fill: C.snow,
      }, slope));
      svg.appendChild(el("text", {
        x: S(ln.x2), y: S(ln.y2) + 50, "text-anchor": "middle", "font-size": 30,
        fill: C.soft, "font-weight": 700,
      }, "SLOPE " + slope));
    }

    // Searched cells
    const cov = el("g", { fill: C.frozen, "fill-opacity": 0.42 });
    (map.covered || []).forEach(([gx, gy]) => {
      cov.appendChild(el("rect", { x: gx * cell, y: gy * cell, width: cell + 0.5, height: cell + 0.5 }));
    });
    svg.appendChild(cov);

    // Likely-burial cones
    (map.cones || []).forEach((c) => {
      const half = (c.half_angle_deg || 28) * Math.PI / 180;
      const base = Math.atan2(c.dir.y, c.dir.x);
      const L = c.length;
      const p1 = { x: c.apex.x + Math.cos(base - half) * L, y: c.apex.y + Math.sin(base - half) * L };
      const p2 = { x: c.apex.x + Math.cos(base + half) * L, y: c.apex.y + Math.sin(base + half) * L };
      const r = S(L);
      svg.appendChild(el("path", {
        d: `M${S(c.apex.x)},${S(c.apex.y)} L${S(p1.x)},${S(p1.y)} A${r},${r} 0 0 1 ${S(p2.x)},${S(p2.y)} Z`,
        fill: C.signal, "fill-opacity": 0.14, stroke: C.signal, "stroke-width": 2.5,
        "stroke-dasharray": "8 7", "stroke-linejoin": "round",
      }));
    });

    // Lifts — only the ones that serve the affected slope.
    lifts.filter((lf) => (LIFT_SLOPES[lf.lift] || []).includes(slope)).forEach((lf) => {
      const x = S(lf.x), y = S(lf.y);
      svg.appendChild(el("rect", {
        x: x - 11, y: y - 11, width: 22, height: 22, rx: 4,
        fill: C.forest, transform: `rotate(45 ${x} ${y})`,
      }));
      svg.appendChild(el("text", { x: x, y: y - 22, "text-anchor": "middle", "font-size": 22, fill: C.forest, class: "halo" }, lf.lift));
    });

    // Suggested target
    if (opts.target) {
      const tx = S(opts.target.x), ty = S(opts.target.y);
      svg.appendChild(el("circle", {
        cx: tx, cy: ty, r: 30, fill: "none", stroke: C.forest, "stroke-width": 3,
        "stroke-dasharray": "8 4", class: "target",
      }));
      svg.appendChild(el("circle", { cx: tx, cy: ty, r: 4, fill: C.forest }));
    }

    // Skier pins
    (map.pins || []).forEach((p) => {
      const x = S(p.x), y = S(p.y);
      if (p.found) {
        svg.appendChild(el("circle", { cx: x, cy: y, r: 11, fill: C.forest, stroke: C.snow, "stroke-width": 3 }));
      } else {
        if (p.state === "HELP") svg.appendChild(el("circle", { cx: x, cy: y, r: 22, fill: "none", stroke: C.signal, "stroke-width": 4 }));
        svg.appendChild(el("circle", { cx: x, cy: y, r: 13, fill: C.signal, stroke: C.forest, "stroke-width": 3 }));
      }
    });
    // Pin labels: stack per lift so they don't overlap
    const byPos = {};
    (map.pins || []).filter((p) => !p.found).forEach((p) => {
      const k = p.x.toFixed(3) + "," + p.y.toFixed(3);
      (byPos[k] = byPos[k] || []).push(p);
    });
    Object.values(byPos).forEach((group) => {
      group.forEach((p, i) => {
        svg.appendChild(el("text", {
          x: S(p.x) + 22, y: S(p.y) + 30 + i * 24, "font-size": 20, fill: C.forest, class: "halo",
        }, p.pass + (p.state === "HELP" ? " HELP" : "")));
      });
    });

    // Rescuers
    (map.rescuers || []).forEach((r) => {
      const trail = r.trail || [];
      if (trail.length > 1) {
        svg.appendChild(el("polyline", {
          points: trail.map((p) => `${S(p.x)},${S(p.y)}`).join(" "),
          fill: "none", stroke: r.color, "stroke-opacity": 0.6, "stroke-width": 5,
          "stroke-linecap": "round", "stroke-linejoin": "round",
        }));
      }
      const x = S(r.x), y = S(r.y), me = opts.me === r.id;
      if (me) svg.appendChild(el("circle", { cx: x, cy: y, r: 30, fill: "none", stroke: r.color, "stroke-width": 4, class: "me-ring" }));
      svg.appendChild(el("circle", { cx: x, cy: y, r: me ? 17 : 14, fill: r.color, stroke: C.forest, "stroke-width": 3 }));
      svg.appendChild(el("text", {
        x: x, y: y - (me ? 28 : 24), "text-anchor": "middle", "font-size": 22,
        "font-weight": 700, fill: C.forest, class: "halo",
      }, me ? "You" : r.id));
    });

    svg.appendChild(el("text", { x: 18, y: V - 18, "font-size": 18, fill: C.soft }, "Stylized slope · not to scale"));
  }

  window.LavinvilleMap = { drawMap, analyze, STEP };
})();
