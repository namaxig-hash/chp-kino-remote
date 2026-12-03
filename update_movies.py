# tool/update_movies.py
#
# Управление удалёнными фильмами:
#  - поиск новых релизов в TMDB
#  - ручное добавление по TMDB ID
#  - автокоммит remote_movies.json в GitHub
#
# Использование:
#   python update_movies.py --fetch-new
#   python update_movies.py --fetch-new --days 14 --upload
#   python update_movies.py --add 12345 --upload
#   python update_movies.py --list
#
# Требования: pip install requests
#
# Настройка ниже: TMDB_API_KEY, GITHUB_TOKEN, GITHUB_REPO.

import argparse
import base64
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
import os
PROXIES = None
PROXIES = {
    "http":  "socks5://127.0.0.1:10808",
    "https": "socks5://127.0.0.1:10808",
}
import requests

# ─── НАСТРОЙКИ ────────────────────────────────────────────
import os
TMDB_API_KEY = os.environ.get("238f73ac723fad66108b7d4d400066ce", "")
GITHUB_REPO = "namaxig-hash/chp-kino-remote"     # owner/repo
GITHUB_BRANCH = "main"
GITHUB_FILE_PATH = "remote_movies.json"

REMOTE_JSON_PATH = Path("remote_movies.json")
LOCAL_DB_PATH = Path("../assets/movies.db")

# Критерии «интересного» нового фильма
MIN_RATING = 6.5
MIN_VOTES = 100

TMDB_BASE = "https://api.themoviedb.org/3"


# ─── TMDB ─────────────────────────────────────────────────
def fetch_tmdb_movie(tmdb_id: int) -> dict | None:
    url = f"{TMDB_BASE}/movie/{tmdb_id}"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "ru-RU",
        "append_to_response": "credits,external_ids",
    }
    try:
        r = requests.get(url, params=params, timeout=15, proxies=PROXIES)
    except Exception as e:
        print(f"  [!] сеть: {e}")
        return None
    if r.status_code != 200:
        print(f"  [!] TMDB {r.status_code} id={tmdb_id}")
        return None
    return _normalize_tmdb(r.json())


def fetch_new_releases(days: int = 7) -> list[dict]:
    date_to = datetime.now().date()
    date_from = date_to - timedelta(days=days)
    url = f"{TMDB_BASE}/discover/movie"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "ru-RU",
        "sort_by": "popularity.desc",
        "primary_release_date.gte": date_from.isoformat(),
        "primary_release_date.lte": date_to.isoformat(),
        "vote_count.gte": MIN_VOTES,
        "vote_average.gte": MIN_RATING,
    }
    result = []
    page = 1
    while page <= 5:
        params["page"] = page
        r = requests.get(url, params=params, timeout=15,proxies=PROXIES)
        if r.status_code != 200:
            break
        data = r.json()
        for item in data.get("results", []):
            full = fetch_tmdb_movie(item["id"])
            if full:
                result.append(full)
                print(f"  [+] {full['title_ru'] or full['title']} "
                      f"({full['year']}) ★ {full['rating']}")
        if page >= data.get("total_pages", 1):
            break
        page += 1
    return result


def _normalize_tmdb(d: dict) -> dict:
    genres = ", ".join(g.get("name", "") for g in d.get("genres", []))
    crew = d.get("credits", {}).get("crew", [])
    director = ", ".join(c["name"] for c in crew if c.get("job") == "Director")
    cast_list = d.get("credits", {}).get("cast", [])
    cast = ", ".join(c["name"] for c in cast_list[:10])
    countries = ", ".join(c.get("name", "")
                          for c in d.get("production_countries", []))

    g = genres.lower()
    mood = ""
    if any(x in g for x in ("комедия", "comedy")):
        mood = "fun"
    elif any(x in g for x in ("ужасы", "horror", "триллер")):
        mood = "scare"
    elif any(x in g for x in ("боевик", "action", "приключения")):
        mood = "thrill"
    elif any(x in g for x in ("драма", "drama", "истори")):
        mood = "think"

    watch_with = ""
    if any(x in g for x in ("семейный", "мультфильм", "family", "animation")):
        watch_with = "kids"
    elif "романтика" in g or "romance" in g:
        watch_with = "date"
    elif any(x in g for x in ("комедия", "приключения")):
        watch_with = "friends"

    release_date = d.get("release_date") or ""
    year = int(release_date[:4]) if len(release_date) >= 4 else 0

    poster_path = d.get("poster_path") or ""
    poster_url = (f"https://image.tmdb.org/t/p/w500{poster_path}"
                  if poster_path else "")

    return {
        "tmdb_id": d.get("id"),
        "imdb_id": (d.get("external_ids") or {}).get("imdb_id") or "",
        "title": d.get("original_title") or d.get("title") or "",
        "title_ru": d.get("title") or "",
        "year": year,
        "rating": round(float(d.get("vote_average", 0)), 1),
        "votes": int(d.get("vote_count", 0)),
        "genres": genres,
        "poster_url": poster_url,
        "description": d.get("overview") or "",
        "description_ru": d.get("overview") or "",
        "director": director,
        "cast_list": cast,
        "country": countries,
        "mood": mood,
        "watch_with": watch_with,
        "is_series": 0,
        "franchise": "",
        "franchise_name": "",
        "trailer_url": "",
        "is_new_year": 0,
        "source": "remote_tmdb",
    }


# ─── Дедупликация с основной БД ───────────────────────────
def is_in_main_db(tmdb_id: int) -> bool:
    if not LOCAL_DB_PATH.exists():
        return False
    try:
        conn = sqlite3.connect(str(LOCAL_DB_PATH))
        cur = conn.cursor()
        cur.execute("SELECT 1 FROM movies WHERE tmdb_id = ? LIMIT 1",
                    (tmdb_id,))
        found = cur.fetchone() is not None
        conn.close()
        return found
    except Exception as e:
        print(f"  [!] БД: {e}")
        return False


# ─── JSON ─────────────────────────────────────────────────
def load_remote() -> list[dict]:
    if not REMOTE_JSON_PATH.exists():
        return []
    try:
        return json.loads(REMOTE_JSON_PATH.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[!] JSON: {e}")
        return []


def save_remote(movies: list[dict]) -> None:
    REMOTE_JSON_PATH.write_text(
        json.dumps(movies, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[✓] Сохранено {len(movies)} фильмов "
          f"({REMOTE_JSON_PATH.stat().st_size / 1024:.1f} KB)")


def merge_movies(existing: list[dict], new: list[dict]) -> list[dict]:
    by_id = {m["tmdb_id"]: m for m in existing if m.get("tmdb_id")}
    for movie in new:
        tid = movie.get("tmdb_id")
        if tid:
            by_id[tid] = movie
    return list(by_id.values())


# ─── CLI ──────────────────────────────────────────────────
def main():
    p = argparse.ArgumentParser()
    p.add_argument("--fetch-new", action="store_true")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--add", type=int, metavar="TMDB_ID")
    p.add_argument("--list", action="store_true")
    p.add_argument("--upload", action="store_true")
    p.add_argument("--upload-ci", action="store_true",
               help="Запуск в GitHub Actions")
    args = p.parse_args()

    existing = load_remote()
    print(f"[i] В текущем JSON: {len(existing)} фильмов")

    if args.list:
        for m in existing:
            print(f"  {m.get('tmdb_id')}: {m.get('title_ru') or m.get('title')} "
                  f"({m.get('year')}) ★{m.get('rating')}")
        return

    new_movies = []

    if args.fetch_new:
        print(f"[→] Ищу новые за {args.days} дней...")
        for c in fetch_new_releases(args.days):
            tid = c.get("tmdb_id")
            if not tid:
                continue
            if is_in_main_db(tid):
                print(f"  [skip] уже в main: {c['title_ru'] or c['title']}")
                continue
            new_movies.append(c)

    if args.add:
        print(f"[→] Тяну фильм TMDB ID {args.add}...")
        movie = fetch_tmdb_movie(args.add)
        if movie:
            if is_in_main_db(args.add):
                print(f"  [warn] Есть в main — перезапишу в remote")
            new_movies.append(movie)

    if new_movies:
        merged = merge_movies(existing, new_movies)
        save_remote(merged)
    elif not args.upload and not (args.fetch_new or args.add):
        print("[i] Ничего не делать. Используй --fetch-new, --add, --upload")

    if args.upload and not args.upload_ci:
        upload_to_github()


if __name__ == "__main__":
    main()