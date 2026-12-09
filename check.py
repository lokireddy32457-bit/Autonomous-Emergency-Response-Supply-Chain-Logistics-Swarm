import httpx

print("1) Open-Meteo...")
r = httpx.get("https://api.open-meteo.com/v1/forecast",
              params={"latitude": 17.385, "longitude": 78.4867,
                      "current": "temperature_2m,precipitation,wind_speed_10m"},
              timeout=15)
print(r.status_code, r.json().get("current"))

print("2) OSRM routing...")
url = "https://router.project-osrm.org/route/v1/driving/78.4867,17.385;78.3915,17.4435"
r = httpx.get(url, params={"overview": "false", "alternatives": "true"}, timeout=20)
data = r.json()
print(r.status_code, data.get("code"), "routes:", len(data.get("routes", [])))
