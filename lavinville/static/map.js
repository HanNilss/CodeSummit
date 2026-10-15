/* Lavinville searched-area map renderer (Task 13).
 *
 * Central is the single source of truth: it owns coverage + cones and ships
 * them in the SSE snapshot's `map` field. This file only DRAWS what it is given
 * (no coverage computed client-side). Shared by the rescuer phone screen and the
 * read-only /patrol screen.
 *
 * Map coords are normalized 0..1 (0,0 top-left, 1,1 bottom-right; +y = downhill).
 */
(function () {
  "use strict";

  const NS = "http://www.w3.org/2000/svg";

  function el(name, attrs) {
    const n = document.createElementNS(NS, name);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    return n;
  }

  // Draw a map snapshot into an <svg> element. `size` is the svg pixel size.
  function drawMap(svg, map, size) {
    size = size || 420;
    const S = (v) => v * size; // normalized -> pixels
    // Clear.
    while (svg.firstChild) svg.removeChild(svg.firstChild);
    svg.setAttribute("viewBox", `0 0 ${size} ${size}`);

    if (!map) return;

    const n = map.grid_n || 24;
    const cell = size / n;

    // --- stylized slope face (a shaped region, not real geodata) ---
    svg.appendChild(el("rect", {
      x: 0, y: 0, width: size, height: size,
      fill: "#0b1322", stroke: "#26354f", "stroke-width": 1, rx: 10,
    }));
    // A soft snow-field wedge for a bit of shape/polish.
    svg.appendChild(el("polygon", {
      points: `${S(0.08)},${S(0.08)} ${S(0.92)},${S(0.14)} ${S(0.98)},${S(0.95)} ${S(0.03)},${S(0.9)}`,
      fill: "#101d33", stroke: "#26354f", "stroke-width": 1,
    }));

    // --- covered (searched) cells: green ~0.5 opacity, boxy, no blur ---
    (map.covered || []).forEach(([gx, gy]) => {
      svg.appendChild(el("rect", {
        x: gx * cell, y: gy * cell, width: cell, height: cell,
        fill: "#37d67a", "fill-opacity": 0.5,
      }));
    });

    // --- likely-burial cones (orange translucent wedges) ---
    (map.cones || []).forEach((c) => {
      const ax = c.apex.x, ay = c.apex.y;
      const half = (c.half_angle_deg || 28) * Math.PI / 180;
      const base = Math.atan2(c.dir.y, c.dir.x);
      const L = c.length;
      const p1x = ax + Math.cos(base - half) * L;
      const p1y = ay + Math.sin(base - half) * L;
      const p2x = ax + Math.cos(base + half) * L;
      const p2y = ay + Math.sin(base + half) * L;
      svg.appendChild(el("polygon", {
        points: `${S(ax)},${S(ay)} ${S(p1x)},${S(p1y)} ${S(p2x)},${S(p2y)}`,
        fill: "#ffb02e", "fill-opacity": 0.22, stroke: "#ffb02e",
        "stroke-opacity": 0.5, "stroke-width": 1,
      }));
    });

    // --- lift markers ---
    (map.lifts || []).forEach((lf) => {
      svg.appendChild(el("rect", {
        x: S(lf.x) - 5, y: S(lf.y) - 5, width: 10, height: 10,
        fill: "#93a4bd", stroke: "#e8eef7", "stroke-width": 1, rx: 2,
        transform: `rotate(45 ${S(lf.x)} ${S(lf.y)})`,
      }));
      const t = el("text", {
        x: S(lf.x) + 9, y: S(lf.y) + 4, fill: "#93a4bd", "font-size": 11,
      });
      t.textContent = lf.lift;
      svg.appendChild(t);
    });

    // --- rescuer trails + dots ---
    (map.rescuers || []).forEach((r) => {
      const trail = r.trail || [];
      if (trail.length > 1) {
        const pts = trail.map((p) => `${S(p.x)},${S(p.y)}`).join(" ");
        svg.appendChild(el("polyline", {
          points: pts, fill: "none", stroke: r.color,
          "stroke-opacity": 0.7, "stroke-width": 2,
        }));
      }
      svg.appendChild(el("circle", {
        cx: S(r.x), cy: S(r.y), r: 7, fill: r.color,
        stroke: "#0b1322", "stroke-width": 2,
      }));
      const t = el("text", {
        x: S(r.x) + 9, y: S(r.y) - 7, fill: r.color, "font-size": 11,
        "font-weight": 700,
      });
      t.textContent = r.id;
      svg.appendChild(t);
    });

    // --- skier pins (orange = on-list "last seen here", grey = found) ---
    (map.pins || []).forEach((p) => {
      const color = p.found ? "#6b7a93" : "#ff5a5f";
      svg.appendChild(el("circle", {
        cx: S(p.x), cy: S(p.y), r: 6, fill: color,
        stroke: "#0b1322", "stroke-width": 2,
      }));
      const t = el("text", {
        x: S(p.x) + 8, y: S(p.y) + 4, fill: color, "font-size": 11,
      });
      t.textContent = p.pass;
      svg.appendChild(t);
    });
  }

  window.LavinvilleMap = { drawMap };
})();
