const map = L.map("map").setView([17.415, 78.465], 12);

L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
  attribution: "&copy; OpenStreetMap contributors",
  maxZoom: 19,
}).addTo(map);

const layers = {
  suppliers: L.layerGroup().addTo(map),
  camps: L.layerGroup().addTo(map),
  vehicles: L.layerGroup().addTo(map),
  routes: L.layerGroup().addTo(map),
  hazards: L.layerGroup().addTo(map),
};

const vehicleMarkers = new Map();
const vehicleRoutes = new Map();
const vehicleOldRoutes = new Map();

const campSelect = document.getElementById("camp-select");
const prioritySelect = document.getElementById("priority-select");
const btnSend = document.getElementById("btn-send");
const btnFlood = document.getElementById("btn-flood");
const btnRain = document.getElementById("btn-rain");
const btnAutopilot = document.getElementById("btn-autopilot");
const autopilotLabel = document.getElementById("autopilot-label");
const btnReset = document.getElementById("btn-reset");
const vehicleCards = document.getElementById("vehicle-cards");
const supplierCards = document.getElementById("supplier-cards");
const weatherRows = document.getElementById("weather-rows");
const agentNetwork = document.getElementById("agent-network");
const agentComm = document.getElementById("agent-comm");
const routeComparisons = document.getElementById("route-comparisons");
const ordersTbody = document.getElementById("orders-tbody");
const agentLog = document.getElementById("agent-log");
const sseStatus = document.getElementById("sse-status");
const kpiDelivered = document.getElementById("kpi-delivered");
const kpiActive = document.getElementById("kpi-active");
const kpiReroutes = document.getElementById("kpi-reroutes");
const kpiHazards = document.getElementById("kpi-hazards");
const kpiStock = document.getElementById("kpi-stock");
const toastContainer = document.getElementById("toast-container");

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const target = btn.dataset.tab;
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.toggle("active", b === btn));
    document.querySelectorAll(".tab-pane").forEach((p) => p.classList.toggle("active", p.dataset.pane === target));
  });
});

function showToast(text, kind = "info") {
  if (!toastContainer) return;
  const el = document.createElement("div");
  el.className = `toast toast-${kind}`;
  el.textContent = text;
  toastContainer.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

let currentState = null;

const AGENTS = [
  { id: "HazardAgent", label: "Hazard" },
  { id: "SupplyAgent", label: "Supply" },
  { id: "RouteAgent", label: "Route" },
  { id: "DispatchAgent", label: "Dispatch" },
  { id: "Coordinator", label: "Coordinator" },
];
const agentStats = new Map();

function resetAgentStats() {
  AGENTS.forEach((a) => {
    const prev = agentStats.get(a.id);
    if (prev && prev.timer) clearTimeout(prev.timer);
    agentStats.set(a.id, { count: 0, status: "idle", lastMsg: "Waiting...", timer: null, pulse: false });
  });
  if (agentComm) agentComm.textContent = "Awaiting agent messages...";
  renderAgentNetwork();
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined && text !== null) node.textContent = String(text);
  return node;
}

function renderAgentNetwork() {
  if (!agentNetwork) return;
  const nodes = AGENTS.map((a) => {
    const s = agentStats.get(a.id) || { count: 0, status: "idle", lastMsg: "Waiting...", pulse: false };
    const card = el("div", `agent-card ${s.pulse ? "agent-pulse" : ""}`);
    const top = el("div", "agent-card-top");
    top.appendChild(el("strong", "", a.label));
    top.appendChild(el("span", `agent-pill agent-status-${s.status}`, s.status));
    top.appendChild(el("span", "agent-cnt", s.count));
    const last = el("div", "agent-last", s.lastMsg);
    last.title = String(s.lastMsg);
    card.append(top, last);
    return card;
  });
  agentNetwork.replaceChildren(...nodes);
}

function recordAgentEvent(ev) {
  const s = agentStats.get(ev.agent);
  if (agentComm && ev.agent && ev.to) {
    agentComm.textContent = `${ev.agent} \u2192 ${ev.to} (${ev.type})`;
  }
  if (!s) return;
  s.count += 1;
  s.status = "working";
  s.lastMsg = ev.text || ev.type;
  s.pulse = true;
  if (s.timer) clearTimeout(s.timer);
  s.timer = setTimeout(() => {
    s.status = "idle";
    s.pulse = false;
    renderAgentNetwork();
  }, 900);
  renderAgentNetwork();
}

resetAgentStats();

function makeCircleIcon(color, size = 14, border = "#ffffff") {
  return L.divIcon({
    className: "",
    html: `<div style="width:${size}px;height:${size}px;border-radius:50%;background:${color};border:2px solid ${border};box-shadow:0 0 4px rgba(0,0,0,0.6);"></div>`,
    iconSize: [size, size],
    iconAnchor: [size / 2, size / 2],
  });
}

function renderStaticLayers(state) {
  layers.suppliers.clearLayers();
  layers.camps.clearLayers();
  layers.hazards.clearLayers();

  if (campSelect.options.length === 0) {
    state.camps.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c.id;
      opt.textContent = c.name;
      campSelect.appendChild(opt);
    });
  }

  state.suppliers.forEach((s) => {
    const inv = s.inventory;
    const popup = el("div");
    popup.appendChild(el("strong", "", s.name));
    popup.appendChild(document.createElement("br"));
    popup.appendChild(document.createTextNode(`Water: ${inv.water}, Food: ${inv.food}`));
    popup.appendChild(document.createElement("br"));
    popup.appendChild(document.createTextNode(`Medicine: ${inv.medicine}, Blankets: ${inv.blankets}`));
    L.marker([s.lat, s.lng], { icon: makeCircleIcon("#3b82f6", 15) })
      .bindPopup(popup)
      .addTo(layers.suppliers);
  });

  state.camps.forEach((c) => {
    const popup = el("div");
    popup.appendChild(el("strong", "", c.name));
    popup.appendChild(document.createTextNode(" (Relief Camp)"));
    L.marker([c.lat, c.lng], { icon: makeCircleIcon("#22c55e", 16) })
      .bindPopup(popup)
      .addTo(layers.camps);
  });

  state.hazards.forEach((hz) => {
    const color = hz.type === "road_closure" ? "#f59e0b" : "#ef4444";
    const popup = el("div");
    popup.appendChild(el("strong", "", String(hz.type).toUpperCase()));
    popup.appendChild(document.createTextNode(` (${hz.id})`));
    popup.appendChild(document.createElement("br"));
    popup.appendChild(document.createTextNode(`Radius: ${hz.radius_m}m`));
    L.circle([hz.lat, hz.lng], {
      radius: hz.radius_m,
      color,
      weight: 2,
      fillColor: color,
      fillOpacity: 0.28,
    })
      .bindPopup(popup)
      .addTo(layers.hazards);
  });
}

function upsertVehicleOnMap(v) {
  const pos = [v.position.lat, v.position.lng];
  let marker = vehicleMarkers.get(v.id);
  if (!marker) {
    marker = L.marker(pos, { icon: makeCircleIcon("#f97316", 15, "#fff7ed") })
      .bindTooltip(`${v.name} (${v.status})`, { direction: "top" })
      .addTo(layers.vehicles);
    vehicleMarkers.set(v.id, marker);
  } else {
    marker.setLatLng(pos);
    marker.setTooltipContent(`${v.name} (${v.status})`);
  }

  // Active route polyline (solid blue)
  const activeCoords = v.route && v.route.length ? v.route.slice(v.route_index || 0) : [];
  let poly = vehicleRoutes.get(v.id);
  if (activeCoords.length > 1 && v.status !== "delivered") {
    if (!poly) {
      poly = L.polyline(activeCoords, { color: "#3b82f6", weight: 4, opacity: 0.9 }).addTo(
        layers.routes
      );
      vehicleRoutes.set(v.id, poly);
    } else {
      poly.setLatLngs(activeCoords);
    }
  } else if (poly) {
    layers.routes.removeLayer(poly);
    vehicleRoutes.delete(v.id);
  }

  // Replaced route polyline (dashed grey after re-plan)
  const oldCoords = v.previous_route || [];
  let oldPoly = vehicleOldRoutes.get(v.id);
  if (oldCoords.length > 1) {
    if (!oldPoly) {
      oldPoly = L.polyline(oldCoords, {
        color: "#94a3b8",
        weight: 3,
        dashArray: "6, 8",
        opacity: 0.85,
      }).addTo(layers.routes);
      vehicleOldRoutes.set(v.id, oldPoly);
    } else {
      oldPoly.setLatLngs(oldCoords);
    }
  } else if (oldPoly) {
    layers.routes.removeLayer(oldPoly);
    vehicleOldRoutes.delete(v.id);
  }
}

function haversineKm(a, b) {
  const toRad = (d) => (d * Math.PI) / 180;
  const R = 6371;
  const dLat = toRad(b[0] - a[0]);
  const dLng = toRad(b[1] - a[1]);
  const x =
    Math.sin(dLat / 2) ** 2 +
    Math.cos(toRad(a[0])) * Math.cos(toRad(b[0])) * Math.sin(dLng / 2) ** 2;
  return 2 * R * Math.atan2(Math.sqrt(x), Math.sqrt(1 - x));
}

function vehicleRemainingKm(v) {
  const route = v.route || [];
  const idx = v.route_index || 0;
  if (idx >= route.length - 1) return 0;
  let km = 0;
  for (let i = idx; i < route.length - 1; i++) {
    km += haversineKm(route[i], route[i + 1]);
  }
  return km;
}

function renderWeather(weatherMap) {
  const entries = Object.values(weatherMap || {});
  if (!entries.length) {
    weatherRows.replaceChildren(el("div", "empty-cell", "Waiting for weather scan..."));
    return;
  }
  const nodes = entries.map((w) => {
    const badgeCls =
      w.source === "SIMULATED" || w.precipitation_mm >= 10
        ? "w-red"
        : w.status === "elevated"
        ? "w-amber"
        : "w-green";
    const srcCls = w.source === "SIMULATED" ? "src-sim" : "src-real";
    const row = el("div", "weather-row");
    row.appendChild(el("span", "w-loc", w.location));
    row.appendChild(
      el(
        "span",
        "w-vals",
        `${Math.round(w.temperature_c)}°C · ${Number(w.precipitation_mm).toFixed(1)}mm · ${Math.round(w.wind_kmh)}km/h`
      )
    );
    const badges = el("span", "w-badges");
    badges.appendChild(el("span", `w-badge ${badgeCls}`, w.status));
    badges.appendChild(el("span", `src-tag ${srcCls}`, w.source || "REAL"));
    row.appendChild(badges);
    return row;
  });
  weatherRows.replaceChildren(...nodes);
}

function renderStatusCards(state) {
  const ordersById = new Map((state.orders || []).map((o) => [o.id, o]));
  const fleetNodes = state.vehicles.map((v) => {
    const route = v.route || [];
    const idx = v.route_index || 0;
    const pct =
      v.status === "delivered"
        ? 100
        : route.length > 1
        ? Math.min(100, Math.round((idx / (route.length - 1)) * 100))
        : 0;
    const remKm = v.status === "en_route" ? vehicleRemainingKm(v) : 0;
    const etaMin = v.status === "en_route" ? ((remKm * 1000) / 380 / 60).toFixed(1) : null;
    const ord = v.order_id ? ordersById.get(v.order_id) : null;
    const ordText = ord ? `${ord.id} (${ord.camp})` : "No active order";

    const item = el("div", "fleet-item");
    const row = el("div", "status-row");
    const nameWrap = el("span");
    nameWrap.appendChild(el("strong", "", v.name));
    row.appendChild(nameWrap);
    row.appendChild(el("span", `badge badge-${v.status}`, String(v.status).replace("_", " ")));

    const track = el("div", "progress-track");
    const fill = el("div", "progress-fill");
    fill.style.width = `${pct}%`;
    track.appendChild(fill);

    const meta = el("div", "fleet-meta");
    meta.appendChild(el("span", "", ordText));
    meta.appendChild(el("span", "", v.status === "en_route" ? `${remKm.toFixed(1)}km · ${etaMin}m` : `${pct}%`));
    item.append(row, track, meta);
    return item;
  });
  vehicleCards.replaceChildren(...fleetNodes);

  // KPIs
  const orders = state.orders || [];
  kpiDelivered.textContent = orders.filter((o) => o.status === "delivered").length;
  kpiActive.textContent = state.vehicles.filter((v) => v.status === "en_route" || v.status === "rerouting").length;
  kpiReroutes.textContent = state.reroutes_count || 0;
  kpiHazards.textContent = (state.hazards || []).length;
  const totalStock = (state.suppliers || []).reduce(
    (sum, s) => sum + Object.values(s.inventory || {}).reduce((a, b) => a + b, 0),
    0
  );
  kpiStock.textContent = totalStock;

  renderWeather(state.weather);

  const comps = (state.route_comparisons || []).slice().reverse();
  if (comps.length) {
    const compNodes = comps.map((c) => {
      const sign = c.delta_km >= 0 ? "+" : "";
      const card = el("div", "comp-card");
      const row = el("div", "status-row");
      row.appendChild(el("strong", "", c.vehicle_name));
      row.appendChild(el("span", `prio-badge prio-${c.risk === "high" ? "high" : "normal"}`, `${c.risk} risk`));
      const meta = el("div", "fleet-meta");
      meta.appendChild(el("span", "", `${c.original_km}km \u2192 ${c.new_km}km (${sign}${c.delta_km}km)`));
      meta.appendChild(el("span", "", `Avoided: ${c.hazard_avoided}`));
      card.append(row, meta);
      return card;
    });
    routeComparisons.replaceChildren(...compNodes);
  } else {
    routeComparisons.replaceChildren(el("div", "empty-cell", "No reroutes yet"));
  }

  const supNodes = state.suppliers.map((s) => {
    const i = s.inventory;
    const row = el("div", "stock-row");
    row.appendChild(el("div", "stock-name", s.name));
    row.appendChild(el("div", "stock-nums", `W:${i.water} F:${i.food} M:${i.medicine} B:${i.blankets}`));
    return row;
  });
  supplierCards.replaceChildren(...supNodes);

  const revOrders = (state.orders || []).slice().reverse();
  if (revOrders.length) {
    const orderRows = revOrders.map((o) => {
      const tr = document.createElement("tr");
      tr.appendChild(el("td", "", o.camp));
      const prioTd = document.createElement("td");
      prioTd.appendChild(el("span", `prio-badge prio-${o.priority}`, o.priority));
      tr.appendChild(prioTd);
      const statusTd = document.createElement("td");
      statusTd.appendChild(el("span", `status-chip status-${o.status}`, String(o.status).replace("_", " ")));
      tr.appendChild(statusTd);
      tr.appendChild(el("td", "", o.supplier || "-"));
      tr.appendChild(el("td", "", o.vehicle || "-"));
      tr.appendChild(el("td", "", o.eta_min != null ? `${o.eta_min}m` : "-"));
      return tr;
    });
    ordersTbody.replaceChildren(...orderRows);
  } else {
    const tr = document.createElement("tr");
    const td = el("td", "empty-cell", "No orders yet");
    td.colSpan = 6;
    tr.appendChild(td);
    ordersTbody.replaceChildren(tr);
  }

  const ap = state.autopilot || { running: false, step: "Idle" };
  autopilotLabel.textContent = ap.step || "Idle";
  btnAutopilot.disabled = !!ap.running;
}

async function refreshState() {
  const res = await fetch("/api/state");
  const state = await res.json();
  currentState = state;
  renderStaticLayers(state);
  state.vehicles.forEach(upsertVehicleOnMap);
  renderStatusCards(state);
}

function appendLog(ev) {
  if (ev.type === "vehicle_position") return;
  const div = el("div", `log-entry agent-${ev.agent}`);
  const timeStr = new Date(ev.timestamp).toLocaleTimeString();
  const meta = el("div", "log-meta");
  meta.appendChild(document.createTextNode(`[${timeStr}] `));
  meta.appendChild(el("strong", "", ev.agent));
  meta.appendChild(document.createTextNode(` \u2192 ${ev.to} (${ev.type})`));
  const body = el("div", "", ev.text);
  div.append(meta, body);
  agentLog.appendChild(div);
  agentLog.scrollTop = agentLog.scrollHeight;
}

function connectSSE() {
  const es = new EventSource("/api/events");
  es.onopen = () => {
    sseStatus.textContent = "Live";
    sseStatus.classList.add("connected");
  };
  es.onerror = () => {
    sseStatus.textContent = "Reconnecting";
    sseStatus.classList.remove("connected");
  };
  es.onmessage = (msg) => {
    const ev = JSON.parse(msg.data);
    if (ev.type === "vehicle_position") {
      const d = ev.data;
      if (currentState) {
        const v = currentState.vehicles.find((x) => x.id === d.vehicle_id);
        if (v) {
          v.position = d.position;
          v.status = d.status;
          v.route_index = d.route_index;
          v.route = d.route;
          v.previous_route = d.previous_route || [];
          upsertVehicleOnMap(v);
          renderStatusCards(currentState);
        }
      }
      return;
    }

    if (ev.type === "weather_status" && ev.data && ev.data.location && currentState) {
      currentState.weather = currentState.weather || {};
      currentState.weather[ev.data.location] = ev.data;
      renderWeather(currentState.weather);
    }

    if (ev.type === "autopilot_status") {
      autopilotLabel.textContent = ev.data.step || ev.text;
      btnAutopilot.disabled = !!ev.data.running;
    }

    appendLog(ev);
    recordAgentEvent(ev);
    if (ev.type === "hazard_alert") showToast(ev.text, "danger");
    if (ev.type === "vehicle_rerouted") showToast(ev.text, "warn");
    if (ev.type === "vehicle_delivered") showToast(ev.text, "success");
    if (
      [
        "supply_allocated",
        "supply_shortage",
        "vehicle_dispatched",
        "vehicle_rerouted",
        "vehicle_delivered",
        "vehicle_returned",
        "hazard_alert",
        "system_reset",
      ].includes(ev.type)
    ) {
      refreshState();
    }
  };
}

btnSend.addEventListener("click", async () => {
  btnSend.disabled = true;
  try {
    await fetch("/api/requests", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        camp_id: campSelect.value,
        priority: prioritySelect.value,
        items: { water: 30, food: 25, medicine: 15, blankets: 15 },
      }),
    });
    await refreshState();
  } finally {
    btnSend.disabled = false;
  }
});

btnFlood.addEventListener("click", async () => {
  btnFlood.disabled = true;
  try {
    await fetch("/api/hazard/trigger", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    });
    await refreshState();
  } finally {
    btnFlood.disabled = false;
  }
});

btnRain.addEventListener("click", async () => {
  btnRain.disabled = true;
  try {
    await fetch("/api/weather/simulate_rain", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ camp_id: campSelect.value }),
    });
    await refreshState();
  } finally {
    btnRain.disabled = false;
  }
});

btnAutopilot.addEventListener("click", async () => {
  btnAutopilot.disabled = true;
  agentLog.replaceChildren();
  resetAgentStats();
  layers.vehicles.clearLayers();
  layers.routes.clearLayers();
  vehicleMarkers.clear();
  vehicleRoutes.clear();
  vehicleOldRoutes.clear();
  await fetch("/api/autopilot/start", { method: "POST" });
  await refreshState();
});

btnReset.addEventListener("click", async () => {
  btnReset.disabled = true;
  try {
    agentLog.replaceChildren();
    resetAgentStats();
    layers.vehicles.clearLayers();
    layers.routes.clearLayers();
    vehicleMarkers.clear();
    vehicleRoutes.clear();
    vehicleOldRoutes.clear();
    await fetch("/api/reset", { method: "POST" });
    await refreshState();
  } finally {
    btnReset.disabled = false;
  }
});

refreshState().then(connectSSE);
