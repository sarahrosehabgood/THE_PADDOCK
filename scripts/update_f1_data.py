# ============================================================
# THE PADDOCK — AUTOMATED F1 CHAMPIONSHIP STANDINGS
# ============================================================

import os
import json
import html
import time
import requests

from pathlib import Path
from datetime import datetime, timedelta, timezone


# ------------------------------------------------------------
# 1. PROJECT SETTINGS
# ------------------------------------------------------------

PROJECT_ROOT = Path(__file__).resolve().parents[1]

DATA_DIR = PROJECT_ROOT / "data"
INCLUDES_DIR = PROJECT_ROOT / "includes"

CALENDAR_FILE = DATA_DIR / "f1-calendar.json"
STANDINGS_FILE = DATA_DIR / "f1-standings.json"

SEASON = int(os.getenv("F1_SEASON", datetime.now(timezone.utc).year))

FORCE_UPDATE = os.getenv("FORCE_UPDATE", "false").lower() == "true"

API_BASE = "https://api.jolpi.ca/ergast/f1"

HEADERS = {
    "User-Agent": "ThePaddock/1.0"
}

CALENDAR_REFRESH_DAYS = 30
POST_RACE_MONITORING_DAYS = 7


# ------------------------------------------------------------
# 2. GENERAL HELPERS
# ------------------------------------------------------------

def fetch_json(url):

    for attempt in range(3):

        response = requests.get(
            url,
            headers=HEADERS,
            timeout=30
        )

        if response.status_code == 429:
            retry_after = int(
                response.headers.get("Retry-After", 10)
            )
            time.sleep(retry_after)
            continue

        if response.status_code >= 500:
            time.sleep(5 * (attempt + 1))
            continue

        response.raise_for_status()
        return response.json()

    raise RuntimeError(f"Unable to retrieve: {url}")


def write_json_if_changed(path, data):

    content = json.dumps(
        data,
        indent=2,
        ensure_ascii=False
    ) + "\n"

    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")

    return True


def parse_datetime(date_value, time_value=None):

    if not date_value:
        return None

    time_value = time_value or "12:00:00Z"

    value = f"{date_value}T{time_value}"

    if value.endswith("Z"):
        value = value[:-1] + "+00:00"

    return datetime.fromisoformat(value).astimezone(timezone.utc)


# ------------------------------------------------------------
# 3. RETRIEVE AND CACHE THE RACE CALENDAR
# ------------------------------------------------------------

def refresh_calendar_if_needed():

    if CALENDAR_FILE.exists():

        calendar = json.loads(
            CALENDAR_FILE.read_text(encoding="utf-8")
        )

        last_refresh = datetime.fromisoformat(
            calendar["fetched_at"]
        )

        age = datetime.now(timezone.utc) - last_refresh

        if age < timedelta(days=CALENDAR_REFRESH_DAYS):
            return calendar, False

    print("Refreshing the F1 race calendar.")

    url = f"{API_BASE}/{SEASON}.json?limit=100"

    response = fetch_json(url)

    races = (
        response
        .get("MRData", {})
        .get("RaceTable", {})
        .get("Races", [])
    )

    if not races:
        raise RuntimeError("The API returned no race calendar.")

    calendar = {
        "season": SEASON,
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        "races": races
    }

    changed = write_json_if_changed(
        CALENDAR_FILE,
        calendar
    )

    return calendar, changed


# ------------------------------------------------------------
# 4. IDENTIFY THE CURRENT RACE-MONITORING WINDOW
# ------------------------------------------------------------

def get_first_session(race):

    session_fields = [
        "FirstPractice",
        "SecondPractice",
        "ThirdPractice",
        "SprintQualifying",
        "Sprint",
        "Qualifying"
    ]

    session_dates = []

    for field in session_fields:

        session = race.get(field)

        if isinstance(session, dict):

            session_date = parse_datetime(
                session.get("date"),
                session.get("time")
            )

            if session_date:
                session_dates.append(session_date)

    if session_dates:
        return min(session_dates)

    # Fallback if the API does not provide session dates.

    race_datetime = parse_datetime(
        race.get("date"),
        race.get("time")
    )

    if race_datetime:
        return race_datetime - timedelta(days=2)

    return None


def find_active_race(calendar):

    now = datetime.now(timezone.utc)

    active_races = []

    for race in calendar["races"]:

        race_datetime = parse_datetime(
            race.get("date"),
            race.get("time")
        )

        first_session = get_first_session(race)

        if not race_datetime or not first_session:
            continue

        monitoring_start = (
            first_session - timedelta(hours=12)
        )

        monitoring_end = (
            race_datetime +
            timedelta(days=POST_RACE_MONITORING_DAYS)
        )

        if monitoring_start <= now <= monitoring_end:
            active_races.append(race)

    if not active_races:
        return None

    return max(
        active_races,
        key=lambda race: int(race["round"])
    )


# ------------------------------------------------------------
# 5. CHECK WHETHER THE GRAND PRIX HAS BEEN COMPLETED
# ------------------------------------------------------------

def grand_prix_results_available(round_number):

    url = (
        f"{API_BASE}/{SEASON}/"
        f"{round_number}/results.json?limit=100"
    )

    response = fetch_json(url)

    races = (
        response
        .get("MRData", {})
        .get("RaceTable", {})
        .get("Races", [])
    )

    if not races:
        return False

    returned_race = races[0]

    if str(returned_race.get("round")) != str(round_number):
        return False

    return bool(returned_race.get("Results", []))


# ------------------------------------------------------------
# 6. RETRIEVE CHAMPIONSHIP STANDINGS
# ------------------------------------------------------------

def get_standings(endpoint, round_number=None):

    if round_number is None:

        url = (
            f"{API_BASE}/{SEASON}/"
            f"{endpoint}.json?limit=100"
        )

    else:

        url = (
            f"{API_BASE}/{SEASON}/{round_number}/"
            f"{endpoint}.json?limit=100"
        )

    response = fetch_json(url)

    mr_data = response.get("MRData", {})

    standings_lists = (
        mr_data
        .get("StandingsTable", {})
        .get("StandingsLists", [])
    )

    if not standings_lists:
        return None

    standings = standings_lists[0]

    if round_number is not None:

        if str(standings.get("round")) != str(round_number):
            return None

    return standings


# ------------------------------------------------------------
# 7. PREPARE THE STANDINGS DATA
# ------------------------------------------------------------

def prepare_standings(race, driver_data, constructor_data):

    drivers = []

    for entry in driver_data.get("DriverStandings", []):

        driver = entry.get("Driver", {})
        constructors = entry.get("Constructors", [])

        constructor_name = (
            constructors[0].get("name", "Unknown")
            if constructors else "Unknown"
        )

        drivers.append({
            "position": entry.get("position"),
            "driver": (
                f"{driver.get('givenName', '')} "
                f"{driver.get('familyName', '')}"
            ).strip(),
            "constructor": constructor_name,
            "points": entry.get("points", "0"),
            "wins": entry.get("wins", "0")
        })

    constructors = []

    for entry in constructor_data.get(
        "ConstructorStandings", []
    ):

        constructor = entry.get("Constructor", {})

        constructors.append({
            "position": entry.get("position"),
            "constructor": constructor.get("name", "Unknown"),
            "points": entry.get("points", "0"),
            "wins": entry.get("wins", "0")
        })

    return {
        "season": SEASON,
        "round": driver_data.get("round"),
        "race_name": race,
        "drivers": drivers,
        "constructors": constructors
    }


# ------------------------------------------------------------
# 8. GENERATE THE QUARTO TABLE FRAGMENTS
# ------------------------------------------------------------

def format_number(value):

    try:
        number = float(value)

        if number.is_integer():
            return str(int(number))

        return str(number)

    except (ValueError, TypeError):
        return str(value)


def safe_text(value):

    return html.escape(str(value)).replace("|", "&#124;")


def generate_driver_table(standings):

    lines = [
        "::: {.drivers-standings}",
        "",
        "| POS. | DRIVER | POINTS | WINS |",
        "|:---:|:---|---:|---:|"
    ]

    for entry in standings["drivers"]:

        position = int(entry["position"])

        if position == 1:
            position_text = (
                '<span class="position-leader">01</span>'
            )
        else:
            position_text = f"{position:02d}"

        driver = safe_text(entry["driver"])
        constructor = safe_text(entry["constructor"])

        lines.append(
            f"| {position_text} "
            f"| **{driver}**<br>"
            f'<span class="constructor-name">{constructor}</span> '
            f"| **{format_number(entry['points'])}** "
            f"| {format_number(entry['wins'])} |"
        )

    lines.extend(["", ":::"])

    return "\n".join(lines) + "\n"


def generate_constructor_table(standings):

    lines = [
        "::: {.constructors-standings}",
        "",
        "| POS. | CONSTRUCTOR | POINTS | WINS |",
        "|:---:|:---|---:|---:|"
    ]

    for entry in standings["constructors"]:

        position = int(entry["position"])

        if position == 1:
            position_text = (
                '<span class="position-leader">01</span>'
            )
        else:
            position_text = f"{position:02d}"

        constructor = safe_text(entry["constructor"])

        lines.append(
            f"| {position_text} "
            f"| **{constructor}** "
            f"| **{format_number(entry['points'])}** "
            f"| {format_number(entry['wins'])} |"
        )

    lines.extend(["", ":::"])

    return "\n".join(lines) + "\n"


def generate_includes(standings):

    INCLUDES_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    updated = datetime.fromisoformat(
        standings["updated_at"]
    )

    updated_text = updated.strftime(
        "%d %B %Y at %H:%M UTC"
    )

    metadata = (
        f"*Standings after Round {standings['round']} "
        f"— {standings['race_name']} · "
        f"Data last updated {updated_text}.*\n"
    )

    write_text_if_changed(
        INCLUDES_DIR / "standings-meta.qmd",
        metadata
    )

    write_text_if_changed(
        INCLUDES_DIR / "driver-standings.qmd",
        generate_driver_table(standings)
    )

    write_text_if_changed(
        INCLUDES_DIR / "constructor-standings.qmd",
        generate_constructor_table(standings)
    )


def write_text_if_changed(path, content):

    if path.exists() and path.read_text(encoding="utf-8") == content:
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")

    return True


# ------------------------------------------------------------
# 9. MAIN UPDATE PROCESS
# ------------------------------------------------------------

def main():

    DATA_DIR.mkdir(parents=True, exist_ok=True)

    calendar, calendar_changed = refresh_calendar_if_needed()

    active_race = find_active_race(calendar)

    new_standings = None

    if FORCE_UPDATE:

        print("Manual refresh requested.")

        driver_data = get_standings("driverstandings")
        constructor_data = get_standings("constructorstandings")

        if driver_data and constructor_data:

            latest_round = str(driver_data.get("round", ""))
            constructor_round = str(constructor_data.get("round", ""))

            if not latest_round or latest_round != constructor_round:
                raise RuntimeError(
                  "Driver and constructor standings do not match."
                )

            latest_race = next(
                (
                    race for race in calendar["races"]
                    if str(race.get("round")) == latest_round
                ),
                None
            )

            race_name = (
                latest_race.get("raceName", f"Round {latest_round}")
                if latest_race
                else f"Round {latest_round}"
            )

            new_standings = prepare_standings(
                race_name,
                driver_data,
                constructor_data
            )

    elif active_race:

        round_number = active_race["round"]

        print(
            f"Monitoring Round {round_number}: "
            f"{active_race['raceName']}"
        )

        if grand_prix_results_available(round_number):

            print("Grand Prix results are available.")

            driver_data = get_standings(
                "driverstandings",
                round_number
            )

            constructor_data = get_standings(
                "constructorstandings",
                round_number
            )

            if driver_data and constructor_data:

                new_standings = prepare_standings(
                    active_race["raceName"],
                    driver_data,
                    constructor_data
                )

            else:
                print("Championship standings are not published yet.")

        else:
            print("Waiting for the Grand Prix results.")
            print("Sprint results alone will not trigger an update.")

    else:

        print("No active race-monitoring window.")
        print("No standings API requests will be made.")

    standings_changed = False

    if new_standings:

        old_standings = {}

        if STANDINGS_FILE.exists():

            old_standings = json.loads(
                STANDINGS_FILE.read_text(encoding="utf-8")
            )

        comparison_fields = [
            "season",
            "round",
            "race_name",
            "drivers",
            "constructors"
        ]

        changed = any(
            old_standings.get(field) != new_standings.get(field)
            for field in comparison_fields
        )

        if changed:

            new_standings["updated_at"] = (
                datetime.now(timezone.utc).isoformat()
            )

            write_json_if_changed(
                STANDINGS_FILE,
                new_standings
            )

            generate_includes(new_standings)

            standings_changed = True

            print("Standings have changed and the tables were regenerated.")

        else:

            print("Standings are unchanged.")

    elif STANDINGS_FILE.exists():

        # Keep the previously published tables if the API
        # has not yet supplied new standings.

        existing = json.loads(
            STANDINGS_FILE.read_text(encoding="utf-8")
        )

        generate_includes(existing)

    else:

        print("No standings are available yet.")

    any_changes = calendar_changed or standings_changed

    github_output = os.getenv("GITHUB_OUTPUT")

    if github_output:

        with open(github_output, "a", encoding="utf-8") as output:
            output.write(
                f"changed={'true' if any_changes else 'false'}\n"
            )

    print("Update process complete.")


if __name__ == "__main__":
    main()
