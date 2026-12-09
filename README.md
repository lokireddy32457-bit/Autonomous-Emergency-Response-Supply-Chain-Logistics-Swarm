# Autonomous Emergency Response & Supply Chain Logistics Swarm

A multi-agent emergency logistics coordination system built with FastAPI, plain HTML/JS, and Leaflet. During a flood or disaster in Hyderabad, autonomous agents monitor real weather, allocate relief supplies, plan safe road routes, dispatch vehicles, and automatically re-route en-route vehicles around newly triggered flood zones.

## How to Run

1. Activate the virtual environment and install dependencies (if not already installed):
   ```powershell
   .venv\Scripts\activate
   pip install -r requirements.txt
   ```
2. Ensure `.env` contains `GROQ_API_KEY` and `GROQ_MODEL` (optional — deterministic fallback summaries are used if absent or throttled).
3. Start the server:
   ```powershell
   uvicorn main:app --reload
   ```
4. Open `http://127.0.0.1:8000` in your browser.
5. Click **Send Relief** to dispatch a vehicle, then click **Trigger Flood** while it is en route to watch the agents negotiate and re-route the vehicle in real time.

## Real vs. Simulated

- **REAL**:
  - Weather monitoring via [Open-Meteo](https://open-meteo.com/) (every 30s for all supplier hubs and relief camps)
  - Road routing via [OSRM](https://router.project-osrm.org/) (`alternatives=true`, GeoJSON polylines)
  - Coordinator situation summaries via Groq Chat Completions API (with deterministic fallback)
- **SIMULATED**:
  - Suppliers, inventory levels, relief camps, and vehicles (seeded from `data/seed.json`)
  - Vehicle movement along real OSRM road polylines at accelerated speed (1s simulation ticks)
  - Flood hazard triggers

## Agent Architecture

```text
                    +-------------------+
                    |    Coordinator    |  <-- Only LLM user (Groq)
                    +-------------------+
                   /    |          |     \
                  v     v          v      ^
        +--------+  +-------+  +--------+  +------------+
        | Supply |  | Route |  |Dispatch|  |   Hazard   |
        | Agent  |  | Agent |  | Agent  |  |   Agent    |
        +--------+  +-------+  +--------+  +------------+
            |           |          |             |
            v           v          v             v
      [Inventory]   [OSRM API]  [Vehicles]  [Open-Meteo]
            \           |          |             /
             +----------+----------+------------+
                        |
                        v
               [ In-Memory Message Bus ] ---> SSE (/api/events) ---> Leaflet UI
```
