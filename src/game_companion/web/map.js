function goalPoint(goalId) {
  const pid = GOAL_POINT[goalId];
  return pid ? MAP_POINTS.find(pt => pt.id === pid) : null;
}

function bearingWord(dx, dy) {
  const ang = (Math.atan2(-dy, dx) * 180) / Math.PI;
  const dirs = ["east", "northeast", "north", "northwest", "west", "southwest", "south", "southeast"];
  return dirs[Math.round(((ang + 360) % 360) / 45) % 8];
}

function goalRouteText(goalId) {
  const gp = goalPoint(goalId);
  const dist = GOAL_DIST[goalId];
  if (!gp || !REAL_MAP.you) return dist || null;
  const dir = bearingWord(gp.x - REAL_MAP.you.x, gp.y - REAL_MAP.you.y);
  return dist ? dist + " " + dir : dir;
}

function pointLevel(pt) {
  if (!pt.lvl) return null;
  const item = { lvl: pt.lvl, scales: true, lvlNote: "Its Daisho are level " + pt.lvl + "." };
  const L = levelOf(item);
  return { L, text: levelText(L, item) };
}

function pointLabel(pt) {
  const lv = pointLevel(pt);
  return pt.name + ". " + pt.note + (lv ? " " + lv.text : "");
}

function pointTip(pt) {
  const lv = pointLevel(pt);
  return html`
    <div>
      <div style=${{ display: "flex", alignItems: "center", gap: 6, fontWeight: 700 }}>
        ${lv ? html`<${Diamond} n=${lv.L.n} tone=${levelTone(lv.L.n)} size=${18} />` : null}${pt.name}
      </div>
      <div style=${{ marginTop: 4 }}>${pt.note}</div>
      ${lv ? html`<div style=${{ marginTop: 4, opacity: 0.85 }}>${lv.text}</div>` : null}
    </div>`;
}

function RegionChip() {
  const n = regionLevel(PLAYER.region);
  if (!n) return null;
  const text = PLAYER.region + " is level " + n + ". " + youText(n);
  return html`
    <${Tooltip} label=${text} withArrow events=${{ hover: true, focus: true, touch: true }}>
      <span className="region-chip" tabIndex=${0} role="img" aria-label=${text}>
        <${Diamond} n=${n} tone=${levelTone(n)} size=${20} />
        <${Text} component="span" size="xs" fw=${700} tt="uppercase" style=${{ letterSpacing: "0.08em" }}>${PLAYER.region}</${Text}>
      </span>
    </${Tooltip}>`;
}

function viewFor(crop, gp, aspect) {
  // The whole capture whenever John's arrow or the goal is not found (decisions.md, 2026-12-20).
  if (crop === "Region" || !REAL_MAP.you || !gp) return { x: 0, y: 0, w: REAL_MAP.w, h: REAL_MAP.h };
  const a = REAL_MAP.you, b = gp || { x: a.x + 60, y: a.y - 40 };
  const pad = 230, R = Math.min(4, Math.max(1.2, aspect || 2.3)), minW = 1100;
  let x0 = Math.min(a.x, b.x) - pad, x1 = Math.max(a.x, b.x) + pad;
  let y0 = Math.min(a.y, b.y) - pad, y1 = Math.max(a.y, b.y) + pad;
  let w = x1 - x0, h = y1 - y0;
  if (w < minW) { x0 -= (minW - w) / 2; w = minW; }
  if (w / h < R) { const nw = h * R; x0 -= (nw - w) / 2; w = nw; } else { const nh = w / R; y0 -= (nh - h) / 2; h = nh; }
  // Keep the crop on the image; when it is wider or taller than the image, center it.
  x0 = w >= REAL_MAP.w ? (REAL_MAP.w - w) / 2 : Math.max(0, Math.min(x0, REAL_MAP.w - w));
  y0 = h >= REAL_MAP.h ? (REAL_MAP.h - h) / 2 : Math.max(0, Math.min(y0, REAL_MAP.h - h));
  return { x: x0, y: y0, w, h };
}

function RealMap({ goalId, crop, c, aspect, pxW }) {
  const gp = goalPoint(goalId);
  const v = viewFor(crop, gp, aspect);
  const s = Math.max(v.w / (pxW || 760), v.h / ((pxW || 760) / (aspect || 2.3)));
  const you = REAL_MAP.you;
  const youLabel = "You, " + REAL_MAP.seen.toLowerCase();
  const pin = gp ? [gp.x, gp.y - 34 * s, gp.x + 9 * s, gp.y - 25 * s, gp.x, gp.y - 16 * s, gp.x - 9 * s, gp.y - 25 * s].join(",") : "";
  return html`
    <svg viewBox=${[v.x, v.y, v.w, v.h].join(" ")} width="100%" height="100%" preserveAspectRatio="xMidYMid meet" className="frame-fill" style=${{ display: "block", background: "#0b0c0d" }} role="img" aria-label=${you ? "Your last map capture, cropped to you and your goal" : "Your last map capture"}>
      <image href=${REAL_MAP.src} x="0" y="0" width=${REAL_MAP.w} height=${REAL_MAP.h} />
      ${gp && you ? html`<line x1=${you.x} y1=${you.y} x2=${gp.x} y2=${gp.y} stroke=${c.route} strokeWidth=${3 * s} strokeDasharray=${(8 * s) + " " + (6 * s)} strokeLinecap="round" />` : null}
      ${MAP_POINTS.map(pt => html`
        <${Tooltip} key=${pt.id} label=${pointTip(pt)} withArrow multiline w=${240} events=${{ hover: true, focus: true, touch: true }}>
          <circle cx=${pt.x} cy=${pt.y} r=${15 * s} fill="transparent" stroke="transparent" strokeWidth=${2 * s} className="map-hit" tabIndex=${0} aria-label=${pointLabel(pt)} />
        </${Tooltip}>`)}
      ${gp ? html`<g pointerEvents="none">
        <circle cx=${gp.x} cy=${gp.y} r=${21 * s} fill="none" stroke=${c.goal} strokeWidth=${2.5 * s} className="pulse" />
        <polygon points=${pin} fill=${c.goal} stroke="#0b0c0d" strokeWidth=${1.5 * s} />
      </g>` : null}
      ${you ? html`<${Tooltip} label=${youLabel} withArrow events=${{ hover: true, focus: true, touch: true }}>
        <circle cx=${you.x} cy=${you.y} r=${17 * s} fill="rgba(81, 207, 102, 0.12)" stroke=${c.you} strokeWidth=${2.5 * s} className="map-you" tabIndex=${0} aria-label=${youLabel} />
      </${Tooltip}>` : null}
    </svg>`;
}
