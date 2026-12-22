#!/usr/bin/env python3
"""
Merged AU + NZ Indian Cinema Box Office & Advance Booking Scraper (v2).

Chains — LIVE 6/6 (Movies + Shows + Seats + Sold + Real Ticket Prices + Gross):
  H - Hoyts AU & NZ          (cinemaapi + seat-map + REAL per-area ticket prices via /ticket/{cinemaId}/{sessionId}/)
  S - Showbiz Cinemas AU     (Indy Systems GraphQL, single-call ticketsSold + seatsRemaining + real priceCard)
  D - Dendy Cinemas AU       (Indy Systems GraphQL, single-call ticketsSold + seatsRemaining + real priceCard)
  L - Limelight Cinemas AU   (Vista Browsing HTML + book.limelightcinemas.com.au Inertia + /api/seat-plan + /api/ticket-types)

Chains — WORKING ON GITHUB ACTIONS (exact event-new-working.py method):
  E - Event Cinemas AU & NZ  (cloudscraper stealth + brotli check + consistent headers + proxy rotation + repeated cinemaIds + SeatsAvailable fallback)

Chains — PARTIAL / PROXY-READY (AU geo-fence or Cloudflare WAF; hooks ready for residential AU proxies):
  P - Palace Cinemas AU      (Workers API + Next.js __NEXT_DATA__ sessions work anywhere; buy.palacecinemas.com.au/api/* requires AU proxy)
  V - Village Cinemas AU     (Cloudflare 403 block on plain HTTP & headless Chromium; optional curl_cffi + VILLAGE_PROXIES hook)
  R - Reading Cinemas AU/NZ  (S3 SPA HTML fallback + api.readingcinemas.com.au SSL alert 40; optional READING_PROXIES hook)

Compact day-wise JSON output (backward-compatible schema):
    australia boxoffice/YYYY/MM-DD.json
    australia advance/YYYY/MM-DD.json
    newzealand boxoffice/YYYY/MM-DD.json
    newzealand advance/YYYY/MM-DD.json

Record format (array of values, no keys):
    [movie, id, time, gross, seats, sold, source]
    source: "H" | "E" | "S" | "D" | "L" | "P" | "V" | "R"
"""

import ast
import html as htmllib
import json
import os
import random
import re
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Set, Tuple

try:
    from zoneinfo import ZoneInfo
except ImportError:
    ZoneInfo = None  # type: ignore

import requests
import cloudscraper

try:
    from curl_cffi import requests as cffi_requests  # Optional Chrome TLS impersonation
except ImportError:
    cffi_requests = None  # type: ignore


# ------------------------------------------------------------------
# 1. Country & chain configuration
# ------------------------------------------------------------------
COUNTRIES: Dict[str, Dict] = {
    "AU": {
        "label": "Australia",
        "dir": "australia",
        "tz": "Australia/Sydney",
        "hoyts_cinema": "https://apim-aea.hoyts.com.au/cinemaapi-au-live/api",
        "hoyts_ticket": "https://apim-aea.hoyts.com.au/ticketing-au-live/api/v1",
        "hoyts_host": "www.hoyts.com.au",
        "event_base": "https://www.eventcinemas.com.au",
        "event_host": "www.eventcinemas.com.au",
    },
    "NZ": {
        "label": "New Zealand",
        "dir": "newzealand",
        "tz": "Pacific/Auckland",
        "hoyts_cinema": "https://apim-aea.hoyts.co.nz/cinemaapi-nz-live/api",
        "hoyts_ticket": "https://apim-aea.hoyts.co.nz/ticketing-nz-live/api/v1",
        "hoyts_host": "www.hoyts.co.nz",
        "event_base": "https://www.eventcinemas.co.nz",
        "event_host": "www.eventcinemas.co.nz",
    },
}

INDY_CHAINS: Dict[str, Dict] = {
    "S": {
        "label": "Showbiz Cinemas",
        "country": "AU",
        "graphql_url": "https://api-au.indy.systems/graphql",
        "sites": [
            ("2", "29", "Ballarat Cinemas"),
            ("2", "2", "Swan Hill"),
            ("2", "44", "Waverley"),
        ],
        "env_flag": "ENABLE_SHOWBIZ",
    },
    "D": {
        "label": "Dendy Cinemas",
        "country": "AU",
        "graphql_url": "https://api-au.indy.systems/graphql",
        "sites": [
            ("15", "36", "Dendy Newtown"),
            ("15", "34", "Dendy Canberra"),
            ("15", "37", "Dendy Southport"),
            ("15", "38", "Dendy Portside"),
            ("15", "39", "Dendy Coorparoo"),
            ("15", "45", "Dendy Powerhouse"),
        ],
        "env_flag": "ENABLE_DENDY",
    },
    "M": {
        "label": "Metro Cinemas",
        "country": "AU",
        "graphql_url": "https://api-au.indy.systems/graphql",
        "sites": [
            ("19", "46", "Metro Bathurst"),
            ("19", "47", "Metro Lake Haven"),
            ("19", "48", "Metro Burnie"),
        ],
        "env_flag": "ENABLE_METRO",
    },
    "J": {
        "label": "Majestic / Regional Cinemas",
        "country": "AU",
        "graphql_url": "https://api-au.indy.systems/graphql",
        "sites": [
            ("3", "5", "Wynnum"),
            ("3", "6", "Port Macquarie"),
            ("3", "13", "Singleton"),
            ("3", "14", "Riverside Movies"),
            ("3", "15", "Nambucca"),
            ("3", "16", "Sawtell"),
            ("3", "18", "Nambour"),
            ("3", "33", "Nelson Bay"),
            ("3", "62", "Belgrave Armidale"),
            ("3", "90", "Lake Haven Cinemas"),
        ],
        "env_flag": "ENABLE_MAJESTIC",
    },
    "U": {
        "label": "AU Indy Independents",
        "country": "AU",
        "graphql_url": "https://api-au.indy.systems/graphql",
        "sites": [
            ("21", "58", "Bayside Cinemas"),
            ("25", "67", "Lismore Cinema"),
            ("13", "31", "Scotty's Raymond Terrace"),
            ("4", "7", "Dumaresq St Cinema"),
            ("12", "26", "Ace Midland Gate"),
            ("12", "27", "Ace Rockingham"),
        ],
        "env_flag": "ENABLE_AU_INDY",
    },
    "C": {
        "label": "Cineverse Cinemas",
        "country": "NZ",
        "graphql_url": "https://api-nz.indy.systems/graphql",
        "sites": [
            ("36", "41", "Cineverse Hastings"),
        ],
        "env_flag": "ENABLE_CINEVERSE_NZ",
    },
    "T": {
        "label": "State Cinemas",
        "country": "NZ",
        "graphql_url": "https://api-nz.indy.systems/graphql",
        "sites": [
            ("31", "30", "State Cinemas Nelson"),
            ("31", "32", "Suter Theatre"),
        ],
        "env_flag": "ENABLE_STATE_NZ",
    },
    "Z": {
        "label": "NZ Indy Independents",
        "country": "NZ",
        "graphql_url": "https://api-nz.indy.systems/graphql",
        "sites": [
            ("24", "23", "Cinema 3 Pukekohe"),
            ("34", "34", "Riviera Balclutha"),
            ("34", "37", "Riviera Oamaru"),
            ("37", "43", "Tivoli Cinema"),
            ("35", "36", "WhakaMax Movies"),
            ("30", "29", "Empire Cinema"),
            ("28", "27", "Matakana Cinemas"),
            ("32", "31", "The Screening Room"),
            ("29", "28", "Tivoli Cambridge"),
        ],
        "env_flag": "ENABLE_NZ_INDY",
    },
}

PALACE_LOCALITIES = [
    "melbourne",
    "sydney",
    "brisbane",
    "perth",
    "canberra",
    "byronBay",
    "ballarat",
]

# ------------------------------------------------------------------
# 2. Global settings
# ------------------------------------------------------------------
KEYWORDS = {"hindi", "tamil", "telugu", "kannada", "malayalam", "punjabi", "bengali", "marathi", "gujarati"}
INDIAN_LANG_CODES = {"hi", "ta", "te", "kn", "ml", "pa", "bn", "mr", "gu"}
CINE_INDIA_ATTR = "cine india"

# Known current Indian releases whose titles may omit a language tag on some chains
INDIAN_TITLE_HINTS = {
    "drishyam: the conclusion",
    "athimanoharam",
    "king",
    "dada",
    "mayan chapter 1 - beyond the shadows",
    "ramayana - rise of a legend",
}

MAX_WORKERS_HOYTS = int(os.environ.get("MAX_WORKERS_HOYTS", "8"))
MAX_WORKERS_EVENT = int(os.environ.get("MAX_WORKERS_EVENT", "6"))
MAX_WORKERS_LIMELIGHT = int(os.environ.get("MAX_WORKERS_LIMELIGHT", "6"))
TIMEOUT_HOYTS = 30
TIMEOUT_EVENT = 40
RETRY_ATTEMPTS = 3
RETRY_BACKOFF = 3.0
EVENT_DAY_WINDOW = int(os.environ.get("EVENT_DAY_WINDOW", "3"))
INDY_DAY_WINDOW = int(os.environ.get("INDY_DAY_WINDOW", "7"))
EVENT_CINEMA_CHUNK = int(os.environ.get("EVENT_CINEMA_CHUNK", "0"))

# Fallback ATP (AUD / NZD) only used when a session omits live ticket pricing (e.g., sold-out 410)
ATP = float(os.environ.get("DEFAULT_ATP", "24.0"))

IDX_MOVIE, IDX_ID, IDX_TIME, IDX_GROSS, IDX_SEATS, IDX_SOLD, IDX_SRC = range(7)


def get_tz(country_key: str):
    name = COUNTRIES[country_key]["tz"]
    if ZoneInfo is not None:
        try:
            return ZoneInfo(name)
        except Exception:
            pass
    offsets = {"AU": 11, "NZ": 13}
    return timezone(timedelta(hours=offsets.get(country_key, 0)))


def log(msg: str, level: str = "INFO"):
    ts = datetime.now(timezone.utc).strftime("%H:%M:%S")
    tag = {
        "INFO": "INFO ",
        "OK": "OK   ",
        "WARN": "WARN ",
        "ERR": "ERROR",
        "STEP": "STEP ",
        "NET": "NET  ",
        "DATA": "DATA ",
    }.get(level, "     ")
    print(f"[{ts}] {tag} {msg}", flush=True)


def normalize_title(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def title_matches_indian(name: str) -> bool:
    norm = normalize_title(name)
    if any(kw in norm for kw in KEYWORDS):
        return True
    # Match exact title hints (avoid false positives like "The Comeback King")
    stripped = re.sub(r"\s*\([^)]*\)\s*$", "", norm).strip()
    return norm in INDIAN_TITLE_HINTS or stripped in INDIAN_TITLE_HINTS


# ------------------------------------------------------------------
# 3. Shared UA / header builders
# ------------------------------------------------------------------
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:133.0) "
    "Gecko/20100101 Firefox/133.0",
]

ACCEPT_LANGUAGES = ["en-AU,en;q=0.9", "en-US,en;q=0.9", "en-GB,en;q=0.9"]


def build_cors_headers(host: str) -> Dict[str, str]:
    ua = random.choice(USER_AGENTS)
    platform = "Windows"
    if "Macintosh" in ua:
        platform = "macOS"
    elif "Linux" in ua:
        platform = "Linux"

    sec_ch_ua = '"Chromium";v="133", "Google Chrome";v="133", "Not-A.Brand";v="24"'
    m = re.search(r"Firefox/(\d+)", ua)
    if m:
        sec_ch_ua = f'"Firefox";v="{m.group(1)}", "Gecko";v="{m.group(1)}"'

    return {
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": random.choice(ACCEPT_LANGUAGES),
        "Cache-Control": "no-cache",
        "Origin": f"https://{host}",
        "Pragma": "no-cache",
        "Referer": f"https://{host}/",
        "Sec-CH-UA": sec_ch_ua,
        "Sec-CH-UA-Mobile": "?0",
        "Sec-CH-UA-Platform": f'"{platform}"',
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-site",
        "User-Agent": ua,
    }


# ------------------------------------------------------------------
# 4. Country-aware proxy rotation with banning & self-IP fallback
# ------------------------------------------------------------------
class ProxyPool:
    def __init__(self, proxies: List[str], ban_seconds: int = 300):
        self.proxies = proxies
        self.ban_seconds = ban_seconds
        self._bad: Dict[str, float] = {}
        self._idx = 0
        self._lock = threading.Lock()

    def next_proxy(self) -> Optional[Dict[str, str]]:
        now = time.time()
        with self._lock:
            alive = [p for p in self.proxies if self._bad.get(p, 0) < now]
            if not alive:
                return None
            p = alive[self._idx % len(alive)]
            self._idx += 1
        return {"http": p, "https": p}

    def mark_bad(self, proxy_url: str, label: str):
        with self._lock:
            self._bad[proxy_url] = time.time() + self.ban_seconds
        log(f"{label}: proxy banned {self.ban_seconds}s -> {proxy_url}", "WARN")


def env_pool(*env_names: str) -> ProxyPool:
    for name in env_names:
        raw = os.environ.get(name, "").strip()
        if raw:
            return ProxyPool([p.strip() for p in raw.split(",") if p.strip()])
    return ProxyPool([])


def make_hoyts_pool(country_key: str) -> ProxyPool:
    if country_key == "AU":
        return env_pool("HOYTS_PROXY")
    return env_pool("HOYTS_NZ_PROXY", "HOYTS_PROXY")


def make_event_pool(country_key: str) -> ProxyPool:
    if country_key == "AU":
        return env_pool("EVENT_PROXIES")
    return env_pool("EVENT_NZ_PROXIES", "EVENT_PROXIES")


def safe_json(resp, label: str):
    try:
        return resp.json()
    except Exception as e:
        ctype = resp.headers.get("Content-Type", "unknown")
        cenc = resp.headers.get("Content-Encoding", "none")
        preview = (resp.text or "")[:600].replace("\n", " ")
        log(
            f"{label}: non-JSON response (status={resp.status_code}, ct={ctype}, ce={cenc})",
            "ERR",
        )
        log(f"body[:600]={preview!r}", "ERR")
        raise e


# ==================================================================
#  HOYTS (AU + NZ) — NOW WITH REAL PER-AREA TICKET PRICING!
# ==================================================================
def hoyts_request(url: str, country_key: str, pool: ProxyPool) -> Dict:
    host = COUNTRIES[country_key]["hoyts_host"]
    last_exc: Optional[Exception] = None

    for attempt in range(RETRY_ATTEMPTS):
        proxy = pool.next_proxy()
        proxy_url = proxy["http"] if proxy else None
        via = proxy_url or "self-IP"
        try:
            r = requests.get(
                url,
                headers=build_cors_headers(host),
                proxies=proxy,
                timeout=TIMEOUT_HOYTS,
            )
            r.raise_for_status()
            return safe_json(r, f"HOYTS[{country_key}]")
        except Exception as e:
            last_exc = e
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            # 410 = session sold out (don't retry uselessly)
            if status_code == 410:
                raise
            log(
                f"HOYTS[{country_key}] attempt {attempt + 1}/{RETRY_ATTEMPTS} "
                f"via {via} failed: {e}",
                "WARN",
            )
            if proxy_url:
                pool.mark_bad(proxy_url, f"HOYTS[{country_key}]")
            if attempt < RETRY_ATTEMPTS - 1:
                time.sleep(2.0 * (2 ** attempt))

    raise RuntimeError(f"HOYTS[{country_key}] GET failed {url}: {last_exc}")


def is_hoyts_target_movie(movie: Dict) -> bool:
    name = (movie.get("name") or "").strip().lower()
    if any(kw in name for kw in KEYWORDS):
        return True
    return title_matches_indian(name)


def hoyts_parse_seat_map_and_prices(
    seat_map: Dict, ticket_data: Optional[Dict]
) -> Tuple[int, int, float, bool]:
    """
    Calculate exact total seats, sold seats, and gross revenue using real per-area
    Adult ticket prices from /ticketing-{au|nz}-live/api/v1/ticket/{cinemaId}/{sessionId}/.
    Falls back to ATP only if the ticket-types endpoint omits prices.
    """
    area_prices: Dict[int, float] = {}
    fallback_price = 0.0

    if ticket_data and isinstance(ticket_data.get("ticketTypes"), list):
        candidates = []
        for tt in ticket_data["ticketTypes"]:
            if tt.get("isThirdPartyMemberTicket"):
                continue
            price_cents = tt.get("priceInCents") or 0
            seats_per_tkt = max(int(tt.get("seats") or 1), 1)
            unit_price = (price_cents / 100.0) / seats_per_tkt
            if unit_price <= 0:
                continue
            tname = (tt.get("name") or "").strip().lower()
            area_id = tt.get("areaId")
            # Prefer standard Adult over loyalty/child/cheap promos
            if "adult" in tname:
                candidates.append((0, area_id, unit_price))
            elif "standard" in tname or "stnd" in tname or "general" in tname:
                candidates.append((1, area_id, unit_price))
            elif "cheap" not in tname and "child" not in tname and "senior" not in tname and "student" not in tname:
                candidates.append((2, area_id, unit_price))

        candidates.sort(key=lambda x: (x[0], x[2]))
        for _, area_id, unit_price in candidates:
            if area_id is not None and area_id not in area_prices:
                area_prices[int(area_id)] = unit_price
            if fallback_price <= 0:
                fallback_price = unit_price

    used_live_price = fallback_price > 0 or bool(area_prices)
    base_price = fallback_price if fallback_price > 0 else ATP

    total = sold = 0
    gross = 0.0
    for row in seat_map.get("rows", []):
        for seat in row.get("seats", []):
            if seat.get("typeId") == "gap":
                continue
            total += 1
            if seat.get("sold", False):
                sold += 1
                aid = seat.get("areaId")
                price = area_prices.get(int(aid), base_price) if aid is not None else base_price
                gross += price

    return total, sold, round(gross, 2), used_live_price


def run_hoyts(country_key: str) -> Tuple[List[List], Dict]:
    cfg = COUNTRIES[country_key]
    pool = make_hoyts_pool(country_key)
    status = {
        "chain": f"Hoyts {country_key}",
        "code": "H",
        "country": country_key,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": f"Real per-area ticket price (fallback ATP {ATP:.2f})",
        "note": "",
    }

    log(f"HOYTS[{country_key}]: fetching movies", "STEP")
    movies = hoyts_request(f"{cfg['hoyts_cinema']}/movies", country_key, pool)
    filtered = [m for m in movies if m.get("vistaId") and is_hoyts_target_movie(m)]
    status["moviesMatched"] = len(filtered)
    log(f"HOYTS[{country_key}]: {len(filtered)}/{len(movies)} Indian/special matches", "OK")

    if not filtered:
        status["ok"] = True
        status["note"] = "No matching Indian movies scheduled."
        return [], status

    by_id = {m["vistaId"]: m for m in filtered}
    raw_sessions = hoyts_request(f"{cfg['hoyts_cinema']}/sessions", country_key, pool)
    if isinstance(raw_sessions, dict):
        sessions = next(
            (raw_sessions[k] for k in ("sessions", "items", "data") if isinstance(raw_sessions.get(k), list)),
            [],
        )
    else:
        sessions = raw_sessions if isinstance(raw_sessions, list) else []

    matched = [s for s in sessions if s.get("movieId") in by_id]
    log(f"HOYTS[{country_key}]: {len(matched)}/{len(sessions)} sessions matched", "OK")

    if not matched:
        status["ok"] = True
        status["note"] = "Movies listed but no active sessions."
        return [], status

    results: List[List] = []
    live_price_hits = 0
    price_lock = threading.Lock()

    def task(s):
        nonlocal live_price_hits
        cid, sid = s["cinemaId"], s["id"]
        seat_url = f"{cfg['hoyts_ticket']}/ticket/seats/{cid}/{sid}/"
        ticket_url = f"{cfg['hoyts_ticket']}/ticket/{cid}/{sid}/"
        try:
            sm = hoyts_request(seat_url, country_key, pool)
            ticket_data = None
            try:
                ticket_data = hoyts_request(ticket_url, country_key, pool)
            except Exception as te:
                # 410 = sold out session; safely fall back to ATP
                if "410" not in str(te):
                    log(f"HOYTS[{country_key}] ticket prices {sid} fallback to ATP: {te}", "WARN")
            total, sold, gross, used_live = hoyts_parse_seat_map_and_prices(sm, ticket_data)
            if used_live:
                with price_lock:
                    live_price_hits += 1
            return [
                by_id[s["movieId"]].get("name", ""),
                sid,
                s.get("date", ""),
                gross,
                total,
                sold,
                "H",
            ]
        except Exception as e:
            log(f"HOYTS[{country_key}] seat map {sid} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS_HOYTS) as ex:
        futs = [ex.submit(task, s) for s in matched]
        for i, f in enumerate(as_completed(futs), 1):
            rec = f.result()
            if rec:
                results.append(rec)
            if i % 25 == 0 or i == len(futs):
                log(f"HOYTS[{country_key}]: {i}/{len(futs)} seat maps+prices", "DATA")

    status["ok"] = True
    status["shows"] = len(results)
    status["note"] = (
        f"Live seat maps + real per-area ticket prices ({live_price_hits}/{len(results)} priced live)."
    )
    log(f"HOYTS[{country_key}]: {len(results)} shows OK ({live_price_hits} live-priced)", "OK")
    return results, status


# ==================================================================
#  EVENT CINEMAS (AU + NZ) — Exact working method from event-new-working.py
#  (cloudscraper-enhanced stealth -> base cloudscraper + brotli check,
#   consistent headers per request, proxy rotation w/ 300s ban & self-IP fallback)
# ==================================================================
def create_event_session() -> cloudscraper.CloudScraper:
    """
    Build a Cloudscraper session using the user's proven event-new-working.py setup.

    Tries cloudscraper-enhanced's stealth kwargs first. If the installed package
    is base cloudscraper (no stealth support), falls back cleanly with brotli check.
    """
    try:
        return cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "mobile": False},
            enable_stealth=True,
            stealth_options={
                "min_delay": 1.0,
                "max_delay": 4.0,
                "human_like_delays": True,
                "randomize_headers": True,
                "browser_quirks": True,
            },
            allow_brotli=True,
        )
    except TypeError as e:
        log(
            f"cloudscraper-enhanced kwargs rejected ({e}); falling back to base cloudscraper",
            "WARN",
        )
        scraper = cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows"},
        )
        try:
            import brotli  # noqa: F401
            log("brotli decoder available for fallback session", "INFO")
        except ImportError:
            log(
                "brotli package missing - br responses will fail. Install with: pip install brotli",
                "WARN",
            )
        return scraper


def event_request(url: str, session, country_key: str, pool: ProxyPool, label: str):
    host = COUNTRIES[country_key]["event_host"]
    headers = build_cors_headers(host)

    last_exc: Optional[Exception] = None
    for attempt in range(RETRY_ATTEMPTS):
        proxy = pool.next_proxy()
        proxy_url = proxy["http"] if proxy else None
        via = proxy_url or "self-IP"
        try:
            resp = session.request(
                "GET",
                url,
                headers=headers,
                proxies=proxy,
                timeout=TIMEOUT_EVENT,
            )
            resp.raise_for_status()
            return safe_json(resp, label)
        except Exception as e:
            last_exc = e
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            log(
                f"EVENT[{country_key}] attempt {attempt + 1}/{RETRY_ATTEMPTS} "
                f"via {via} failed (status={status_code}) for {url}: {e}",
                "WARN",
            )
            if proxy_url:
                pool.mark_bad(proxy_url, f"EVENT[{country_key}]")
            if attempt < RETRY_ATTEMPTS - 1:
                time.sleep(RETRY_BACKOFF * (2 ** attempt))

    raise RuntimeError(f"EVENT[{country_key}] Max retries exceeded for {url}: {last_exc}")


def event_movie_langs(movie: Dict) -> Set[str]:
    langs: Set[str] = set()
    for attr in movie.get("Attributes") or []:
        langs.add(str(attr).strip().lower())
    for f in movie.get("AllFilters") or []:
        code = (f.get("code") or "").strip().lower()
        name = (f.get("name") or "").strip().lower()
        if code:
            langs.add(code)
        if name:
            langs.add(name)
    return langs


def is_event_indian(movie: Dict) -> bool:
    langs = event_movie_langs(movie)
    if CINE_INDIA_ATTR in langs:
        return True
    if any(kw in langs for kw in KEYWORDS):
        return True
    return title_matches_indian(movie.get("Name") or "")


def parse_event_seat_map(seat_data: Dict) -> Tuple[int, int, float]:
    total = sold = 0
    rows = ((seat_data.get("Data") or {}).get("Seats") or {}).get("Rows") or []
    for row in rows:
        for seat in row.get("Seats") or []:
            st = seat.get("Status")
            if not st or st == "Spacer":
                continue
            total += 1
            if st == "Booked":
                sold += 1

    adult_price = 0.0
    for t in (seat_data.get("Data") or {}).get("Tickets") or []:
        if (t.get("Name") or "").strip().lower() == "adult":
            try:
                adult_price = float(t.get("Price") or 0)
            except (TypeError, ValueError):
                adult_price = 0.0
            break
    return total, sold, adult_price if adult_price > 0 else ATP


def event_date_window(movie: Dict, country_key: str, days: int = EVENT_DAY_WINDOW) -> List[str]:
    tz = get_tz(country_key)
    today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    raw = movie.get("ReleasedAt") or movie.get("FirstSession")
    release = None
    if raw:
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
            try:
                release = datetime.strptime(str(raw), fmt).replace(tzinfo=tz)
                break
            except ValueError:
                continue
    start = release if (release is not None and release > today) else today
    return [(start + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(days)]


def run_event(country_key: str) -> Tuple[List[List], Dict]:
    cfg = COUNTRIES[country_key]
    base = cfg["event_base"]
    pool = make_event_pool(country_key)
    status = {
        "chain": f"Event {country_key}",
        "code": "E",
        "country": country_key,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Real Adult price (Data.Tickets) via cloudscraper",
        "note": "",
    }

    log(f"EVENT[{country_key}]: fetching movies (event-new-working.py cloudscraper mode)", "STEP")
    main_session = create_event_session()

    merged: Dict[int, Dict] = {}
    for path in ("Movies/GetNowShowing", "Movies/GetComingSoon"):
        d = event_request(f"{base}/{path}", main_session, country_key, pool, path)
        for m in (d.get("Data") or {}).get("Movies") or []:
            if m.get("Id") is not None:
                merged[m["Id"]] = m

    indian = [m for m in merged.values() if is_event_indian(m)]
    status["moviesMatched"] = len(indian)
    log(f"EVENT[{country_key}]: {len(indian)}/{len(merged)} Indian-language matches", "OK")

    if not indian:
        status["ok"] = True
        status["note"] = "No Indian-language movies currently listed."
        return [], status

    tasks: List[Tuple[Dict, Dict]] = []
    seen_sids: Set[int] = set()
    for movie in indian:
        cinema_ids = movie.get("CinemaIds") or []
        if not cinema_ids:
            continue
        movie_name = (movie.get("Name") or "").strip()
        dates = event_date_window(movie, country_key)
        # ALWAYS use repeated query params (?cinemaIds=15&cinemaIds=16), matching event-new-working.py.
        # Comma-separated cinemaIds triggers HTTP 500 on Event's backend.
        chunks = (
            [cinema_ids[i : i + EVENT_CINEMA_CHUNK] for i in range(0, len(cinema_ids), EVENT_CINEMA_CHUNK)]
            if EVENT_CINEMA_CHUNK > 0
            else [cinema_ids]
        )
        for chunk in chunks:
            params = "&".join(f"cinemaIds={c}" for c in chunk)
            for d in dates:
                try:
                    res = event_request(
                        f"{base}/Cinemas/GetSessions?{params}&date={d}",
                        main_session,
                        country_key,
                        pool,
                        f"GetSessions({d})",
                    )
                    for m_item in (res.get("Data") or {}).get("Movies") or []:
                        if (m_item.get("Name") or "").strip() != movie_name:
                            continue
                        for cinema in m_item.get("CinemaModels") or []:
                            for s in cinema.get("Sessions") or []:
                                sid = s.get("Id")
                                if sid is not None and sid not in seen_sids:
                                    seen_sids.add(sid)
                                    tasks.append((movie, {
                                        "sessionId": sid,
                                        "startTime": s.get("StartTime", ""),
                                        "seatsAvailable": s.get("SeatsAvailable"),
                                    }))
                except Exception as e:
                    log(f"EVENT[{country_key}] sessions {movie_name}@{d} failed: {e}", "WARN")

    log(f"EVENT[{country_key}]: {len(tasks)} sessions discovered", "OK")
    if not tasks:
        status["ok"] = True
        status["note"] = "Movies matched but no sessions returned."
        return [], status

    tl = threading.local()

    def get_sess():
        if not hasattr(tl, "s"):
            tl.s = create_event_session()
        return tl.s

    results: List[List] = []
    full_seat_hits = 0
    avail_only_hits = 0
    lock = threading.Lock()

    def task(movie, sinfo):
        nonlocal full_seat_hits, avail_only_hits
        sid = sinfo["sessionId"]
        try:
            sd = event_request(
                f"{base}/api/ticketing/session?sessionId={sid}",
                get_sess(),
                country_key,
                pool,
                f"seat_map({sid})",
            )
            total, sold, price = parse_event_seat_map(sd)
            with lock:
                full_seat_hits += 1
            return [
                movie.get("Name", ""),
                sid,
                sinfo.get("startTime", ""),
                round(sold * price, 2),
                total,
                sold,
                "E",
            ]
        except Exception as e:
            # Non-destructive fallback: preserve showtime & live SeatsAvailable from GetSessions
            # if a specific session fails all cloudscraper retries.
            avail = sinfo.get("seatsAvailable")
            if isinstance(avail, int) and avail >= 0:
                with lock:
                    avail_only_hits += 1
                return [
                    movie.get("Name", ""),
                    sid,
                    sinfo.get("startTime", ""),
                    0.0,
                    avail,
                    0,
                    "E",
                ]
            log(f"EVENT[{country_key}] seat map {sid} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS_EVENT) as ex:
        futs = [ex.submit(task, m, s) for m, s in tasks]
        for i, f in enumerate(as_completed(futs), 1):
            rec = f.result()
            if rec:
                results.append(rec)
            if i % 25 == 0 or i == len(futs):
                log(f"EVENT[{country_key}]: {i}/{len(futs)} sessions processed", "DATA")

    status["ok"] = len(results) > 0
    status["shows"] = len(results)
    if full_seat_hits > 0:
        status["note"] = (
            f"Full seat maps + real Adult prices ({full_seat_hits} full, {avail_only_hits} avail-only)."
        )
    elif avail_only_hits > 0:
        status["pricing"] = "Pending Turnstile bypass (EVENT_PROXIES)"
        status["note"] = (
            f"Shows + live SeatsAvailable saved ({avail_only_hits}); /api/ticketing/session hit Cloudflare Turnstile."
        )
    else:
        status["note"] = "Failed to fetch seat maps or available counts."
    log(
        f"EVENT[{country_key}]: {len(results)}/{len(tasks)} shows OK "
        f"(full={full_seat_hits}, avail_only={avail_only_hits})",
        "OK",
    )
    return results, status


# ==================================================================
#  INDY SYSTEMS GRAPHQL (Showbiz AU "S" + Dendy AU "D")
# ==================================================================
INDY_QUERY = """
query($date: String, $siteIds: [ID]) {
  showingsForDate(date: $date, siteIds: $siteIds) {
    data {
      id
      time
      ticketsSold
      seatsRemaining
      movie {
        id
        name
        originalLanguage
        countryOfOrigin
      }
      priceCard {
        name
        priceCardItems {
          ticketType {
            name
            price
          }
        }
      }
    }
  }
}
"""


def is_indy_indian(movie: Dict) -> bool:
    name = (movie.get("name") or "").strip().lower()
    lang = (movie.get("originalLanguage") or "").strip().lower()
    origin = (movie.get("countryOfOrigin") or "").strip().upper()
    if origin == "IN" or lang in INDIAN_LANG_CODES:
        return True
    return title_matches_indian(name)


def parse_indy_price(price_card: Optional[Dict]) -> float:
    items = (price_card or {}).get("priceCardItems") or []
    for preferred in ("general admission", "adult", "standard", "budget"):
        for item in items:
            tt = item.get("ticketType") or {}
            tname = (tt.get("name") or "").strip().lower()
            try:
                price = float(tt.get("price") or 0)
            except (TypeError, ValueError):
                price = 0.0
            if preferred in tname and price > 0:
                return price
    return ATP


def run_indy_chain(code: str) -> Tuple[List[List], Dict]:
    cfg = INDY_CHAINS[code]
    label = cfg["label"]
    country_key = cfg["country"]
    url = cfg["graphql_url"]
    origin = url.rsplit("/graphql", 1)[0]
    tz = get_tz(country_key)
    today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)

    status = {
        "chain": f"{label} {country_key}",
        "code": code,
        "country": country_key,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Real priceCard Adult/General price",
        "note": "",
    }

    if os.environ.get(cfg["env_flag"], "1").strip() == "0":
        status["note"] = f"Disabled via {cfg['env_flag']}=0"
        return [], status

    log(f"{label}[{country_key}]: querying {len(cfg['sites'])} sites x {INDY_DAY_WINDOW} days", "STEP")
    results: List[List] = []
    seen_movies: Set[str] = set()
    dates = [(today + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(INDY_DAY_WINDOW)]

    for circuit_id, site_id, site_name in cfg["sites"]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Origin": origin,
            "Referer": f"{origin}/",
            "User-Agent": random.choice(USER_AGENTS),
            "site-id": site_id,
            "circuit-id": circuit_id,
            "client-type": "consumer",
        }
        for d in dates:
            try:
                resp = requests.post(
                    url,
                    json={"query": INDY_QUERY, "variables": {"date": d, "siteIds": [site_id]}},
                    headers=headers,
                    timeout=TIMEOUT_HOYTS,
                )
                resp.raise_for_status()
                payload = resp.json()
                rows = ((payload.get("data") or {}).get("showingsForDate") or {}).get("data") or []
                for row in rows:
                    mv = row.get("movie") or {}
                    if not is_indy_indian(mv):
                        continue
                    mname = (mv.get("name") or "").strip()
                    seen_movies.add(mname)
                    sold = int(row.get("ticketsSold") or 0)
                    rem = int(row.get("seatsRemaining") or 0)
                    total = sold + rem
                    price = parse_indy_price(row.get("priceCard"))
                    raw_time = (row.get("time") or "").strip()
                    try:
                        if raw_time.endswith("Z"):
                            dt_utc = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
                            local_time = dt_utc.astimezone(tz).strftime("%Y-%m-%dT%H:%M:%S")
                        else:
                            local_time = raw_time[:19]
                    except Exception:
                        local_time = raw_time.replace("Z", "")[:19]
                    results.append([
                        mname,
                        int(row["id"]),
                        local_time,
                        round(sold * price, 2),
                        total,
                        sold,
                        code,
                    ])
            except Exception as e:
                log(f"{label}[{country_key}] {site_name} @ {d} failed: {e}", "WARN")

    status["ok"] = True
    status["moviesMatched"] = len(seen_movies)
    status["shows"] = len(results)
    status["note"] = (
        "Single GraphQL call per site/date returns ticketsSold, seatsRemaining & real ticket price."
        if results
        else "GraphQL endpoint healthy; 0 Indian-language screenings in current window."
    )
    log(f"{label}[{country_key}]: {len(results)} shows across {len(seen_movies)} Indian titles", "OK")
    return results, status


# ==================================================================
#  LIMELIGHT CINEMAS AU ("L") — NEW 6/6 FULL LIVE ADAPTER!
#  Uses zero-Cloudflare Vista Browsing HTML + book.limelightcinemas.com.au
#  Inertia JSON + /api/seat-plan + /api/ticket-types
# ==================================================================
def limelight_parse_seat_plan_and_prices(
    seat_plan: Dict, ticket_data: Optional[Dict]
) -> Tuple[int, int, float]:
    """
    Accurate Vista seat-status enum verified from Limelight's booking bundle:
      0 = Empty (available), 1 = Sold, 3 = Wheelchair/Special (available),
      6 = Placeholder, 7 = Companion (available). House/held (e.g., 2) excluded.
    """
    area_prices: Dict[str, float] = {}
    fallback_price = 0.0

    for t in (ticket_data or {}).get("Tickets") or []:
        if (
            t.get("IsAvailableForLoyaltyMembersOnly")
            or t.get("IsPackageTicket")
            or t.get("IsComplimentaryTicket")
            or t.get("IsChildOnlyTicket")
        ):
            continue
        desc = (t.get("Description") or "").strip().lower()
        price = float(t.get("PriceInCents") or 0) / 100.0
        if price <= 0:
            continue
        if "adult" in desc:
            ac = t.get("AreaCategoryCode") or ""
            if ac and (ac not in area_prices or price < area_prices[ac]):
                area_prices[ac] = price
            if fallback_price <= 0 or price < fallback_price:
                fallback_price = price

    base_price = fallback_price if fallback_price > 0 else ATP
    total = sold = 0
    gross = 0.0
    for area in seat_plan.get("Areas") or []:
        ac = area.get("AreaCategoryCode") or ""
        ap = area_prices.get(ac, base_price)
        for row in area.get("Rows") or []:
            for seat in row.get("Seats") or []:
                st = seat.get("Status")
                if st in (0, 1, 3, 7):
                    total += 1
                if st == 1:
                    sold += 1
                    gross += ap
    return total, sold, round(gross, 2)


def run_limelight() -> Tuple[List[List], Dict]:
    status = {
        "chain": "Limelight Cinemas AU",
        "code": "L",
        "country": "AU",
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Real per-area Adult price (/api/ticket-types)",
        "note": "",
    }
    if os.environ.get("ENABLE_LIMELIGHT", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_LIMELIGHT=0"
        return [], status

    tickets_base = "https://tickets.limelightcinemas.com.au"
    book_base = "https://book.limelightcinemas.com.au"
    hdrs = {"User-Agent": random.choice(USER_AGENTS)}
    log("LIMELIGHT[AU]: discovering movies via Vista Browsing HTML", "STEP")

    movie_ids: Set[str] = set()
    for page in ("NowShowing", "ComingSoon"):
        try:
            r = requests.get(f"{tickets_base}/Browsing/Movies/{page}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            r.raise_for_status()
            for mid in re.findall(r"Details/(h-[A-Z0-9]+)", r.text):
                movie_ids.add(mid)
        except Exception as e:
            log(f"LIMELIGHT[AU] {page} failed: {e}", "WARN")

    # Quick title probe on each movie's first session via Inertia JSON to avoid false positives
    matched_sessions: List[Tuple[str, str, str, str]] = []  # (title, cinema_code, session_id, starts_at)
    matched_titles: Set[str] = set()

    for mid in sorted(movie_ids):
        try:
            r = requests.get(f"{tickets_base}/Browsing/Movies/Details/{mid}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code != 200:
                continue
            sids = sorted(set(re.findall(r"cinemacode=(\d+)&(?:amp;)?txtSessionId=(\d+)", r.text, re.I)))
            if not sids:
                continue
            cc0, sid0 = sids[0]
            br = requests.get(f"{book_base}/session/{sid0}?cinemaId={cc0}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            m_dp = re.search(r'data-page="([^"]+)"', br.text)
            if not m_dp:
                continue
            dp = json.loads(htmllib.unescape(m_dp.group(1)))
            film_title = ((dp.get("props") or {}).get("session") or {}).get("film", {}).get("title") or ""
            if not title_matches_indian(film_title):
                continue
            matched_titles.add(film_title)
            for cc, sid in sids:
                matched_sessions.append((film_title, cc, sid, ""))
        except Exception as e:
            log(f"LIMELIGHT[AU] movie {mid} inspect failed: {e}", "WARN")

    status["moviesMatched"] = len(matched_titles)
    log(f"LIMELIGHT[AU]: {len(matched_titles)} Indian movies, {len(matched_sessions)} sessions", "OK")
    if not matched_sessions:
        status["ok"] = True
        status["note"] = "Vista + Inertia endpoints healthy; 0 Indian movies scheduled."
        return [], status

    results: List[List] = []

    def task(item):
        title, cc, sid, _ = item
        try:
            # 1. Exact local start time from Inertia props (trailing Z is wall-clock time on Limelight)
            br = requests.get(f"{book_base}/session/{sid}?cinemaId={cc}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            m_dp = re.search(r'data-page="([^"]+)"', br.text)
            starts_at = ""
            if m_dp:
                dp = json.loads(htmllib.unescape(m_dp.group(1)))
                raw_st = ((dp.get("props") or {}).get("session") or {}).get("starts_at") or ""
                starts_at = raw_st.replace("Z", "").split(".")[0]
            # 2. Exact seat plan
            sp = requests.get(f"{book_base}/api/seat-plan/{cc}/{sid}", headers=hdrs, timeout=TIMEOUT_HOYTS).json()
            # 3. Exact per-area Adult ticket prices
            td = None
            try:
                td = requests.get(f"{book_base}/api/ticket-types/{cc}/{sid}", headers=hdrs, timeout=TIMEOUT_HOYTS).json()
            except Exception:
                pass
            total, sold, gross = limelight_parse_seat_plan_and_prices(sp, td)
            return [
                title,
                int(sid),
                starts_at,
                gross,
                total,
                sold,
                "L",
            ]
        except Exception as e:
            log(f"LIMELIGHT[AU] session {cc}/{sid} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS_LIMELIGHT) as ex:
        futs = [ex.submit(task, item) for item in matched_sessions]
        for f in as_completed(futs):
            rec = f.result()
            if rec:
                results.append(rec)

    status["ok"] = True
    status["shows"] = len(results)
    status["note"] = "Zero-Cloudflare Vista HTML + Inertia + /api/seat-plan + /api/ticket-types (accurate sold enum)."
    log(f"LIMELIGHT[AU]: {len(results)} shows OK across {len(matched_titles)} Indian titles", "OK")
    return results, status


# ==================================================================
#  FOCAL POINT CINEMA NZ ("F") — CRACKED 6/6 FULL LIVE ADAPTER!
#  Uses zero-Cloudflare Admit-One inline GlobalColumnData seat maps
#  (s[4]=='3' physical seat, s[4]=='4' blocked wheelchair excluded,
#   s[2]=='O' available, s[2]=='X' sold) + live /prices ($17/$20 NZD).
# ==================================================================
def parse_admit_one_seats(html_text: str) -> Tuple[int, int]:
    """
    Parse Admit-One inline `GlobalColumnData` JS array into (total_seats, sold_seats).
    Verified on live Focal Point NZ sessions:
      - s[4] == ''  -> aisle/spacer (excluded)
      - s[4] == '4' and s[8] == 1 -> blocked wheelchair spot (excluded from sold/total)
      - s[2] == 'O' -> open/available
      - s[2] != 'O' -> sold/occupied ('X')
    """
    m = re.search(r"GlobalColumnData\s*=\s*(\[\[.*?\]\])\s*;", html_text, re.S)
    if not m:
        return 0, 0
    try:
        gcd = ast.literal_eval(m.group(1))
    except Exception:
        return 0, 0

    total = 0
    sold = 0
    for row in gcd:
        if not isinstance(row, list):
            continue
        for s in row:
            if not isinstance(s, list) or len(s) < 5:
                continue
            seat_type = str(s[4]).strip()
            if seat_type == "":
                continue
            # Exclude static blocked wheelchair spot observed as 'X' on empty shows
            if seat_type == "4" and len(s) > 8 and s[8] == 1:
                continue
            total += 1
            if str(s[2]).strip().upper() != "O":
                sold += 1
    return total, sold


def fetch_focal_point_prices(hdrs: Dict[str, str]) -> Tuple[float, float]:
    """Return (before_5pm_adult_nzd, from_5pm_adult_nzd) from focalpointcinema.co.nz/prices."""
    try:
        r = requests.get("https://www.focalpointcinema.co.nz/prices", headers=hdrs, timeout=TIMEOUT_HOYTS)
        if r.status_code == 200:
            m_bef = re.search(r"before\s+5\s*pm[^$]{0,50}\$(\d+(?:\.\d{2})?)", r.text, re.I)
            m_aft = re.search(r"after\s+5\s*pm[^$]{0,50}\$(\d+(?:\.\d{2})?)", r.text, re.I)
            bef = float(m_bef.group(1)) if m_bef else 17.0
            aft = float(m_aft.group(1)) if m_aft else 20.0
            return bef, aft
    except Exception as e:
        log(f"FOCAL_POINT[NZ] /prices fallback to $17/$20: {e}", "WARN")
    return 17.0, 20.0


def run_focal_point() -> Tuple[List[List], Dict]:
    status = {
        "chain": "Focal Point Cinema NZ",
        "code": "F",
        "country": "NZ",
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Live /prices NZD Adult ($17 before 5pm / $20 from 5pm)",
        "note": "",
    }
    if os.environ.get("ENABLE_FOCAL_POINT", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_FOCAL_POINT=0"
        return [], status

    hdrs = {"User-Agent": random.choice(USER_AGENTS), "Accept": "text/html,*/*"}
    log("FOCAL_POINT[NZ]: fetching Admit-One perfCodes & published prices", "STEP")
    try:
        home_r = requests.get("https://www.focalpointcinema.co.nz/", headers=hdrs, timeout=TIMEOUT_HOYTS)
        home_r.raise_for_status()
        perf_codes = sorted(set(re.findall(r"perfCode=(\d+)", home_r.text)))
    except Exception as e:
        status["note"] = f"Homepage fetch failed: {e}"
        return [], status

    price_bef, price_aft = fetch_focal_point_prices(hdrs)
    results: List[List] = []
    matched_titles: Set[str] = set()

    def task(pc: str) -> Optional[List]:
        try:
            r = requests.get(
                f"https://fp-havelocknorth.admit-one.eu/seats/{pc}/",
                headers=hdrs,
                timeout=TIMEOUT_HOYTS,
            )
            if r.status_code != 200:
                return None
            m_title = re.search(r"<title>\s*Focal Point Cinema\s*\(([^)]+)\)\s*</title>", r.text, re.I)
            if not m_title:
                return None
            title = htmllib.unescape(m_title.group(1)).strip()
            if not title_matches_indian(title):
                return None
            m_dt = re.search(
                r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})\s*\|\s*(\d{1,2}:\d{2})\b",
                r.text,
                re.I,
            )
            if not m_dt:
                return None
            dt_obj = datetime.strptime(f"{m_dt.group(1)} {m_dt.group(2)}", "%d %B %Y %H:%M")
            iso_time = dt_obj.strftime("%Y-%m-%dT%H:%M:00")
            total, sold = parse_admit_one_seats(r.text)
            if total <= 0:
                return None
            unit_price = price_aft if dt_obj.hour >= 17 else price_bef
            matched_titles.add(title)
            return [title, int(pc), iso_time, round(sold * unit_price, 2), total, sold, "F"]
        except Exception as e:
            log(f"FOCAL_POINT[NZ] perf={pc} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        for rec in ex.map(task, perf_codes):
            if rec:
                results.append(rec)

    status["ok"] = True
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = len(results)
    status["note"] = (
        f"Cracked 6/6 Admit-One GlobalColumnData seat map across {len(perf_codes)} live perfCodes "
        f"(wheelchair static spot excluded); NZ${price_bef:.2f}/NZ${price_aft:.2f} published prices."
    )
    log(f"FOCAL_POINT[NZ]: {len(results)} shows across {len(matched_titles)} Indian titles (scanned {len(perf_codes)} perfCodes)", "OK")
    return results, status


# ==================================================================
#  CINEMA NOVA AU ("N") — Partial 2/6 live (movies + exact showtimes)
#  Seat selection requires session-bound ASP.NET visSelectTickets.aspx
# ==================================================================
def run_cinema_nova() -> Tuple[List[List], Dict]:
    status = {
        "chain": "Cinema Nova AU",
        "code": "N",
        "country": "AU",
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Checkout-bound ASP.NET (no public seat JSON)",
        "note": "",
    }
    if os.environ.get("ENABLE_CINEMA_NOVA", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_CINEMA_NOVA=0"
        return [], status

    base = "https://ticketing.cinemanova.com.au"
    hdrs = {"User-Agent": random.choice(USER_AGENTS)}
    movie_ids: Set[str] = set()
    for page in ("NowShowing", "ComingSoon"):
        try:
            r = requests.get(f"{base}/Browsing/Movies/{page}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code == 200:
                for mid in re.findall(r"/Browsing/Movies/Details/(f-[A-Za-z0-9]+)", r.text):
                    movie_ids.add(mid)
        except Exception as e:
            log(f"NOVA[AU] {page} failed: {e}", "WARN")

    matched_titles: Set[str] = set()
    shows_found = 0
    for mid in sorted(movie_ids):
        try:
            r = requests.get(f"{base}/Browsing/Movies/Details/{mid}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code != 200:
                continue
            m_t = re.search(r"<h[123][^>]*class=\"[^\"]*boxout-title[^\"]*\"[^>]*>([^<]+)</", r.text, re.I) or re.search(r"<title>([^<|]+)", r.text, re.I)
            title = htmllib.unescape(m_t.group(1)).strip() if m_t else ""
            if not title or not title_matches_indian(title):
                continue
            times = re.findall(r'txtSessionId=(\d+).*?<time\s+datetime="([^"]+)"', r.text, re.S | re.I)
            if times:
                matched_titles.add(title)
                shows_found += len(times)
        except Exception:
            continue

    status["ok"] = bool(movie_ids)
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = shows_found
    status["note"] = (
        f"Live Vista WebClient catalog ({len(movie_ids)} films) + exact showtime discovery; "
        f"OCAPI requires bearer token & seat maps are behind ASP.NET visSelectTickets.aspx."
    )
    log(f"NOVA[AU]: {shows_found} showtimes across {len(matched_titles)} Indian titles (catalog={len(movie_ids)})", "OK")
    return [], status


# ==================================================================
#  CINEPLEX QLD AU ("Q") — Partial 2/6 live (AJAX showtimes, 8 sites)
#  /booking/{id} redirects to /Account/Login (seats require login)
# ==================================================================
def run_cineplex_qld() -> Tuple[List[List], Dict]:
    status = {
        "chain": "Cineplex QLD AU",
        "code": "Q",
        "country": "AU",
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Behind user login (/Account/Login)",
        "note": "",
    }
    if os.environ.get("ENABLE_CINEPLEX", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_CINEPLEX=0"
        return [], status

    hdrs = {"User-Agent": random.choice(USER_AGENTS)}
    ajax_hdrs = {**hdrs, "X-Requested-With": "XMLHttpRequest"}
    movies: Dict[str, str] = {}
    for page in ("NowShowing", "ComingSoon"):
        try:
            r = requests.get(f"https://www.cineplex.com.au/Movie/{page}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code == 200:
                for mid, raw_title in re.findall(r'/Movie/(\d+)[^>]*>([^<]{2,80})<', r.text):
                    title = htmllib.unescape(raw_title).strip()
                    if title:
                        movies[mid] = title
        except Exception as e:
            log(f"CINEPLEX[AU] {page} failed: {e}", "WARN")

    today = datetime.now(get_tz("AU")).strftime("%Y-%m-%d")
    matched_titles: Set[str] = set()
    shows_found = 0
    for mid, title in movies.items():
        if not title_matches_indian(title):
            continue
        matched_titles.add(title)
        try:
            sr = requests.get(
                f"https://www.cineplex.com.au/Movie/GetMovieSessions?id={mid}&date={today}&cinemaLocation=SouthBank",
                headers={**ajax_hdrs, "Referer": f"https://www.cineplex.com.au/Movie/{mid}"},
                timeout=TIMEOUT_HOYTS,
            )
            if sr.status_code == 200:
                shows_found += len(set(re.findall(r"/booking/(\d+)", sr.text)))
        except Exception:
            continue

    status["ok"] = bool(movies)
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = shows_found
    status["note"] = (
        f"Live AJAX /Movie/GetMovieSessions ({len(movies)} films across 8 QLD cinemas); "
        f"/booking/{{id}} redirects to /Account/Login so seat maps require authentication."
    )
    log(f"CINEPLEX[AU]: {shows_found} showtimes across {len(matched_titles)} Indian titles (catalog={len(movies)})", "OK")
    return [], status


# ==================================================================
#  PALACE CINEMAS AU ("P") — Partial live (movies + sessions)
#  Checkout/seat API on buy.palacecinemas.com.au is AU geo-fenced (403)
# ==================================================================
def run_palace() -> Tuple[List[List], Dict]:
    status = {
        "chain": "Palace Cinemas AU",
        "code": "P",
        "country": "AU",
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Requires AU proxy (geo-fenced checkout)",
        "note": "",
    }
    if os.environ.get("ENABLE_PALACE", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_PALACE=0"
        return [], status

    api_base = "https://prod-api.palace-cinemas.workers.dev"
    hdrs = {"User-Agent": random.choice(USER_AGENTS)}
    log("PALACE[AU]: checking Workers API for Indian movies across 7 localities", "STEP")
    slugs: Dict[str, str] = {}
    for loc in PALACE_LOCALITIES:
        try:
            r = requests.get(f"{api_base}/movies?locality={loc}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code != 200:
                continue
            for m in r.json():
                title = m.get("title") or ""
                if title_matches_indian(title) and m.get("slug"):
                    slugs[m["slug"]] = title
        except Exception as e:
            log(f"PALACE[AU] locality {loc} failed: {e}", "WARN")

    status["moviesMatched"] = len(slugs)
    if not slugs:
        status["ok"] = True
        status["note"] = "Workers API + Next.js sessions healthy; 0 Indian titles currently listed. Checkout seat API geo-fenced to AU IPs."
        return [], status

    sessions_found = 0
    for slug in slugs:
        try:
            r = requests.get(f"https://www.palacecinemas.com.au/movies/{slug}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
            if m:
                nd = json.loads(m.group(1))
                for mv in (nd.get("props") or {}).get("pageProps", {}).get("sessions") or []:
                    sessions_found += len(mv.get("sessions") or [])
        except Exception:
            pass

    status["ok"] = True
    status["shows"] = sessions_found
    status["note"] = (
        f"Discovered {sessions_found} showtimes via Next.js __NEXT_DATA__; buy.palacecinemas.com.au/api/* is AU geo-fenced (HTTP 403 + reCAPTCHA). Set PALACE_PROXIES for AU exit IP."
    )
    log(f"PALACE[AU]: {len(slugs)} Indian titles, {sessions_found} showtimes (seat API geo-fenced)", "OK")
    return [], status


# ==================================================================
#  DIAGNOSTIC HOOKS — Village AU ("V") & Reading AU/NZ ("R")
# ==================================================================
def probe_blocked_chain(code: str, name: str, country: str, url: str, env_proxy_var: str, reason: str) -> Dict:
    pool = env_pool(env_proxy_var)
    proxy = pool.next_proxy()
    sess = cffi_requests.Session(impersonate="chrome") if cffi_requests is not None else create_event_session()
    st_code = None
    try:
        r = sess.get(url, headers={"User-Agent": random.choice(USER_AGENTS)}, proxies=proxy, timeout=15)
        st_code = r.status_code
    except Exception as e:
        st_code = str(e)[:60]
    return {
        "chain": name,
        "code": code,
        "country": country,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Blocked",
        "note": f"{reason} (probe={st_code}; proxy={'set' if proxy else 'unset via ' + env_proxy_var})",
    }


# ==================================================================
#  STORAGE — Production-grade merge, atomic write, guaranteed
#  advance -> boxoffice rollover & disk-wide aggregation
# ==================================================================
DATE_FILE_RE = re.compile(r"^(\d{4})[/\\](\d{2}-\d{2})\.json$")


def get_data_base() -> str:
    """Base directory holding boxoffice/advance/status folders (e.g. '.' or 'data-repo')."""
    base = os.environ.get("DATA_BASE", ".").strip()
    return base or "."


def date_to_path(country_dir: str, bucket: str, date_str: str) -> str:
    """Return '<DATA_BASE>/<country_dir> <bucket>/YYYY/MM-DD.json'."""
    return os.path.join(get_data_base(), f"{country_dir} {bucket}", date_str[:4], f"{date_str[5:]}.json")


def load_records_map(path: str) -> Tuple[Dict[str, List], bool]:
    """
    Load a compact day-wise JSON file into a dict keyed by 'SRC:ID'.
    Returns (records_map, loaded_ok).
    """
    records: Dict[str, List] = {}
    if not os.path.exists(path):
        return records, True
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            log(f"Unexpected non-list JSON in {path}", "WARN")
            return records, False
        for r in data:
            if isinstance(r, list) and len(r) >= 7:
                key = f"{str(r[IDX_SRC]).strip().upper()}:{r[IDX_ID]}"
                records[key] = [
                    str(r[IDX_MOVIE] or ""),
                    r[IDX_ID],
                    str(r[IDX_TIME] or ""),
                    round(float(r[IDX_GROSS] or 0.0), 2),
                    int(r[IDX_SEATS] or 0),
                    int(r[IDX_SOLD] or 0),
                    str(r[IDX_SRC]).strip().upper(),
                ]
        return records, True
    except Exception as e:
        log(f"Read failed {path}: {e}", "WARN")
        return records, False


def merge_record(old: List, new: List) -> Tuple[List, bool]:
    """
    Safely merge a newly fetched record into an existing stored record.

    Production guarantees:
      * Never wipes previously recorded real sales (old_sold > 0) with a
        degraded zero-sales fallback (new_sold == 0 and new_gross == 0).
      * Upgrades gross if a session moves from SeatsAvailable fallback to real pricing.
      * Allows genuine live updates including small ticket refunds (new_sold > 0).
    """
    merged = list(old)
    changed = False

    new_movie = str(new[IDX_MOVIE] or "").strip()
    new_time = str(new[IDX_TIME] or "").strip()
    if new_movie and new_movie != merged[IDX_MOVIE]:
        merged[IDX_MOVIE] = new_movie
        changed = True
    if new_time and new_time != merged[IDX_TIME]:
        merged[IDX_TIME] = new_time
        changed = True

    old_gross = round(float(old[IDX_GROSS] or 0.0), 2)
    old_seats = int(old[IDX_SEATS] or 0)
    old_sold = int(old[IDX_SOLD] or 0)

    new_gross = round(float(new[IDX_GROSS] or 0.0), 2)
    new_seats = int(new[IDX_SEATS] or 0)
    new_sold = int(new[IDX_SOLD] or 0)

    is_degraded_fallback = (old_sold > 0 and new_sold == 0 and new_gross == 0.0)
    if is_degraded_fallback:
        return merged, changed

    # Preserve higher seat capacity when a fallback only had SeatsAvailable
    target_seats = new_seats if (new_seats > 0 or old_seats == 0) else old_seats
    if new_sold == old_sold and new_gross == 0.0 and old_gross > 0.0:
        target_gross = old_gross
        target_seats = max(old_seats, new_seats)
    else:
        target_gross = new_gross

    if target_gross != old_gross:
        merged[IDX_GROSS] = target_gross
        changed = True
    if target_seats != old_seats:
        merged[IDX_SEATS] = target_seats
        changed = True
    if new_sold != old_sold:
        merged[IDX_SOLD] = new_sold
        changed = True

    return merged, changed


def write_json_atomic(path: str, payload, *, indent: Optional[int] = None) -> None:
    """Write JSON atomically via temp file + os.replace to prevent partial files."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp_path = f"{path}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        if indent is None:
            json.dump(payload, f, separators=(",", ":"), ensure_ascii=False)
        else:
            json.dump(payload, f, indent=indent, ensure_ascii=False)
    os.replace(tmp_path, path)


def sorted_records(records_map: Dict[str, List]) -> List[List]:
    return sorted(
        records_map.values(),
        key=lambda r: (str(r[IDX_TIME] or ""), str(r[IDX_SRC] or ""), str(r[IDX_ID])),
    )


def merge_and_save(
    path: str,
    new_records: List[List],
    seed_records: Optional[List[List]] = None,
) -> Dict:
    """
    Merge existing file + optional seed_records (e.g., from advance/) + new_records.
    Always writes deterministically sorted JSON when any record is added/updated or file is missing.
    """
    file_existed = os.path.exists(path)
    existing, loaded_ok = load_records_map(path)

    # Guard against overwriting a corrupted existing file with empty data
    if file_existed and not loaded_ok and not new_records and not seed_records:
        return {"path": path, "added": 0, "updated": 0, "rolledOver": 0, "total": 0, "written": False}

    added = updated = rolled_over = 0

    # 1. Seed from advance/ first so NO advance show is ever missed in boxoffice/
    for rec in seed_records or []:
        if not isinstance(rec, list) or len(rec) < 7:
            continue
        norm_rec = [
            str(rec[IDX_MOVIE] or ""),
            rec[IDX_ID],
            str(rec[IDX_TIME] or ""),
            round(float(rec[IDX_GROSS] or 0.0), 2),
            int(rec[IDX_SEATS] or 0),
            int(rec[IDX_SOLD] or 0),
            str(rec[IDX_SRC]).strip().upper(),
        ]
        key = f"{norm_rec[IDX_SRC]}:{norm_rec[IDX_ID]}"
        if key in existing:
            merged, changed = merge_record(existing[key], norm_rec)
            if changed:
                existing[key] = merged
                updated += 1
        else:
            existing[key] = norm_rec
            rolled_over += 1

    # 2. Merge live newly fetched records
    for rec in new_records:
        if not isinstance(rec, list) or len(rec) < 7:
            continue
        norm_rec = [
            str(rec[IDX_MOVIE] or ""),
            rec[IDX_ID],
            str(rec[IDX_TIME] or ""),
            round(float(rec[IDX_GROSS] or 0.0), 2),
            int(rec[IDX_SEATS] or 0),
            int(rec[IDX_SOLD] or 0),
            str(rec[IDX_SRC]).strip().upper(),
        ]
        key = f"{norm_rec[IDX_SRC]}:{norm_rec[IDX_ID]}"
        if key in existing:
            merged, changed = merge_record(existing[key], norm_rec)
            if changed:
                existing[key] = merged
                updated += 1
        else:
            existing[key] = norm_rec
            added += 1

    written = False
    if existing and (not file_existed or added > 0 or updated > 0 or rolled_over > 0):
        write_json_atomic(path, sorted_records(existing), indent=None)
        written = True

    total_sold = sum(int(r[IDX_SOLD] or 0) for r in existing.values())
    total_gross = round(sum(float(r[IDX_GROSS] or 0.0) for r in existing.values()), 2)
    log(
        f"{path}: +{added} new, +{rolled_over} rolled, ~{updated} updated, "
        f"total={len(existing)}, sold={total_sold}, gross=${total_gross:.2f}"
        + (" [saved]" if written else " [unchanged]"),
        "OK",
    )
    return {
        "path": path,
        "added": added,
        "updated": updated,
        "rolledOver": rolled_over,
        "total": len(existing),
        "sold": total_sold,
        "gross": total_gross,
        "written": written,
    }


def list_bucket_files(country_dir: str, bucket: str) -> Dict[str, str]:
    """Return { 'YYYY-MM-DD': path } for all JSON files inside '<DATA_BASE>/<country_dir> <bucket>/'."""
    root = os.path.join(get_data_base(), f"{country_dir} {bucket}")
    found: Dict[str, str] = {}
    if not os.path.isdir(root):
        return found
    for year_name in sorted(os.listdir(root)):
        year_dir = os.path.join(root, year_name)
        if not os.path.isdir(year_dir) or not year_name.isdigit() or len(year_name) != 4:
            continue
        for fname in sorted(os.listdir(year_dir)):
            if not fname.endswith(".json"):
                continue
            stem = fname[:-5]
            if re.match(r"^\d{2}-\d{2}$", stem):
                found[f"{year_name}-{stem}"] = os.path.join(year_dir, fname)
    return found


def reconcile_and_save_country(
    country_key: str,
    country_dir: str,
    today_str: str,
    live_records: List[List],
) -> Dict:
    """
    Production routing & rollover engine:
      1. Routes live records with date == today -> '<country> boxoffice/YYYY/MM-DD.json'
         (merges existing boxoffice + ALL advance shows for date <= today + live shows).
      2. Routes live records with date >  today -> '<country> advance/YYYY/MM-DD.json'
         (merges existing advance + live shows so no future show is ever lost).
      3. Scans ALL existing '<country> advance/YYYY/MM-DD.json' where date <= today
         (including today AND any missed past dates from skipped CI runs!) and guarantees
         every single show from advance is seeded into '<country> boxoffice/YYYY/MM-DD.json'.
      4. NEVER deletes or modifies existing advance files during boxoffice rollover.
    """
    live_by_date: Dict[str, List[List]] = defaultdict(list)
    for rec in live_records:
        d = str(rec[IDX_TIME] or "").split("T")[0].strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            live_by_date[d].append(rec)

    advance_files = list_bucket_files(country_dir, "advance")
    rollover_dates = sorted(d for d in advance_files if d <= today_str)
    all_boxoffice_dates = sorted(
        set(rollover_dates) | {d for d in live_by_date if d == today_str}
    )
    all_advance_dates = sorted(d for d in live_by_date if d > today_str)

    stats = {
        "country": country_key,
        "today": today_str,
        "liveRecords": len(live_records),
        "boxofficeFilesTouched": 0,
        "advanceFilesTouched": 0,
        "added": 0,
        "updated": 0,
        "rolledOver": 0,
        "filesWritten": [],
    }

    # A) Box office dates (today + any advance dates <= today) — advance files kept intact!
    for date_str in all_boxoffice_dates:
        seed_records: List[List] = []
        adv_path = advance_files.get(date_str)
        if adv_path:
            adv_map, _ = load_records_map(adv_path)
            seed_records = list(adv_map.values())
            log(
                f"ROLLOVER[{country_key}] {date_str}: seeding {len(seed_records)} "
                f"advance show(s) into boxoffice (advance file preserved)",
                "STEP",
            )

        bo_path = date_to_path(country_dir, "boxoffice", date_str)
        res = merge_and_save(bo_path, live_by_date.get(date_str, []), seed_records=seed_records)
        stats["added"] += res["added"]
        stats["updated"] += res["updated"]
        stats["rolledOver"] += res["rolledOver"]
        if res["written"]:
            stats["boxofficeFilesTouched"] += 1
            stats["filesWritten"].append(os.path.relpath(bo_path, get_data_base()))

    # B) Advance dates (strictly future: date > today)
    for date_str in all_advance_dates:
        adv_path = date_to_path(country_dir, "advance", date_str)
        res = merge_and_save(adv_path, live_by_date[date_str])
        stats["added"] += res["added"]
        stats["updated"] += res["updated"]
        if res["written"]:
            stats["advanceFilesTouched"] += 1
            stats["filesWritten"].append(os.path.relpath(adv_path, get_data_base()))

    return stats


def build_disk_summary() -> Dict:
    """Aggregate totals across ALL boxoffice/ and advance/ JSON files currently on disk."""
    summary: Dict[str, Dict] = {}
    for country_key, cfg in COUNTRIES.items():
        cdir = cfg["dir"]
        c_summary: Dict[str, Dict] = {"boxoffice": {}, "advance": {}}
        totals = {"shows": 0, "seats": 0, "sold": 0, "gross": 0.0, "files": 0}

        for bucket in ("boxoffice", "advance"):
            for date_str, fpath in sorted(list_bucket_files(cdir, bucket).items()):
                rec_map, _ = load_records_map(fpath)
                shows = len(rec_map)
                seats = sum(int(r[IDX_SEATS] or 0) for r in rec_map.values())
                sold = sum(int(r[IDX_SOLD] or 0) for r in rec_map.values())
                gross = round(sum(float(r[IDX_GROSS] or 0.0) for r in rec_map.values()), 2)
                occ = round((sold / seats * 100.0) if seats > 0 else 0.0, 2)
                c_summary[bucket][date_str] = {
                    "shows": shows,
                    "seats": seats,
                    "sold": sold,
                    "gross": gross,
                    "occupancy": occ,
                }
                totals["shows"] += shows
                totals["seats"] += seats
                totals["sold"] += sold
                totals["gross"] = round(totals["gross"] + gross, 2)
                totals["files"] += 1

        totals["occupancy"] = round(
            (totals["sold"] / totals["seats"] * 100.0) if totals["seats"] > 0 else 0.0, 2
        )
        summary[country_key] = {"totals": totals, **c_summary}
    return summary


def save_run_status(chain_statuses: List[Dict], country_stats: List[Dict]) -> None:
    status_dir = os.path.join(get_data_base(), "status")
    os.makedirs(status_dir, exist_ok=True)
    total_added = sum(s["added"] for s in country_stats)
    total_updated = sum(s["updated"] for s in country_stats)
    total_rolled = sum(s["rolledOver"] for s in country_stats)
    files_written = [p for s in country_stats for p in s["filesWritten"]]
    disk_summary = build_disk_summary()

    latest_payload = {
        "updatedAt": datetime.now(timezone.utc).isoformat(),
        "githubRunId": os.environ.get("GITHUB_RUN_ID", ""),
        "defaultAtp": ATP,
        "totals": {
            "added": total_added,
            "updated": total_updated,
            "rolledOver": total_rolled,
            "filesWritten": len(files_written),
        },
        "filesWritten": files_written,
        "countries": country_stats,
        "chains": chain_statuses,
    }
    write_json_atomic(os.path.join(status_dir, "latest.json"), latest_payload, indent=2)

    summary_payload = {
        "updatedAt": latest_payload["updatedAt"],
        "countries": disk_summary,
    }
    write_json_atomic(os.path.join(status_dir, "summary.json"), summary_payload, indent=2)
    log(
        f"{os.path.join(status_dir, 'latest.json')} + summary.json updated "
        f"(+{total_added} new, +{total_rolled} rolled, ~{total_updated} updated, "
        f"{len(files_written)} data files written)",
        "OK",
    )


# ==================================================================
#  MAIN
# ==================================================================
def main():
    started = time.time()
    target_date_override = os.environ.get("TARGET_DATE", "").strip()
    log(
        f"Merged AU+NZ scraper v4 (18 chains/groups + advance-preserving rollover) starting | "
        f"Python {sys.version.split()[0]} | DATA_BASE={get_data_base()} "
        f"| curl_cffi={'yes' if cffi_requests else 'no'} | fallback ATP={ATP}",
        "STEP",
    )
    chain_statuses: List[Dict] = []
    country_stats: List[Dict] = []

    for country_key in ("AU", "NZ"):
        cfg = COUNTRIES[country_key]
        tz = get_tz(country_key)
        today = (
            target_date_override
            if re.match(r"^\d{4}-\d{2}-\d{2}$", target_date_override)
            else datetime.now(tz).strftime("%Y-%m-%d")
        )
        log(f"════════ {cfg['label']} ({country_key}) | today={today} ════════", "STEP")

        records: List[List] = []

        # 1. Hoyts (with REAL per-area ticket pricing!)
        try:
            r, st = run_hoyts(country_key)
            records += r
            chain_statuses.append(st)
        except Exception as e:
            log(f"HOYTS[{country_key}] aborted: {e}", "ERR")
            chain_statuses.append({"chain": f"Hoyts {country_key}", "code": "H", "country": country_key, "ok": False, "shows": 0, "note": str(e)})

        # 2. Event Cinemas (exact event-new-working.py cloudscraper method)
        try:
            r, st = run_event(country_key)
            records += r
            chain_statuses.append(st)
        except Exception as e:
            log(f"EVENT[{country_key}] aborted: {e}", "ERR")
            chain_statuses.append({"chain": f"Event {country_key}", "code": "E", "country": country_key, "ok": False, "shows": 0, "note": str(e)})

        # 3. Indy Systems GraphQL chains (Showbiz AU + Dendy AU)
        for code, icfg in INDY_CHAINS.items():
            if icfg["country"] != country_key:
                continue
            try:
                r, st = run_indy_chain(code)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"{icfg['label']}[{country_key}] aborted: {e}", "ERR")
                chain_statuses.append({"chain": f"{icfg['label']} {country_key}", "code": code, "country": country_key, "ok": False, "shows": 0, "note": str(e)})

        # 4. AU-only chains (Limelight 6/6 live, Palace partial/geo-fenced, Village & Reading diagnostics)
        if country_key == "AU":
            try:
                r, st = run_limelight()
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"LIMELIGHT[AU] aborted: {e}", "ERR")
                chain_statuses.append({"chain": "Limelight Cinemas AU", "code": "L", "country": "AU", "ok": False, "shows": 0, "note": str(e)})

            try:
                r, st = run_palace()
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"PALACE[AU] aborted: {e}", "ERR")
                chain_statuses.append({"chain": "Palace Cinemas AU", "code": "P", "country": "AU", "ok": False, "shows": 0, "note": str(e)})

            try:
                r, st = run_cinema_nova()
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"NOVA[AU] aborted: {e}", "ERR")
                chain_statuses.append({"chain": "Cinema Nova AU", "code": "N", "country": "AU", "ok": False, "shows": 0, "note": str(e)})

            try:
                r, st = run_cineplex_qld()
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"CINEPLEX[AU] aborted: {e}", "ERR")
                chain_statuses.append({"chain": "Cineplex QLD AU", "code": "Q", "country": "AU", "ok": False, "shows": 0, "note": str(e)})

            chain_statuses.append(
                probe_blocked_chain(
                    "I", "IMAX Melbourne AU", "AU",
                    "https://web.imaxmelbourne.com.au/",
                    "IMAX_PROXIES",
                    "Vista Lumos (web.imaxmelbourne.com.au / lumos.website) Cloudflare WAF 403 even in headless Chromium",
                )
            )
            chain_statuses.append(
                probe_blocked_chain(
                    "V", "Village Cinemas AU", "AU",
                    "https://api.villagecinemas.com.au/",
                    "VILLAGE_PROXIES",
                    "Cloudflare WAF 403 block on plain HTTP & headless Chromium",
                )
            )
            chain_statuses.append(
                probe_blocked_chain(
                    "R", "Reading Cinemas AU", "AU",
                    "https://readingcinemas.com.au/static/js/main.92b2c8df.js",
                    "READING_PROXIES",
                    "S3 SPA returns HTML fallback; api.readingcinemas.com.au rejects TLS (alert 40)",
                )
            )
        else:
            try:
                r, st = run_focal_point()
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"FOCAL_POINT[NZ] aborted: {e}", "ERR")
                chain_statuses.append({"chain": "Focal Point Cinema NZ", "code": "F", "country": "NZ", "ok": False, "shows": 0, "note": str(e)})

            chain_statuses.append(
                probe_blocked_chain(
                    "R", "Reading Cinemas NZ", "NZ",
                    "https://readingcinemas.co.nz/",
                    "READING_PROXIES",
                    "Same S3 SPA fallback + unreadable API host as Reading AU",
                )
            )

        # ALWAYS reconcile advance -> boxoffice even if live fetch returned 0 shows!
        cstats = reconcile_and_save_country(
            country_key=country_key,
            country_dir=cfg["dir"],
            today_str=today,
            live_records=records,
        )
        country_stats.append(cstats)

    save_run_status(chain_statuses, country_stats)
    log(f"Done in {time.time() - started:.1f}s", "OK")


if __name__ == "__main__":
    main()
