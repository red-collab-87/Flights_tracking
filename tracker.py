import calendar
import json
import os
import smtplib
from datetime import date, datetime, timedelta, timezone
from email.mime.text import MIMEText

import requests

CONFIG_FILE = "config.json"
HISTORY_FILE = "prices_history.json"


def add_months(base_date: date, months: int = 3) -> date:
    year = base_date.year + (base_date.month - 1 + months) // 12
    month = (base_date.month - 1 + months) % 12 + 1
    day = min(base_date.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def load_config():
    default_start = (date.today() + timedelta(days=14)).isoformat()
    if os.path.exists(CONFIG_FILE):
        with open(CONFIG_FILE, "r", encoding="utf-8") as f:
            try:
                cfg = json.load(f)
                return {
                    "first_date": cfg.get("first_date", default_start),
                    "stay_days": int(cfg.get("stay_days", 7)),
                }
            except (json.JSONDecodeError, ValueError):
                pass
    return {"first_date": default_start, "stay_days": 7}


def build_searches():
    cfg = load_config()
    today = date.today()
    max_date = add_months(today, 3)

    outbound = date.fromisoformat(cfg["first_date"])
    inbound = outbound + timedelta(days=cfg["stay_days"])

    candidates = [
        {"label": "Paris -> Rabat", "departure_id": "PAR", "arrival_id": "RBA", "outbound_date": outbound},
        {"label": "Rabat -> Paris", "departure_id": "RBA", "arrival_id": "PAR", "outbound_date": inbound},
    ]

    valid_searches = []
    for item in candidates:
        flight_date = item["outbound_date"]
        if today <= flight_date <= max_date:
            valid_searches.append({
                "label": item["label"],
                "departure_id": item["departure_id"],
                "arrival_id": item["arrival_id"],
                "outbound_date": flight_date.isoformat(),
            })
        else:
            print(
                f"Vol ignoré ({item['label']} le {flight_date.isoformat()}) : "
                f"en dehors de la fenêtre des 3 prochains mois ({today} -> {max_date})."
            )
    return valid_searches


def load_history():
    if os.path.exists(HISTORY_FILE):
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            try:
                return json.load(f)
            except json.JSONDecodeError:
                return []
    return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


def fetch_lowest_flight(api_key, search):
    params = {
        "engine": "google_flights",
        "departure_id": search["departure_id"],
        "arrival_id": search["arrival_id"],
        "outbound_date": search["outbound_date"],
        "type": "2",
        "currency": "EUR",
        "hl": "fr",
        "api_key": api_key,
    }
    response = requests.get("https://serpapi.com/search.json", params=params, timeout=30)
    response.raise_for_status()
    data = response.json()

    flights = data.get("best_flights", []) + data.get("other_flights", [])
    if not flights:
        return None

    cheapest = min(flights, key=lambda x: x.get("price", float("inf")))
    first_leg = cheapest.get("flights", [{}])[0]

    return {
        "price": cheapest.get("price"),
        "airline": first_leg.get("airline", "Inconnue"),
        "stops": max(0, len(cheapest.get("flights", [])) - 1),
        "duration_min": cheapest.get("total_duration"),
    }


def send_ntfy(topic, title, message):
    if not topic:
        return
    url = f"https://ntfy.sh/{topic.strip()}"
    requests.post(
        url,
        data=message.encode("utf-8"),
        headers={"Title": title.encode("utf-8"), "Priority": "high", "Tags": "airplane,chart_with_downwards_trend"},
        timeout=15,
    )


def send_email(sender, password, receiver, subject, body):
    if not (sender and password and receiver):
        return
    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = receiver

    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as server:
        server.login(sender.strip(), password.strip())
        server.sendmail(sender.strip(), [receiver.strip()], msg.as_string())


def main():
    api_key = os.environ.get("SERPAPI_KEY", "").strip()
    if not api_key:
        raise RuntimeError("Variable d'environnement SERPAPI_KEY manquante.")

    searches = build_searches()
    if not searches:
        print("Aucune date valide dans les 3 prochains mois. Aucun appel SerpApi effectué.")
        return

    ntfy_topic = os.environ.get("NTFY_TOPIC", "")
    email_sender = os.environ.get("EMAIL_SENDER", "")
    email_password = os.environ.get("EMAIL_PASSWORD", "")
    email_receiver = os.environ.get("EMAIL_RECEIVER", "")

    history = load_history()
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    alerts = []

    for search in searches:
        result = fetch_lowest_flight(api_key, search)
        if not result or result["price"] is None:
            print(f"Aucun vol trouvé pour {search['label']} ({search['outbound_date']}).")
            continue

        previous_entries = [
            item for item in history
            if item["label"] == search["label"] and item["outbound_date"] == search["outbound_date"]
        ]
        prev_price = previous_entries[-1]["price"] if previous_entries else None
        best_so_far = min((item["price"] for item in previous_entries), default=None)

        entry = {
            "timestamp": now_iso,
            "label": search["label"],
            "departure_id": search["departure_id"],
            "arrival_id": search["arrival_id"],
            "outbound_date": search["outbound_date"],
            "price": result["price"],
            "airline": result["airline"],
            "stops": result["stops"],
            "duration_min": result["duration_min"],
        }
        history.append(entry)

        if prev_price is None:
            alerts.append(
                f"Suivi initialisé : {search['label']} le {search['outbound_date']} à {result['price']} € "
                f"({result['airline']}, {result['stops']} escale(s))."
            )
        elif result["price"] < prev_price:
            diff = prev_price - result["price"]
            record_note = " (Nouveau record bas !)" if (best_so_far is None or result["price"] <= best_so_far) else ""
            alerts.append(
                f"Baisse de -{diff} € sur {search['label']} ({search['outbound_date']}) : "
                f"{result['price']} € au lieu de {prev_price} € ({result['airline']}){record_note}."
            )

    save_history(history)

    if alerts:
        summary = "\n".join(alerts)
        print("Alerte déclenchée :\n" + summary)
        send_ntfy(ntfy_topic, "Alerte Prix Vols Paris-Rabat", summary)
        send_email(email_sender, email_password, email_receiver, "Alerte Prix Vols Paris - Rabat", summary)
    else:
        print("Aucune baisse de prix détectée lors de ce relevé.")


if __name__ == "__main__":
    main()
