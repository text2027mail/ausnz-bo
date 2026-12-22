#!/usr/bin/env python3
"""
Merged AU + NZ Indian Cinema Box Office & Advance Booking Scraper (v6).

What's new in v6:
  * Full display chain names in every JSON ("HOYTS", "Event Cinemas", ...) — no short codes
  * INDIAN_TITLE_HINTS loaded from env (.env.example) with a built-in fallback
  * Custom date override (CUSTOM_DATE_FILE > TARGET_DATE > today)
  * build_summaries (movie summary files) merged into the same process
  * All storage guarantees from test_scraper_storage.py still hold

Chains — LIVE (Movies + Shows + Seats + Sold + Real Ticket Prices + Gross):
  HOYTS (AU & NZ)              — cinemaapi + seat-map + real per-area ticket prices
  Showbiz Cinemas AU           — Indy Systems GraphQL
  Dendy Cinemas AU             — Indy Systems GraphQL
  Limelight Cinemas AU         — Vista Browsing + Inertia + /api/seat-plan + /api/ticket-types
  Focal Point Cinema NZ        — Admit-One GlobalColumnData + /prices
  Event Cinemas (AU & NZ)      — cloudscraper stealth + brotli

Partial / proxy-ready:
  Palace Cinemas AU, Village Cinemas AU, Reading Cinemas AU/NZ, IMAX Melbourne AU,
  Cinema Nova AU, Cineplex QLD AU, plus NZ Indy independents

Compact day-wise JSON output:
    <DATA_BASE>/australia boxoffice/YYYY/MM-DD.json
    <DATA_BASE>/australia advance/YYYY/MM-DD.json
    <DATA_BASE>/newzealand boxoffice/YYYY/MM-DD.json
    <DATA_BASE>/newzealand advance/YYYY/MM-DD.json

Record format (array, no keys):
    [movie, id, time, gross, seats, sold, chain_display_name]

Per-movie summary JSON (built automatically at end of run):
    <DATA_BASE>/australia data/<slug>.json
    <DATA_BASE>/newzealand data/<slug>.json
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

try:
    import yaml as _yaml
except ImportError:
    _yaml = None  # type: ignore

import requests
import cloudscraper

try:
    from curl_cffi import requests as cffi_requests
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
        "label": "Majestic Regional Cinemas",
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
    "melbourne", "sydney", "brisbane", "perth",
    "canberra", "byronBay", "ballarat",
]


# ------------------------------------------------------------------
# 1b. Chain display names  (single source of truth)
#     Records and summaries MUST use these names — never short codes.
# ------------------------------------------------------------------
CHAIN_DISPLAY_NAMES: Dict[str, str] = {
    **{code: cfg["label"] for code, cfg in INDY_CHAINS.items()},
    "H": "HOYTS",
    "E": "Event Cinemas",
    "L": "Limelight Cinemas",
    "P": "Palace Cinemas",
    "N": "Cinema Nova",
    "Q": "Cineplex QLD",
    "V": "Village Cinemas",
    "R": "Reading Cinemas",
    "I": "IMAX Melbourne",
    "F": "Focal Point Cinema",
}


def chain_display(code: str) -> str:
    """Short code -> display name (safe fallback)."""
    return CHAIN_DISPLAY_NAMES.get(code, code)


def normalize_chain_src(raw_src: str) -> str:
    """
    Normalize a chain source string into its canonical display name.
    Accepts legacy short codes ('H', 'E', 'S') OR display names
    ('HOYTS', 'Event Cinemas', 'Showbiz Cinemas') — case-insensitive.
    """
    s = str(raw_src or "").strip()
    if not s:
        return s
    for display in CHAIN_DISPLAY_NAMES.values():
        if s.lower() == display.lower():
            return display
    upper = s.upper()
    if upper in CHAIN_DISPLAY_NAMES:
        return CHAIN_DISPLAY_NAMES[upper]
    return s


# ------------------------------------------------------------------
# 2. Global settings
# ------------------------------------------------------------------
KEYWORDS = {"hindi", "tamil", "telugu", "kannada", "malayalam",
            "punjabi", "bengali", "marathi", "gujarati"}
INDIAN_LANG_CODES = {"hi", "ta", "te", "kn", "ml", "pa", "bn", "mr", "gu"}
CINE_INDIA_ATTR = "cine india"


def _load_indian_title_hints() -> Set[str]:
    """Load INDIAN_TITLE_HINTS from env (comma-separated). Falls back to a
    built-in default when the env var is unset or empty."""
    raw = os.environ.get("INDIAN_TITLE_HINTS", "").strip()
    if raw:
        return {h.strip().lower() for h in raw.split(",") if h.strip()}
    return {
        "drishyam: the conclusion",
        "athimanoharam",
        "king",
        "dada",
        "mayan chapter 1 - beyond the shadows",
        "ramayana - rise of a legend",
    }


INDIAN_TITLE_HINTS: Set[str] = _load_indian_title_hints()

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
        "INFO": "INFO ", "OK": "OK   ", "WARN": "WARN ", "ERR": "ERROR",
        "STEP": "STEP ", "NET": "NET  ", "DATA": "DATA ",
    }.get(level, "     ")
    print(f"[{ts}] {tag} {msg}", flush=True)


# ------------------------------------------------------------------
# 2b. Movie title parsing
# ------------------------------------------------------------------
LANG_CANONICAL: Dict[str, str] = {
    "hindi": "Hindi", "tamil": "Tamil", "telugu": "Telugu", "kannada": "Kannada",
    "malayalam": "Malayalam", "punjabi": "Punjabi", "bengali": "Bengali",
    "marathi": "Marathi", "gujarati": "Gujarati", "odia": "Odia", "oriya": "Odia",
    "assamese": "Assamese", "urdu": "Urdu", "bhojpuri": "Bhojpuri",
}
LANG_CODE_TO_NAME: Dict[str, str] = {
    "hi": "Hindi", "ta": "Tamil", "te": "Telugu", "kn": "Kannada",
    "ml": "Malayalam", "pa": "Punjabi", "bn": "Bengali", "mr": "Marathi",
    "gu": "Gujarati", "or": "Odia", "as": "Assamese", "ur": "Urdu",
    "bho": "Bhojpuri",
}
YEAR_TOKEN_RE = re.compile(r"^(19[2-9]\d|20[0-3]\d)$")
META_NOISE_RE = re.compile(
    r"^(?:"
    r"eng(?:lish)?\s*sub(?:titles?|titled)?|with\s+(?:eng(?:lish)?\s*)?sub(?:titles?)?|"
    r"no\s*sub(?:titles?)?|sub(?:titles?|titled)?|cc|oc|dub(?:bed)?|orig(?:inal)?|"
    r"2d|3d|imax|4dx|dolby(?:\s*atmos)?|atmos|hfr|vmax|xtreme(?:screen)?|"
    r"gold\s*class|lux|boutique|screenx|d-?box|luxe|re-?release|rerelease|"
    r"special\s*(?:event|screening|edition)|anniversary(?:\s*edition)?|"
    r"premiere|advance(?:\s*screening)?|unrated|uncut|extended(?:\s*edition)?|"
    r"director'?s?\s*cut|eng(?:lish)?|audio|version|edition"
    r")$",
    re.I,
)
TRAILING_GROUP_RE = re.compile(r"\s*([(\[])([^()\[\]]+)([)\]])\s*$")
TRAILING_DASH_RE = re.compile(r"^(.*?)\s+[-–—]\s+([^–—]+?)\s*$")
TRAILING_COLON_YEAR_RE = re.compile(r"^(.*?)\s*:\s*(19[2-9]\d|20[0-3]\d)\s*$")


def _classify_meta_token(token: str) -> Tuple[bool, Optional[int], List[str], bool]:
    cleaned = re.sub(r"\s+", " ", (token or "").strip())
    if not cleaned:
        return False, None, [], False
    low = cleaned.lower()
    if YEAR_TOKEN_RE.match(low):
        return True, int(low), [], False

    langs: List[str] = []
    subtitled = bool(re.search(r"\bsub(?:titles?|titled)?\b", low))
    residual = low
    for kw, canon in LANG_CANONICAL.items():
        if re.search(rf"\b{re.escape(kw)}\b", residual):
            if canon not in langs:
                langs.append(canon)
            residual = re.sub(rf"\b{re.escape(kw)}\b", " ", residual)
    if langs:
        residual = re.sub(
            r"\b(?:eng(?:lish)?|with|no|sub(?:titles?|titled)?|dub(?:bed)?|orig(?:inal)?|"
            r"audio|version|2d|3d|imax|4dx|dolby|atmos|re-?release|rerelease|cc|oc)\b",
            " ", residual,
        )
        residual = re.sub(r"[\s&+]+", "", residual)
        if not residual:
            return True, None, langs, subtitled

    if low in LANG_CODE_TO_NAME:
        return True, None, [LANG_CODE_TO_NAME[low]], subtitled
    if META_NOISE_RE.match(cleaned):
        return True, None, [], subtitled

    m_yr = re.search(r"\b(19[2-9]\d|20[0-3]\d)\b", low)
    if m_yr:
        yr_val = int(m_yr.group(1))
        rest = re.sub(r"\b(19[2-9]\d|20[0-3]\d)\b", " ", low)
        rest_langs: List[str] = []
        for kw, canon in LANG_CANONICAL.items():
            if re.search(rf"\b{re.escape(kw)}\b", rest):
                if canon not in rest_langs:
                    rest_langs.append(canon)
                rest = re.sub(rf"\b{re.escape(kw)}\b", " ", rest)
        rest = re.sub(
            r"\b(?:eng(?:lish)?|with|no|sub(?:titles?|titled)?|dub(?:bed)?|orig(?:inal)?|"
            r"audio|version|2d|3d|imax|4dx|dolby|atmos|re-?release|rerelease|cc|oc)\b",
            " ", rest,
        )
        rest = re.sub(r"[\s&+,/|\-]+", "", rest)
        if not rest:
            return True, yr_val, rest_langs, subtitled

    return False, None, [], False


def _classify_meta_group(group_text: str) -> Tuple[bool, Optional[int], List[str], bool]:
    parts = [p.strip() for p in re.split(r"[,/|;•]+|\s+-\s+|\s+–\s+", group_text or "") if p.strip()]
    if not parts:
        return False, None, [], False
    year: Optional[int] = None
    langs: List[str] = []
    subtitled = False
    for part in parts:
        ok, p_year, p_langs, p_sub = _classify_meta_token(part)
        if not ok:
            return False, None, [], False
        if p_year is not None and year is None:
            year = p_year
        for lg in p_langs:
            if lg not in langs:
                langs.append(lg)
        if p_sub:
            subtitled = True
    return True, year, langs, subtitled


def canonical_movie_key(name: str) -> str:
    s = (name or "").strip().lower()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = s.replace("&", " and ")
    s = re.sub(r"[–—\-:.,!?'\"()\[\]/]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def parse_movie_title(raw_name: str, extra_langs: Optional[Set[str]] = None) -> Dict:
    raw = re.sub(r"\s+", " ", (raw_name or "").strip())
    working = raw
    year: Optional[int] = None
    languages: List[str] = []
    subtitled = False
    stripped_tags: List[str] = []

    def _add_langs(items: List[str]):
        for lg in items:
            if lg not in languages:
                languages.append(lg)

    for _ in range(8):
        matched_any = False
        m_grp = TRAILING_GROUP_RE.search(working)
        if m_grp:
            prefix = working[: m_grp.start()].strip()
            prefix = re.sub(r"[\s\-–—:]+$", "", prefix).strip()
            inner = m_grp.group(2).strip()
            if prefix:
                ok, g_year, g_langs, g_sub = _classify_meta_group(inner)
                if ok:
                    if g_year is not None and year is None:
                        year = g_year
                    _add_langs(g_langs)
                    subtitled = subtitled or g_sub
                    stripped_tags.append(m_grp.group(0).strip())
                    working = prefix
                    matched_any = True
                    continue
        m_cy = TRAILING_COLON_YEAR_RE.match(working)
        if m_cy:
            prefix = m_cy.group(1).strip()
            if prefix:
                if year is None:
                    year = int(m_cy.group(2))
                stripped_tags.append(f": {m_cy.group(2)}")
                working = prefix
                matched_any = True
                continue
        m_dash = TRAILING_DASH_RE.match(working)
        if m_dash:
            prefix = m_dash.group(1).strip()
            suffix = m_dash.group(2).strip()
            if prefix:
                ok, g_year, g_langs, g_sub = _classify_meta_group(suffix)
                if ok:
                    if g_year is not None and year is None:
                        year = g_year
                    _add_langs(g_langs)
                    subtitled = subtitled or g_sub
                    stripped_tags.append(f"- {suffix}")
                    working = prefix
                    matched_any = True
                    continue
        if not matched_any:
            break

    original = re.sub(r"\s+", " ", working).strip(" -–—:")
    if not original:
        original = raw
    if extra_langs:
        for item in sorted(extra_langs):
            tok = str(item or "").strip().lower()
            if tok in LANG_CANONICAL:
                _add_langs([LANG_CANONICAL[tok]])
            elif tok in LANG_CODE_TO_NAME:
                _add_langs([LANG_CODE_TO_NAME[tok]])
    norm_orig = original.lower()
    if not languages:
        for kw, canon in LANG_CANONICAL.items():
            if re.search(rf"\b{re.escape(kw)}\b", norm_orig):
                _add_langs([canon])

    return {
        "raw": raw,
        "originalTitle": original,
        "canonicalKey": canonical_movie_key(original),
        "year": year,
        "languages": languages,
        "subtitled": subtitled,
        "strippedTags": list(reversed(stripped_tags)),
    }


def normalize_title(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip().lower())


def title_matches_indian(name: str, discovered_keys: Optional[Set[str]] = None) -> bool:
    parsed = parse_movie_title(name)
    norm = normalize_title(name)
    if any(re.search(rf"\b{re.escape(kw)}\b", norm) for kw in KEYWORDS):
        return True
    canon = parsed["canonicalKey"]
    if not canon:
        return False
    if discovered_keys and canon in discovered_keys:
        return True
    hint_keys = {canonical_movie_key(h) for h in INDIAN_TITLE_HINTS}
    return canon in hint_keys


class DiscoveredMovieIndex:
    def __init__(self, static_hints: Optional[Set[str]] = None):
        self._lock = threading.Lock()
        self.entries: Dict[str, Dict] = {}
        self.static_keys: Set[str] = {
            canonical_movie_key(h) for h in (static_hints or INDIAN_TITLE_HINTS) if canonical_movie_key(h)
        }

    @staticmethod
    def _pick_best_display_title(current: str, candidate: str) -> str:
        if not current:
            return candidate
        if not candidate:
            return current
        def score(t: str) -> Tuple[int, int, int]:
            is_mixed = 1 if (t != t.upper() and t != t.lower()) else 0
            has_punct = 2 if ":" in t else (1 if "-" in t else 0)
            return (is_mixed, has_punct, len(t))
        return candidate if score(candidate) > score(current) else current

    def _ensure_entry(self, parsed: Dict) -> Dict:
        key = parsed["canonicalKey"]
        if key not in self.entries:
            self.entries[key] = {
                "canonicalKey": key,
                "originalTitle": parsed["originalTitle"],
                "years": set(),
                "languages": set(),
                "rawVariants": set(),
                "discoveredIn": set(),
                "matchReasons": set(),
                "targetedChains": {},
            }
        entry = self.entries[key]
        entry["originalTitle"] = self._pick_best_display_title(
            entry["originalTitle"], parsed["originalTitle"]
        )
        if parsed.get("raw"):
            entry["rawVariants"].add(parsed["raw"])
        if parsed.get("year") is not None:
            entry["years"].add(int(parsed["year"]))
        for lg in parsed.get("languages") or []:
            entry["languages"].add(lg)
        return entry

    def register_discovery(self, raw_name: str, source_label: str,
                           extra_langs: Optional[Set[str]] = None,
                           reason: str = "keyword") -> Dict:
        parsed = parse_movie_title(raw_name, extra_langs=extra_langs)
        if not parsed["canonicalKey"]:
            return parsed
        with self._lock:
            entry = self._ensure_entry(parsed)
            entry["discoveredIn"].add(source_label)
            if reason:
                entry["matchReasons"].add(reason)
        return parsed

    def discovered_keys(self) -> Set[str]:
        with self._lock:
            return {k for k in self.entries if len(k) >= 3}

    def match_title(self, raw_name: str,
                    extra_langs: Optional[Set[str]] = None) -> Tuple[bool, str, Dict]:
        parsed = parse_movie_title(raw_name, extra_langs=extra_langs)
        norm = normalize_title(raw_name)
        canon = parsed["canonicalKey"]
        if any(re.search(rf"\b{re.escape(kw)}\b", norm) for kw in KEYWORDS):
            return True, "keyword", parsed
        if canon and len(canon) >= 3:
            with self._lock:
                if canon in self.entries:
                    srcs = ", ".join(sorted(self.entries[canon]["discoveredIn"]))
                    return True, f"discovered:{srcs}", parsed
        if canon and canon in self.static_keys:
            return True, "static_hint", parsed
        return False, "", parsed

    def record_chain_hit(self, raw_name: str, chain_label: str, chain_code: str,
                         reason: str, shows: int = 0,
                         extra_langs: Optional[Set[str]] = None) -> Dict:
        parsed = parse_movie_title(raw_name, extra_langs=extra_langs)
        if not parsed["canonicalKey"]:
            return parsed
        with self._lock:
            entry = self._ensure_entry(parsed)
            if reason:
                entry["matchReasons"].add(reason)
            tc = entry["targetedChains"].setdefault(
                chain_label,
                {"code": chain_code, "rawTitles": set(), "shows": 0, "reason": reason},
            )
            if parsed["raw"]:
                tc["rawTitles"].add(parsed["raw"])
            tc["shows"] += int(shows or 0)
            if reason and not tc["reason"]:
                tc["reason"] = reason
        return parsed

    def log_discovery_summary(self, country_key: str) -> None:
        with self._lock:
            items = sorted(self.entries.values(), key=lambda e: e["originalTitle"].lower())
        if not items:
            log(f"DISCOVERY[{country_key}]: 0 titles discovered from primary chains", "INFO")
            return
        log(f"DISCOVERY[{country_key}]: {len(items)} unique original movie(s) resolved:", "STEP")
        for e in items:
            yr = "/".join(str(y) for y in sorted(e["years"])) if e["years"] else "n/a"
            lg = ", ".join(sorted(e["languages"])) if e["languages"] else "n/a"
            srcs = ", ".join(sorted(e["discoveredIn"])) or "static"
            variants = " | ".join(sorted(e["rawVariants"]))
            log(f"  -> '{e['originalTitle']}' [year={yr}, lang={lg}] from [{srcs}] | entries: {variants}", "DATA")

    def log_targeting_report(self, country_key: str) -> None:
        with self._lock:
            items = sorted(self.entries.values(), key=lambda e: e["originalTitle"].lower())
        if not items:
            return
        log(f"TARGET REPORT[{country_key}]: cross-chain match summary", "STEP")
        for e in items:
            yr = "/".join(str(y) for y in sorted(e["years"])) if e["years"] else "n/a"
            lg = ", ".join(sorted(e["languages"])) if e["languages"] else "n/a"
            disc = ", ".join(sorted(e["discoveredIn"])) or "secondary-only"
            if e["targetedChains"]:
                hits = ", ".join(
                    f"{cl} ({meta['code']}: {meta['shows']} show(s))"
                    for cl, meta in sorted(e["targetedChains"].items())
                )
            else:
                hits = "no secondary chain hits"
            log(f"  * '{e['originalTitle']}' [{yr} | {lg}] | found: [{disc}] -> targeted hits: {hits}", "OK")

    def to_list(self) -> List[Dict]:
        with self._lock:
            items = sorted(self.entries.values(), key=lambda e: e["originalTitle"].lower())
            out = []
            for e in items:
                years_sorted = sorted(e["years"])
                out.append({
                    "canonicalKey": e["canonicalKey"],
                    "originalTitle": e["originalTitle"],
                    "year": years_sorted[0] if years_sorted else None,
                    "years": years_sorted,
                    "languages": sorted(e["languages"]),
                    "rawVariants": sorted(e["rawVariants"]),
                    "discoveredIn": sorted(e["discoveredIn"]),
                    "matchReasons": sorted(e["matchReasons"]),
                    "targetedChains": {
                        cl: {
                            "code": meta["code"],
                            "rawTitles": sorted(meta["rawTitles"]),
                            "shows": meta["shows"],
                            "reason": meta["reason"],
                        }
                        for cl, meta in sorted(e["targetedChains"].items())
                    },
                })
            return out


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
# 4. Proxy rotation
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
        log(f"{label}: non-JSON response (status={resp.status_code}, ct={ctype}, ce={cenc})", "ERR")
        log(f"body[:600]={preview!r}", "ERR")
        raise e


# ==================================================================
#  HOYTS (AU + NZ)
# ==================================================================
def hoyts_request(url: str, country_key: str, pool: ProxyPool) -> Dict:
    host = COUNTRIES[country_key]["hoyts_host"]
    last_exc: Optional[Exception] = None
    for attempt in range(RETRY_ATTEMPTS):
        proxy = pool.next_proxy()
        proxy_url = proxy["http"] if proxy else None
        via = proxy_url or "self-IP"
        try:
            r = requests.get(url, headers=build_cors_headers(host),
                             proxies=proxy, timeout=TIMEOUT_HOYTS)
            r.raise_for_status()
            return safe_json(r, f"HOYTS[{country_key}]")
        except Exception as e:
            last_exc = e
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            if status_code == 410:
                raise
            log(f"HOYTS[{country_key}] attempt {attempt + 1}/{RETRY_ATTEMPTS} via {via} failed: {e}", "WARN")
            if proxy_url:
                pool.mark_bad(proxy_url, f"HOYTS[{country_key}]")
            if attempt < RETRY_ATTEMPTS - 1:
                time.sleep(2.0 * (2 ** attempt))
    raise RuntimeError(f"HOYTS[{country_key}] GET failed {url}: {last_exc}")


def hoyts_movie_extra_langs(movie: Dict) -> Set[str]:
    extras: Set[str] = set()
    for field in ("language", "spokenLanguage", "originalLanguage"):
        val = movie.get(field)
        if isinstance(val, str) and val.strip():
            extras.add(val.strip().lower())
    for field in ("genres", "tags", "attributes"):
        vals = movie.get(field)
        if isinstance(vals, list):
            for v in vals:
                if isinstance(v, str) and v.strip():
                    extras.add(v.strip().lower())
                elif isinstance(v, dict):
                    nm = (v.get("name") or v.get("code") or "").strip().lower()
                    if nm:
                        extras.add(nm)
    return extras


def is_hoyts_target_movie(movie: Dict, discovered_keys: Optional[Set[str]] = None) -> Tuple[bool, str, Set[str]]:
    name = (movie.get("name") or "").strip()
    extras = hoyts_movie_extra_langs(movie)
    if any(re.search(rf"\b{re.escape(kw)}\b", name.lower()) for kw in KEYWORDS):
        return True, "keyword", extras
    if any(kw in extras for kw in KEYWORDS):
        return True, "language_meta", extras
    if any(code in extras for code in INDIAN_LANG_CODES):
        return True, "language_code_meta", extras
    if title_matches_indian(name, discovered_keys=discovered_keys):
        return True, "static_hint", extras
    return False, "", extras


def hoyts_parse_seat_map_and_prices(seat_map: Dict, ticket_data: Optional[Dict]) -> Tuple[int, int, float, bool]:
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


def run_hoyts(country_key: str, registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    cfg = COUNTRIES[country_key]
    pool = make_hoyts_pool(country_key)
    status = {
        "chain": f"Hoyts {country_key}",
        "code": chain_display("H"),
        "country": country_key,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": f"Real per-area ticket price (fallback ATP {ATP:.2f})",
        "note": "",
    }
    log(f"HOYTS[{country_key}]: fetching movies", "STEP")
    movies = hoyts_request(f"{cfg['hoyts_cinema']}/movies", country_key, pool)
    disc_keys = registry.discovered_keys() if registry else None
    filtered: List[Dict] = []
    for m in movies:
        if not m.get("vistaId"):
            continue
        matched_ok, reason, extras = is_hoyts_target_movie(m, discovered_keys=disc_keys)
        if not matched_ok:
            continue
        filtered.append(m)
        raw_name = (m.get("name") or "").strip()
        if registry:
            parsed = registry.register_discovery(raw_name, f"Hoyts {country_key}", extra_langs=extras, reason=reason)
        else:
            parsed = parse_movie_title(raw_name, extra_langs=extras)
        log(f"  [HOYTS {country_key}] '{raw_name}' -> original='{parsed['originalTitle']}' "
            f"year={parsed['year'] or 'n/a'} lang={','.join(parsed['languages']) or 'n/a'} via={reason}", "DATA")
    status["moviesMatched"] = len(filtered)
    log(f"HOYTS[{country_key}]: {len(filtered)}/{len(movies)} Indian/special matches", "OK")
    if not filtered:
        status["ok"] = True
        status["note"] = "No matching Indian movies scheduled."
        return [], status

    by_id = {m["vistaId"]: m for m in filtered}
    raw_sessions = hoyts_request(f"{cfg['hoyts_cinema']}/sessions", country_key, pool)
    if isinstance(raw_sessions, dict):
        sessions = next((raw_sessions[k] for k in ("sessions", "items", "data") if isinstance(raw_sessions.get(k), list)), [])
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
                chain_display("H"),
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
    status["note"] = f"Live seat maps + real per-area ticket prices ({live_price_hits}/{len(results)} priced live)."
    log(f"HOYTS[{country_key}]: {len(results)} shows OK ({live_price_hits} live-priced)", "OK")
    return results, status


# ==================================================================
#  EVENT CINEMAS (AU + NZ)
# ==================================================================
def create_event_session() -> cloudscraper.CloudScraper:
    try:
        return cloudscraper.create_scraper(
            browser={"browser": "chrome", "platform": "windows", "mobile": False},
            enable_stealth=True,
            stealth_options={
                "min_delay": 1.0, "max_delay": 4.0,
                "human_like_delays": True, "randomize_headers": True, "browser_quirks": True,
            },
            allow_brotli=True,
        )
    except TypeError as e:
        log(f"cloudscraper-enhanced kwargs rejected ({e}); falling back to base cloudscraper", "WARN")
        scraper = cloudscraper.create_scraper(browser={"browser": "chrome", "platform": "windows"})
        try:
            import brotli  # noqa: F401
            log("brotli decoder available for fallback session", "INFO")
        except ImportError:
            log("brotli package missing - br responses will fail. Install with: pip install brotli", "WARN")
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
            resp = session.request("GET", url, headers=headers,
                                   proxies=proxy, timeout=TIMEOUT_EVENT)
            resp.raise_for_status()
            return safe_json(resp, label)
        except Exception as e:
            last_exc = e
            status_code = getattr(getattr(e, "response", None), "status_code", None)
            log(f"EVENT[{country_key}] attempt {attempt + 1}/{RETRY_ATTEMPTS} via {via} failed "
                f"(status={status_code}) for {url}: {e}", "WARN")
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


def is_event_indian(movie: Dict, discovered_keys: Optional[Set[str]] = None) -> Tuple[bool, str, Set[str]]:
    langs = event_movie_langs(movie)
    if CINE_INDIA_ATTR in langs:
        return True, "cine_india_attr", langs
    if any(kw in langs for kw in KEYWORDS):
        return True, "language_meta", langs
    if any(code in langs for code in INDIAN_LANG_CODES):
        return True, "language_code_meta", langs
    name = (movie.get("Name") or "").strip()
    if any(re.search(rf"\b{re.escape(kw)}\b", name.lower()) for kw in KEYWORDS):
        return True, "keyword", langs
    if title_matches_indian(name, discovered_keys=discovered_keys):
        return True, "discovered_or_hint", langs
    return False, "", langs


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


def run_event(country_key: str, registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    cfg = COUNTRIES[country_key]
    base = cfg["event_base"]
    pool = make_event_pool(country_key)
    status = {
        "chain": f"Event {country_key}",
        "code": chain_display("E"),
        "country": country_key,
        "ok": False,
        "moviesMatched": 0,
        "shows": 0,
        "pricing": "Real Adult price (Data.Tickets) via cloudscraper",
        "note": "",
    }
    log(f"EVENT[{country_key}]: fetching movies", "STEP")
    main_session = create_event_session()
    merged: Dict[int, Dict] = {}
    for path in ("Movies/GetNowShowing", "Movies/GetComingSoon"):
        d = event_request(f"{base}/{path}", main_session, country_key, pool, path)
        for m in (d.get("Data") or {}).get("Movies") or []:
            if m.get("Id") is not None:
                merged[m["Id"]] = m
    disc_keys = registry.discovered_keys() if registry else None
    indian: List[Dict] = []
    for m in merged.values():
        matched_ok, reason, extras = is_event_indian(m, discovered_keys=disc_keys)
        if not matched_ok:
            continue
        indian.append(m)
        raw_name = (m.get("Name") or "").strip()
        if registry:
            parsed = registry.register_discovery(raw_name, f"Event {country_key}", extra_langs=extras, reason=reason)
        else:
            parsed = parse_movie_title(raw_name, extra_langs=extras)
        log(f"  [EVENT {country_key}] '{raw_name}' -> original='{parsed['originalTitle']}' "
            f"year={parsed['year'] or 'n/a'} lang={','.join(parsed['languages']) or 'n/a'} via={reason}", "DATA")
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
        movie_canon = canonical_movie_key(parse_movie_title(movie_name)["originalTitle"])
        dates = event_date_window(movie, country_key)
        chunks = (
            [cinema_ids[i : i + EVENT_CINEMA_CHUNK] for i in range(0, len(cinema_ids), EVENT_CINEMA_CHUNK)]
            if EVENT_CINEMA_CHUNK > 0 else [cinema_ids]
        )
        for chunk in chunks:
            params = "&".join(f"cinemaIds={c}" for c in chunk)
            for d in dates:
                try:
                    res = event_request(f"{base}/Cinemas/GetSessions?{params}&date={d}",
                                        main_session, country_key, pool, f"GetSessions({d})")
                    for m_item in (res.get("Data") or {}).get("Movies") or []:
                        item_name = (m_item.get("Name") or "").strip()
                        item_canon = canonical_movie_key(parse_movie_title(item_name)["originalTitle"])
                        if item_name != movie_name and (not movie_canon or item_canon != movie_canon):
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
            sd = event_request(f"{base}/api/ticketing/session?sessionId={sid}",
                               get_sess(), country_key, pool, f"seat_map({sid})")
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
                chain_display("E"),
            ]
        except Exception as e:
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
                    chain_display("E"),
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
        status["note"] = f"Full seat maps + real Adult prices ({full_seat_hits} full, {avail_only_hits} avail-only)."
    elif avail_only_hits > 0:
        status["pricing"] = "Pending Turnstile bypass (EVENT_PROXIES)"
        status["note"] = f"Shows + live SeatsAvailable saved ({avail_only_hits}); /api/ticketing/session hit Cloudflare Turnstile."
    else:
        status["note"] = "Failed to fetch seat maps or available counts."
    log(f"EVENT[{country_key}]: {len(results)}/{len(tasks)} shows OK (full={full_seat_hits}, avail_only={avail_only_hits})", "OK")
    return results, status


# ==================================================================
#  INDY SYSTEMS GRAPHQL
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


def match_indy_movie(movie: Dict, registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[bool, str, Set[str]]:
    name = (movie.get("name") or "").strip()
    lang = (movie.get("originalLanguage") or "").strip().lower()
    origin = (movie.get("countryOfOrigin") or "").strip().upper()
    extras: Set[str] = {lang} if lang else set()
    if origin == "IN":
        return True, "origin_in", extras
    if lang in INDIAN_LANG_CODES:
        return True, f"lang_meta:{lang}", extras
    if registry is not None:
        ok, reason, _ = registry.match_title(name, extra_langs=extras)
        return ok, reason, extras
    if title_matches_indian(name):
        return True, "keyword_or_hint", extras
    return False, "", extras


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


def run_indy_chain(code: str, registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    cfg = INDY_CHAINS[code]
    label = cfg["label"]
    country_key = cfg["country"]
    url = cfg["graphql_url"]
    origin = url.rsplit("/graphql", 1)[0]
    tz = get_tz(country_key)
    today = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    status = {
        "chain": f"{label} {country_key}",
        "code": chain_display(code),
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
    hit_counts: Dict[Tuple[str, str], Tuple[int, Set[str]]] = {}
    dates = [(today + timedelta(days=i)).strftime("%Y-%m-%d") for i in range(INDY_DAY_WINDOW)]

    for circuit_id, site_id, site_name in cfg["sites"]:
        headers = {
            "Content-Type": "application/json", "Accept": "application/json",
            "Origin": origin, "Referer": f"{origin}/",
            "User-Agent": random.choice(USER_AGENTS),
            "site-id": site_id, "circuit-id": circuit_id, "client-type": "consumer",
        }
        for d in dates:
            try:
                resp = requests.post(url,
                                     json={"query": INDY_QUERY, "variables": {"date": d, "siteIds": [site_id]}},
                                     headers=headers, timeout=TIMEOUT_HOYTS)
                resp.raise_for_status()
                payload = resp.json()
                rows = ((payload.get("data") or {}).get("showingsForDate") or {}).get("data") or []
                for row in rows:
                    mv = row.get("movie") or {}
                    ok, reason, extras = match_indy_movie(mv, registry=registry)
                    if not ok:
                        continue
                    mname = (mv.get("name") or "").strip()
                    seen_movies.add(mname)
                    prev_cnt, prev_extras = hit_counts.get((mname, reason), (0, set()))
                    hit_counts[(mname, reason)] = (prev_cnt + 1, prev_extras | extras)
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
                        mname, int(row["id"]), local_time,
                        round(sold * price, 2), total, sold,
                        chain_display(code),
                    ])
            except Exception as e:
                log(f"{label}[{country_key}] {site_name} @ {d} failed: {e}", "WARN")

    for (mname, reason), (cnt, extras) in sorted(hit_counts.items()):
        if registry:
            parsed = registry.record_chain_hit(mname, f"{label} {country_key}",
                                               chain_display(code), reason, shows=cnt, extra_langs=extras)
        else:
            parsed = parse_movie_title(mname, extra_langs=extras)
        log(f"  [TARGET {label} {country_key}] '{mname}' -> original='{parsed['originalTitle']}' shows={cnt} via={reason}", "DATA")

    status["ok"] = True
    status["moviesMatched"] = len(seen_movies)
    status["shows"] = len(results)
    status["note"] = ("Single GraphQL call per site/date returns ticketsSold, seatsRemaining & real ticket price."
                      if results else "GraphQL endpoint healthy; 0 Indian-language screenings in current window.")
    log(f"{label}[{country_key}]: {len(results)} shows across {len(seen_movies)} Indian titles", "OK")
    return results, status


# ==================================================================
#  LIMELIGHT CINEMAS AU
# ==================================================================
def limelight_parse_seat_plan_and_prices(seat_plan: Dict, ticket_data: Optional[Dict]) -> Tuple[int, int, float]:
    area_prices: Dict[str, float] = {}
    fallback_price = 0.0
    for t in (ticket_data or {}).get("Tickets") or []:
        if (t.get("IsAvailableForLoyaltyMembersOnly") or t.get("IsPackageTicket")
                or t.get("IsComplimentaryTicket") or t.get("IsChildOnlyTicket")):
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


def run_limelight(registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    status = {
        "chain": "Limelight Cinemas AU",
        "code": chain_display("L"),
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

    matched_sessions: List[Tuple[str, str, str, str]] = []
    matched_titles: Set[str] = set()
    hit_reasons: Dict[str, str] = {}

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
            if registry is not None:
                ok, reason, _ = registry.match_title(film_title)
            else:
                ok = title_matches_indian(film_title)
                reason = "keyword_or_hint" if ok else ""
            if not ok:
                continue
            matched_titles.add(film_title)
            hit_reasons[film_title] = reason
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
            br = requests.get(f"{book_base}/session/{sid}?cinemaId={cc}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            m_dp = re.search(r'data-page="([^"]+)"', br.text)
            starts_at = ""
            if m_dp:
                dp = json.loads(htmllib.unescape(m_dp.group(1)))
                raw_st = ((dp.get("props") or {}).get("session") or {}).get("starts_at") or ""
                starts_at = raw_st.replace("Z", "").split(".")[0]
            sp = requests.get(f"{book_base}/api/seat-plan/{cc}/{sid}", headers=hdrs, timeout=TIMEOUT_HOYTS).json()
            td = None
            try:
                td = requests.get(f"{book_base}/api/ticket-types/{cc}/{sid}", headers=hdrs, timeout=TIMEOUT_HOYTS).json()
            except Exception:
                pass
            total, sold, gross = limelight_parse_seat_plan_and_prices(sp, td)
            return [title, int(sid), starts_at, gross, total, sold, chain_display("L")]
        except Exception as e:
            log(f"LIMELIGHT[AU] session {cc}/{sid} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=MAX_WORKERS_LIMELIGHT) as ex:
        futs = [ex.submit(task, item) for item in matched_sessions]
        for f in as_completed(futs):
            rec = f.result()
            if rec:
                results.append(rec)

    by_title_cnt: Dict[str, int] = defaultdict(int)
    for rec in results:
        by_title_cnt[str(rec[0])] += 1
    for tname, reason in sorted(hit_reasons.items()):
        cnt = by_title_cnt.get(tname, 0)
        if registry:
            parsed = registry.record_chain_hit(tname, "Limelight Cinemas AU",
                                               chain_display("L"), reason, shows=cnt)
        else:
            parsed = parse_movie_title(tname)
        log(f"  [TARGET Limelight AU] '{tname}' -> original='{parsed['originalTitle']}' shows={cnt} via={reason}", "DATA")

    status["ok"] = True
    status["shows"] = len(results)
    status["note"] = "Zero-Cloudflare Vista HTML + Inertia + /api/seat-plan + /api/ticket-types."
    log(f"LIMELIGHT[AU]: {len(results)} shows OK across {len(matched_titles)} Indian titles", "OK")
    return results, status


# ==================================================================
#  FOCAL POINT CINEMA NZ
# ==================================================================
def parse_admit_one_seats(html_text: str) -> Tuple[int, int]:
    """
    Parse Admit-One inline `GlobalColumnData` JS array into (total_seats, sold_seats).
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
            if seat_type == "4" and len(s) > 8 and s[8] == 1:
                continue
            total += 1
            if str(s[2]).strip().upper() != "O":
                sold += 1
    return total, sold


def fetch_focal_point_prices(hdrs: Dict[str, str]) -> Tuple[float, float]:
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


def run_focal_point(registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    status = {
        "chain": "Focal Point Cinema NZ",
        "code": chain_display("F"),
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
    hit_reasons: Dict[str, str] = {}
    lock = threading.Lock()

    def task(pc: str) -> Optional[List]:
        try:
            r = requests.get(f"https://fp-havelocknorth.admit-one.eu/seats/{pc}/",
                             headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code != 200:
                return None
            m_title = re.search(r"<title>\s*Focal Point Cinema\s*\(([^)]+)\)\s*</title>", r.text, re.I)
            if not m_title:
                return None
            title = htmllib.unescape(m_title.group(1)).strip()
            if registry is not None:
                ok, reason, _ = registry.match_title(title)
            else:
                ok = title_matches_indian(title)
                reason = "keyword_or_hint" if ok else ""
            if not ok:
                return None
            m_dt = re.search(
                r"\b(\d{1,2}\s+(?:January|February|March|April|May|June|July|August|September|October|November|December)\s+\d{4})\s*\|\s*(\d{1,2}:\d{2})\b",
                r.text, re.I,
            )
            if not m_dt:
                return None
            dt_obj = datetime.strptime(f"{m_dt.group(1)} {m_dt.group(2)}", "%d %B %Y %H:%M")
            iso_time = dt_obj.strftime("%Y-%m-%dT%H:%M:00")
            total, sold = parse_admit_one_seats(r.text)
            if total <= 0:
                return None
            unit_price = price_aft if dt_obj.hour >= 17 else price_bef
            with lock:
                matched_titles.add(title)
                hit_reasons[title] = reason
            return [title, int(pc), iso_time, round(sold * unit_price, 2), total, sold, chain_display("F")]
        except Exception as e:
            log(f"FOCAL_POINT[NZ] perf={pc} failed: {e}", "WARN")
            return None

    with ThreadPoolExecutor(max_workers=6) as ex:
        for rec in ex.map(task, perf_codes):
            if rec:
                results.append(rec)

    by_title_cnt: Dict[str, int] = defaultdict(int)
    for rec in results:
        by_title_cnt[str(rec[0])] += 1
    for tname, reason in sorted(hit_reasons.items()):
        cnt = by_title_cnt.get(tname, 0)
        if registry:
            parsed = registry.record_chain_hit(tname, "Focal Point Cinema NZ",
                                               chain_display("F"), reason, shows=cnt)
        else:
            parsed = parse_movie_title(tname)
        log(f"  [TARGET Focal Point NZ] '{tname}' -> original='{parsed['originalTitle']}' shows={cnt} via={reason}", "DATA")

    status["ok"] = True
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = len(results)
    status["note"] = f"Admit-One GlobalColumnData across {len(perf_codes)} perfCodes; NZ${price_bef:.2f}/NZ${price_aft:.2f}."
    log(f"FOCAL_POINT[NZ]: {len(results)} shows across {len(matched_titles)} Indian titles (scanned {len(perf_codes)} perfCodes)", "OK")
    return results, status


# ==================================================================
#  CINEMA NOVA AU  (partial)
# ==================================================================
def run_cinema_nova(registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    status = {
        "chain": "Cinema Nova AU",
        "code": chain_display("N"),
        "country": "AU",
        "ok": False, "moviesMatched": 0, "shows": 0,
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
            m_t = (re.search(r'<h[123][^>]*class="[^"]*boxout-title[^"]*"[^>]*>([^<]+)</', r.text, re.I)
                   or re.search(r"<title>([^<|]+)", r.text, re.I))
            title = htmllib.unescape(m_t.group(1)).strip() if m_t else ""
            if not title:
                continue
            if registry is not None:
                ok, reason, _ = registry.match_title(title)
            else:
                ok = title_matches_indian(title)
                reason = "keyword_or_hint" if ok else ""
            if not ok:
                continue
            times = re.findall(r'txtSessionId=(\d+).*?<time\s+datetime="([^"]+)"', r.text, re.S | re.I)
            if times:
                matched_titles.add(title)
                shows_found += len(times)
                if registry:
                    parsed = registry.record_chain_hit(title, "Cinema Nova AU",
                                                       chain_display("N"), reason, shows=len(times))
                else:
                    parsed = parse_movie_title(title)
                log(f"  [TARGET Cinema Nova AU] '{title}' -> original='{parsed['originalTitle']}' showtimes={len(times)} via={reason}", "DATA")
        except Exception:
            continue
    status["ok"] = bool(movie_ids)
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = shows_found
    status["note"] = f"Live Vista WebClient ({len(movie_ids)} films); seat maps behind ASP.NET visSelectTickets.aspx."
    log(f"NOVA[AU]: {shows_found} showtimes across {len(matched_titles)} Indian titles", "OK")
    return [], status


# ==================================================================
#  CINEPLEX QLD AU  (partial)
# ==================================================================
def run_cineplex_qld(registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    status = {
        "chain": "Cineplex QLD AU",
        "code": chain_display("Q"),
        "country": "AU",
        "ok": False, "moviesMatched": 0, "shows": 0,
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
        if registry is not None:
            ok, reason, _ = registry.match_title(title)
        else:
            ok = title_matches_indian(title)
            reason = "keyword_or_hint" if ok else ""
        if not ok:
            continue
        matched_titles.add(title)
        cnt = 0
        try:
            sr = requests.get(
                f"https://www.cineplex.com.au/Movie/GetMovieSessions?id={mid}&date={today}&cinemaLocation=SouthBank",
                headers={**ajax_hdrs, "Referer": f"https://www.cineplex.com.au/Movie/{mid}"},
                timeout=TIMEOUT_HOYTS,
            )
            if sr.status_code == 200:
                cnt = len(set(re.findall(r"/booking/(\d+)", sr.text)))
                shows_found += cnt
        except Exception:
            pass
        if registry:
            parsed = registry.record_chain_hit(title, "Cineplex QLD AU",
                                               chain_display("Q"), reason, shows=cnt)
        else:
            parsed = parse_movie_title(title)
        log(f"  [TARGET Cineplex QLD AU] '{title}' -> original='{parsed['originalTitle']}' showtimes={cnt} via={reason}", "DATA")

    status["ok"] = bool(movies)
    status["moviesMatched"] = len(matched_titles)
    status["shows"] = shows_found
    status["note"] = f"Live AJAX showtimes ({len(movies)} films); seat maps require login."
    log(f"CINEPLEX[AU]: {shows_found} showtimes across {len(matched_titles)} Indian titles", "OK")
    return [], status


# ==================================================================
#  PALACE CINEMAS AU  (partial)
# ==================================================================
def run_palace(registry: Optional[DiscoveredMovieIndex] = None) -> Tuple[List[List], Dict]:
    status = {
        "chain": "Palace Cinemas AU",
        "code": chain_display("P"),
        "country": "AU",
        "ok": False, "moviesMatched": 0, "shows": 0,
        "pricing": "Requires AU proxy (geo-fenced checkout)",
        "note": "",
    }
    if os.environ.get("ENABLE_PALACE", "1").strip() == "0":
        status["note"] = "Disabled via ENABLE_PALACE=0"
        return [], status
    api_base = "https://prod-api.palace-cinemas.workers.dev"
    hdrs = {"User-Agent": random.choice(USER_AGENTS)}
    log("PALACE[AU]: checking Workers API for Indian movies across 7 localities", "STEP")
    slugs: Dict[str, Tuple[str, str]] = {}
    for loc in PALACE_LOCALITIES:
        try:
            r = requests.get(f"{api_base}/movies?locality={loc}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            if r.status_code != 200:
                continue
            for m in r.json():
                title = m.get("title") or ""
                if registry is not None:
                    ok, reason, _ = registry.match_title(title)
                else:
                    ok = title_matches_indian(title)
                    reason = "keyword_or_hint" if ok else ""
                if ok and m.get("slug"):
                    slugs[m["slug"]] = (title, reason)
        except Exception as e:
            log(f"PALACE[AU] locality {loc} failed: {e}", "WARN")

    status["moviesMatched"] = len(slugs)
    if not slugs:
        status["ok"] = True
        status["note"] = "Workers API healthy; 0 Indian titles currently listed."
        return [], status

    sessions_found = 0
    for slug, (title, reason) in slugs.items():
        cnt = 0
        try:
            r = requests.get(f"https://www.palacecinemas.com.au/movies/{slug}", headers=hdrs, timeout=TIMEOUT_HOYTS)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', r.text, re.S)
            if m:
                nd = json.loads(m.group(1))
                for mv in (nd.get("props") or {}).get("pageProps", {}).get("sessions") or []:
                    cnt += len(mv.get("sessions") or [])
                sessions_found += cnt
        except Exception:
            pass
        if registry:
            parsed = registry.record_chain_hit(title, "Palace Cinemas AU",
                                               chain_display("P"), reason, shows=cnt)
        else:
            parsed = parse_movie_title(title)
        log(f"  [TARGET Palace AU] '{title}' -> original='{parsed['originalTitle']}' showtimes={cnt} via={reason}", "DATA")

    status["ok"] = True
    status["shows"] = sessions_found
    status["note"] = f"Discovered {sessions_found} showtimes; checkout geo-fenced (HTTP 403). Set PALACE_PROXIES for AU exit IP."
    log(f"PALACE[AU]: {len(slugs)} Indian titles, {sessions_found} showtimes", "OK")
    return [], status


# ==================================================================
#  DIAGNOSTIC HOOKS — Village / Reading / IMAX
# ==================================================================
def probe_blocked_chain(code: str, name: str, country: str, url: str,
                        env_proxy_var: str, reason: str) -> Dict:
    pool = env_pool(env_proxy_var)
    proxy = pool.next_proxy()
    sess = cffi_requests.Session(impersonate="chrome") if cffi_requests is not None else create_event_session()
    st_code = None
    try:
        r = sess.get(url, headers={"User-Agent": random.choice(USER_AGENTS)},
                     proxies=proxy, timeout=15)
        st_code = r.status_code
    except Exception as e:
        st_code = str(e)[:60]
    return {
        "chain": name,
        "code": chain_display(code),
        "country": country,
        "ok": False, "moviesMatched": 0, "shows": 0,
        "pricing": "Blocked",
        "note": f"{reason} (probe={st_code}; proxy={'set' if proxy else 'unset via ' + env_proxy_var})",
    }


# ==================================================================
#  STORAGE — merge, atomic write, guaranteed advance -> boxoffice rollover
# ==================================================================
DATE_FILE_RE = re.compile(r"^(\d{4})[/\\](\d{2}-\d{2})\.json$")


def get_data_base() -> str:
    base = os.environ.get("DATA_BASE", ".").strip()
    return base or "."


def date_to_path(country_dir: str, bucket: str, date_str: str) -> str:
    return os.path.join(get_data_base(), f"{country_dir} {bucket}",
                        date_str[:4], f"{date_str[5:]}.json")


def load_records_map(path: str) -> Tuple[Dict[str, List], bool]:
    """
    Load a compact day-wise JSON file into a dict keyed by 'CHAIN:ID'.
    Normalizes legacy short codes ('H') to display names ('HOYTS').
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
                src = normalize_chain_src(r[IDX_SRC])
                key = f"{src}:{r[IDX_ID]}"
                records[key] = [
                    str(r[IDX_MOVIE] or ""),
                    r[IDX_ID],
                    str(r[IDX_TIME] or ""),
                    round(float(r[IDX_GROSS] or 0.0), 2),
                    int(r[IDX_SEATS] or 0),
                    int(r[IDX_SOLD] or 0),
                    src,
                ]
        return records, True
    except Exception as e:
        log(f"Read failed {path}: {e}", "WARN")
        return records, False


def merge_record(old: List, new: List) -> Tuple[List, bool]:
    """
    Safely merge a newly fetched record into an existing stored record.
    Never wipes recorded sales with a degraded fallback. Allows real refunds.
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


def merge_and_save(path: str, new_records: List[List],
                   seed_records: Optional[List[List]] = None) -> Dict:
    file_existed = os.path.exists(path)
    existing, loaded_ok = load_records_map(path)
    if file_existed and not loaded_ok and not new_records and not seed_records:
        return {"path": path, "added": 0, "updated": 0, "rolledOver": 0,
                "total": 0, "written": False}
    added = updated = rolled_over = 0

    # 1. Seed from advance/ first
    for rec in seed_records or []:
        if not isinstance(rec, list) or len(rec) < 7:
            continue
        norm_rec = [
            str(rec[IDX_MOVIE] or ""), rec[IDX_ID], str(rec[IDX_TIME] or ""),
            round(float(rec[IDX_GROSS] or 0.0), 2),
            int(rec[IDX_SEATS] or 0), int(rec[IDX_SOLD] or 0),
            normalize_chain_src(rec[IDX_SRC]),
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

    # 2. Merge live
    for rec in new_records:
        if not isinstance(rec, list) or len(rec) < 7:
            continue
        norm_rec = [
            str(rec[IDX_MOVIE] or ""), rec[IDX_ID], str(rec[IDX_TIME] or ""),
            round(float(rec[IDX_GROSS] or 0.0), 2),
            int(rec[IDX_SEATS] or 0), int(rec[IDX_SOLD] or 0),
            normalize_chain_src(rec[IDX_SRC]),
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
    log(f"{path}: +{added} new, +{rolled_over} rolled, ~{updated} updated, "
        f"total={len(existing)}, sold={total_sold}, gross=${total_gross:.2f}"
        + (" [saved]" if written else " [unchanged]"), "OK")
    return {"path": path, "added": added, "updated": updated,
            "rolledOver": rolled_over, "total": len(existing),
            "sold": total_sold, "gross": total_gross, "written": written}


def list_bucket_files(country_dir: str, bucket: str) -> Dict[str, str]:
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


def reconcile_and_save_country(country_key: str, country_dir: str, today_str: str,
                               live_records: List[List]) -> Dict:
    live_by_date: Dict[str, List[List]] = defaultdict(list)
    for rec in live_records:
        d = str(rec[IDX_TIME] or "").split("T")[0].strip()
        if re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            live_by_date[d].append(rec)

    advance_files = list_bucket_files(country_dir, "advance")
    rollover_dates = sorted(d for d in advance_files if d <= today_str)
    all_boxoffice_dates = sorted(set(rollover_dates) | {d for d in live_by_date if d == today_str})
    all_advance_dates = sorted(d for d in live_by_date if d > today_str)

    stats = {
        "country": country_key, "today": today_str,
        "liveRecords": len(live_records),
        "boxofficeFilesTouched": 0, "advanceFilesTouched": 0,
        "added": 0, "updated": 0, "rolledOver": 0, "filesWritten": [],
    }

    for date_str in all_boxoffice_dates:
        seed_records: List[List] = []
        adv_path = advance_files.get(date_str)
        if adv_path:
            adv_map, _ = load_records_map(adv_path)
            seed_records = list(adv_map.values())
            log(f"ROLLOVER[{country_key}] {date_str}: seeding {len(seed_records)} "
                f"advance show(s) into boxoffice", "STEP")
        bo_path = date_to_path(country_dir, "boxoffice", date_str)
        res = merge_and_save(bo_path, live_by_date.get(date_str, []), seed_records=seed_records)
        stats["added"] += res["added"]
        stats["updated"] += res["updated"]
        stats["rolledOver"] += res["rolledOver"]
        if res["written"]:
            stats["boxofficeFilesTouched"] += 1
            stats["filesWritten"].append(os.path.relpath(bo_path, get_data_base()))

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
                c_summary[bucket][date_str] = {"shows": shows, "seats": seats,
                                               "sold": sold, "gross": gross, "occupancy": occ}
                totals["shows"] += shows
                totals["seats"] += seats
                totals["sold"] += sold
                totals["gross"] = round(totals["gross"] + gross, 2)
                totals["files"] += 1
        totals["occupancy"] = round((totals["sold"] / totals["seats"] * 100.0)
                                    if totals["seats"] > 0 else 0.0, 2)
        summary[country_key] = {"totals": totals, **c_summary}
    return summary


def save_run_status(chain_statuses: List[Dict], country_stats: List[Dict],
                    movie_discovery: Optional[Dict[str, List[Dict]]] = None) -> None:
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
            "added": total_added, "updated": total_updated,
            "rolledOver": total_rolled, "filesWritten": len(files_written),
        },
        "filesWritten": files_written,
        "countries": country_stats,
        "chains": chain_statuses,
        "movieDiscovery": movie_discovery or {},
    }
    write_json_atomic(os.path.join(status_dir, "latest.json"), latest_payload, indent=2)

    summary_payload = {
        "updatedAt": latest_payload["updatedAt"],
        "countries": disk_summary,
    }
    write_json_atomic(os.path.join(status_dir, "summary.json"), summary_payload, indent=2)
    log(f"{os.path.join(status_dir, 'latest.json')} + summary.json updated "
        f"(+{total_added} new, +{total_rolled} rolled, ~{total_updated} updated)", "OK")


# ==================================================================
#  BUILD SUMMARIES  (merged from build_summaries.py)
#  Runs automatically at the end of every scrape.
#  Outputs:
#     <DATA_BASE>/australia data/<slug>.json
#     <DATA_BASE>/newzealand data/<slug>.json
# ==================================================================
PRIMARY_CHAIN_BUCKETS = ("HOYTS", "Event Cinemas")


def movie_slug(raw_name: str) -> str:
    parsed = parse_movie_title(raw_name or "")
    base = parsed.get("originalTitle") or raw_name or ""
    s = base.strip().lower()
    s = s.replace("’", "").replace("‘", "").replace("'", "")
    s = s.replace("&", " and ")
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s


def pick_display_name(slug_names: Dict[str, int]) -> str:
    if not slug_names:
        return ""
    cleaned: Dict[str, int] = {}
    for raw, count in slug_names.items():
        c = re.sub(r"\s*\([^)]*\)\s*$", "", raw).strip()
        if c:
            cleaned[c] = cleaned.get(c, 0) + count
    if not cleaned:
        return next(iter(slug_names))
    return max(cleaned.items(), key=lambda kv: (kv[1], -len(kv[0]), kv[0]))[0]


def _summary_empty_stats() -> Dict:
    out = {"shows": 0, "seats": 0, "sold": 0, "gross": 0.0}
    for name in PRIMARY_CHAIN_BUCKETS:
        out[name] = {"shows": 0, "seats": 0, "sold": 0, "gross": 0.0}
    return out


def _summary_add_to_stats(stats: Dict, src: str, seats: int, sold: int, gross: float) -> None:
    stats["shows"] += 1
    stats["seats"] += seats
    stats["sold"] += sold
    stats["gross"] += gross
    if src in PRIMARY_CHAIN_BUCKETS:
        stats[src]["shows"] += 1
        stats[src]["seats"] += seats
        stats[src]["sold"] += sold
        stats[src]["gross"] += gross


def _summary_finalize_stats(stats: Dict) -> Dict:
    stats["gross"] = round(stats["gross"], 2)
    for name in PRIMARY_CHAIN_BUCKETS:
        stats[name]["gross"] = round(stats[name]["gross"], 2)
    return stats


def load_country_summary_records(country_dir: str) -> List[List]:
    by_key: Dict[str, List] = {}
    for path in sorted(list_bucket_files(country_dir, "advance").values()):
        m, _ = load_records_map(path)
        for k, v in m.items():
            by_key[k] = v
    for path in sorted(list_bucket_files(country_dir, "boxoffice").values()):
        m, _ = load_records_map(path)
        for k, v in m.items():
            by_key[k] = v
    return list(by_key.values())


def build_movie_summaries(records: List[List]) -> Dict[str, Dict]:
    slug_names: Dict[str, Dict[str, int]] = defaultdict(lambda: defaultdict(int))
    slug_days: Dict[str, Dict[str, Dict]] = defaultdict(lambda: defaultdict(_summary_empty_stats))

    for r in records:
        raw_name = (r[IDX_MOVIE] or "").strip()
        if not raw_name:
            continue
        slug = movie_slug(raw_name)
        if not slug:
            continue
        slug_names[slug][raw_name] += 1
        date = (r[IDX_TIME] or "").split("T")[0]
        if not date:
            continue
        src = normalize_chain_src(r[IDX_SRC])
        gross = float(r[IDX_GROSS] or 0.0)
        seats = int(r[IDX_SEATS] or 0)
        sold = int(r[IDX_SOLD] or 0)
        _summary_add_to_stats(slug_days[slug][date], src, seats, sold, gross)

    summaries: Dict[str, Dict] = {}
    for slug, days_map in slug_days.items():
        display = pick_display_name(slug_names[slug])
        days_out: Dict[str, Dict] = {}
        totals = _summary_empty_stats()
        for date in sorted(days_map.keys()):
            day_stats = _summary_finalize_stats(days_map[date])
            days_out[date] = day_stats
            totals["shows"] += day_stats["shows"]
            totals["seats"] += day_stats["seats"]
            totals["sold"] += day_stats["sold"]
            totals["gross"] += day_stats["gross"]
            for name in PRIMARY_CHAIN_BUCKETS:
                totals[name]["shows"] += day_stats[name]["shows"]
                totals[name]["seats"] += day_stats[name]["seats"]
                totals[name]["sold"] += day_stats[name]["sold"]
                totals[name]["gross"] += day_stats[name]["gross"]
        _summary_finalize_stats(totals)
        summaries[slug] = {"movie": display, "days": days_out, "totals": totals}
    return summaries


def save_movie_summaries(summaries: Dict[str, Dict], out_dir: str) -> None:
    os.makedirs(out_dir, exist_ok=True)
    for fname in os.listdir(out_dir):
        if fname.endswith(".json"):
            try:
                os.remove(os.path.join(out_dir, fname))
            except OSError:
                pass
    for slug, data in summaries.items():
        path = os.path.join(out_dir, f"{slug}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, separators=(",", ":"), ensure_ascii=False)
    log(f"  {out_dir}: wrote {len(summaries)} movie summary file(s)", "OK")


def run_build_summaries() -> None:
    log("Building per-movie summaries...", "STEP")
    for country_key, cfg in COUNTRIES.items():
        cdir = cfg["dir"]
        records = load_country_summary_records(cdir)
        if not records:
            log(f"  {country_key}: no records — skipping summary build", "INFO")
            continue
        summaries = build_movie_summaries(records)
        out_dir = os.path.join(get_data_base(), f"{cdir} data")
        save_movie_summaries(summaries, out_dir)
    log("Per-movie summaries complete.", "OK")


# ==================================================================
#  CUSTOM DATE OVERRIDE (CUSTOM_DATE_FILE / TARGET_DATE / today)
# ==================================================================
def _parse_custom_date_yaml_naive(text: str) -> List[str]:
    dates: List[str] = []
    in_dates = False
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("dates:"):
            in_dates = True
            continue
        if in_dates and stripped.startswith("-"):
            val = stripped[1:].strip().strip('"').strip("'")
            if re.match(r"^\d{4}-\d{2}-\d{2}$", val):
                dates.append(val)
    return dates


def load_custom_date_config() -> Tuple[Optional[str], bool]:
    """Return (date_str, filter_records) from CUSTOM_DATE_FILE YAML."""
    path = os.environ.get("CUSTOM_DATE_FILE", "").strip()
    if not path or not os.path.exists(path):
        return None, False
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except OSError as e:
        log(f"custom date file unreadable: {e}", "WARN")
        return None, False

    dates: List[str] = []
    filter_records = True
    if _yaml is not None:
        try:
            data = _yaml.safe_load(text) or {}
            dates = list(data.get("dates") or [])
            filter_records = bool(data.get("filter_records", True))
        except Exception:
            dates = _parse_custom_date_yaml_naive(text)
    else:
        dates = _parse_custom_date_yaml_naive(text)

    if not dates:
        log(f"custom date file has no valid dates: {path}", "WARN")
        return None, False

    d = str(dates[0]).strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
        log(f"custom date file first date invalid: {d!r}", "WARN")
        return None, False
    return d, filter_records


# ==================================================================
#  MAIN
# ==================================================================
def main():
    started = time.time()

    custom_date, filter_records = load_custom_date_config()
    if custom_date:
        log(f"Custom date override active: {custom_date} (filter_records={filter_records})", "STEP")

    target_date_override = (custom_date or os.environ.get("TARGET_DATE", "").strip())

    log(
        f"Merged AU+NZ scraper v6 (display chain names + merged summaries + custom date) starting | "
        f"Python {sys.version.split()[0]} | DATA_BASE={get_data_base()} "
        f"| curl_cffi={'yes' if cffi_requests else 'no'} | fallback ATP={ATP}",
        "STEP",
    )
    chain_statuses: List[Dict] = []
    country_stats: List[Dict] = []
    movie_discovery: Dict[str, List[Dict]] = {}

    for country_key in ("AU", "NZ"):
        cfg = COUNTRIES[country_key]
        tz = get_tz(country_key)
        today = (target_date_override
                 if re.match(r"^\d{4}-\d{2}-\d{2}$", target_date_override)
                 else datetime.now(tz).strftime("%Y-%m-%d"))
        log(f"════════ {cfg['label']} ({country_key}) | today={today} ════════", "STEP")

        records: List[List] = []
        registry = DiscoveredMovieIndex(INDIAN_TITLE_HINTS)

        # 1. HOYTS
        try:
            r, st = run_hoyts(country_key, registry=registry)
            records += r
            chain_statuses.append(st)
        except Exception as e:
            log(f"HOYTS[{country_key}] aborted: {e}", "ERR")
            chain_statuses.append({
                "chain": f"Hoyts {country_key}", "code": chain_display("H"),
                "country": country_key, "ok": False, "shows": 0, "note": str(e),
            })

        # 2. Event Cinemas
        try:
            r, st = run_event(country_key, registry=registry)
            records += r
            chain_statuses.append(st)
        except Exception as e:
            log(f"EVENT[{country_key}] aborted: {e}", "ERR")
            chain_statuses.append({
                "chain": f"Event {country_key}", "code": chain_display("E"),
                "country": country_key, "ok": False, "shows": 0, "note": str(e),
            })

        registry.log_discovery_summary(country_key)

        # 3. Indy GraphQL chains
        for code, icfg in INDY_CHAINS.items():
            if icfg["country"] != country_key:
                continue
            try:
                r, st = run_indy_chain(code, registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"{icfg['label']}[{country_key}] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": f"{icfg['label']} {country_key}", "code": chain_display(code),
                    "country": country_key, "ok": False, "shows": 0, "note": str(e),
                })

        # 4. Country-specific secondary chains
        if country_key == "AU":
            try:
                r, st = run_limelight(registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"LIMELIGHT[AU] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": "Limelight Cinemas AU", "code": chain_display("L"),
                    "country": "AU", "ok": False, "shows": 0, "note": str(e),
                })
            try:
                r, st = run_palace(registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"PALACE[AU] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": "Palace Cinemas AU", "code": chain_display("P"),
                    "country": "AU", "ok": False, "shows": 0, "note": str(e),
                })
            try:
                r, st = run_cinema_nova(registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"NOVA[AU] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": "Cinema Nova AU", "code": chain_display("N"),
                    "country": "AU", "ok": False, "shows": 0, "note": str(e),
                })
            try:
                r, st = run_cineplex_qld(registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"CINEPLEX[AU] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": "Cineplex QLD AU", "code": chain_display("Q"),
                    "country": "AU", "ok": False, "shows": 0, "note": str(e),
                })
            chain_statuses.append(probe_blocked_chain(
                "I", "IMAX Melbourne AU", "AU",
                "https://web.imaxmelbourne.com.au/", "IMAX_PROXIES",
                "Vista Lumos Cloudflare WAF 403 even in headless Chromium"))
            chain_statuses.append(probe_blocked_chain(
                "V", "Village Cinemas AU", "AU",
                "https://api.villagecinemas.com.au/", "VILLAGE_PROXIES",
                "Cloudflare WAF 403 block on plain HTTP & headless Chromium"))
            chain_statuses.append(probe_blocked_chain(
                "R", "Reading Cinemas AU", "AU",
                "https://readingcinemas.com.au/static/js/main.92b2c8df.js", "READING_PROXIES",
                "S3 SPA returns HTML fallback; api.readingcinemas.com.au rejects TLS"))
        else:
            try:
                r, st = run_focal_point(registry=registry)
                records += r
                chain_statuses.append(st)
            except Exception as e:
                log(f"FOCAL_POINT[NZ] aborted: {e}", "ERR")
                chain_statuses.append({
                    "chain": "Focal Point Cinema NZ", "code": chain_display("F"),
                    "country": "NZ", "ok": False, "shows": 0, "note": str(e),
                })
            chain_statuses.append(probe_blocked_chain(
                "R", "Reading Cinemas NZ", "NZ",
                "https://readingcinemas.co.nz/", "READING_PROXIES",
                "Same S3 SPA fallback + unreadable API host as Reading AU"))

        registry.log_targeting_report(country_key)
        movie_discovery[country_key] = registry.to_list()

        # Optional: filter live records to the custom date only
        if filter_records and target_date_override and re.match(r"^\d{4}-\d{2}-\d{2}$", target_date_override):
            before = len(records)
            records = [
                r for r in records
                if str(r[IDX_TIME] or "").split("T")[0] == target_date_override
            ]
            log(f"Date filter [{country_key}]: {len(records)}/{before} records match {target_date_override}", "INFO")

        cstats = reconcile_and_save_country(
            country_key=country_key,
            country_dir=cfg["dir"],
            today_str=today,
            live_records=records,
        )
        country_stats.append(cstats)

    save_run_status(chain_statuses, country_stats, movie_discovery=movie_discovery)
    run_build_summaries()
    log(f"Done in {time.time() - started:.1f}s", "OK")


if __name__ == "__main__":
    main()
