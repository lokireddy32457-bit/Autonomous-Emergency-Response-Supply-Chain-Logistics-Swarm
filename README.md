# Autonomous Emergency Response & Supply Chain Logistics Swarm

A multi-agent emergency logistics coordination system built with FastAPI, plain HTML/JS, and Leaflet. During a flood or disaster in Hyderabad, autonomous agents continuously monitor weather and vehicle locations, allocate relief supplies, plan safe road routes, coordinate priority orders, and automatically re-route en-route vehicles around hazards.

## Features

- **Orders & Priority Autonomy**: Concurrent relief orders (`high` | `normal` priority) with full lifecycle (`pending -> allocated -> dispatched -> in_transit -> delivered | blocked`), camp received-item tracking, automatic vehicle return-to-hub (~5s after delivery), and priority-first dispatch of pending orders.
- **Autopilot Demo**: One-click scripted scenario (`POST /api/autopilot/start`) with live progress indicator and full reset cleanup.
- **Autonomous Hazard Detection**: **Simulate Heavy Rain** injects a clearly labelled `SIMULATED` rain override; `HazardAgent` detects it, publishes a `weather_advisory`, creates a flood zone near the affected location, and triggers automatic re-planning.
- **Live Monitoring & KPIs**: Top KPI strip (orders delivered, active deliveries, reroutes performed, hazards active, stock remaining), live Open-Meteo / override weather table with `REAL` vs `SIMULATED` badges, and per-vehicle telemetry (progress bar, km remaining, ETA, current order).
- **Route Comparison**: Side-by-side original vs. new route cards (original km, new km, delta, hazard avoided, risk level) and dashed-grey vs. solid-blue map polylines.
- **Agent Network View**: Live cards for `HazardAgent`, `SupplyAgent`, `RouteAgent`, `DispatchAgent`, and `Coordinator` with status (`idle` | `working`), message counter, last message, pulse animation, and `who -> whom` communication indicator.

## How to Run

1. Activate the virtual environment and install dependencies (if not already installed):
   ```powershell
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Optionally configure `.env` with `LLM_API_KEY`, `LLM_BASE_URL`, `LLM_MODEL` (or `GROQ_API_KEY` / `GROQ_MODEL`). Deterministic fallback summaries are used if no key is set or the API call fails.
3. Start the server:
   ```powershell
   uvicorn main:app --reload
   ```
4. Open `http://127.0.0.1:8000` in your browser.

## Running tests

```powershell
pip install -r requirements-dev.txt
pytest
```

## How Autopilot Works

Clicking **Run Autopilot Demo** calls `POST /api/autopilot/start`, which resets the simulation and runs an autonomous timeline:
- `t=0s`: Weather scan across all supplier hubs and relief camps
- `t=3s`: High-priority relief order for LB Nagar Relief Camp
- `t=8s`: Normal-priority relief order for Kukatpally Relief Camp
- `t=20s`: Flood zone (`flood`, red) placed on an active route, triggering autonomous re-planning
- `t=35s`: Road closure (`road_closure`, amber) placed on another route, triggering re-planning
- Final coordinator summary published to the bus

Clicking **Reset** cancels any active autopilot run and restores seed state.

## Real vs. Simulated

- **REAL**:
  - Weather monitoring via [Open-Meteo](https://open-meteo.com/) (every 30s for all supplier hubs and relief camps)
  - Road routing via [OSRM](https://router.project-osrm.org/) (`alternatives=true`, GeoJSON polylines)
  - Coordinator situation summaries via OpenAI-compatible Chat Completions API / Groq (with deterministic fallback)
- **SIMULATED**:
  - Suppliers, inventory levels, relief camps, orders, and vehicles (seeded from `data/seed.json`)
  - Vehicle movement along real OSRM road polylines at accelerated speed (1s simulation ticks)
  - Manual flood/road-closure triggers and heavy-rain weather overrides
