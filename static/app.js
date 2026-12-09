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

function renderAgentNetwork() {
  if (!agentNetwork) return;
  agentNetwork.innerHTML = AGENTS.map((a) => {
    const s = agentStats.get(a.id) || { count: 0, status: "idle", lastMsg: "Waiting...", pulse: false };
    return `
      <div class="agent-card ${s.pulse ? "agent-pulse" : ""}">
        <div class="agent-card-top">
          <strong>${a.label}</strong>
          <span class="agent-pill agent-status-${s.status}">${s.status}</span>
          <span class="agent-cnt">${s.count}</span>
        </div>
        <div class="agent-last" title="${s.lastMsg}">${s.lastMsg}</div>
      </div>`;
  }).join("");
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
    L.marker([s.lat, s.lng], { icon: makeCircleIcon("#3b82f6", 15) })
      .bindPopup(
        `<strong>${s.name}</strong><br/>Water: ${inv.water}, Food: ${inv.food}<br/>Medicine: ${inv.medicine}, Blankets: ${inv.blankets}`
      )
      .addTo(layers.suppliers);
  });

  state.camps.forEach((c) => {
    L.marker([c.lat, c.lng], { icon: makeCircleIcon("#22c55e", 16) })
      .bindPopup(`<strong>${c.name}</strong> (Relief Camp)`)
      .addTo(layers.camps);
  });

  state.hazards.forEach((hz) => {
    const color = hz.type === "road_closure" ? "#f59e0b" : "#ef4444";
    L.circle([hz.lat, hz.lng], {
      radius: hz.radius_m,
      color,
      weight: 2,
      fillColor: color,
      fillOpacity: 0.28,
    })
      .bindPopup(`<strong>${hz.type.toUpperCase()}</strong> (${hz.id})<br/>Radius: ${hz.radius_m}m`)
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
    weatherRows.innerHTML = `<div class="empty-cell">Waiting for weather scan...</div>`;
    return;
  }
  weatherRows.innerHTML = entries
    .map((w) => {
      const badgeCls =
        w.source === "SIMULATED" || w.precipitation_mm >= 10
          ? "w-red"
          : w.status === "elevated"
          ? "w-amber"
          : "w-green";
      const srcCls = w.source === "SIMULATED" ? "src-sim" : "src-real";
      return `
      <div class="weather-row">
        <span class="w-loc">${w.location}</span>
        <span class="w-vals">${Math.round(w.temperature_c)}°C · ${Number(w.precipitation_mm).toFixed(1)}mm · ${Math.round(w.wind_kmh)}km/h</span>
        <span class="w-badges">
          <span class="w-badge ${badgeCls}">${w.status}</span>
          <span class="src-tag ${srcCls}">${w.source || "REAL"}</span>
        </span>
      </div>`;
    })
    .join("");
}

function renderStatusCards(state) {
  const ordersById = new Map((state.orders || []).map((o) => [o.id, o]));
  vehicleCards.innerHTML = state.vehicles
    .map((v) => {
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
      return `
      <div class="fleet-item">
        <div class="status-row">
          <span><strong>${v.name}</strong></span>
          <span class="badge badge-${v.status}">${v.status.replace("_", " ")}</span>
        </div>
        <div class="progress-track"><div class="progress-fill" style="width:${pct}%"></div></div>
        <div class="fleet-meta">
          <span>${ordText}</span>
          <span>${v.status === "en_route" ? `${remKm.toFixed(1)}km · ${etaMin}m` : `${pct}%`}</span>
        </div>
      </div>`;
    })
    .join("");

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
  routeComparisons.innerHTML = comps.length
    ? comps
        .map((c) => {
          const sign = c.delta_km >= 0 ? "+" : "";
          return `
      <div class="comp-card">
        <div class="status-row">
          <strong>${c.vehicle_name}</strong>
          <span class="prio-badge prio-${c.risk === "high" ? "high" : "normal"}">${c.risk} risk</span>
        </div>
        <div class="fleet-meta">
          <span>${c.original_km}km &rarr; ${c.new_km}km (${sign}${c.delta_km}km)</span>
          <span>Avoided: ${c.hazard_avoided}</span>
        </div>
      </div>`;
        })
        .join("")
    : `<div class="empty-cell">No reroutes yet</div>`;

  supplierCards.innerHTML = state.suppliers
    .map((s) => {
      const i = s.inventory;
      return `
      <div class="stock-row">
        <div class="stock-name">${s.name}</div>
        <div class="stock-nums">W:${i.water} F:${i.food} M:${i.medicine} B:${i.blankets}</div>
      </div>`;
    })
    .join("");

  const revOrders = (state.orders || []).slice().reverse();
  ordersTbody.innerHTML = revOrders.length
    ? revOrders
        .map(
          (o) => `
      <tr>
        <td>${o.camp}</td>
        <td><span class="prio-badge prio-${o.priority}">${o.priority}</span></td>
        <td><span class="status-chip status-${o.status}">${o.status.replace("_", " ")}</span></td>
        <td>${o.supplier || "-"}</td>
        <td>${o.vehicle || "-"}</td>
        <td>${o.eta_min != null ? o.eta_min + "m" : "-"}</td>
      </tr>`
        )
        .join("")
    : `<tr><td colspan="6" class="empty-cell">No orders yet</td></tr>`;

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
  const div = document.createElement("div");
  div.className = `log-entry agent-${ev.agent}`;
  const timeStr = new Date(ev.timestamp).toLocaleTimeString();
  div.innerHTML = `
    <div class="log-meta">[${timeStr}] <strong>${ev.agent}</strong> &rarr; ${ev.to} (${ev.type})</div>
    <div>${ev.text}</div>
  `;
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
  agentLog.innerHTML = "";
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
    agentLog.innerHTML = "";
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
