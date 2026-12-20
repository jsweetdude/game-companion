const NEXT_LABEL = { active: "collapse", collapsed: "show all", all: "show active" };
const NEXT_STATE = { active: "collapsed", collapsed: "all", all: "active" };

function fmtMin(m) {
  m = Math.max(1, Math.round(m));
  if (m < 60) return m + " min";
  const h = Math.floor(m / 60), r = m % 60;
  return r ? h + " h " + r : h + " h";
}

function Ctx({ label, children, position }) {
  if (!label) return children;
  return html`<${Tooltip} label=${label} multiline w=${260} withArrow openDelay=${150} position=${position || "left"} events=${{ hover: true, focus: true, touch: true }}>${children}</${Tooltip}>`;
}

function Icon({ name, size, color, style }) {
  return html`<i className=${"ti ti-" + name} aria-hidden="true" style=${{ fontSize: size || 16, color, lineHeight: 1, ...(style || {}) }}></i>`;
}

function allGoals() {
  const out = [];
  for (const c of CIRCLES) for (const g of c.groups) for (const it of (g.items || [])) out.push({ it, c, g });
  return out;
}

function isExtra(id) {
  return EXTRA.some(e => e.id === id);
}

function findGoal(id) {
  const hit = allGoals().find(x => x.it.id === id);
  if (hit) return hit;
  const ex = EXTRA.find(e => e.id === id);
  if (!ex) return null;
  if (ex.tie) {
    const t = allGoals().find(x => x.it.id === ex.tie.id);
    if (t) return { it: ex, c: t.c, g: t.g, via: t.it };
  }
  return { it: ex, c: { name: ex.circle }, g: null };
}

function selectable(id) {
  const hit = allGoals().find(x => x.it.id === id);
  return hit ? hit.it.status === "active" : isExtra(id);
}

/* Levels: the item's own level first, else its region's level from the game map. */

const DIAMOND_TONES = {
  ok: { fill: "#2c2e33", stroke: "#adb5bd", text: "#f1f3f5", line: "#ced4da" },
  near: { fill: "#f59f00", stroke: "#f59f00", text: "#1a1b1e", line: "#fcc419" },
  far: { fill: "#e03131", stroke: "#e03131", text: "#ffffff", line: "#ff8787" }
};

function levelOf(it) {
  if (!it) return null;
  if (it.lvl) return it.scales && PLAYER.level > it.lvl ? { n: PLAYER.level, own: true, scaled: true } : { n: it.lvl, own: true };
  if (it.region && REGION_START[it.region]) return { n: regionLevel(it.region), own: false, region: it.region };
  return null;
}

function levelTone(n) {
  if (!PLAYER.level) return "ok";
  const gap = n - PLAYER.level;
  return gap <= 0 ? "ok" : gap <= 2 ? "near" : "far";
}

function youText(n) {
  return PLAYER.level ? "You're " + PLAYER.level + "." : "";
}

function levelText(L, it) {
  if (L.scaled) return "Its Daisho rise to your level. " + youText(L.n);
  if (L.own) return (it && it.lvlNote ? it.lvlNote : "Recommended level " + L.n + ".") + " " + youText(L.n);
  return "No level of its own. " + L.region + " is level " + L.n + ". " + youText(L.n);
}

function Diamond({ n, tone, hollow, size }) {
  const s = size || 22, c = DIAMOND_TONES[tone || "ok"];
  return html`
    <svg width=${s} height=${s} viewBox="0 0 24 24" aria-hidden="true" style=${{ display: "block", flexShrink: 0 }}>
      <polygon points="12,1.5 22.5,12 12,22.5 1.5,12" fill=${hollow ? "none" : c.fill} stroke=${hollow ? c.line : c.stroke} strokeWidth="1.5" strokeDasharray=${hollow ? "2.6 2" : undefined} strokeLinejoin="round" />
      <text x="12" y="12.8" textAnchor="middle" dominantBaseline="middle" fontSize=${String(n).length > 1 ? 10 : 11.5} fontWeight="700" fontFamily="Inter, system-ui, sans-serif" fill=${hollow ? c.line : c.text}>${n}</text>
    </svg>`;
}

function LevelChip({ it, size, tip }) {
  const L = levelOf(it);
  if (!L) return null;
  const tone = levelTone(L.n), text = levelText(L, it);
  const chip = html`
    <span className="lvl-chip" role="img" aria-label=${text} tabIndex=${tip ? 0 : undefined}>
      <${Diamond} n=${L.n} tone=${tone} hollow=${!L.own} size=${size} />
    </span>`;
  return tip ? html`<${Tooltip} label=${text} withArrow multiline w=${230} events=${{ hover: true, focus: true, touch: true }}>${chip}</${Tooltip}>` : chip;
}

function tipBody(it, extra) {
  const L = levelOf(it);
  if (!it.ctx && !L && !extra) return null;
  return html`
    <div>
      ${it.ctx ? html`<div>${it.ctx}</div>` : null}
      ${extra ? html`<div style=${{ marginTop: 6 }}>${extra}</div>` : null}
      ${L ? html`<div style=${{ marginTop: it.ctx || extra ? 6 : 0, opacity: 0.85 }}>${levelText(L, it)}</div>` : null}
    </div>`;
}

/* Next steps: the goal first, then the top objectives, then what's nearby. */

function nextIds(sel) {
  const ids = [sel];
  for (const id of RANK) if (id !== sel && ids.length < 4) ids.push(id);
  for (const id of NEARBY) if (id !== sel) ids.push(id);
  if (sel !== "roam") ids.push("roam");
  return ids;
}

function makePlan(ids, box) {
  if (!box) return null;
  if (ids[0] === "roam") return { box, used: box, spare: 0, order: { roam: 1 }, partway: null };
  let used = 0, n = 0, partway = null;
  const order = {};
  for (const id of ids) {
    if (id === "roam") continue;
    const m = findGoal(id).it.mins || 0;
    if (!m) continue;
    if (used + m <= box) { used += m; order[id] = ++n; }
    else if (id === ids[0]) { partway = id; used = box; order[id] = ++n; break; }
  }
  const spare = box - used;
  if (spare >= 10) order.roam = ++n;
  return { box, used, spare, order, partway };
}

const SMOOTH = () => (matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth");

function ItemRow({ item, p }) {
  const selected = p.sel === item.id;
  const rowRef = useRef(null);
  useEffect(() => { if (selected && rowRef.current) rowRef.current.scrollIntoView({ block: "nearest", behavior: SMOOTH() }); }, [selected]);
  const active = item.status === "active";
  const planNum = p.plan && p.plan.order[item.id];
  const notTonight = !!p.plan && active && !planNum && !selected;
  const dim = !active || item.low || notTonight;
  const green = item.suggested && active && !selected && !notTonight;
  const icon = selected ? "target-arrow" : item.status === "done" ? "circle-check" : item.status === "locked" ? "lock" : "circle-dot";
  const iconColor = selected ? p.th.selectedBorder : green ? p.th.suggestedDot : "var(--mantine-color-dimmed)";
  const style = {
    display: "flex", alignItems: "center", gap: 8, width: "100%", padding: "5px 8px", borderRadius: 8,
    border: "1.5px solid " + (selected ? p.th.selectedBorder : "transparent"),
    background: selected ? p.th.selectedBg : green ? p.th.suggestedBg : "transparent",
    cursor: active ? "pointer" : "default"
  };
  return html`
    <${Ctx} label=${active ? tipBody(item) : item.ctx}>
      <${UnstyledButton} ref=${rowRef} className="obj-row" style=${style} onClick=${() => active && p.onSelect(item.id)} aria-pressed=${selected}>
        <${Icon} name=${icon} color=${iconColor} />
        <div style=${{ flex: 1, minWidth: 0 }}>
          <${Text} size="sm" fw=${selected ? 700 : 400} c=${dim ? "dimmed" : undefined} td=${item.status === "done" ? "line-through" : undefined} truncate="end">${item.name}</${Text}>
          ${active && item.step ? html`<${Text} size="xs" c=${selected ? p.th.stepColor : "dimmed"} truncate="end">${item.step}</${Text}>` : null}
        </div>
        ${planNum ? html`<span className="plan-num" title=${"Stop " + planNum + " in your plan"}>${planNum}</span>` : null}
        ${notTonight && item.mins ? html`<${Badge} size="xs" variant="outline" color="gray">${fmtMin(item.mins)}</${Badge}>` : null}
        ${!p.plan && green ? html`<${Badge} size="xs" variant="light" color=${p.th.suggestedColor}>Suggested</${Badge}>` : null}
        ${active ? html`<${LevelChip} it=${item} size=${24} />` : null}
      </${UnstyledButton}>
    </${Ctx}>`;
}

function GroupBlock({ group, circleMode, p }) {
  const [mode, setMode] = useState(circleMode === "all" ? "all" : "active");
  useEffect(() => { setMode(circleMode === "all" ? "all" : "active"); }, [circleMode]);
  const [open, setOpen] = useState(group.open !== false);
  const holdsGoal = (group.items || []).some(i => i.id === p.sel);
  useEffect(() => { if (holdsGoal) setOpen(true); }, [holdsGoal]);
  if (group.lockedGroup) {
    if (circleMode !== "all") return null;
    return html`
      <div style=${{ padding: "4px 8px 4px 36px" }}>
        <${Ctx} label=${group.ctx}>
          <${Text} component="span" tabIndex=${0} size="sm" c="dimmed" className="ctx-target">
            <${Icon} name="lock" size=${14} style=${{ marginRight: 8, verticalAlign: -2 }} />${group.name}
          </${Text}>
        </${Ctx}>
      </div>`;
  }
  const items = group.items || [];
  const hasActive = items.some(i => i.status === "active");
  if (circleMode === "active" && !hasActive) return null;
  const visible = mode === "all" ? items : items.filter(i => i.status === "active");
  return html`
    <div style=${{ marginBottom: 4 }}>
      <div style=${{ display: "flex", alignItems: "center", gap: 6, padding: "2px 4px" }}>
        <${ActionIcon} variant="subtle" color="gray" size="sm" onClick=${() => setOpen(!open)} aria-label=${(open ? "Hide " : "Show ") + group.name} aria-expanded=${open}>
          <${Icon} name=${open ? "chevron-down" : "chevron-right"} size=${14} />
        </${ActionIcon}>
        <div style=${{ flex: 1, minWidth: 0, whiteSpace: "nowrap", overflow: "hidden", textOverflow: "ellipsis" }}>
          <${Ctx} label=${group.ctx}>
            <${Text} component="span" tabIndex=${0} size="sm" fw=${600} className="ctx-target">${group.name}</${Text}>
          </${Ctx}>
          ${group.alias ? html`<${Text} component="span" size="xs" c="dimmed">${"  ·  " + group.alias}</${Text}>` : null}
        </div>
        ${group.total ? html`<${Text} size="xs" c="dimmed" style=${{ fontVariantNumeric: "tabular-nums" }}>${group.done}/${group.total}</${Text}>` : null}
        <${Button} variant="subtle" color="gray" size="compact-xs" onClick=${() => setMode(mode === "active" ? "all" : "active")} styles=${{ root: { minWidth: 82 } }}>${mode === "active" ? "show all" : "show active"}</${Button}>
      </div>
      ${open ? html`
        <div style=${{ display: "flex", flexDirection: "column", gap: 2, paddingLeft: 28, marginTop: 2 }}>
          ${visible.length ? visible.map(it => html`<${ItemRow} key=${it.id} item=${it} p=${p} />`) : html`<${Text} size="xs" c="dimmed" px=${8}>No open objectives</${Text}>`}
        </div>` : null}
    </div>`;
}

function CircleBlock({ circle, p }) {
  const [mode, setMode] = useState(circle.defaultMode || "active");
  const ringColor = p.th.ring[circle.tone] || "gray";
  const ringValue = circle.ringValue != null ? circle.ringValue : (circle.pct || 0);
  return html`
    <div id=${"circle-" + circle.id} style=${{ marginBottom: 10 }}>
      <div className="circle-head" style=${{ display: "flex", alignItems: "center", gap: 8, padding: "4px 4px 4px 0" }}>
        <${RingProgress} size=${46} thickness=${4} roundCaps rootColor=${p.th.ringRoot} sections=${[{ value: ringValue, color: ringColor }]}
          label=${circle.art ? html`<img src=${circle.art} alt="" style=${{ width: 32, height: 32, borderRadius: "50%", display: "block", margin: "0 auto", objectFit: "cover" }} />` : null} />
        <div style=${{ flex: 1, minWidth: 0 }}>
          <${Ctx} label=${circle.ctx}>
            <${Text} component="span" tabIndex=${0} fw=${700} size="md" className="ctx-target circle-name">${circle.name}</${Text}>
          </${Ctx}>
        </div>
        ${circle.pct != null
          ? html`<${Text} fw=${700} size="sm" style=${{ fontVariantNumeric: "tabular-nums" }}>${circle.pct}%</${Text}>`
          : circle.sub ? html`<${Text} size="xs" c="dimmed">${circle.sub}</${Text}>` : null}
        <${Button} variant="light" color="gray" size="compact-xs" onClick=${() => setMode(NEXT_STATE[mode])} styles=${{ root: { minWidth: 86 } }}>${NEXT_LABEL[mode]}</${Button}>
      </div>
      ${mode !== "collapsed" ? html`<div style=${{ marginTop: 2 }}>${circle.groups.map(g => html`<${GroupBlock} key=${g.id} group=${g} circleMode=${mode} p=${p} />`)}</div>` : null}
    </div>`;
}

function PlayerChip() {
  return html`
    <${Tooltip} label="Your level. Amber and red diamonds are above it." withArrow multiline w=${200}>
      <${Badge} variant="light" color="gray" size="lg" leftSection=${html`<${Icon} name="shield-half" size=${13} />`}>${PLAYER.hero}${PLAYER.level ? " · Lv " + PLAYER.level : ""}</${Badge}>
    </${Tooltip}>`;
}

function ObjectivesPanel({ p }) {
  return html`
    <${Paper} withBorder radius="lg" p="md" className="panel" style=${{ background: p.th.panelBg }}>
      <div style=${{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8, minHeight: 28 }}>
        <div style=${{ display: "flex", alignItems: "center", gap: 8 }}>
          <${Icon} name="list-details" size=${18} />
          <${Title} order=${4} className="panel-title">Objectives</${Title}>
        </div>
        <${PlayerChip} />
      </div>
      <${ScrollArea} className="fill" type="auto" offsetScrollbars scrollbarSize=${8}>
        ${CIRCLES.map(c => html`<${CircleBlock} key=${c.id} circle=${c} p=${p} />`)}
      </${ScrollArea}>
    </${Paper}>`;
}

function TimeBar({ p, size }) {
  const played = SESSION.segments.reduce((a, s) => a + s.min, 0);
  const total = played + (p.box || 0) || 1;
  return html`
    <${Progress.Root} size=${size || 10} radius="xl">
      ${SESSION.segments.map((s, i) => html`
        <${Tooltip} key=${i} label=${s.label + ", " + fmtMin(s.min)} withArrow>
          <${Progress.Section} value=${(s.min / total) * 100} color=${s.state === "on" ? p.th.on : s.state === "off" ? p.th.off : p.th.unknown} />
        </${Tooltip}>`)}
      ${p.box ? html`
        <${Tooltip} key="box" label=${fmtMin(p.box) + " to go"} withArrow>
          <${Progress.Section} value=${(p.box / total) * 100} color="gray.7" striped />
        </${Tooltip}>` : null}
    </${Progress.Root}>`;
}

function ladderOf(goal) {
  const crumbs = [];
  if (goal.c && goal.c.name) crumbs.push(goal.c.name + (goal.c.pct != null ? " " + goal.c.pct + "%" : ""));
  if (goal.g && goal.g.name && goal.g.name !== goal.it.name) crumbs.push(goal.g.name + (goal.g.total ? " " + goal.g.done + "/" + goal.g.total : ""));
  if (goal.via) crumbs.push(goal.via.name);
  return crumbs.join("  ›  ");
}

function NextCard({ id, p, big, num, later }) {
  const g = findGoal(id);
  const it = g.it;
  const selected = p.sel === id;
  const extra = isExtra(id);
  const lane = extra ? { name: it.circle } : { name: g.c.name, art: g.c.art };
  const green = !selected && !extra && it.suggested && !later;
  const tied = it.tie ? findGoal(it.tie.id) : null;
  const route = goalRouteText(id);
  const roamPlan = id === "roam" && p.plan;
  const step = roamPlan ? (num ? p.plan.spare + " min left over" : "No time left over") : it.step;
  const mins = roamPlan ? (num ? p.plan.spare : null) : it.mins;
  const partway = p.plan && p.plan.partway === id;
  const style = {
    border: selected ? "2px solid " + p.th.selectedBorder : "1px solid " + (green ? p.th.suggestedBorder : p.th.border),
    background: selected ? p.th.selectedBg : green ? p.th.suggestedBg : p.th.cardBg,
    borderRadius: 12, padding: selected ? "9px 11px" : "10px 12px", width: "100%", height: "100%", textAlign: "left", display: "block"
  };
  return html`
    <${Ctx} label=${tipBody(it, it.tie ? it.tie.text : null)} position="top">
      <${UnstyledButton} onClick=${() => p.onSelect(id)} className=${"next-card" + (later ? " later" : "") + (selected ? " flash" : "")} style=${style} aria-pressed=${selected}>
        <div className="card-head">
          ${num ? html`<span className="plan-num">${num}</span>` : null}
          ${lane.art ? html`<img src=${lane.art} alt="" className="lane-art" />` : null}
          <${Text} size="xs" fw=${700} c="dimmed" className="lane" truncate="end" style=${{ flex: 1, minWidth: 0 }}>${later ? "Next time · " + lane.name : big && !extra ? ladderOf(g) : big && g.via ? ladderOf(g) : lane.name}</${Text}>
          <${LevelChip} it=${it} size=${24} />
          ${mins ? html`<${Text} size="xs" c="dimmed" style=${{ whiteSpace: "nowrap" }}>${fmtMin(mins)}</${Text}>` : null}
        </div>
        <${Text} fw=${700} size=${big ? "lg" : "sm"} mt=${2} className="card-title" truncate="end">${it.name}</${Text}>
        ${step ? html`<${Text} size="sm" fw=${500} c=${p.th.stepColor} truncate="end">${step}</${Text}>` : null}
        ${partway ? html`<${Text} size="xs" fw=${600} c="yellow.4" mt=${2}>Gets you partway: ${fmtMin(p.plan.box)} of ${fmtMin(it.mins)}</${Text}>` : null}
        ${it.why || route ? html`
          <${Text} size="xs" c="dimmed" mt=${4} truncate="end">
            ${it.why ? "Why: " + it.why : ""}${it.why && route ? "  ·  " : ""}${route ? html`<${Icon} name="map-pin" size=${12} style=${{ verticalAlign: -1, marginRight: 3 }} />` : null}${route || ""}
          </${Text}>` : null}
        ${tied ? html`
          <div className="tie">
            ${tied.c.art ? html`<img src=${tied.c.art} alt="" />` : null}
            <${Text} component="span" size="xs" fw=${600}>${it.tie.res} for ${it.tie.label}</${Text}>
          </div>` : null}
      </${UnstyledButton}>
    </${Ctx}>`;
}

function NextSteps({ p, ids, box, setBox }) {
  const plan = p.plan;
  let order = ids;
  if (plan) {
    const inPlan = ids.filter(id => plan.order[id]).sort((a, b) => plan.order[a] - plan.order[b]);
    order = inPlan.concat(ids.filter(id => !plan.order[id]));
  }
  const stops = plan ? Object.keys(plan.order).filter(k => k !== "roam").length : 0;
  const summary = !plan ? null
    : plan.order.roam && stops === 0 ? fmtMin(plan.box) + " of free roam"
    : stops + (stops === 1 ? " stop" : " stops") + (plan.order.roam ? ", then " + plan.spare + " min free roam" : plan.spare ? ", " + plan.spare + " min spare" : "");
  const vp = useRef(null);
  useEffect(() => { if (vp.current) vp.current.scrollTo({ top: 0, behavior: SMOOTH() }); }, [p.sel, box]);
  const timeText = SESSION.total + " this session · " + SESSION.offCourse + " min off course" + (plan ? " · " + summary + " · stop in " + fmtMin(plan.box) : "");
  return html`
    <${Paper} withBorder radius="lg" p="md" className="panel" style=${{ background: p.th.panelBg }}>
      <div style=${{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8, marginBottom: 8 }}>
        <div style=${{ display: "flex", alignItems: "center", gap: 8 }}>
          <${Icon} name="route" size=${18} />
          <${Title} order=${4} className="panel-title">Next steps</${Title}>
        </div>
        <div style=${{ display: "flex", alignItems: "center", gap: 10, minWidth: 0 }}>
          <${Menu} shadow="md" width=${210} position="bottom-end">
            <${Menu.Target}>
              <${Button} size="compact-sm" variant=${box ? "light" : "default"} leftSection=${html`<${Icon} name="hourglass" size=${14} />`}>${box ? "Plan: " + fmtMin(box) : "Plan my time"}</${Button}>
            </${Menu.Target}>
            <${Menu.Dropdown}>
              <${Menu.Label}>How long can you keep playing?</${Menu.Label}>
              ${[30, 60, 90, 120].map(m => html`<${Menu.Item} key=${m} onClick=${() => setBox(m)} rightSection=${box === m ? html`<${Icon} name="check" size=${14} />` : null}>${fmtMin(m)}</${Menu.Item}>`)}
              <${Menu.Divider} />
              <${Menu.Item} onClick=${() => setBox(null)} rightSection=${!box ? html`<${Icon} name="check" size=${14} />` : null}>No time limit</${Menu.Item}>
            </${Menu.Dropdown}>
          </${Menu}>
        </div>
      </div>
      <div style=${{ display: "flex", alignItems: "center", gap: 10, marginBottom: 10 }}>
        <div style=${{ flex: 1, minWidth: 80 }}><${TimeBar} p=${p} size=${8} /></div>
        <${Text} size="xs" c="dimmed" truncate="end" style=${{ maxWidth: "70%" }}>${timeText}</${Text}>
      </div>
      <${ScrollArea} viewportRef=${vp} className="fill" type="auto" offsetScrollbars scrollbarSize=${8}>
        <div className="next-grid">
          ${order.map((id, i) => html`<div key=${id} className=${i === 0 ? "span2" : ""}><${NextCard} id=${id} p=${p} big=${i === 0} num=${plan ? plan.order[id] : null} later=${!!plan && !plan.order[id]} /></div>`)}
        </div>
      </${ScrollArea}>
    </${Paper}>`;
}

function TalkButton() {
  return html`<${Button} size="compact-sm" disabled leftSection=${html`<${Icon} name="microphone" size=${15} />`} rightSection=${html`<${Kbd} size="xs">Space</${Kbd}>`}>Hold to talk</${Button}>`;
}

function TipsPanel({ goal, p }) {
  const t = TIPS[goal.it.id] || { rows: [] };
  const sources = t.sources && t.sources.length ? t.sources : null;
  return html`
    <${Paper} withBorder radius="lg" p="md" className="panel" style=${{ background: p.th.panelBg }}>
      <div style=${{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style=${{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
          <${Icon} name="alert-circle" size=${18} />
          <${Title} order=${4} className="panel-title" style=${{ whiteSpace: "nowrap" }}>Tips for current objective</${Title}>
        </div>
        <${TalkButton} />
      </div>
      <div style=${{ display: "flex", alignItems: "center", gap: 8, marginTop: 4, marginBottom: 10 }}>
        <${Text} size="sm" c="dimmed" truncate="end">${goal.it.name}${goal.it.where ? " · " + goal.it.where : ""}</${Text}>
        <${LevelChip} it=${goal.it} size=${24} tip=${true} />
      </div>
      <${ScrollArea} className="fill" type="auto" offsetScrollbars scrollbarSize=${8}>
        <div style=${{ display: "grid", gridTemplateColumns: "auto 1fr", columnGap: 12, rowGap: 8 }}>
          ${t.rows.map((r, i) => html`
            <${React.Fragment} key=${i}>
              <${Text} size="xs" fw=${700} c="dimmed" style=${{ whiteSpace: "nowrap", paddingTop: 2 }}>${r.k}</${Text}>
              <${Text} size="sm">${r.t}</${Text}>
            </${React.Fragment}>`)}
        </div>
        ${sources ? html`
          <${Text} size="xs" c="dimmed" mt="md">Sources: ${sources.map((s, i) => html`<${React.Fragment} key=${i}>${i ? ", " : ""}<${Anchor} href=${s.url} target="_blank" rel="noreferrer" size="xs">${s.label}</${Anchor}></${React.Fragment}>`)}</${Text}>` : null}
      </${ScrollArea}>
    </${Paper}>`;
}

