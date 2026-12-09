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
const btnSend = document.getElementById("btn-send");
const btnFlood = document.getElementById("btn-flood");
const btnReset = document.getElementById("btn-reset");
const vehicleCards = document.getElementById("vehicle-cards");
const supplierCards = document.getElementById("supplier-cards");
const agentLog = document.getElementById("agent-log");
const sseStatus = document.getElementById("sse-status");

let currentState = null;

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
    L.circle([hz.lat, hz.lng], {
      radius: hz.radius_m,
      color: "#ef4444",
      weight: 2,
      fillColor: "#ef4444",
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

  // Active route polyline
  const activeCoords = v.route && v.route.length ? v.route.slice(v.route_index || 0) : [];
  let poly = vehicleRoutes.get(v.id);
  if (activeCoords.length > 1 && v.status !== "delivered") {
    if (!poly) {
      poly = L.polyline(activeCoords, { color: "#38bdf8", weight: 4, opacity: 0.9 }).addTo(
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

  // Replaced route polyline (shown in dashed amber after re-plan)
  const oldCoords = v.previous_route || [];
  let oldPoly = vehicleOldRoutes.get(v.id);
  if (oldCoords.length > 1) {
    if (!oldPoly) {
      oldPoly = L.polyline(oldCoords, {
        color: "#f59e0b",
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

function renderStatusCards(state) {
  vehicleCards.innerHTML = state.vehicles
    .map(
      (v) => `
      <div class="status-row">
        <span>${v.name}</span>
        <span class="badge badge-${v.status}">${v.status.replace("_", " ")}</span>
      </div>`
    )
    .join("");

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
        }
      }
      return;
    }

    appendLog(ev);
    if (
      [
        "supply_allocated",
        "supply_shortage",
        "vehicle_dispatched",
        "vehicle_rerouted",
        "vehicle_delivered",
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

btnReset.addEventListener("click", async () => {
  btnReset.disabled = true;
  try {
    agentLog.innerHTML = "";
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
