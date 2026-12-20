const THEME_A = createTheme({
  primaryColor: "blue",
  fontFamily: "Inter, system-ui, -apple-system, sans-serif",
  headings: { fontFamily: "Inter, system-ui, -apple-system, sans-serif" }
});

const TH_A = {
  selectedBorder: "var(--mantine-color-blue-5)",
  selectedBg: "rgba(51, 154, 240, 0.14)",
  stepColor: "var(--mantine-color-blue-3)",
  suggestedBg: "rgba(64, 192, 87, 0.10)",
  suggestedBorder: "rgba(64, 192, 87, 0.45)",
  suggestedDot: "var(--mantine-color-green-5)",
  suggestedColor: "green",
  border: "var(--mantine-color-dark-4)",
  cardBg: "var(--mantine-color-dark-6)",
  panelBg: "var(--mantine-color-dark-7)",
  on: "green",
  off: "orange",
  unknown: "gray.6",
  ringRoot: "var(--mantine-color-dark-4)",
  ring: { main: "blue", side: "teal", base: "yellow", hero: "grape", low: "gray" }
};

const MAP_COLORS_A = {
  sea: "#13283c", land: "#1d2620", field: "#232e25", tree: "#26352a", river: "#3f7fc2", border: "#55634f", road: "#4b5646", mountain: "#2b382d",
  text: "#d7dfd2", textDim: "#5d6b5b", keep: "#c9cfc4", travel: "#38d9a9", loot: "#fab005", giver: "#cc5de8",
  done: "#6b7568", you: "#51cf66", goal: "#4dabf7", route: "#4dabf7"
};

function useSize(ref) {
  const [size, setSize] = useState({ w: 760, h: 300 });
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const ro = new ResizeObserver(([e]) => {
      const r = e.contentRect;
      if (r.width && r.height) setSize({ w: r.width, h: r.height });
    });
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  return size;
}

function RouteView({ goal, p }) {
  const stops = ROUTE.goal === goal.it.id && ROUTE.stops.length ? ROUTE.stops.map((st, i) => i === ROUTE.stops.length - 1 ? { ...st, dist: goalRouteText(goal.it.id) || "" } : st) : [
    { name: "You", note: "Where you are", state: "here", ctx: "Your last known spot." },
    { name: goal.it.where || goal.it.name, note: goal.it.name, state: "goal", ctx: goal.it.ctx, dist: goalRouteText(goal.it.id) || "" }
  ];
  const dot = st => ({
    width: st === "goal" ? 22 : 16, height: st === "goal" ? 22 : 16, borderRadius: 99,
    background: st === "done" ? "#5c5f66" : st === "here" ? "var(--mantine-color-blue-5)" : st === "goal" ? "#fa5252" : "var(--mantine-color-dark-6)",
    border: "3px solid " + (st === "next" ? "#909296" : "var(--mantine-color-dark-7)"),
    boxShadow: st === "here" ? "0 0 0 5px rgba(51, 154, 240, 0.25)" : "none"
  });
  return html`
    <div className="frame-fill" style=${{ display: "flex", flexDirection: "column", justifyContent: "center", padding: "0 18px", background: "var(--mantine-color-dark-8)" }}>
      <div className="ribbon" style=${{ gridTemplateColumns: "repeat(" + stops.length + ", minmax(0, 1fr))" }}>
        ${stops.map((st, i) => html`
          <${Ctx} key=${i} label=${st.ctx} position="top">
            <div className="stop" tabIndex=${0}>
              ${i > 0 ? html`<div className=${"rail" + (stops[i - 1].state === "done" ? " rail-done" : "")}></div>` : null}
              ${i > 0 && st.dist ? html`<${Text} size="xs" c="dimmed" className="rail-dist">${st.dist}</${Text}>` : null}
              <div style=${{ display: "flex", justifyContent: "center", height: 24, alignItems: "center", position: "relative", zIndex: 1 }}><div style=${dot(st.state)}></div></div>
              <${Text} size="sm" fw=${700} ta="center" mt=${8}>${st.name}</${Text}>
              <${Text} size="xs" ta="center" c=${st.state === "here" ? "blue.3" : "dimmed"} fw=${st.state === "here" ? 700 : 400}>${st.note}</${Text}>
            </div>
          </${Ctx}>`)}
      </div>
      <${Text} size="xs" c="dimmed" ta="center" mt=${28}>Compass: ${goalRouteText(goal.it.id) || "no marker for this goal"}</${Text}>
    </div>`;
}

function MapPanelA({ p, goal }) {
  const [view, setView] = useState("You + goal");
  const frame = useRef(null);
  const size = useSize(frame);
  const route = goalRouteText(goal.it.id);
  const legend = (sw, label) => html`<span style=${{ display: "inline-flex", alignItems: "center", gap: 6 }}>${sw}<${Text} size="xs" c="dimmed">${label}</${Text}></span>`;
  return html`
    <${Paper} withBorder radius="lg" p="md" className="panel" style=${{ background: p.th.panelBg }}>
      <div style=${{ display: "flex", alignItems: "center", justifyContent: "space-between", marginBottom: 8, gap: 8 }}>
        <div style=${{ display: "flex", alignItems: "center", gap: 8 }}>
          <${Icon} name="map-2" size=${18} />
          <${Title} order=${4}>Live map</${Title}>
          <${Badge} variant="light" color="teal" leftSection=${html`<${Icon} name="eye" size=${12} />`}>${REAL_MAP.seen}</${Badge}>
          <${RegionChip} />
          ${STATUS.warning ? html`<${Badge} variant="filled" color="red" leftSection=${html`<${Icon} name="alert-triangle" size=${12} />`}>${STATUS.warning}</${Badge}>` : null}
        </div>
        <${SegmentedControl} size="xs" data=${["You + goal", "Region", "Route"]} value=${view} onChange=${setView} />
      </div>
      <div ref=${frame} className="map-frame fill" style=${{ borderRadius: 10, overflow: "hidden", border: "1px solid " + p.th.border }}>
        ${view === "Route"
          ? html`<${RouteView} goal=${goal} p=${p} />`
          : html`<${RealMap} goalId=${goal.it.id} crop=${view} c=${MAP_COLORS_A} aspect=${size.w / size.h} pxW=${size.w} />`}
      </div>
      <div style=${{ display: "flex", justifyContent: "space-between", alignItems: "center", marginTop: 8, gap: 12, flexWrap: "wrap" }}>
        <div style=${{ display: "flex", gap: 14, flexWrap: "wrap", visibility: view === "Route" ? "hidden" : "visible" }}>
          ${legend(html`<span style=${{ width: 12, height: 12, borderRadius: 99, border: "2px solid " + MAP_COLORS_A.you, display: "inline-block" }}></span>`, "You")}
          ${legend(html`<span style=${{ width: 10, height: 10, transform: "rotate(45deg)", background: MAP_COLORS_A.goal, display: "inline-block" }}></span>`, "Goal")}
          ${legend(html`<span style=${{ width: 16, borderTop: "2px dashed " + MAP_COLORS_A.route, display: "inline-block" }}></span>`, "Way there")}
          ${legend(html`<${Icon} name="pointer" size=${13} color="var(--mantine-color-dimmed)" />`, "Hover the map's icons")}
        </div>
        <${Text} size="sm" fw=${600} c=${route ? "blue.3" : "dimmed"}>${route ? "Goal: " + route : "No map point for this goal"}</${Text}>
      </div>
    </${Paper}>`;
}

function AppA() {
  const { ready, version } = useLive();
  const [sel, setSel] = useState(null);
  const [box, setBoxLocal] = useState(null);
  const saving = useRef(0);
  const [chat, setChat] = useState(false);
  useHoldToTalk(ready && !chat);
  useEffect(() => {
    const k = e => { if (e.key === "/" && !/INPUT|TEXTAREA/.test(e.target.tagName)) { e.preventDefault(); setChat(true); } };
    window.addEventListener("keydown", k);
    return () => window.removeEventListener("keydown", k);
  }, []);
  // The server's goal and plan win, except while a change John just made is being saved.
  useEffect(() => { if (ready && saving.current === 0) { setSel(SERVER_GOAL); setBoxLocal(SERVER_PLAN); } }, [ready, version]);
  const save = (url, body) => {
    saving.current += 1;
    return postJSON(url, body)
      .then(r => { if (!r.ok) throw new Error(String(r.status)); })
      .catch(() => { setSel(SERVER_GOAL); setBoxLocal(SERVER_PLAN); })
      .finally(() => { saving.current -= 1; });
  };
  if (!ready || !sel || !findGoal(sel)) {
    return html`<${MantineProvider} theme=${THEME_A} forceColorScheme="dark"><div className="shell"><${Text} c="dimmed">Connecting to the companion…</${Text}></div></${MantineProvider}>`;
  }
  const goal = findGoal(sel);
  const ids = nextIds(sel).filter(id => findGoal(id));
  const plan = makePlan(ids, box);
  const onSelect = id => { if (selectable(id)) { setSel(id); save("/api/goal", { id }); } };
  const setBox = m => { setBoxLocal(m); save("/api/plan", { minutes: m }); };
  const p = { th: TH_A, sel, box, plan, onSelect, version, openChat: () => setChat(true) };
  return html`
    <${MantineProvider} theme=${THEME_A} forceColorScheme="dark">
      <div className="shell">
        <div className="grid-a">
          <div className="col col-l">
            <${MapPanelA} p=${p} goal=${goal} />
            <${NextSteps} p=${p} ids=${ids} box=${box} setBox=${setBox} />
          </div>
          <div className="col col-r">
            <${ObjectivesPanel} p=${p} />
            <${TipsPanel} goal=${goal} p=${p} />
          </div>
        </div>
      </div>
      <${ChatDrawer} opened=${chat} onClose=${() => setChat(false)} />
    </${MantineProvider}>`;
}

createRoot(document.getElementById("root")).render(html`<${AppA} />`);
