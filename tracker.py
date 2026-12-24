Python
import json
import os
import smtplib
from datetime import datetime, timedelta
from email.mime.text import MIMEText
import requests

# --- CONFIGURATION ---
SERPAPI_KEY = os.getenv("SERPAPI_KEY", "VOTRE_CLE_SERPAPI")
HISTORY_FILE = "prices_history.json"

# Nombre de semaines à venir à surveiller (ex: 4 semaines = 16 dates analysées par exécution)
WEEKS_AHEAD = int(os.getenv("WEEKS_AHEAD", "4"))

# Configuration E-mail (ex: Gmail SMTP avec mot de passe d'application)
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 587
EMAIL_SENDER = os.getenv("EMAIL_SENDER", "votre.email@gmail.com")
EMAIL_PASSWORD = os.getenv("EMAIL_PASSWORD", "votre_mot_de_passe_application")
EMAIL_RECEIVER = os.getenv("EMAIL_RECEIVER", "votre.email@gmail.com")

# Notification Push mobile instantanée via l'app gratuite ntfy (iOS / Android)
NTFY_TOPIC = os.getenv("NTFY_TOPIC", "alerte-vols-par-rba-9842")

JOURS_FR = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]

# Règles de filtrage par jour de la semaine (0=Lundi ... 6=Dimanche)
SCHEDULE_RULES = [
    # Paris -> Rabat : Mardis (1) et Mercredis (2) après 19h30
    {
        "direction": "Paris → Rabat",
        "departure_id": "ORY,CDG",
        "arrival_id": "RBA",
        "weekdays": [1, 2],
        "min_time": "19:30",
        "outbound_times": "19,23"
    },
    # Rabat -> Paris : Dimanches (6) après 11h00
    {
        "direction": "Rabat → Paris",
        "departure_id": "RBA",
        "arrival_id": "ORY,CDG",
        "weekdays": [6],
        "min_time": "11:00",
        "outbound_times": "11,23"
    },
    # Rabat -> Paris : Lundis (0) après 16h00
    {
        "direction": "Rabat → Paris",
        "departure_id": "RBA",
        "arrival_id": "ORY,CDG",
        "weekdays": [0],
        "min_time": "16:00",
        "outbound_times": "16,23"
    }
]


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {}


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, indent=2, ensure_ascii=False)


def generate_target_searches():
    """Génère toutes les dates à venir correspondant aux règles hebdomadaires."""
    today = datetime.now().date()
    searches = []

    for day_offset in range(1, WEEKS_AHEAD * 7 + 1):
        target_date = today + timedelta(days=day_offset)
        wd = target_date.weekday()
        date_str = target_date.strftime("%Y-%m-%d")
        day_name = JOURS_FR[wd]

        for rule in SCHEDULE_RULES:
            if wd in rule["weekdays"]:
                searches.append({
                    "direction": rule["direction"],
                    "departure_id": rule["departure_id"],
                    "arrival_id": rule["arrival_id"],
                    "date": date_str,
                    "day_name": day_name,
                    "min_time": rule["min_time"],
                    "outbound_times": rule["outbound_times"]
                })
    return searches


def fetch_direct_flights(search_cfg):
    """Récupère les vols directs (sans escale) respectant l'horaire minimum."""
    params = {
        "engine": "google_flights",
        "departure_id": search_cfg["departure_id"],
        "arrival_id": search_cfg["arrival_id"],
        "outbound_date": search_cfg["date"],
        "type": "2",          # 2 = Aller simple
        "stops": "1",         # 1 = Vol direct sans escale uniquement
        "currency": "EUR",
        "hl": "fr",
        "outbound_times": search_cfg["outbound_times"],
        "api_key": SERPAPI_KEY
    }

    response = requests.get("https://serpapi.com/search", params=params, timeout=30)
    response.raise_for_status()
    data = response.json()

    matching_flights = []
    all_options = data.get("best_flights", []) + data.get("other_flights", [])

    for option in all_options:
        legs = option.get("flights", [])
        # Double sécurité : un vol direct n'a exactement qu'un seul segment
        if len(legs) != 1:
            continue

        leg = legs[0]
        dep_full = leg.get("departure_airport", {}).get("time", "")  # ex: "2027-01-05 20:15"
        arr_full = leg.get("arrival_airport", {}).get("time", "")
        if " " not in dep_full:
            continue

        dep_time = dep_full.split(" ")[1]  # "20:15"
        arr_time = arr_full.split(" ")[1] if " " in arr_full else ""

        # Vérification stricte de l'horaire minimum (ex: >= "19:30")
        if dep_time >= search_cfg["min_time"] and option.get("price") is not None:
            dep_airport = leg.get("departure_airport", {}).get("id", search_cfg["departure_id"])
            arr_airport = leg.get("arrival_airport", {}).get("id", search_cfg["arrival_id"])
            flight_num = leg.get("flight_number", "N/A").replace(" ", "")

            matching_flights.append({
                "flight_key": f"{dep_airport}-{arr_airport}_{search_cfg['date']}_{dep_time}_{flight_num}",
                "direction": search_cfg["direction"],
                "route": f"{dep_airport} → {arr_airport}",
                "day_name": search_cfg["day_name"],
                "date": search_cfg["date"],
                "dep_time": dep_time,
                "arr_time": arr_time,
                "airline": leg.get("airline", ""),
                "flight_number": flight_num,
                "price": option["price"]
            })

    return matching_flights


def send_notifications(flight, old_price, new_price):
    diff = old_price - new_price
    subject = f"📉 Baisse de {diff} € ({new_price} €) : {flight['route']} le {flight['day_name']} {flight['date']}"
    body = (
        f"Baisse de prix détectée sur un vol direct suivi !\n\n"
        f"• Trajet : {flight['direction']} ({flight['route']} - Direct sans escale)\n"
        f"• Date : {flight['day_name']} {flight['date']}\n"
        f"• Horaires : Départ {flight['dep_time']} → Arrivée {flight['arr_time']}\n"
        f"• Compagnie / Vol : {flight['airline']} ({flight['flight_number']})\n"
        f"• Ancien prix : {old_price} €\n"
        f"• Nouveau prix : {new_price} € (-{diff} €)\n"
    )

    # 1. Notification Push instantanée (ntfy.sh)
    if NTFY_TOPIC:
        requests.post(
            f"https://ntfy.sh/{NTFY_TOPIC}",
            data=body.encode("utf-8"),
            headers={
                "Title": subject.encode("utf-8"),
                "Priority": "high",
                "Tags": "airplane,chart_with_downwards_trend"
            },
            timeout=15
        )

    # 2. E-mail instantané
    if EMAIL_SENDER and EMAIL_PASSWORD:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = EMAIL_SENDER
        msg["To"] = EMAIL_RECEIVER
        with smtplib.SMTP(SMTP_SERVER, SMTP_PORT) as server:
            server.starttls()
            server.login(EMAIL_SENDER, EMAIL_PASSWORD)
            server.send_message(msg)


def run():
    history = load_history()
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M")
    searches = generate_target_searches()

    for search_cfg in searches:
        try:
            flights = fetch_direct_flights(search_cfg)
        except Exception as e:
            print(f"[{now_iso}] Erreur sur {search_cfg['direction']} ({search_cfg['date']}): {e}")
            continue

        for flight in flights:
            fkey = flight["flight_key"]
            current_price = flight["price"]

            entry = history.setdefault(fkey, {
                "direction": flight["direction"],
                "route": flight["route"],
                "day_name": flight["day_name"],
                "date": flight["date"],
                "dep_time": flight["dep_time"],
                "arr_time": flight["arr_time"],
                "airline": flight["airline"],
                "flight_number": flight["flight_number"],
                "records": []
            })

            records = entry["records"]
            if records:
                last_price = records[-1]["price"]
                if current_price < last_price:
                    print(f"[{now_iso}] BAISSE : {fkey} ({last_price}€ -> {current_price}€)")
                    send_notifications(flight, last_price, current_price)

            records.append({
                "timestamp": now_iso,
                "price": current_price
            })

    save_history(history)


if __name__ == "__main__":
    run()
2. Page Web d'analyse et de suivi (index.html)

Cette interface classe automatiquement vos vols en deux colonnes (Paris → Rabat et Rabat → Paris), trie les dates chronologiquement et affiche la courbe d'évolution, le prix actuel et le plus bas historique pour chaque vol direct.
<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <title>Suivi Vols Directs : Paris ↔ Rabat</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    body { font-family: system-ui, -apple-system, sans-serif; background: #f1f5f9; color: #0f172a; margin: 0; padding: 2rem; }
    h1 { margin-bottom: 0.25rem; }
    .subtitle { color: #475569; margin-bottom: 2rem; }
    .columns { display: grid; grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); gap: 2rem; }
    .section-title { font-size: 1.35rem; margin-bottom: 1rem; padding-bottom: 0.5rem; border-bottom: 2px solid #cbd5e1; }
    .card { background: #fff; border-radius: 12px; padding: 1.25rem; margin-bottom: 1.25rem; box-shadow: 0 2px 8px rgba(0,0,0,0.05); }
    .card-header { display: flex; justify-content: space-between; align-items: center; margin-bottom: 0.75rem; }
    .badge { background: #e0f2fe; color: #0369a1; padding: 0.2rem 0.6rem; border-radius: 6px; font-size: 0.8rem; font-weight: 600; }
    .stats { display: flex; gap: 0.75rem; margin: 0.75rem 0; }
    .stat { background: #f8fafc; padding: 0.6rem 0.8rem; border-radius: 8px; flex: 1; }
    .stat span { display: block; font-size: 0.75rem; color: #64748b; }
    .stat strong { font-size: 1.15rem; }
    .down { color: #16a34a; }
    .up { color: #dc2626; }
  </style>
</head>
<body>
  <h1>Suivi des vols directs Paris ↔ Rabat</h1>
  <p class="subtitle">Paris → Rabat (Mar/Mer ≥ 19h30) • Rabat → Paris (Dim ≥ 11h00, Lun ≥ 16h00)</p>

  <div class="columns">
    <div>
      <h2 class="section-title">✈️ Paris → Rabat (Direct)</h2>
      <div id="col-par-rba"></div>
    </div>
    <div>
      <h2 class="section-title">✈️ Rabat → Paris (Direct)</h2>
      <div id="col-rba-par"></div>
    </div>
  </div>

  <script>
    async function loadDashboard() {
      const res = await fetch('prices_history.json');
      const data = await res.json();

      const flights = Object.values(data).sort((a, b) =>
        `${a.date} ${a.dep_time}`.localeCompare(`${b.date} ${b.dep_time}`)
      );

      flights.forEach((flight, idx) => {
        const containerId = flight.direction.startsWith('Paris') ? 'col-par-rba' : 'col-rba-par';
        const container = document.getElementById(containerId);

        const prices = flight.records.map(r => r.price);
        const labels = flight.records.map(r => r.timestamp);
        const current = prices[prices.length - 1];
        const min = Math.min(...prices);
        const prev = prices.length > 1 ? prices[prices.length - 2] : current;
        const diff = current - prev;

        const card = document.createElement('div');
        card.className = 'card';
        card.innerHTML = `
          <div class="card-header">
            <strong>${flight.day_name} ${flight.date} • ${flight.dep_time} → ${flight.arr_time}</strong>
            <span class="badge">${flight.route} • ${flight.airline} (${flight.flight_number})</span>
          </div>
          <div class="stats">
            <div class="stat"><span>Prix actuel</span><strong>${current} €</strong></div>
            <div class="stat"><span>Plus bas</span><strong class="down">${min} €</strong></div>
            <div class="stat"><span>Variation</span>
              <strong class="${diff <= 0 ? 'down' : 'up'}">${diff > 0 ? '+' : ''}${diff} €</strong>
            </div>
          </div>
          <canvas id="chart-${idx}" height="100"></canvas>
        `;
        container.appendChild(card);

        new Chart(document.getElementById(`chart-${idx}`), {
          type: 'line',
          data: {
            labels,
            datasets: [{
              label: 'Prix (€)',
              data: prices,
              borderColor: '#2563eb',
              backgroundColor: 'rgba(37, 99, 235, 0.1)',
              fill: true,
              tension: 0.25
            }]
          },
          options: { plugins: { legend: { display: false } } }
        });
      });
    }
    loadDashboard();
  </script>
</body>
</html>
