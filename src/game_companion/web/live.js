/* Live data from the companion service. The prototype's sample constants are
   now variables that each snapshot from the server replaces. */

let PLAYER = { level: null, hero: "Naoe", region: "" };
let REGION_START = {};
let SESSION = { total: "0 min", offCourse: 0, segments: [] };
let CIRCLES = [];
let EXTRA = [];
let RANK = [];
let NEARBY = [];
let TIPS = {};
let ROUTE = { goal: null, stops: [] };
let REAL_MAP = { src: "", w: 1, h: 1, you: null, seen: "" };
let MAP_POINTS = [];
let GOAL_POINT = {};
let GOAL_DIST = {};
let STATUS = { warning: null };
let SERVER_GOAL = null;
let SERVER_PLAN = null;

function regionLevel(region) {
  const start = REGION_START[region];
  if (start == null) return null;
  return PLAYER.level ? Math.max(start, PLAYER.level) : start;
}

function applySnapshot(s) {
  PLAYER = s.player;
  REGION_START = s.regionStart;
  SESSION = s.session;
  CIRCLES = s.circles;
  EXTRA = s.extra;
  RANK = s.rank;
  NEARBY = s.nearby;
  TIPS = s.tips;
  ROUTE = s.route;
  REAL_MAP = { src: s.map.src, w: s.map.w, h: s.map.h, you: s.map.you, seen: s.map.seen };
  MAP_POINTS = s.map.points;
  GOAL_POINT = s.map.goalPoint;
  GOAL_DIST = s.map.goalDist;
  STATUS = s.status || { warning: null };
  SERVER_GOAL = s.goal;
  SERVER_PLAN = s.plan;
}

function useLive() {
  const [version, setVersion] = useState(0);
  const [ready, setReady] = useState(false);
  useEffect(() => {
    let ws = null, stop = false, retry = null;
    const connect = () => {
      ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
      ws.onmessage = ev => {
        const m = JSON.parse(ev.data);
        if (m.type === "state") { applySnapshot(m.data); setReady(true); setVersion(v => v + 1); }
        else Talk.onMessage(m);
      };
      ws.onclose = () => { if (!stop) retry = setTimeout(connect, 2000); };
    };
    connect();
    return () => { stop = true; clearTimeout(retry); if (ws) ws.close(); };
  }, []);
  return { version, ready };
}

function postJSON(url, body) {
  return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}
