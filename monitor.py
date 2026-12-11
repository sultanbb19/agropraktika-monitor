import os
import re
import json
import time
import base64
import requests

from bs4 import BeautifulSoup
from urllib.parse import urljoin, unquote

BASE_URL = "https://agropraktika.eu/vacancies"
CLOSED_TEXT = "Регистрация временно приостановлена"

ALLOWED_COUNTRIES = [
    "Germany",
    "Norway",
    "Sweden",
    "United Kingdom",
    "Northern Ireland",
]

MAX_PAGES = 6

BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GITHUB_TOKEN = os.environ["GITHUB_TOKEN"]
REPOSITORY = os.environ["GITHUB_REPOSITORY"]

API_URL = (
    f"https://api.github.com/repos/"
    f"{REPOSITORY}/contents/state.json"
)

session = requests.Session()
session.headers.update({
    "User-Agent": "Mozilla/5.0 Agropraktika-Monitor/1.0"
})


def get_page(url):
    response = session.get(url, timeout=30)
    response.raise_for_status()
    return BeautifulSoup(response.text, "html.parser")


def is_vacancy_href(href):
    decoded = unquote(href)
    path = decoded.split("?", 1)[0].rstrip("/")

    return bool(
        re.search(r"/vacancies/[^/]+:\d+$", path, re.IGNORECASE)
    )


def get_catalogue_vacancy_links(page):
    links = set()

    for a in page.find_all("a", href=True):
        href = a["href"]

        if is_vacancy_href(href):
            links.add(urljoin(BASE_URL, href))

    return links


def get_vacancy_links(page):
    links = set()

    for a in page.find_all("a", href=True):
        if not is_vacancy_href(a["href"]):
            continue

        node = a

        for _ in range(15):
            if node is None:
                break

            card_text = node.get_text(" ", strip=True)

            countries = [
                name for name in ALLOWED_COUNTRIES
                if re.search(
                    r"\(\s*" + re.escape(name) + r"\s*\)",
                    card_text,
                    re.IGNORECASE
                )
            ]

            candidates = []

            if node.name == "a":
                candidates.append(node)

            candidates.extend(node.find_all("a", href=True))

            card_links = {
                urljoin(BASE_URL, item["href"])
                for item in candidates
                if is_vacancy_href(item["href"])
            }

            if len(countries) == 1 and len(card_links) == 1:
                links.update(card_links)
                break

            if len(card_links) > 1:
                break

            node = node.parent

    return links


def get_all_vacancies():
    all_links = set()
    seen_catalogue_links = set()

    for page_number in range(1, MAX_PAGES + 1):

        if page_number == 1:
            url = BASE_URL
        else:
            url = f"{BASE_URL}?page={page_number}"

        print(f"Checking catalogue page {page_number}")

        try:
            page = get_page(url)

        except requests.exceptions.HTTPError as error:
            if page_number > 1 and error.response.status_code == 404:
                print("Page does not exist. Stopping.")
                break
            raise

        catalogue_links = get_catalogue_vacancy_links(page)

        new_catalogue_links = catalogue_links - seen_catalogue_links

        if not new_catalogue_links:
            print("No more vacancies. Stopping.")
            break

        seen_catalogue_links.update(catalogue_links)

        target_links = get_vacancy_links(page)

        all_links.update(target_links)

        print(
            f"Catalogue vacancies: {len(catalogue_links)}; "
            f"target-country vacancies: {len(target_links)}"
        )

        time.sleep(0.5)

    return sorted(all_links)


def inspect_vacancy(url):
    page = get_page(url)

    text = page.get_text("\n", strip=True)

    country = None

    location_pattern = re.compile(
        r"\(\s*(" +
        "|".join(map(re.escape, ALLOWED_COUNTRIES)) +
        r")\s*\)",
        re.IGNORECASE
    )

    for line in text.splitlines()[:50]:
        match = location_pattern.search(line)

        if match:
            country = next(
                name for name in ALLOWED_COUNTRIES
                if name.lower() == match.group(1).lower()
            )
            break

    if not country:
        print("Country not in allowed list. Skipping:", url)
        return None

    title_tag = page.find(["h1", "h2", "h3"])

    if not title_tag:
        raise ValueError("Vacancy title not found")

    title = title_tag.get_text(" ", strip=True)

    is_open = CLOSED_TEXT not in text

    return {
        "title": title,
        "country": country,
        "url": url,
        "open": is_open,
    }


def load_state():
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }

    response = requests.get(
        API_URL,
        headers=headers,
        timeout=30
    )

    if response.status_code == 404:
        return {}, None

    response.raise_for_status()

    data = response.json()

    content = base64.b64decode(
        data["content"]
    ).decode("utf-8")

    return json.loads(content), data["sha"]


def save_state(state, sha):
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
    }

    content = base64.b64encode(
        json.dumps(
            state,
            ensure_ascii=False,
            indent=2
        ).encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update vacancy monitoring state",
        "content": content,
    }

    if sha:
        payload["sha"] = sha

    response = requests.put(
        API_URL,
        headers=headers,
        json=payload,
        timeout=30
    )

    response.raise_for_status()


def send_telegram(vacancy, event):
    if event == "new":
        event_text = "🆕 <b>Появилась новая вакансия!</b>"
        status_text = (
            "🟢 Регистрация уже доступна!"
            if vacancy["open"]
            else "🔴 Регистрация пока закрыта."
        )

    elif event == "opened":
        event_text = "🟢 <b>Регистрация открылась!</b>"
        status_text = ""

    else:
        event_text = "🔴 <b>Регистрация закрылась!</b>"
        status_text = ""

    message = (
        "🔔 <b>AGROPRAKTIKA</b>\n\n"
        f"{event_text}\n\n"
        f"🌍 Страна: {vacancy['country']}\n"
        f"💼 Вакансия: {vacancy['title']}\n\n"
        f"{status_text}\n\n"
        f"🔗 <a href=\"{vacancy['url']}\">Открыть вакансию</a>"
    )

    response = requests.post(
        f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        json={
            "chat_id": CHAT_ID,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30
    )

    response.raise_for_status()


def main():
    print("Starting Agropraktika monitor")

    old_state, sha = load_state()
    links = get_all_vacancies()

    print(f"Found {len(links)} vacancy links")

    new_state = old_state.copy()
    notifications = []

    for url in links:
        try:
            vacancy = inspect_vacancy(url)

            if vacancy is None:
                continue

            was_open = old_state.get(url)
            is_open = vacancy["open"]

            new_state[url] = is_open

            if url not in old_state:
                notifications.append((vacancy, "new"))

            elif was_open is False and is_open is True:
                notifications.append((vacancy, "opened"))

            elif was_open is True and is_open is False:
                notifications.append((vacancy, "closed"))

            print(
                vacancy["country"],
                vacancy["title"],
                "OPEN" if is_open else "CLOSED"
            )

            time.sleep(0.5)

        except Exception as error:
            print(f"Error: {url}: {error}")
            continue

    for vacancy, event in notifications:
        send_telegram(vacancy, event)
        print("Notification sent:", event, vacancy["title"])

    if new_state != old_state:
        save_state(new_state, sha)
        print("State saved.")
    else:
        print("No state changes.")

    print("Monitoring completed successfully")


if __name__ == "__main__":
    main()


def main():
    print("Starting Agropraktika monitor")

    old_state, sha = load_state()
    links = get_all_vacancies()

    print(f"Found {len(links)} vacancy links")

    new_state = old_state.copy()
    notifications = []

    for url in links:
        try:
            vacancy = inspect_vacancy(url)

            if vacancy is None:
                continue

            new_state[url] = vacancy["open"]

            was_open = old_state.get(url)

            if vacancy["open"] and was_open is not True:
                notifications.append(vacancy)

            print(
                vacancy["country"],
                vacancy["title"],
                "OPEN" if vacancy["open"] else "CLOSED"
            )

            time.sleep(0.5)

        except Exception as error:
            print(f"Error: {url}: {error}")
            continue

    for vacancy in notifications:
        send_telegram(vacancy)
        print("Notification sent:", vacancy["title"])

    if new_state != old_state:
        save_state(new_state, sha)
        print("State saved.")
    else:
        print("No state changes.")

    print("Monitoring completed successfully")


if __name__ == "__main__":
    main()
