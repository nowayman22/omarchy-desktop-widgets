#!/usr/bin/env python3
"""Desktop-layer weather, status, currency, DeepSeek, disk, app, calendar,
battery and YouTube widgets.

Nine layer-shell surfaces are created per monitor on the Hyprland "bottom"
layer: above the wallpaper, below normal windows, visible on every workspace.
They drift like bubbles with spring, damping and collision physics, settle
still when movement dies down, and can be dragged with the mouse. Animation
pauses while an application is visible on the active workspace. A small
top-center control toggles the bubble effect and exposes a gear options panel.
Everything is drawn with alpha equal to the configured opacity.
"""

from __future__ import annotations

import calendar
import datetime
import fcntl
import heapq
import json
import logging
from logging.handlers import RotatingFileHandler
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

import cairo

try:
    import evdev as evdev_module
except Exception:  # Optional runtime dependency for global mouse release.
    evdev_module = None
# Keep the layer surface geometry in output pixels (Hyprland output scale is 1
# on this build) instead of inheriting the global 1.5 GTK text scale.
os.environ["GDK_BACKEND"] = "wayland"
os.environ["GDK_SCALE"] = "1"
os.environ["GDK_DPI_SCALE"] = "1"

import gi

gi.require_version("Gdk", "3.0")
gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
try:
    gi.require_version("GioUnix", "2.0")
    from gi.repository import GioUnix
except Exception:
    GioUnix = None

from gi.repository import Gdk, Gio, GLib, Gtk, GtkLayerShell, Pango

SCRIPT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = SCRIPT_DIR / "config.json"
STATE_PATH = SCRIPT_DIR / "state.json"
THEME_COLORS_PATH = (
    Path.home() / ".config" / "omarchy" / "current" / "theme" / "colors.toml"
)
CACHE_DIR = Path.home() / ".cache" / "omarchy-desktop-widgets"
WEATHER_CACHE_PATH = CACHE_DIR / "weather.json"
CURRENCY_CACHE_PATH = CACHE_DIR / "currency.json"
DISK_CACHE_PATH = CACHE_DIR / "disk.json"
DEEPSEEK_STATE_PATH = Path.home() / ".cache" / "deepseek-usage" / "state.json"
LOCK_PATH = CACHE_DIR / "instance.lock"

CACHE_DIR.mkdir(parents=True, exist_ok=True)

LOGGER = logging.getLogger("omarchy-desktop-widgets")
LOGGER.setLevel(logging.INFO)
if not LOGGER.handlers:
    _handler = RotatingFileHandler(
        CACHE_DIR / "widgets.log", maxBytes=256 * 1024, backupCount=1
    )
    _handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    )
    LOGGER.addHandler(_handler)

WIDGET_OPTIONS = (
    ("weather", "Weather"),
    ("status", "PC Status"),
    ("currency", "Currency"),
    ("deepseek", "DeepSeek"),
    ("disk", "Disk"),
    ("apps", "Custom Apps"),
    ("calendar", "Calendar"),
    ("battery", "Battery"),
    ("youtube", "YouTube"),
)

CUSTOM_APP_FILES = (
    "Odysseus.desktop",
    "capcut.desktop",
    "converter.desktop",
    "deepseek-harness.desktop",
    "file-organizer.desktop",
    "flowchart-automation.desktop",
    "midgard-survivors.desktop",
    "openvpn-manager.desktop",
    "ragnarok-offline.desktop",
    "suumo-scout.desktop",
    "uaro.desktop",
    "windows-vm.desktop",
)

DEFAULT_CONFIG = {
    "opacity": 0.97,
    "widget_visibility": {
        key: True for key, _label in WIDGET_OPTIONS
    },
    "bubbles_enabled": True,
    "bubble_spring": 0.35,
    "bubble_damping": 0.80,
    "bubble_wander": 22.0,
    "bubble_swirl": 0.018,
    "bubble_max_speed": 190.0,
    "bubble_bounce": 0.78,
    "bubble_rest_speed": 5.0,
    "bubble_rest_delay": 1.2,
    "weather_refresh_seconds": 600,
    "system_refresh_seconds": 2,
    "battery_refresh_seconds": 2,
    "youtube_download_dir": "~/Downloads/YouTube",
    "currency_refresh_seconds": 1800,
    "deepseek_refresh_seconds": 60,
    "deepseek_window_hours": 24,
    "disk_refresh_seconds": 10,
    "disk_scan_refresh_seconds": 3600,
    "disk_scan_paths": ["~"],
    "disk_top_files": 8,
    "disk_max_mounts": 4,
    "top_process_count": 5,
    "custom_apps": list(CUSTOM_APP_FILES),
    "weather": [
        {"label": "Current location", "auto": True},
        {
            "label": "Toronto, Canada",
            "latitude": 43.6532,
            "longitude": -79.3832,
        },
    ],
    "margins": {"top": 44, "bottom": 32, "left": 32, "right": 32},
}

# (config key, label, minimum, maximum, slider step, displayed decimals)
BUBBLE_OPTION_DEFS = (
    ("bubble_spring", "Spring", 0.05, 1.0, 0.01, 2),
    ("bubble_damping", "Damping", 0.10, 2.0, 0.01, 2),
    ("bubble_wander", "Wander", 0.0, 60.0, 1.0, 1),
    ("bubble_swirl", "Swirl", 0.0, 0.06, 0.001, 3),
    ("bubble_max_speed", "Max speed", 40.0, 400.0, 5.0, 0),
    ("bubble_bounce", "Bounce", 0.20, 1.0, 0.01, 2),
    ("bubble_rest_speed", "Rest speed", 1.0, 20.0, 0.5, 1),
    ("bubble_rest_delay", "Rest delay", 0.2, 5.0, 0.1, 1),
    ("opacity", "Opacity", 0.30, 1.0, 0.01, 2),
)
BUBBLE_OPTION_MAP = {entry[0]: entry for entry in BUBBLE_OPTION_DEFS}

# Bank of Canada Valet daily series: CAD per USD and CAD per JPY.
CURRENCY_URL = (
    "https://www.bankofcanada.ca/valet/observations/"
    "FXUSDCAD,FXJPYCAD/json"
)
CURRENCY_RANGES = ("24h", "1m", "1y")
CURRENCY_RANGE_LABELS = {"24h": "24H", "1m": "1M", "1y": "1Y"}
CURRENCY_YAHOO_SYMBOLS = {
    "usd_cad": "CAD=X",
    "usd_jpy": "JPY=X",
    "cad_jpy": "CADJPY=X",
}
PSEUDO_FILESYSTEMS = {
    "proc",
    "sysfs",
    "tmpfs",
    "devtmpfs",
    "devpts",
    "cgroup",
    "cgroup2",
    "pstore",
    "mqueue",
    "hugetlbfs",
    "securityfs",
    "debugfs",
    "tracefs",
    "configfs",
    "fusectl",
    "binfmt_misc",
    "autofs",
    "rpc_pipefs",
    "nsfs",
    "efivarfs",
    "ramfs",
    "selinuxfs",
    "overlay",
    "squashfs",
}

# (data key, label, CSS class, theme colour key, decimal places)
CURRENCY_PAIRS = (
    ("usd_cad", "USD/CAD", "pair-usd-cad", "accent", 4),
    ("usd_jpy", "USD/JPY", "pair-usd-jpy", "color2", 2),
    ("cad_jpy", "CAD/JPY", "pair-cad-jpy", "color3", 2),
)

# DeepSeek Flash pricing, matching the LiteLLM/ccusage price table. Rates are
# USD per token. Off-peak receipts get a 50% discount: weekends all day UTC,
# and weekdays 00:00-01:00, 04:00-06:00 and 10:00-24:00 UTC.
DEEPSEEK_RATES = {
    "input": 3.0e-7,
    "output": 1.2e-6,
    "cache": 6.0e-9,
}
DEEPSEEK_USAGE_RE = re.compile(
    rb'"usage":\{"inputTokens":(\d+),"outputTokens":(\d+),'
    rb'"totalTokens":(\d+),"cacheReadTokens":(\d+)'
    rb'(?:,"reasoningTokens":(\d+))?\}'
)
DEEPSEEK_TYPE_RE = re.compile(rb'^\{"type":"([^"]+)"')
DEEPSEEK_TIME_RE = re.compile(rb'"time":(\d+)')
DEEPSEEK_SEQ_RE = re.compile(rb'"seq":(\d+)')
DEEPSEEK_MODEL_RE = re.compile(rb'"model":"([^"]+)"')

WMO_DESCRIPTIONS = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Rime fog",
    51: "Light drizzle",
    53: "Drizzle",
    55: "Heavy drizzle",
    56: "Freezing drizzle",
    57: "Freezing drizzle",
    61: "Light rain",
    63: "Rain",
    65: "Heavy rain",
    66: "Freezing rain",
    67: "Freezing rain",
    71: "Light snow",
    73: "Snow",
    75: "Heavy snow",
    77: "Snow grains",
    80: "Light rain showers",
    81: "Rain showers",
    82: "Heavy rain showers",
    85: "Light snow showers",
    86: "Snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with hail",
    99: "Thunderstorm with heavy hail",
}


def load_config() -> dict:
    config = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text())
            if isinstance(raw, dict):
                for key, value in raw.items():
                    if key == "margins" and isinstance(value, dict):
                        config["margins"].update(value)
                    else:
                        config[key] = value
        except Exception:
            LOGGER.exception("Could not parse %s; using defaults", CONFIG_PATH)

    config["bubbles_enabled"] = bool(config.get("bubbles_enabled", True))
    raw_visibility = config.get("widget_visibility")
    if isinstance(raw_visibility, dict):
        config["widget_visibility"] = {
            key: bool(raw_visibility.get(key, True))
            for key, _label in WIDGET_OPTIONS
        }
    else:
        legacy_visible = bool(config.get("widgets_enabled", True))
        config["widget_visibility"] = {
            key: legacy_visible for key, _label in WIDGET_OPTIONS
        }
    config.pop("widgets_enabled", None)
    for key, _label, lower, upper, _step, _digits in BUBBLE_OPTION_DEFS:
        default = float(DEFAULT_CONFIG.get(key, lower))
        try:
            value = float(config.get(key, default))
        except (TypeError, ValueError):
            value = default
        config[key] = min(upper, max(lower, value))

    try:
        config["weather_refresh_seconds"] = max(
            60, int(config.get("weather_refresh_seconds", 600))
        )
    except (TypeError, ValueError):
        config["weather_refresh_seconds"] = 600

    try:
        config["system_refresh_seconds"] = max(
            1, int(config.get("system_refresh_seconds", 2))
        )
    except (TypeError, ValueError):
        config["system_refresh_seconds"] = 2

    try:
        config["battery_refresh_seconds"] = max(
            1, int(config.get("battery_refresh_seconds", 2))
        )
    except (TypeError, ValueError):
        config["battery_refresh_seconds"] = 2

    youtube_download_dir = config.get("youtube_download_dir")
    if not isinstance(youtube_download_dir, str) or not youtube_download_dir.strip():
        youtube_download_dir = "~/Downloads/YouTube"
    config["youtube_download_dir"] = youtube_download_dir.strip()

    try:
        config["currency_refresh_seconds"] = max(
            60, int(config.get("currency_refresh_seconds", 1800))
        )
    except (TypeError, ValueError):
        config["currency_refresh_seconds"] = 1800

    try:
        config["deepseek_refresh_seconds"] = max(
            15, int(config.get("deepseek_refresh_seconds", 60))
        )
    except (TypeError, ValueError):
        config["deepseek_refresh_seconds"] = 60

    try:
        config["deepseek_window_hours"] = max(
            1, int(config.get("deepseek_window_hours", 24))
        )
    except (TypeError, ValueError):
        config["deepseek_window_hours"] = 24

    try:
        config["disk_refresh_seconds"] = max(
            2, int(config.get("disk_refresh_seconds", 10))
        )
    except (TypeError, ValueError):
        config["disk_refresh_seconds"] = 10

    try:
        config["disk_scan_refresh_seconds"] = max(
            300, int(config.get("disk_scan_refresh_seconds", 3600))
        )
    except (TypeError, ValueError):
        config["disk_scan_refresh_seconds"] = 3600

    try:
        config["disk_top_files"] = min(
            15, max(1, int(config.get("disk_top_files", 8)))
        )
    except (TypeError, ValueError):
        config["disk_top_files"] = 8

    try:
        config["disk_max_mounts"] = min(
            8, max(1, int(config.get("disk_max_mounts", 4)))
        )
    except (TypeError, ValueError):
        config["disk_max_mounts"] = 4

    raw_scan_paths = config.get("disk_scan_paths")
    if isinstance(raw_scan_paths, str):
        raw_scan_paths = [raw_scan_paths]
    if not isinstance(raw_scan_paths, list):
        raw_scan_paths = ["~"]
    scan_paths = []
    for entry in raw_scan_paths:
        if isinstance(entry, str) and entry.strip():
            scan_paths.append(entry.strip())
    config["disk_scan_paths"] = scan_paths or ["~"]

    try:
        config["top_process_count"] = min(
            10, max(1, int(config.get("top_process_count", 5)))
        )
    except (TypeError, ValueError):
        config["top_process_count"] = 5

    margins = config.get("margins") or {}
    config["margins"] = {
        "top": int(margins.get("top", 44)),
        "bottom": int(margins.get("bottom", 32)),
        "left": int(margins.get("left", 32)),
        "right": int(margins.get("right", 32)),
    }

    raw_apps = config.get("custom_apps")
    if isinstance(raw_apps, str):
        raw_apps = [raw_apps]
    custom_apps = []
    if isinstance(raw_apps, list):
        for entry in raw_apps:
            if isinstance(entry, str) and entry.strip():
                filename = entry.strip()
                if not filename.endswith(".desktop"):
                    filename += ".desktop"
                custom_apps.append(filename)
    config["custom_apps"] = custom_apps or list(CUSTOM_APP_FILES)

    locations = []
    raw_locations = config.get("weather")
    if isinstance(raw_locations, list):
        for item in raw_locations:
            if not isinstance(item, dict):
                continue
            if item.get("auto"):
                locations.append(
                    {
                        "label": str(item.get("label") or "Current location"),
                        "auto": True,
                    }
                )
                continue
            try:
                latitude = float(item["latitude"])
                longitude = float(item["longitude"])
            except (KeyError, TypeError, ValueError):
                LOGGER.warning("Skipping weather location without coordinates: %r", item)
                continue
            label = str(item.get("label") or item.get("name") or "Location")
            locations.append(
                {
                    "label": label,
                    "name": str(item.get("name") or label),
                    "auto": False,
                    "latitude": latitude,
                    "longitude": longitude,
                }
            )
    if not locations:
        locations = json.loads(json.dumps(DEFAULT_CONFIG["weather"]))
    config["weather"] = locations
    config["opacity"] = min(1.0, max(0.30, float(config["opacity"])))
    return config


def save_config(config: dict):
    try:
        temporary = CONFIG_PATH.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + "\n"
        )
        os.replace(temporary, CONFIG_PATH)
    except Exception:
        LOGGER.exception("Could not save %s", CONFIG_PATH)


def read_saved_states():
    try:
        if not STATE_PATH.exists():
            return {}
        raw = json.loads(STATE_PATH.read_text())
        if not isinstance(raw, dict):
            return {}
        states = raw.get("states")
        if isinstance(states, dict):
            return {
                str(name): state
                for name, state in states.items()
                if isinstance(state, dict)
            }
        if "positions" in raw and "settings" in raw:
            return {"Default": raw}
    except Exception:
        LOGGER.exception("Could not read %s", STATE_PATH)
    return {}


def write_saved_states(states: dict) -> bool:
    try:
        temporary = STATE_PATH.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {"version": 2, "states": states},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        )
        os.replace(temporary, STATE_PATH)
        return True
    except Exception:
        LOGGER.exception("Could not save %s", STATE_PATH)
        return False


def http_json(url: str, timeout: float = 10.0):
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "omarchy-desktop-widgets/1.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = response.read(2_000_000)
    return json.loads(payload.decode("utf-8"))


def place_name(city, region, country) -> str:
    parts = []
    for part in (city, region, country):
        value = str(part or "").strip()
        if value and value not in parts:
            parts.append(value)
    return ", ".join(parts) or "Current location"


def resolve_ip_location() -> dict:
    errors = []
    try:
        data = http_json("https://ipapi.co/json/")
        latitude = float(data["latitude"])
        longitude = float(data["longitude"])
        place = place_name(
            data.get("city"),
            data.get("region"),
            data.get("country_name") or data.get("country_code"),
        )
        return {
            "latitude": latitude,
            "longitude": longitude,
            "place": place,
            "fetched_at": time.time(),
        }
    except Exception as exc:  # noqa: BLE001 - try the next provider
        errors.append(f"ipapi: {exc}")

    try:
        data = http_json("https://ipinfo.io/json")
        latitude_text, longitude_text = str(data.get("loc", "")).split(",")
        latitude = float(latitude_text)
        longitude = float(longitude_text)
        place = place_name(
            data.get("city"), data.get("region"), data.get("country")
        )
        return {
            "latitude": latitude,
            "longitude": longitude,
            "place": place,
            "fetched_at": time.time(),
        }
    except Exception as exc:  # noqa: BLE001
        errors.append(f"ipinfo: {exc}")

    raise RuntimeError("; ".join(errors))


def fetch_forecast(latitude: float, longitude: float) -> dict:
    params = {
        "latitude": f"{latitude:.4f}",
        "longitude": f"{longitude:.4f}",
        "current": (
            "temperature_2m,relative_humidity_2m,apparent_temperature,"
            "weather_code,wind_speed_10m"
        ),
        "daily": (
            "weather_code,temperature_2m_max,temperature_2m_min,"
            "precipitation_probability_max"
        ),
        "timezone": "auto",
        "forecast_days": 2,
    }
    url = "https://api.open-meteo.com/v1/forecast?" + urllib.parse.urlencode(
        params
    )
    data = http_json(url)
    current = data["current"]
    daily = data["daily"]
    code = int(current["weather_code"])
    rain = daily.get("precipitation_probability_max") or [0]
    high = daily["temperature_2m_max"][0]
    low = daily["temperature_2m_min"][0]
    return {
        "temp": current.get("temperature_2m"),
        "feels": current.get("apparent_temperature"),
        "humidity": current.get("relative_humidity_2m"),
        "wind": current.get("wind_speed_10m"),
        "desc": WMO_DESCRIPTIONS.get(code, f"Weather code {code}"),
        "high": high,
        "low": low,
        "rain": rain[0] if rain[0] is not None else 0,
        "time": current.get("time"),
    }


class WeatherService:
    GEO_TTL_SECONDS = 6 * 60 * 60

    def __init__(self, locations: list[dict], on_update):
        self.locations = locations
        self.on_update = on_update
        self.fetching = False
        self.geo_cache = None
        self.entries = []
        self._load_cache()

    def _load_cache(self):
        cache = {}
        try:
            if WEATHER_CACHE_PATH.exists():
                cache = json.loads(WEATHER_CACHE_PATH.read_text())
        except Exception:
            LOGGER.exception("Could not read weather cache")

        geo = cache.get("geo") if isinstance(cache, dict) else None
        if isinstance(geo, dict) and geo.get("latitude") is not None:
            self.geo_cache = geo

        by_label = cache.get("by_label") if isinstance(cache, dict) else None
        if not isinstance(by_label, dict):
            by_label = {}

        for location in self.locations:
            label = location["label"]
            cached = by_label.get(label)
            if isinstance(cached, dict) and cached.get("ok"):
                entry = dict(cached)
                entry["label"] = label
                entry["auto"] = bool(location.get("auto"))
                entry["stale"] = False
                entry["loading"] = False
                self.entries.append(entry)
            else:
                self.entries.append(
                    {
                        "label": label,
                        "auto": bool(location.get("auto")),
                        "ok": False,
                        "loading": True,
                    }
                )

    def _save_cache(self):
        by_label = {}
        for entry in self.entries:
            if entry.get("ok"):
                stored = {
                    key: value
                    for key, value in entry.items()
                    if key not in ("stale", "loading")
                }
                by_label[entry["label"]] = stored
        cache = {"geo": self.geo_cache, "by_label": by_label}
        try:
            temporary = WEATHER_CACHE_PATH.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(cache, ensure_ascii=False, indent=2)
            )
            os.replace(temporary, WEATHER_CACHE_PATH)
        except Exception:
            LOGGER.exception("Could not write weather cache")

    def request_fetch(self):
        if self.fetching:
            return
        self.fetching = True
        previous = {entry["label"]: dict(entry) for entry in self.entries}
        threading.Thread(
            target=self._fetch_worker,
            args=(previous,),
            name="weather-fetch",
            daemon=True,
        ).start()

    def _fetch_worker(self, previous: dict):
        new_entries = []
        for location in self.locations:
            label = location["label"]
            old = previous.get(label)
            is_auto = bool(location.get("auto"))
            try:
                if is_auto:
                    now = time.time()
                    geo = self.geo_cache
                    geo_age = (
                        now - float(geo.get("fetched_at") or 0)
                        if isinstance(geo, dict)
                        else 1e12
                    )
                    if (
                        not isinstance(geo, dict)
                        or geo.get("latitude") is None
                        or geo.get("longitude") is None
                        or geo_age > self.GEO_TTL_SECONDS
                    ):
                        try:
                            geo = resolve_ip_location()
                            self.geo_cache = geo
                        except Exception as exc:  # noqa: BLE001
                            if not (
                                isinstance(geo, dict)
                                and geo.get("latitude") is not None
                                and geo.get("longitude") is not None
                            ):
                                raise exc
                            LOGGER.warning(
                                "Current-location lookup failed; reusing cached location"
                            )
                    latitude = float(geo["latitude"])
                    longitude = float(geo["longitude"])
                    place = str(geo.get("place") or "Current location")
                else:
                    latitude = float(location["latitude"])
                    longitude = float(location["longitude"])
                    place = str(location.get("name") or label)

                forecast = fetch_forecast(latitude, longitude)
                entry = {
                    "label": label,
                    "auto": is_auto,
                    "ok": True,
                    "place": place,
                    "fetched_at": time.time(),
                    "stale": False,
                    "loading": False,
                }
                entry.update(forecast)
                new_entries.append(entry)
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Weather fetch failed for %s: %s", label, exc)
                if old and old.get("ok"):
                    entry = dict(old)
                    entry["label"] = label
                    entry["auto"] = is_auto
                    entry["stale"] = True
                    entry["loading"] = False
                    new_entries.append(entry)
                else:
                    new_entries.append(
                        {
                            "label": label,
                            "auto": is_auto,
                            "ok": False,
                            "loading": False,
                            "error": str(exc),
                        }
                    )
        GLib.idle_add(self._finish_fetch, new_entries)

    def _finish_fetch(self, entries: list[dict]):
        self.fetching = False
        self.entries = entries
        self._save_cache()
        try:
            self.on_update(entries)
        except Exception:
            LOGGER.exception("Weather UI update failed")
        return False


def _build_currency_payload(
    range_key: str, pair_values: dict, period_text: str
) -> dict:
    pairs = {}
    for key, label, css_class, color_key, decimals in CURRENCY_PAIRS:
        values = pair_values.get(key) or []
        if len(values) < 2:
            raise RuntimeError(f"Not enough data for {label}")
        first = values[0]
        last = values[-1]
        change = (last / first - 1.0) * 100.0 if first else 0.0
        normalized = [
            ((value / first - 1.0) * 100.0 if first else 0.0)
            for value in values
        ]
        pairs[key] = {
            "label": label,
            "class": css_class,
            "color_key": color_key,
            "decimals": decimals,
            "value": last,
            "change": change,
            "series": normalized,
        }
    return {
        "ok": True,
        "range": range_key,
        "fetched_at": time.time(),
        "period_text": period_text,
        "pairs": pairs,
    }


def _fetch_yahoo_points(symbol: str, start: int, end: int) -> dict:
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        + urllib.parse.quote(symbol, safe="=")
        + "?"
        + urllib.parse.urlencode(
            {"period1": start, "period2": end, "interval": "5m"}
        )
    )
    payload = http_json(url, timeout=15.0)
    results = (payload.get("chart") or {}).get("result") or []
    if not results:
        raise RuntimeError(f"Yahoo returned no chart result for {symbol}")
    result = results[0]
    timestamps = result.get("timestamp") or []
    quotes = (result.get("indicators") or {}).get("quote") or []
    closes = quotes[0].get("close") if quotes else None
    if not closes:
        raise RuntimeError(f"Yahoo returned no closes for {symbol}")
    points = {}
    for timestamp, close in zip(timestamps, closes):
        if close is None:
            continue
        points[int(timestamp)] = float(close)
    if len(points) < 2:
        raise RuntimeError(f"Yahoo returned too few intraday points for {symbol}")
    return points


def fetch_currency_24h_range() -> dict:
    now = int(time.time())
    start = now - 24 * 3600
    points_by_pair = {}
    for key, _label, _css_class, _color_key, _decimals in CURRENCY_PAIRS:
        points_by_pair[key] = _fetch_yahoo_points(
            CURRENCY_YAHOO_SYMBOLS[key], start, now
        )
    all_timestamps = sorted(
        set().union(*(points.keys() for points in points_by_pair.values()))
    )
    if len(all_timestamps) < 2:
        raise RuntimeError("Yahoo returned too few aligned intraday points")

    pair_values = {}
    for key, _label, _css_class, _color_key, _decimals in CURRENCY_PAIRS:
        mapping = points_by_pair[key]
        filled = []
        last = None
        for timestamp in all_timestamps:
            if timestamp in mapping:
                last = mapping[timestamp]
            filled.append(last)
        first_valid = next((value for value in filled if value is not None), None)
        if first_valid is None:
            raise RuntimeError(f"No intraday values for {key}")
        pair_values[key] = [
            first_valid if value is None else value for value in filled
        ]

    start_local = datetime.datetime.fromtimestamp(
        all_timestamps[0], datetime.timezone.utc
    ).astimezone()
    end_local = datetime.datetime.fromtimestamp(
        all_timestamps[-1], datetime.timezone.utc
    ).astimezone()
    if start_local.date() == end_local.date():
        period_text = (
            f"{start_local:%b %d %H:%M} - {end_local:%H:%M}"
        )
    else:
        period_text = (
            f"{start_local:%b %d %H:%M} - {end_local:%b %d %H:%M}"
        )
    data = _build_currency_payload("24h", pair_values, period_text)
    data["as_of"] = end_local.date().isoformat()
    data["period_start"] = start_local.date().isoformat()
    return data


def fetch_currency_daily_range(range_key: str, days: int) -> dict:
    today = datetime.date.today()
    request_start = today - datetime.timedelta(days=days + 5)
    url = CURRENCY_URL + "?" + urllib.parse.urlencode(
        {"start_date": request_start.isoformat()}
    )
    payload = http_json(url, timeout=15.0)
    observations = []
    for row in payload.get("observations") or []:
        try:
            day = datetime.date.fromisoformat(row["d"])
            usd_cad = float(row["FXUSDCAD"]["v"])
            jpy_cad = float(row["FXJPYCAD"]["v"])
        except (KeyError, TypeError, ValueError):
            continue
        if usd_cad > 0 and jpy_cad > 0:
            observations.append((day, usd_cad, jpy_cad))
    if len(observations) < 2:
        raise RuntimeError("Bank of Canada returned too few observations")

    latest_date = observations[-1][0]
    cutoff = latest_date - datetime.timedelta(days=days)
    selected = [row for row in observations if row[0] >= cutoff]
    if len(selected) < 2:
        selected = observations[-2:]

    pair_values = {}
    for key, _label, _css_class, _color_key, _decimals in CURRENCY_PAIRS:
        values = []
        for _day, usd_cad, jpy_cad in selected:
            if key == "usd_cad":
                value = usd_cad
            elif key == "usd_jpy":
                value = usd_cad / jpy_cad
            else:
                value = 1.0 / jpy_cad
            values.append(value)
        pair_values[key] = values

    if range_key == "1y":
        period_text = (
            f"{selected[0][0]:%b %d %Y} - {latest_date:%b %d %Y}"
        )
    else:
        period_text = (
            f"{selected[0][0]:%b %d} - {latest_date:%b %d}"
        )
    data = _build_currency_payload(range_key, pair_values, period_text)
    data["as_of"] = latest_date.isoformat()
    data["period_start"] = selected[0][0].isoformat()
    return data


class CurrencyService:
    def __init__(self, on_update):
        self.on_update = on_update
        self.fetching = False
        self.ranges = {
            key: {"ok": False, "loading": True} for key in CURRENCY_RANGES
        }
        self._load_cache()

    def _load_cache(self):
        try:
            if CURRENCY_CACHE_PATH.exists():
                cached = json.loads(CURRENCY_CACHE_PATH.read_text())
                if isinstance(cached, dict):
                    for key in CURRENCY_RANGES:
                        item = cached.get(key)
                        if (
                            isinstance(item, dict)
                            and item.get("ok")
                            and isinstance(item.get("pairs"), dict)
                        ):
                            data = dict(item)
                            data["stale"] = False
                            data["loading"] = False
                            self.ranges[key] = data
        except Exception:
            LOGGER.exception("Could not read currency cache")

    def _save_cache(self):
        stored = {}
        for key in CURRENCY_RANGES:
            item = self.ranges.get(key)
            if isinstance(item, dict) and item.get("ok"):
                stored[key] = {
                    name: value
                    for name, value in item.items()
                    if name not in ("stale", "loading", "error")
                }
        if not stored:
            return
        try:
            temporary = CURRENCY_CACHE_PATH.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(stored, ensure_ascii=False, indent=2)
            )
            os.replace(temporary, CURRENCY_CACHE_PATH)
        except Exception:
            LOGGER.exception("Could not write currency cache")

    def request_fetch(self):
        if self.fetching:
            return
        self.fetching = True
        previous = {
            key: dict(value)
            for key, value in self.ranges.items()
            if isinstance(value, dict)
        }
        threading.Thread(
            target=self._fetch_worker,
            args=(previous,),
            name="currency-fetch",
            daemon=True,
        ).start()

    def _fetch_worker(self, previous):
        fetchers = {
            "24h": fetch_currency_24h_range,
            "1m": lambda: fetch_currency_daily_range("1m", 30),
            "1y": lambda: fetch_currency_daily_range("1y", 365),
        }
        new_ranges = {}
        for key in CURRENCY_RANGES:
            try:
                data = fetchers[key]()
                data["stale"] = False
                data["loading"] = False
            except Exception as exc:  # noqa: BLE001
                LOGGER.warning("Currency fetch failed for %s: %s", key, exc)
                old = previous.get(key)
                if old and old.get("ok"):
                    data = dict(old)
                    data["stale"] = True
                    data["loading"] = False
                else:
                    data = {
                        "ok": False,
                        "loading": False,
                        "error": str(exc),
                    }
            new_ranges[key] = data
        GLib.idle_add(self._finish_fetch, new_ranges)

    def _finish_fetch(self, ranges):
        self.fetching = False
        self.ranges = ranges
        self._save_cache()
        try:
            self.on_update(ranges)
        except Exception:
            LOGGER.exception("Currency UI update failed")
        return False


def deepseek_off_peak(ts_ms: int) -> bool:
    moment = datetime.datetime.fromtimestamp(
        ts_ms / 1000.0, datetime.timezone.utc
    )
    if moment.weekday() >= 5:
        return True
    hour = moment.hour
    return hour < 1 or 4 <= hour < 6 or hour >= 10


def deepseek_event_cost(
    input_tokens: int, output_tokens: int, cache_read_tokens: int, ts_ms: int
) -> float:
    multiplier = 0.5 if deepseek_off_peak(ts_ms) else 1.0
    return (
        input_tokens * DEEPSEEK_RATES["input"]
        + output_tokens * DEEPSEEK_RATES["output"]
        + cache_read_tokens * DEEPSEEK_RATES["cache"]
    ) * multiplier


def deepseek_sessions_root() -> Path:
    base = os.environ.get("DSH_HOME") or str(Path.home() / ".dsh")
    return Path(base) / "sessions"


def scan_deepseek_usage(window_seconds: int) -> dict:
    now = time.time()
    window_end_ms = int(now * 1000)
    window_start_ms = int((now - window_seconds) * 1000)
    root = deepseek_sessions_root()
    zstdcat = shutil.which("zstdcat")
    zstd = shutil.which("zstd")

    totals = {
        "ok": True,
        "loaded_ok": True,
        "active_ms": 0.0,
        "sessions": 0,
        "turns": 0,
        "steps": 0,
        "tokens": 0,
        "input": 0,
        "output": 0,
        "cache": 0,
        "cost": 0.0,
        "models": [],
        "window_start": window_start_ms,
        "window_end": window_end_ms,
        "fetched_at": now,
    }
    if not root.exists():
        return totals
    if not zstdcat and not zstd:
        raise RuntimeError("zstd/zstdcat not installed")

    seen_usage = set()
    seen_turns = set()
    seen_intervals = set()
    active_sessions = set()
    models = set()

    for session_file in root.glob("*/*/session.v3.jsonl.zstd"):
        try:
            if session_file.stat().st_mtime * 1000 < window_start_ms - 5000:
                continue
        except OSError:
            continue

        command = (
            [zstdcat, str(session_file)]
            if zstdcat
            else [zstd, "-dc", str(session_file)]
        )
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            LOGGER.exception("Could not read DSH session %s", session_file)
            totals["loaded_ok"] = False
            continue

        steps = {}
        assert process.stdout is not None
        with process.stdout:
            for raw_line in process.stdout:
                if b'"type":"' not in raw_line:
                    continue
                type_match = DEEPSEEK_TYPE_RE.match(raw_line)
                if not type_match:
                    continue
                event_type = type_match.group(1)
                time_match = DEEPSEEK_TIME_RE.search(raw_line)
                if not time_match:
                    continue
                ts = int(time_match.group(1))

                if event_type == b"assistant/message":
                    if ts < window_start_ms or ts > window_end_ms:
                        continue
                    seq_match = DEEPSEEK_SEQ_RE.search(raw_line)
                    seq = int(seq_match.group(1)) if seq_match else -1
                    usage_match = DEEPSEEK_USAGE_RE.search(raw_line)
                    if not usage_match:
                        continue
                    input_tokens, output_tokens, total_tokens, cache_tokens = map(
                        int, usage_match.groups()[:4]
                    )
                    identity = (seq, ts, event_type)
                    if identity in seen_usage:
                        continue
                    seen_usage.add(identity)
                    totals["input"] += input_tokens
                    totals["output"] += output_tokens
                    totals["cache"] += cache_tokens
                    totals["tokens"] += total_tokens
                    totals["cost"] += deepseek_event_cost(
                        input_tokens, output_tokens, cache_tokens, ts
                    )
                    active_sessions.add(session_file.parent.name)

                elif event_type in (b"step/start", b"step/end"):
                    try:
                        data = json.loads(raw_line)["data"]
                        turn = int(data["turn"])
                        step = int(data["step"])
                    except (ValueError, KeyError, TypeError):
                        continue
                    key = (turn, step)
                    bounds = steps.get(key)
                    if bounds is None:
                        bounds = steps[key] = [None, None]
                    if event_type == b"step/start":
                        bounds[0] = ts
                    else:
                        bounds[1] = ts

                elif event_type == b"turn/start":
                    if window_start_ms <= ts <= window_end_ms:
                        seq_match = DEEPSEEK_SEQ_RE.search(raw_line)
                        seq = int(seq_match.group(1)) if seq_match else -1
                        seen_turns.add((seq, ts))

                elif event_type == b"request/header":
                    model_match = DEEPSEEK_MODEL_RE.search(raw_line[:600])
                    if model_match:
                        models.add(
                            model_match.group(1).decode("utf-8", "replace")
                        )

        process.wait()

        for (turn, step), (start, end) in steps.items():
            if start is None:
                continue
            if end is None:
                end = window_end_ms
            clipped_start = max(start, window_start_ms)
            clipped_end = min(end, window_end_ms)
            if clipped_end <= clipped_start:
                continue
            identity = (start, end, turn, step)
            if identity in seen_intervals:
                continue
            seen_intervals.add(identity)
            totals["active_ms"] += clipped_end - clipped_start
            if window_start_ms <= start <= window_end_ms:
                totals["steps"] += 1

    totals["sessions"] = len(active_sessions)
    totals["turns"] = len(seen_turns)
    totals["models"] = sorted(models)
    return totals


def read_deepseek_balance():
    try:
        state = json.loads(DEEPSEEK_STATE_PATH.read_text())
        balance = state.get("balance") or {}
        total = balance.get("total")
        if total is None:
            return None
        return {
            "total": float(total),
            "currency": str(balance.get("currency") or "USD"),
        }
    except Exception:
        return None


class DeepSeekService:
    def __init__(self, window_seconds: int, on_update):
        self.window_seconds = window_seconds
        self.on_update = on_update
        self.fetching = False
        self.data = {"ok": False, "loading": True}

    def request_fetch(self):
        if self.fetching:
            return
        self.fetching = True
        previous = dict(self.data) if isinstance(self.data, dict) else None
        threading.Thread(
            target=self._fetch_worker,
            args=(previous,),
            name="deepseek-usage-fetch",
            daemon=True,
        ).start()

    def _fetch_worker(self, previous):
        try:
            data = scan_deepseek_usage(self.window_seconds)
            data["balance"] = read_deepseek_balance()
            data["stale"] = False
            data["loading"] = False
            if not data.get("loaded_ok", True):
                data["loaded_ok"] = True
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("DeepSeek usage scan failed: %s", exc)
            if previous and previous.get("ok"):
                data = dict(previous)
                data["stale"] = True
                data["loading"] = False
            else:
                data = {
                    "ok": False,
                    "loading": False,
                    "error": str(exc),
                }
        GLib.idle_add(self._finish_fetch, data)

    def _finish_fetch(self, data):
        self.fetching = False
        self.data = data
        try:
            self.on_update(data)
        except Exception:
            LOGGER.exception("DeepSeek usage UI update failed")
        return False


def _unescape_mount_path(value: str) -> str:
    return (
        value.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
    )


def read_disk_mounts(max_mounts: int = 4) -> list[dict]:
    try:
        lines = Path("/proc/mounts").read_text().splitlines()
    except OSError:
        return []
    candidates = []
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        device = _unescape_mount_path(parts[0])
        mountpoint = _unescape_mount_path(parts[1])
        fstype = parts[2]
        if fstype in PSEUDO_FILESYSTEMS:
            continue
        if fstype in ("fuse.portal", "fuse.gvfsd-fuse", "fuse.sshfs"):
            continue
        if not os.path.isdir(mountpoint):
            continue
        try:
            stats = os.statvfs(mountpoint)
        except OSError:
            continue
        if stats.f_blocks <= 0 or stats.f_frsize <= 0:
            continue
        total = stats.f_blocks * stats.f_frsize
        used = (stats.f_blocks - stats.f_bfree) * stats.f_frsize
        free = stats.f_bavail * stats.f_frsize
        denominator = used + free
        percent = 100.0 * used / denominator if denominator else 0.0
        candidates.append(
            {
                "device": device,
                "mount": mountpoint,
                "fstype": fstype,
                "total": total,
                "used": used,
                "free": free,
                "pct": percent,
            }
        )

    # One row per physical filesystem; prefer the shortest mountpoint (for
    # example / over its btrfs subvolumes), then show / and /boot first.
    candidates.sort(key=lambda item: (len(item["mount"]), item["mount"]))
    selected = []
    seen_devices = set()
    for item in candidates:
        if item["device"] in seen_devices:
            continue
        seen_devices.add(item["device"])
        selected.append(item)
    selected.sort(
        key=lambda item: (0 if item["mount"] == "/" else 1, item["mount"])
    )
    return selected[:max_mounts]


def _resolved_scan_roots(raw_paths: list[str]) -> list[Path]:
    roots = []
    seen = set()
    for raw in raw_paths:
        try:
            path = Path(os.path.expanduser(str(raw))).resolve()
        except (OSError, RuntimeError):
            continue
        if path in seen or not path.is_dir():
            continue
        seen.add(path)
        roots.append(path)
    return roots


def _disk_scan_label(roots: list[Path]) -> str:
    home = Path.home().resolve()
    if len(roots) == 1:
        root = roots[0]
        if root == home:
            return "IN HOME"
        text = str(root)
        home_text = str(home)
        if text == home_text:
            return "IN HOME"
        if text.startswith(home_text + os.sep):
            text = "~" + text[len(home_text) :]
        if len(text) > 26:
            text = text[:12] + "..." + text[-11:]
        return f"IN {text}"
    if len(roots) > 1:
        return "IN SELECTED PATHS"
    return ""


def scan_biggest_files(roots: list[Path], top_n: int):
    heap = []
    scanned = 0
    for root in roots:
        stack = [str(root)]
        while stack:
            directory = stack.pop()
            try:
                iterator = os.scandir(directory)
            except OSError:
                continue
            with iterator:
                for entry in iterator:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)
                            continue
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        size = entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
                    scanned += 1
                    item = (int(size), entry.path)
                    if len(heap) < top_n:
                        heapq.heappush(heap, item)
                    elif item[0] > heap[0][0]:
                        heapq.heapreplace(heap, item)
    ranked = sorted(heap, key=lambda item: (item[0], item[1]), reverse=True)
    return (
        [{"path": path, "size": size} for size, path in ranked],
        scanned,
    )


class DiskService:
    def __init__(self, scan_paths, top_n, max_mounts, on_update):
        self.scan_paths = scan_paths
        self.top_n = top_n
        self.max_mounts = max_mounts
        self.on_update = on_update
        self.scanning = False
        self.roots = _resolved_scan_roots(scan_paths)
        self.data = {
            "ok": True,
            "mounts": [],
            "biggest": [],
            "scanned_at": 0.0,
            "scanned_files": 0,
            "roots": [str(path) for path in self.roots],
            "scan_label": _disk_scan_label(self.roots),
            "scanning": False,
            "scan_error": "",
        }
        self._load_cache()
        self.refresh_mounts()

    def _load_cache(self):
        try:
            if DISK_CACHE_PATH.exists():
                cached = json.loads(DISK_CACHE_PATH.read_text())
                if isinstance(cached, dict):
                    cached_roots = cached.get("roots") or []
                    if cached_roots == [str(path) for path in self.roots]:
                        self.data["biggest"] = cached.get("biggest") or []
                        self.data["scanned_at"] = float(
                            cached.get("scanned_at") or 0
                        )
                        self.data["scanned_files"] = int(
                            cached.get("scanned_files") or 0
                        )
                        self.data["scan_label"] = (
                            cached.get("scan_label")
                            or _disk_scan_label(self.roots)
                        )
        except Exception:
            LOGGER.exception("Could not read disk cache")

    def _save_cache(self):
        stored = {
            "biggest": self.data.get("biggest") or [],
            "scanned_at": self.data.get("scanned_at") or 0,
            "scanned_files": self.data.get("scanned_files") or 0,
            "roots": [str(path) for path in self.roots],
            "scan_label": self.data.get("scan_label") or "",
        }
        try:
            temporary = DISK_CACHE_PATH.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(stored, ensure_ascii=False, indent=2)
            )
            os.replace(temporary, DISK_CACHE_PATH)
        except Exception:
            LOGGER.exception("Could not write disk cache")

    def refresh_mounts(self):
        self.data["mounts"] = read_disk_mounts(self.max_mounts)
        self.data["ok"] = True

    def request_scan(self):
        if self.scanning:
            return
        if not self.roots:
            self.data["scanning"] = False
            self.data["scan_error"] = "No accessible scan paths"
            self.on_update(self.data)
            return
        self.scanning = True
        self.data["scanning"] = True
        self.data["scan_error"] = ""
        try:
            self.on_update(self.data)
        except Exception:
            LOGGER.exception("Disk UI update failed")
        threading.Thread(
            target=self._scan_worker,
            args=(list(self.roots),),
            name="disk-scan",
            daemon=True,
        ).start()

    def _scan_worker(self, roots):
        try:
            biggest, scanned = scan_biggest_files(roots, self.top_n)
            result = {
                "biggest": biggest,
                "scanned_at": time.time(),
                "scanned_files": scanned,
                "scanning": False,
                "scan_error": "",
            }
        except Exception as exc:  # noqa: BLE001
            LOGGER.warning("Disk scan failed: %s", exc)
            result = {"scanning": False, "scan_error": str(exc)}
        GLib.idle_add(self._finish_scan, result)

    def _finish_scan(self, result):
        self.scanning = False
        if "biggest" in result:
            self.data.update(result)
            self._save_cache()
        else:
            self.data["scanning"] = False
            self.data["scan_error"] = result.get("scan_error", "")
        try:
            self.on_update(self.data)
        except Exception:
            LOGGER.exception("Disk UI update failed")
        return False


def _read_cpu_times():
    with open("/proc/stat", "r", encoding="utf-8") as handle:
        fields = handle.readline().split()[1:]
    values = [int(value) for value in fields]
    idle = values[3] + (values[4] if len(values) > 4 else 0)
    total = sum(values[:8])
    return total, idle


def _read_meminfo():
    values = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as handle:
            for line in handle:
                key, raw = line.split(":", 1)
                parts = raw.split()
                if parts:
                    values[key] = int(parts[0])
    except OSError:
        pass
    return values


def _find_cpu_temp_path():
    hwmon_root = Path("/sys/class/hwmon")
    try:
        entries = sorted(hwmon_root.glob("hwmon*"))
    except OSError:
        return None
    for entry in entries:
        try:
            name = (entry / "name").read_text().strip()
        except OSError:
            continue
        if name in ("coretemp", "k10temp", "zenpower", "cpu_thermal"):
            candidate = entry / "temp1_input"
            if candidate.exists():
                return candidate
    return None


def _fmt_temp(value) -> str:
    try:
        return f"{round(float(value))}°C"
    except (TypeError, ValueError):
        return "--"


def _fmt_num(value, digits=0, default="--") -> str:
    try:
        return f"{float(value):.{digits}f}"
    except (TypeError, ValueError):
        return default


def _fmt_duration(milliseconds: float) -> str:
    seconds = max(0, int(float(milliseconds or 0) / 1000.0))
    if seconds >= 3600:
        hours, remainder = divmod(seconds, 3600)
        minutes = remainder // 60
        return f"{hours}h {minutes:02d}m"
    if seconds >= 60:
        minutes, remainder = divmod(seconds, 60)
        return f"{minutes}m {remainder:02d}s"
    return f"{seconds}s"


def _fmt_tokens(value) -> str:
    try:
        count = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    if count < 1000:
        return str(int(count))
    if count < 1_000_000:
        return f"{count / 1000:.1f}K"
    if count < 1_000_000_000:
        return f"{count / 1_000_000:.2f}M"
    return f"{count / 1_000_000_000:.2f}B"


def _fmt_money(value, currency: str = "USD") -> str:
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return "--"
    code = (currency or "USD").upper()
    symbol = {
        "USD": "$",
        "CAD": "C$",
        "CNY": "¥",
        "EUR": "€",
        "GBP": "£",
        "JPY": "¥",
    }.get(code, f"{code} ")
    magnitude = abs(amount)
    if magnitude == 0:
        return f"{symbol}0.00"
    if magnitude < 0.01:
        return f"{symbol}{amount:.4f}"
    if magnitude < 100:
        return f"{symbol}{amount:.2f}"
    return f"{symbol}{amount:,.2f}"


def _short_date(value: str) -> str:
    try:
        return datetime.date.fromisoformat(value).strftime("%b %d")
    except (TypeError, ValueError):
        return str(value or "")


def _truncate_middle(text: str, limit: int) -> str:
    text = str(text or "")
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[-limit:]
    left = (limit - 3) // 2
    right = limit - 3 - left
    return text[:left] + "..." + text[-right:]


def _display_disk_path(path: str) -> str:
    home = str(Path.home())
    text = str(path or "")
    if text == home:
        shown = "~"
    elif text.startswith(home + os.sep):
        shown = "~" + text[len(home) :]
    else:
        shown = text
    return _truncate_middle(shown, 42)


def _fmt_file_size(value) -> str:
    try:
        size = float(value or 0)
    except (TypeError, ValueError):
        size = 0.0
    if size >= 1024**3:
        return f"{size / 1024**3:.2f} GiB"
    if size >= 1024**2:
        return f"{size / 1024**2:.1f} MiB"
    if size >= 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{int(size)} B"


class SystemMonitor:
    def __init__(self, top_n: int):
        self.top_n = top_n
        self.prev_total = None
        self.prev_idle = None
        self.prev_pids: dict[int, int] = {}
        self.prev_process_time = None
        self.cores = os.cpu_count() or 1
        self.clk_tck = os.sysconf("SC_CLK_TCK")
        self.page_size = os.sysconf("SC_PAGE_SIZE")
        self.temp_path = _find_cpu_temp_path()

    def sample(self) -> dict:
        now = time.monotonic()
        try:
            uptime = float(Path("/proc/uptime").read_text().split()[0])
        except (OSError, ValueError, IndexError):
            uptime = 0.0

        total, idle = _read_cpu_times()
        if self.prev_total is None:
            cpu_pct = (
                100.0 * (total - idle) / total if total > 0 else 0.0
            )
        else:
            delta_total = total - self.prev_total
            delta_idle = idle - self.prev_idle
            cpu_pct = (
                100.0 * (delta_total - delta_idle) / delta_total
                if delta_total > 0
                else 0.0
            )
        self.prev_total = total
        self.prev_idle = idle

        load_average = (0.0, 0.0, 0.0)
        try:
            load_average = tuple(
                float(value)
                for value in Path("/proc/loadavg").read_text().split()[:3]
            )
        except (OSError, ValueError):
            pass

        meminfo = _read_meminfo()
        mem_total_kib = meminfo.get("MemTotal", 0)
        mem_available_kib = meminfo.get(
            "MemAvailable", meminfo.get("MemFree", 0)
        )
        mem_used_kib = max(0, mem_total_kib - mem_available_kib)
        mem_pct = (
            100.0 * mem_used_kib / mem_total_kib if mem_total_kib else 0.0
        )
        swap_total_kib = meminfo.get("SwapTotal", 0)
        swap_free_kib = meminfo.get("SwapFree", 0)
        swap_used_kib = max(0, swap_total_kib - swap_free_kib)

        disk_total = disk_used = 0
        try:
            usage = shutil.disk_usage("/")
            disk_total = usage.total
            disk_used = usage.used
        except OSError:
            pass
        disk_pct = 100.0 * disk_used / disk_total if disk_total else 0.0

        temperature = None
        if self.temp_path is not None:
            try:
                temperature = int(
                    self.temp_path.read_text().strip()
                ) / 1000.0
            except (OSError, ValueError):
                pass

        process_now = time.monotonic()
        process_snapshot = self._process_snapshot()
        cpu_by_app = defaultdict(float)
        mem_by_app = defaultdict(int)
        elapsed = (
            process_now - self.prev_process_time
            if self.prev_process_time is not None
            else None
        )
        own_pid = os.getpid()

        for pid, (ticks, rss_bytes, name, start_ticks) in process_snapshot.items():
            if pid == own_pid:
                continue
            previous_ticks = self.prev_pids.get(pid)
            if (
                elapsed is not None
                and elapsed > 0
                and previous_ticks is not None
            ):
                delta_ticks = max(0, ticks - previous_ticks)
                share = (
                    delta_ticks / self.clk_tck / elapsed / self.cores * 100.0
                )
            else:
                age = max(uptime - start_ticks / self.clk_tck, 0.05)
                share = ticks / self.clk_tck / age / self.cores * 100.0
            share = min(100.0, max(0.0, share))
            cpu_by_app[name] += share
            mem_by_app[name] += rss_bytes

        self.prev_pids = {
            pid: data[0] for pid, data in process_snapshot.items()
        }
        self.prev_process_time = process_now

        top_cpu = sorted(
            cpu_by_app.items(), key=lambda item: item[1], reverse=True
        )[: self.top_n]
        top_mem = sorted(
            mem_by_app.items(), key=lambda item: item[1], reverse=True
        )[: self.top_n]

        return {
            "cpu_pct": cpu_pct,
            "loads": load_average,
            "temperature": temperature,
            "mem_pct": mem_pct,
            "mem_used_gib": mem_used_kib / (1024 * 1024),
            "mem_total_gib": mem_total_kib / (1024 * 1024),
            "swap_used_gib": swap_used_kib / (1024 * 1024),
            "swap_total_gib": swap_total_kib / (1024 * 1024),
            "disk_pct": disk_pct,
            "disk_used_gib": disk_used / (1024**3),
            "disk_total_gib": disk_total / (1024**3),
            "top_cpu": top_cpu,
            "top_mem": top_mem,
        }

    def _process_snapshot(self):
        snapshot = {}
        try:
            pids = [
                int(entry.name)
                for entry in os.scandir("/proc")
                if entry.name.isdigit()
            ]
        except OSError:
            return snapshot

        for pid in pids:
            try:
                data = Path(f"/proc/{pid}/stat").read_bytes()
            except OSError:
                continue
            left = data.find(b"(")
            right = data.rfind(b")")
            if left == -1 or right == -1:
                continue
            comm = data[left + 1 : right].decode("utf-8", "replace")
            rest = data[right + 2 :].split()
            if len(rest) < 22:
                continue
            try:
                utime = int(rest[11])
                stime = int(rest[12])
                start_ticks = int(rest[19])
                rss_pages = int(rest[21])
            except (ValueError, IndexError):
                continue
            try:
                exe = os.readlink(f"/proc/{pid}/exe")
                name = os.path.basename(exe).replace(" (deleted)", "")
            except OSError:
                # Kernel threads have no executable and an empty cmdline.
                try:
                    cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
                except OSError:
                    cmdline = b""
                if not cmdline.strip():
                    continue
                name = comm
            name = re.sub(r"[\x00-\x1f]", "?", name).strip() or "?"
            snapshot[pid] = (
                utime + stime,
                max(0, rss_pages) * self.page_size,
                name,
                start_ticks,
            )
        return snapshot


class BatteryService:
    HISTORY_SECONDS = 300.0

    def __init__(self, on_update):
        self.on_update = on_update
        self.history = []
        self.battery_devices = []
        self.ac_devices = []
        self.data = {"ok": False, "loading": True}
        self._discover()
        self.sample()

    def _discover(self):
        root = Path("/sys/class/power_supply")
        self.battery_devices = []
        self.ac_devices = []
        try:
            entries = sorted(root.iterdir())
        except OSError:
            entries = []
        for entry in entries:
            try:
                kind = (entry / "type").read_text().strip()
            except OSError:
                continue
            if kind == "Battery":
                self.battery_devices.append(entry)
            elif kind in ("Mains", "USB", "USB_C") or entry.name.startswith("AC"):
                if (entry / "online").exists():
                    self.ac_devices.append(entry)

    @staticmethod
    def _read_number(directory, name):
        try:
            return float((directory / name).read_text().strip())
        except (OSError, ValueError):
            return None

    def _notify(self):
        try:
            self.on_update(self.data)
        except Exception:
            LOGGER.exception("Battery UI update failed")

    def sample(self):
        now = time.time()
        if not self.battery_devices:
            self._discover()
        if not self.battery_devices:
            self.data = {
                "ok": False,
                "loading": False,
                "error": "No battery found",
                "history": [],
                "sampled_at": now,
            }
            self._notify()
            return

        capacities = []
        cycles = []
        statuses = []
        voltages = []
        technologies = []
        manufacturers = []
        models = []
        serials = []
        energy_now = 0.0
        energy_full = 0.0
        energy_design = 0.0
        power_uw = 0.0
        power_known = False
        for device in self.battery_devices:
            capacity = self._read_number(device, "capacity")
            if capacity is not None:
                capacities.append(capacity)
            now_value = self._read_number(device, "energy_now")
            if now_value is not None:
                energy_now += now_value
            full_value = self._read_number(device, "energy_full")
            if full_value is not None:
                energy_full += full_value
            design_value = self._read_number(device, "energy_full_design")
            if design_value is not None:
                energy_design += design_value
            power_value = self._read_number(device, "power_now")
            voltage_value = self._read_number(device, "voltage_now")
            if voltage_value is not None:
                voltages.append(voltage_value)
            if power_value is not None:
                power_uw += abs(power_value)
                power_known = True
            elif voltage_value is not None:
                current_value = self._read_number(device, "current_now")
                if current_value is not None:
                    power_uw += abs(current_value * voltage_value) / 1_000_000.0
                    power_known = True
            cycle_value = self._read_number(device, "cycle_count")
            if cycle_value is not None:
                cycles.append(int(round(cycle_value)))
            try:
                statuses.append((device / "status").read_text().strip())
            except OSError:
                pass
            try:
                technologies.append((device / "technology").read_text().strip())
            except OSError:
                pass
            try:
                manufacturers.append((device / "manufacturer").read_text().strip())
            except OSError:
                pass
            try:
                models.append((device / "model_name").read_text().strip())
            except OSError:
                pass
            try:
                serials.append((device / "serial_number").read_text().strip())
            except OSError:
                pass

        status_lower = [status.lower() for status in statuses]
        if any("discharg" in status for status in status_lower):
            status = "Discharging"
        elif any("charg" in status for status in status_lower):
            status = "Charging"
        elif any("full" in status for status in status_lower):
            status = "Full"
        elif statuses:
            status = statuses[0]
        else:
            status = "Unknown"

        capacity = (
            sum(capacities) / len(capacities) if capacities else None
        )
        energy_now_wh = energy_now / 1_000_000.0 if energy_now else None
        energy_full_wh = energy_full / 1_000_000.0 if energy_full else None
        energy_design_wh = (
            energy_design / 1_000_000.0 if energy_design else None
        )
        health_pct = None
        if energy_full and energy_design:
            health_pct = energy_full / energy_design * 100.0
        elif capacity is not None:
            health_pct = capacity
        voltage_v = (
            (sum(voltages) / len(voltages)) / 1_000_000.0
            if voltages
            else None
        )
        power_w = power_uw / 1_000_000.0 if power_known else None
        current_a = (
            power_w / voltage_v
            if power_w is not None and voltage_v and voltage_v > 0.1
            else None
        )

        ac_online = None
        for device in self.ac_devices:
            online = self._read_number(device, "online")
            if online is not None:
                ac_online = bool(online)
                break

        if power_w is not None:
            self.history.append((now, power_w))
        self.history = [
            (stamp, value)
            for stamp, value in self.history
            if now - stamp <= self.HISTORY_SECONDS
        ]
        window = [value for _stamp, value in self.history]
        recent = [
            value
            for stamp, value in self.history
            if now - stamp <= 60.0
        ]
        avg_power_w = (
            sum(recent) / len(recent)
            if recent
            else power_w
        )
        min_power_w = min(window) if window else None
        max_power_w = max(window) if window else None

        time_seconds = None
        if (
            "discharg" in status.lower()
            and avg_power_w is not None
            and avg_power_w > 0.1
            and energy_now_wh
        ):
            time_seconds = energy_now_wh / avg_power_w * 3600.0
        elif (
            "charg" in status.lower()
            and power_w is not None
            and power_w > 0.1
            and energy_now_wh is not None
            and energy_full_wh is not None
            and energy_full_wh > energy_now_wh
        ):
            time_seconds = (
                (energy_full_wh - energy_now_wh) / power_w * 3600.0
            )

        self.data = {
            "ok": True,
            "loading": False,
            "percent": capacity,
            "status": status,
            "power_w": power_w,
            "avg_power_w": avg_power_w,
            "min_power_w": min_power_w,
            "max_power_w": max_power_w,
            "voltage_v": voltage_v,
            "current_a": current_a,
            "energy_now_wh": energy_now_wh,
            "energy_full_wh": energy_full_wh,
            "energy_design_wh": energy_design_wh,
            "health_pct": health_pct,
            "cycles": max(cycles) if cycles else None,
            "time_seconds": time_seconds,
            "ac_online": ac_online,
            "manufacturer": next(
                (value for value in manufacturers if value), ""
            ),
            "model": next((value for value in models if value), ""),
            "serial": next((value for value in serials if value), ""),
            "technology": next(
                (value for value in technologies if value), ""
            ),
            "history": list(self.history),
            "sampled_at": now,
        }
        self._notify()


class YouTubeService:
    def __init__(self, on_update, download_dir):
        self.on_update = on_update
        self.download_dir = Path(str(download_dir)).expanduser()
        self.active = False
        self.process = None
        self.data = {
            "ok": True,
            "active": False,
            "progress": 0.0,
            "status": "Paste a link to download",
            "path": "",
            "title": "",
            "error": "",
            "destination": str(self.download_dir),
        }

    def _emit(self, data):
        self.data = data
        try:
            self.on_update(data)
        except Exception:
            LOGGER.exception("YouTube UI update failed")
        return False

    def _publish(self, data):
        self.data = data
        GLib.idle_add(self._emit, data)

    def refresh(self):
        try:
            self.on_update(dict(self.data))
        except Exception:
            LOGGER.exception("YouTube UI update failed")

    def _build_command(self, url, music_only, quality):
        command = [
            shutil.which("yt-dlp") or "yt-dlp",
            "--newline",
            "--no-playlist",
            "-P",
            str(self.download_dir),
            "-o",
            "%(title).200s [%(id)s].%(ext)s",
        ]
        if music_only:
            command += [
                "-x",
                "--audio-format",
                "mp3",
                "--audio-quality",
                "0",
            ]
        else:
            formats = {
                "1080": "bv*[height<=1080]+ba/b[height<=1080]",
                "720": "bv*[height<=720]+ba/b[height<=720]",
            }
            command += [
                "-f",
                formats.get(str(quality), "bv*+ba/b"),
                "--merge-output-format",
                "mp4",
            ]
        command.append(url)
        return command

    def request_download(self, url, music_only, quality):
        if self.active or self.data.get("active"):
            return
        url = str(url or "").strip()
        data = dict(self.data)
        data.update(destination=str(self.download_dir), path="", title="")
        if not url:
            data.update(
                ok=False,
                active=False,
                progress=0.0,
                status="Paste YouTube link",
                error="",
            )
            self._publish(data)
            return
        if not re.match(r"^https?://", url, re.IGNORECASE):
            data.update(
                ok=False,
                active=False,
                progress=0.0,
                status="Enter a valid http(s) link",
                error="",
            )
            self._publish(data)
            return
        if not shutil.which("yt-dlp"):
            data.update(
                ok=False,
                active=False,
                progress=0.0,
                status="yt-dlp is not installed",
                error="",
            )
            self._publish(data)
            return
        try:
            self.download_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            data.update(
                ok=False,
                active=False,
                progress=0.0,
                status="Could not create download folder",
                error=str(exc),
            )
            self._publish(data)
            return
        command = self._build_command(url, music_only, quality)
        self.active = True
        data.update(
            ok=True,
            active=True,
            progress=0.0,
            status="Starting download...",
            path="",
            title="",
            error="",
        )
        self._publish(data)
        threading.Thread(
            target=self._worker,
            args=(command, data),
            name="youtube-download",
            daemon=True,
        ).start()

    @staticmethod
    def _destination_from_line(line: str):
        if line.startswith("[download] Destination:"):
            return line.split("Destination:", 1)[1].strip()
        if line.startswith("[ExtractAudio] Destination:"):
            return line.split("Destination:", 1)[1].strip()
        if line.startswith("[Merger] Merging formats into "):
            return line.split("into ", 1)[1].strip().strip('"')
        match = re.match(
            r"^\[download\]\s+(.+?) has already been downloaded",
            line,
        )
        if match:
            return match.group(1).strip()
        return ""

    def _worker(self, command, data):
        last_path = ""
        last_line = ""
        error_line = ""
        code = -1
        try:
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            )
            self.process = process
            assert process.stdout is not None
            with process.stdout:
                for raw_line in process.stdout:
                    line = raw_line.strip()
                    if not line:
                        continue
                    last_line = line
                    if "ERROR:" in line:
                        error_line = line
                    destination = self._destination_from_line(line)
                    if destination:
                        last_path = destination
                    progress_match = re.search(
                        r"\[download\]\s+(\d+(?:\.\d+)?)%", line
                    )
                    if progress_match:
                        data = dict(data)
                        data.update(
                            active=True,
                            progress=float(progress_match.group(1)) / 100.0,
                            status=f"Downloading {progress_match.group(1)}%",
                            path=last_path,
                        )
                        self._publish(data)
                    elif line.startswith(
                        (
                            "[ExtractAudio]",
                            "[Merger]",
                            "[ffmpeg]",
                            "[VideoConvertor]",
                            "[Metadata]",
                        )
                    ):
                        data = dict(data)
                        data.update(
                            active=True,
                            status="Processing download...",
                            path=last_path,
                        )
                        self._publish(data)
            code = process.wait()
        except Exception as exc:
            error_line = str(exc)
            last_line = str(exc)
        finally:
            self.process = None
            self.active = False
        data = dict(data)
        if code == 0:
            data.update(
                active=False,
                ok=True,
                progress=1.0,
                status="Download complete",
                path=last_path,
                error="",
            )
        else:
            data.update(
                active=False,
                ok=False,
                status="Download failed",
                error=error_line
                or last_line
                or f"yt-dlp exited with code {code}",
            )
        self._publish(data)


def load_theme_colors() -> dict:
    colors = {
        "foreground": "#d4be98",
        "background": "#282828",
        "accent": "#7daea3",
        "color1": "#ea6962",
        "color2": "#a9b665",
        "color3": "#d8a657",
        "color4": "#7daea3",
        "color5": "#d3869b",
    }
    try:
        text = THEME_COLORS_PATH.read_text()
    except OSError:
        return colors
    for line in text.splitlines():
        match = re.match(
            r'\s*([A-Za-z0-9_]+)\s*=\s*"?(#[0-9a-fA-F]{6})"?', line
        )
        if match:
            colors[match.group(1).lower()] = match.group(2)
    return colors


def _hex_to_rgb(value: str):
    value = value.lstrip("#")
    if len(value) != 6:
        return (212, 190, 152)
    return tuple(int(value[index : index + 2], 16) for index in (0, 2, 4))


def _rgba(value: str, alpha: float) -> str:
    red, green, blue = _hex_to_rgb(value)
    alpha = min(1.0, max(0.0, alpha))
    return f"rgba({red},{green},{blue},{alpha:.4f})"


def build_css(colors: dict, opacity: float) -> str:
    foreground = colors.get("foreground", "#d4be98")
    background = colors.get("background", "#282828")
    accent = colors.get("accent", "#7daea3")
    color1 = colors.get("color1", "#ea6962")
    color2 = colors.get("color2", "#a9b665")
    color3 = colors.get("color3", "#d8a657")
    return f"""
* {{
    font-family: "JetBrainsMono Nerd Font Mono";
}}
window, window.background {{
    background-color: transparent;
    background-image: none;
}}
.card {{
    background-color: {_rgba(background, 0.55 * opacity)};
    border: 1px solid {_rgba(foreground, 0.18 * opacity)};
    border-radius: 22px;
    padding: 18px 24px;
}}
.title {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 12px;
    font-weight: bold;
}}
.place {{
    color: {_rgba(foreground, opacity)};
    font-size: 18px;
    font-weight: bold;
}}
.cond {{
    color: {_rgba(foreground, 0.95 * opacity)};
    font-size: 17px;
}}
.detail {{
    color: {_rgba(foreground, 0.72 * opacity)};
    font-size: 14px;
}}
.footer {{
    color: {_rgba(foreground, 0.55 * opacity)};
    font-size: 11px;
}}
.key {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 14px;
    font-weight: bold;
}}
.value {{
    color: {_rgba(foreground, opacity)};
    font-size: 15px;
}}
.metric-detail {{
    color: {_rgba(foreground, 0.72 * opacity)};
    font-size: 14px;
}}
.topheading {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 12px;
    font-weight: bold;
}}
.toplist {{
    color: {_rgba(foreground, 0.88 * opacity)};
    font-size: 14px;
}}
.pair-usd-cad {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 15px;
    font-weight: bold;
}}
.pair-usd-jpy {{
    color: {_rgba(color2, 0.95 * opacity)};
    font-size: 15px;
    font-weight: bold;
}}
.pair-cad-jpy {{
    color: {_rgba(color3, 0.95 * opacity)};
    font-size: 15px;
    font-weight: bold;
}}
.widget-controls {{
    background-color: {_rgba(background, 0.82 * opacity)};
    border: 1px solid {_rgba(foreground, 0.22 * opacity)};
    border-radius: 18px;
    padding: 4px 6px;
}}
.control-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 12px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.75 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 10px;
}}
.control-btn:hover {{
    color: {_rgba(foreground, 0.95 * opacity)};
    border-color: {_rgba(foreground, 0.40 * opacity)};
    background-color: {_rgba(foreground, 0.08 * opacity)};
}}
.control-btn.on {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.50 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.gear-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 12px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.75 * opacity)};
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 7px;
}}
.gear-btn:hover,
.gear-btn.active {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.45 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.update-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.62 * opacity)};
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 2px 4px;
}}
.update-btn:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.45 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.options-panel {{
    background-color: {_rgba(background, 0.92 * opacity)};
    border: 1px solid {_rgba(foreground, 0.22 * opacity)};
    border-radius: 16px;
    padding: 14px 18px;
}}
.options-title {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 12px;
    font-weight: bold;
}}
.options-section {{
    color: {_rgba(accent, 0.78 * opacity)};
    font-size: 10px;
    font-weight: bold;
    margin-top: 4px;
}}
.options-close {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.70 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 1px 7px;
}}
.options-close:hover {{
    color: {_rgba(foreground, 0.95 * opacity)};
    border-color: {_rgba(foreground, 0.50 * opacity)};
}}
.tab-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid transparent;
    border-radius: 8px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.60 * opacity)};
    font-size: 10px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 6px;
}}
.tab-btn:hover {{
    color: {_rgba(accent, 0.95 * opacity)};
    border-color: {_rgba(accent, 0.35 * opacity)};
}}
.tab-btn.active {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.50 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.state-bubble {{
    background-color: {_rgba(background, 0.55 * opacity)};
    background-image: none;
    border: 1px solid {_rgba(color3, 0.45 * opacity)};
    border-radius: 12px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(color3, 0.95 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 10px;
}}
.state-bubble:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.state-entry {{
    background-color: {_rgba(background, 0.55 * opacity)};
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    color: {_rgba(foreground, 0.92 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    font-size: 11px;
    min-height: 0;
    padding: 4px 8px;
}}
.state-entry:focus {{
    border-color: {_rgba(accent, 0.65 * opacity)};
}}
.battery-percent {{
    color: {_rgba(accent, 0.98 * opacity)};
    font-size: 30px;
    font-weight: bold;
}}
.battery-status {{
    color: {_rgba(foreground, 0.95 * opacity)};
    font-size: 14px;
    font-weight: bold;
}}
.yt-entry {{
    background-color: {_rgba(background, 0.55 * opacity)};
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    color: {_rgba(foreground, 0.92 * opacity)};
    caret-color: {_rgba(accent, 0.95 * opacity)};
    font-size: 11px;
    min-height: 0;
    padding: 4px 8px;
}}
.yt-entry:focus {{
    border-color: {_rgba(accent, 0.65 * opacity)};
}}
.yt-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.78 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 8px;
}}
.yt-btn:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.yt-download {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.50 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.yt-download:disabled {{
    color: {_rgba(foreground, 0.40 * opacity)};
    border-color: {_rgba(foreground, 0.15 * opacity)};
    background-color: transparent;
}}
.yt-progress trough {{
    background-color: {_rgba(foreground, 0.18 * opacity)};
    border: none;
    border-radius: 2px;
    min-height: 4px;
}}
.yt-progress progress {{
    background-color: {_rgba(accent, 0.80 * opacity)};
    border: none;
    border-radius: 2px;
    min-height: 4px;
}}
.state-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.78 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 8px;
}}
.state-btn:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.preset-scroll,
.preset-scroll viewport {{
    background-color: transparent;
    border: none;
}}
.preset-name {{
    color: {_rgba(foreground, 0.86 * opacity)};
    font-size: 11px;
}}
.preset-btn {{
    font-size: 10px;
    padding: 2px 6px;
}}
.preset-delete {{
    color: {_rgba(foreground, 0.60 * opacity)};
}}
.preset-delete:hover {{
    color: {_rgba(color1, 0.95 * opacity)};
    border-color: {_rgba(color1, 0.55 * opacity)};
    background-color: {_rgba(color1, 0.12 * opacity)};
}}
.delete-confirm {{
    color: {_rgba(color1, 0.98 * opacity)};
    border-color: {_rgba(color1, 0.60 * opacity)};
    background-color: {_rgba(color1, 0.14 * opacity)};
}}
.delete-confirm:hover {{
    color: {_rgba(color1, 1.0 * opacity)};
    border-color: {_rgba(color1, 0.80 * opacity)};
    background-color: {_rgba(color1, 0.20 * opacity)};
}}
.option-label {{
    color: {_rgba(foreground, 0.82 * opacity)};
    font-size: 12px;
}}
.option-value {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 11px;
}}
.option-scale trough {{
    background-color: {_rgba(foreground, 0.18 * opacity)};
    border: none;
    border-radius: 3px;
    min-height: 4px;
}}
.option-scale highlight {{
    background-color: {_rgba(accent, 0.75 * opacity)};
    border-radius: 3px;
    min-height: 4px;
}}
.option-scale slider {{
    background-color: {_rgba(foreground, 0.90 * opacity)};
    border: 1px solid {_rgba(background, 0.90 * opacity)};
    border-radius: 7px;
    min-width: 12px;
    min-height: 12px;
    margin: -5px;
}}
.cal-nav {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.72 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 1px 7px;
}}
.cal-nav:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.cal-nav:disabled {{
    color: {_rgba(foreground, 0.35 * opacity)};
    border-color: {_rgba(foreground, 0.14 * opacity)};
}}
.cal-month {{
    color: {_rgba(accent, 0.95 * opacity)};
    font-size: 13px;
    font-weight: bold;
}}
.cal-weekday {{
    color: {_rgba(foreground, 0.55 * opacity)};
    font-size: 10px;
    font-weight: bold;
}}
.cal-day {{
    color: {_rgba(foreground, 0.92 * opacity)};
    font-size: 12px;
    border-radius: 6px;
}}
.cal-weekend {{
    color: {_rgba(color3, 0.92 * opacity)};
}}
.cal-day-other {{
    color: {_rgba(foreground, 0.28 * opacity)};
}}
.cal-day-today {{
    background-color: {_rgba(accent, 0.88 * opacity)};
    color: {_rgba(background, 0.98 * opacity)};
    font-weight: bold;
}}
.app-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.20 * opacity)};
    border-radius: 8px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.82 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 4px 6px;
}}
.app-btn:hover {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.55 * opacity)};
    background-color: {_rgba(accent, 0.12 * opacity)};
}}
.range-btn {{
    background-color: transparent;
    background-image: none;
    border: 1px solid {_rgba(foreground, 0.25 * opacity)};
    border-radius: 6px;
    box-shadow: none;
    text-shadow: none;
    color: {_rgba(foreground, 0.58 * opacity)};
    font-size: 11px;
    font-weight: bold;
    min-height: 0;
    min-width: 0;
    margin: 0;
    padding: 1px 7px;
}}
.range-btn:hover {{
    color: {_rgba(foreground, 0.92 * opacity)};
    border-color: {_rgba(foreground, 0.50 * opacity)};
    background-color: {_rgba(foreground, 0.08 * opacity)};
}}
.range-btn.active {{
    color: {_rgba(accent, 0.98 * opacity)};
    border-color: {_rgba(accent, 0.62 * opacity)};
    background-color: {_rgba(accent, 0.15 * opacity)};
}}
"""


def make_label(text: str, css_class: str, xalign: float = 0.0) -> Gtk.Label:
    label = Gtk.Label()
    label.set_text(text)
    label.set_xalign(xalign)
    label.get_style_context().add_class(css_class)
    return label


def make_update_button(on_click, tooltip: str) -> Gtk.Button:
    button = Gtk.Button()
    button.set_relief(Gtk.ReliefStyle.NONE)
    button.set_can_focus(False)
    button.set_focus_on_click(False)
    button.set_tooltip_text(tooltip)
    button.get_style_context().add_class("update-btn")
    button.add(
        Gtk.Image.new_from_icon_name(
            "view-refresh-symbolic", Gtk.IconSize.BUTTON
        )
    )
    button.connect("clicked", lambda _button: on_click())
    return button


def monitor_key(monitor) -> str:
    base = None
    try:
        base = monitor.get_connector()
    except Exception:
        pass
    if not base:
        try:
            base = monitor.get_model()
        except Exception:
            pass
    base = base or "monitor"
    try:
        geometry = monitor.get_geometry()
        return (
            f"{base}|{geometry.x},{geometry.y}|"
            f"{geometry.width}x{geometry.height}"
        )
    except Exception:
        return base


def resolve_custom_app(name: str):
    raw = Path(str(name)).expanduser()
    if raw.is_absolute():
        candidates = [raw]
    else:
        candidates = [
            Path.home() / ".local/share/applications" / raw,
            Path("/usr/share/applications") / raw,
        ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def load_custom_app_infos(entries):
    apps = []
    for entry in entries:
        path = resolve_custom_app(entry)
        if path is None:
            LOGGER.warning("Custom app desktop file not found: %s", entry)
            continue
        try:
            if GioUnix is not None:
                info = GioUnix.DesktopAppInfo.new_from_filename(str(path))
            else:
                info = Gio.DesktopAppInfo.new_from_filename(str(path))
        except Exception as exc:
            LOGGER.warning("Could not read custom app %s: %s", path, exc)
            continue
        if info is None:
            LOGGER.warning("Custom app could not be loaded: %s", path)
            continue
        name = info.get_name() or path.stem
        if " - " in name:
            name = name.split(" - ", 1)[0]
        apps.append((name, info, path))
    return apps


def create_layer_window(
    monitor,
    namespace: str,
    width: int,
    anchors: dict,
    margins: dict,
) -> Gtk.Window:
    window = Gtk.Window()
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_app_paintable(True)

    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if visual is not None:
        window.set_visual(visual)

    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_monitor(window, monitor)
    GtkLayerShell.set_namespace(window, namespace)
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.BOTTOM)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    GtkLayerShell.set_exclusive_zone(window, -1)

    # All bubbles are anchored top-left and moved by BubbleField through
    # dynamic left/top margins. The legacy anchors/margins arguments are
    # accepted for callers but intentionally ignored.
    del anchors, margins
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.TOP, True)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.LEFT, True)
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.TOP, 0)
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.LEFT, 0)

    window.set_size_request(width, -1)
    return window


def create_top_center_window(
    monitor,
    namespace: str,
    width: int,
    top_margin: int,
) -> Gtk.Window:
    window = Gtk.Window()
    window.set_decorated(False)
    window.set_resizable(False)
    window.set_skip_taskbar_hint(True)
    window.set_skip_pager_hint(True)
    window.set_accept_focus(False)
    window.set_focus_on_map(False)
    window.set_app_paintable(True)

    screen = window.get_screen()
    visual = screen.get_rgba_visual()
    if visual is not None:
        window.set_visual(visual)

    GtkLayerShell.init_for_window(window)
    GtkLayerShell.set_monitor(window, monitor)
    GtkLayerShell.set_namespace(window, namespace)
    GtkLayerShell.set_layer(window, GtkLayerShell.Layer.TOP)
    GtkLayerShell.set_keyboard_mode(window, GtkLayerShell.KeyboardMode.NONE)
    GtkLayerShell.set_exclusive_zone(window, -1)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.TOP, True)
    GtkLayerShell.set_anchor(window, GtkLayerShell.Edge.LEFT, True)
    GtkLayerShell.set_margin(window, GtkLayerShell.Edge.TOP, top_margin)
    geometry = monitor.get_geometry()
    left_margin = max(0, int((geometry.width - width) / 2.0))
    GtkLayerShell.set_margin(
        window, GtkLayerShell.Edge.LEFT, left_margin
    )
    window.set_size_request(width, -1)
    return window


class WeatherCard:
    def __init__(self, app, monitor, labels: list[str]):
        self.app = app
        self.window = create_layer_window(
            monitor,
            "omarchy-weather-widget",
            470,
            {
                GtkLayerShell.Edge.TOP: True,
                GtkLayerShell.Edge.LEFT: True,
            },
            {
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
            },
        )

        self.main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.title = make_label("WEATHER", "title")
        self.title.set_hexpand(True)
        header.pack_start(self.title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("weather"),
                "Update weather",
            ),
            False,
            False,
            0,
        )
        self.main_box.pack_start(header, False, False, 0)

        self.rows = []
        rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        for label_text in labels:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            place = make_label(label_text, "place")
            condition = make_label("Loading weather...", "cond")
            detail_one = make_label("", "detail")
            detail_two = make_label("", "detail")
            for widget in (place, condition, detail_one, detail_two):
                row.pack_start(widget, False, False, 0)
            rows_box.pack_start(row, False, False, 0)
            self.rows.append((place, condition, detail_one, detail_two))
        self.main_box.pack_start(rows_box, False, False, 0)

        self.footer = make_label("Loading weather...", "footer")
        self.footer.set_margin_top(2)
        self.main_box.pack_start(self.footer, False, False, 0)

        self.window.add(self.main_box)
        self.window.show_all()

    def update(self, entries: list[dict]):
        for row, entry in zip(self.rows, entries):
            place, condition, detail_one, detail_two = row
            label = entry.get("label") or ""
            if entry.get("ok"):
                if entry.get("auto") and entry.get("place"):
                    place.set_text(f"{label} · {entry['place']}")
                else:
                    place.set_text(entry.get("place") or label)
                condition.set_text(
                    f"{_fmt_temp(entry.get('temp'))} · "
                    f"{entry.get('desc') or 'Weather'}"
                )
                detail_one.set_text(
                    f"Feels {_fmt_temp(entry.get('feels'))} · "
                    f"Wind {_fmt_num(entry.get('wind'), 0)} km/h · "
                    f"Humidity {_fmt_num(entry.get('humidity'), 0)}%"
                )
                detail_two.set_text(
                    f"Today {_fmt_num(entry.get('high'), 0)}° / "
                    f"{_fmt_num(entry.get('low'), 0)}° · "
                    f"Precipitation {_fmt_num(entry.get('rain'), 0)}%"
                )
            elif entry.get("loading"):
                place.set_text(label)
                condition.set_text("Loading...")
                detail_one.set_text("")
                detail_two.set_text("")
            else:
                place.set_text(label)
                condition.set_text("Weather unavailable")
                detail_one.set_text("Retrying automatically")
                detail_two.set_text("")

        ok_entries = [entry for entry in entries if entry.get("ok")]
        if not ok_entries:
            if any(entry.get("loading") for entry in entries):
                self.footer.set_text("Loading weather...")
            else:
                self.footer.set_text("Weather unavailable, retrying")
        else:
            newest = max(
                float(entry.get("fetched_at") or 0) for entry in ok_entries
            )
            footer = (
                "Updated " + time.strftime("%H:%M", time.localtime(newest))
            )
            if any(
                entry.get("stale") or not entry.get("ok")
                for entry in entries
            ):
                footer += " · retrying"
            self.footer.set_text(footer)

    def destroy(self):
        self.window.destroy()


class StatusCard:
    def __init__(self, app, monitor):
        self.app = app
        self.window = create_layer_window(
            monitor,
            "omarchy-pc-status-widget",
            600,
            {
                GtkLayerShell.Edge.TOP: True,
                GtkLayerShell.Edge.RIGHT: True,
            },
            {
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
                GtkLayerShell.Edge.RIGHT: app.config["margins"]["right"],
            },
        )

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label("PC STATUS", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("status"),
                "Update PC status",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        self.values = {}
        self.details = {}
        for row_index, key in enumerate(("CPU", "MEM", "DISK")):
            key_label = make_label(key, "key")
            value_label = make_label("--", "value")
            detail_label = make_label("", "metric-detail")
            self.values[key] = value_label
            self.details[key] = detail_label
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(detail_label, 2, row_index, 1, 1)
        main_box.pack_start(grid, False, False, 0)

        top_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=34)
        top_box.set_margin_top(6)

        cpu_column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        cpu_heading = make_label("TOP CPU", "topheading")
        self.cpu_list = make_label("", "toplist")
        cpu_column.pack_start(cpu_heading, False, False, 0)
        cpu_column.pack_start(self.cpu_list, False, False, 0)
        top_box.pack_start(cpu_column, False, False, 0)

        memory_column = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2
        )
        memory_heading = make_label("TOP MEMORY", "topheading")
        self.memory_list = make_label("", "toplist")
        memory_column.pack_start(memory_heading, False, False, 0)
        memory_column.pack_start(self.memory_list, False, False, 0)
        top_box.pack_start(memory_column, False, False, 0)

        main_box.pack_start(top_box, False, False, 0)
        self.window.add(main_box)
        self.window.show_all()

    @staticmethod
    def _short_name(name: str) -> str:
        clean = re.sub(r"[\x00-\x1f]", "?", str(name)).strip() or "?"
        return clean[:16]

    @staticmethod
    def _fmt_memory(byte_count: int) -> str:
        gib = byte_count / (1024**3)
        if gib >= 1:
            return f"{gib:.1f}GiB"
        return f"{byte_count / (1024**2):.0f}MiB"

    @staticmethod
    def _fmt_percent(value: float) -> str:
        return f"{max(0.0, value):.1f}%"

    def update(self, stats: dict):
        loads = stats.get("loads") or (0.0, 0.0, 0.0)
        load_text = f"load {loads[0]:.2f} {loads[1]:.2f} {loads[2]:.2f}"
        temperature = stats.get("temperature")
        if temperature is not None:
            load_text += f" · {temperature:.0f}°C"

        self.values["CPU"].set_text(f"{stats['cpu_pct']:.0f}%")
        self.details["CPU"].set_text(load_text)
        self.values["MEM"].set_text(f"{stats['mem_pct']:.0f}%")
        self.details["MEM"].set_text(
            f"{stats['mem_used_gib']:.1f} / {stats['mem_total_gib']:.1f} GiB · "
            f"swap {stats['swap_used_gib']:.1f} / "
            f"{stats['swap_total_gib']:.1f} GiB"
        )
        self.values["DISK"].set_text(f"{stats['disk_pct']:.0f}%")
        self.details["DISK"].set_text(
            f"{stats['disk_used_gib']:.1f} / {stats['disk_total_gib']:.1f} GiB · /"
        )

        cpu_lines = [
            f"{self._short_name(name):<16} {self._fmt_percent(value):>8}"
            for name, value in stats.get("top_cpu", [])
        ]
        memory_lines = [
            f"{self._short_name(name):<16} {self._fmt_memory(value):>8}"
            for name, value in stats.get("top_mem", [])
        ]
        self.cpu_list.set_text("\n".join(cpu_lines))
        self.memory_list.set_text("\n".join(memory_lines))

    def destroy(self):
        self.window.destroy()


class CurrencyCard:
    def __init__(self, app, monitor):
        self.app = app
        self.data = None
        self.active_range = None
        self.window = create_layer_window(
            monitor,
            "omarchy-currency-widget",
            470,
            {
                GtkLayerShell.Edge.BOTTOM: True,
                GtkLayerShell.Edge.LEFT: True,
            },
            {
                GtkLayerShell.Edge.BOTTOM: app.config["margins"]["bottom"],
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
            },
        )

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        header.set_hexpand(True)
        title = make_label("CURRENCY", "title")
        title.set_hexpand(True)
        title.set_halign(Gtk.Align.START)
        title.set_valign(Gtk.Align.CENTER)
        header.pack_start(title, True, True, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        tabs.set_halign(Gtk.Align.END)
        tabs.set_valign(Gtk.Align.CENTER)
        self.range_buttons = {}
        for range_key in CURRENCY_RANGES:
            button = Gtk.Button(label=CURRENCY_RANGE_LABELS[range_key])
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("range-btn")
            button.connect("clicked", self._on_range_clicked, range_key)
            tabs.pack_start(button, False, False, 0)
            self.range_buttons[range_key] = button
        right_box = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        right_box.pack_start(tabs, False, False, 0)
        right_box.pack_start(
            make_update_button(
                lambda: self.app.refresh_widget("currency"),
                "Update currency",
            ),
            False,
            False,
            0,
        )
        header.pack_end(right_box, False, False, 0)
        main_box.pack_start(header, False, False, 0)

        grid = Gtk.Grid(column_spacing=16, row_spacing=4)
        grid.set_margin_top(2)
        self.rows = {}
        for row_index, (key, label, css_class, _color_key, _decimals) in enumerate(
            CURRENCY_PAIRS
        ):
            pair_label = make_label(label, css_class)
            value_label = make_label("--", "value", xalign=1.0)
            change_label = make_label("", "value", xalign=1.0)
            self.rows[key] = (value_label, change_label)
            grid.attach(pair_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(change_label, 2, row_index, 1, 1)
        main_box.pack_start(grid, False, False, 0)

        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(422, 86)
        self.chart.set_margin_top(4)
        self.chart.connect("draw", self._on_draw)
        main_box.pack_start(self.chart, False, False, 0)

        self.footer = make_label("Loading currency...", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.window.add(main_box)
        self.window.show_all()

    def set_range(self, range_key: str):
        if range_key not in CURRENCY_RANGES:
            return
        self.active_range = range_key
        for key, button in self.range_buttons.items():
            context = button.get_style_context()
            if key == range_key:
                context.add_class("active")
            else:
                context.remove_class("active")

    def _on_range_clicked(self, _button, range_key: str):
        self.app.set_currency_range(range_key)

    def update(self, data: dict):
        self.data = data
        if isinstance(data, dict) and data.get("ok"):
            pairs = data.get("pairs") or {}
            for key, _label, _css_class, _color_key, decimals in CURRENCY_PAIRS:
                pair = pairs.get(key)
                value_label, change_label = self.rows[key]
                if not isinstance(pair, dict):
                    value_label.set_text("--")
                    change_label.set_text("")
                    continue
                try:
                    value_label.set_text(
                        f"{float(pair.get('value')):.{int(pair.get('decimals', decimals))}f}"
                    )
                except (TypeError, ValueError):
                    value_label.set_text("--")
                try:
                    change_label.set_text(f"{float(pair.get('change')):+.2f}%")
                except (TypeError, ValueError):
                    change_label.set_text("")
            fetched = float(data.get("fetched_at") or time.time())
            period_text = data.get("period_text")
            if not period_text:
                period_text = (
                    f"{_short_date(data.get('period_start'))} - "
                    f"{_short_date(data.get('as_of'))}"
                )
            footer = (
                f"{period_text} · Updated "
                f"{time.strftime('%H:%M', time.localtime(fetched))}"
            )
            if data.get("stale"):
                footer += " · retrying"
            self.footer.set_text(footer)
        elif isinstance(data, dict) and data.get("loading"):
            for value_label, change_label in self.rows.values():
                value_label.set_text("--")
                change_label.set_text("")
            self.footer.set_text("Loading currency...")
        else:
            for value_label, change_label in self.rows.values():
                value_label.set_text("--")
                change_label.set_text("")
            self.footer.set_text("Currency unavailable, retrying")
        self.chart.queue_draw()

    def _on_draw(self, widget, cr):
        data = self.data
        if not isinstance(data, dict) or not data.get("ok"):
            return False
        pairs = data.get("pairs") or {}
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 4 or height <= 4:
            return False

        left = 2.0
        right = 2.0
        top = 3.0
        bottom = 3.0
        plotted = []
        all_values = []
        for key, _label, _css_class, _color_key, _decimals in CURRENCY_PAIRS:
            pair = pairs.get(key)
            if not isinstance(pair, dict):
                continue
            series = pair.get("series")
            if not isinstance(series, list) or len(series) < 2:
                continue
            values = [float(value) for value in series]
            plotted.append((key, values))
            all_values.extend(values)
        if not plotted:
            return False

        low = min(all_values)
        high = max(all_values)
        if high - low < 0.05:
            middle = (high + low) / 2.0
            low = middle - 0.05
            high = middle + 0.05
        if low > 0:
            low = 0.0
        if high < 0:
            high = 0.0
        padding = (high - low) * 0.10
        low -= padding
        high += padding

        def x_at(index, count):
            return left + (width - left - right) * (index / (count - 1))

        def y_at(value):
            return top + (height - top - bottom) * (
                1.0 - (value - low) / (high - low)
            )

        colors = self.app.colors or {}
        foreground = colors.get("foreground", "#d4be98")
        red, green, blue = _hex_to_rgb(foreground)
        alpha = max(0.0, min(1.0, 0.18 * self.app.opacity))
        cr.set_source_rgba(red / 255.0, green / 255.0, blue / 255.0, alpha)
        cr.set_line_width(1.0)
        zero_y = y_at(0.0)
        cr.move_to(left, zero_y)
        cr.line_to(width - right, zero_y)
        cr.stroke()

        for key, series in plotted:
            color_key = next(
                (
                    entry[3]
                    for entry in CURRENCY_PAIRS
                    if entry[0] == key
                ),
                "accent",
            )
            color_hex = colors.get(
                color_key, colors.get("accent", "#7daea3")
            )
            red, green, blue = _hex_to_rgb(color_hex)
            alpha = max(0.0, min(1.0, 0.95 * self.app.opacity))
            cr.set_source_rgba(
                red / 255.0, green / 255.0, blue / 255.0, alpha
            )
            cr.set_line_width(1.8)
            cr.set_line_cap(cairo.LINE_CAP_ROUND)
            cr.set_line_join(cairo.LINE_JOIN_ROUND)
            count = len(series)
            cr.move_to(x_at(0, count), y_at(series[0]))
            for index, value in enumerate(series[1:], 1):
                cr.line_to(x_at(index, count), y_at(value))
            cr.stroke()
        return False

    def destroy(self):
        self.window.destroy()


class CustomAppsCard:
    COLUMNS = 3

    def __init__(self, app, monitor):
        self.app = app
        self.window = create_layer_window(
            monitor,
            "omarchy-custom-apps-widget",
            470,
            {
                GtkLayerShell.Edge.LEFT: True,
                GtkLayerShell.Edge.TOP: True,
            },
            {
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
            },
        )
        self.main_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=8
        )
        self.main_box.get_style_context().add_class("card")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label("CUSTOM APPS", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("apps"),
                "Reload custom apps",
            ),
            False,
            False,
            0,
        )
        self.main_box.pack_start(header, False, False, 0)
        self.content_box = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=8
        )
        self.main_box.pack_start(self.content_box, False, False, 0)
        self.window.add(self.main_box)
        self.refresh_apps()
        self.window.show_all()

    def refresh_apps(self):
        for child in list(self.content_box.get_children()):
            child.destroy()
        entries = load_custom_app_infos(
            self.app.config.get("custom_apps", [])
        )
        if not entries:
            placeholder = make_label(
                "No custom apps configured", "footer"
            )
            self.content_box.pack_start(placeholder, False, False, 0)
            placeholder.show()
            return
        grid = Gtk.Grid(column_spacing=6, row_spacing=6)
        grid.set_column_homogeneous(True)
        for index, (name, info, path) in enumerate(entries):
            button = Gtk.Button()
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("app-btn")
            button.set_tooltip_text(name)
            label = Gtk.Label(label=name)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(16)
            label.set_xalign(0.5)
            button.add(label)
            button.connect(
                "clicked", self._on_app_clicked, info, name, path
            )
            grid.attach(
                button,
                index % self.COLUMNS,
                index // self.COLUMNS,
                1,
                1,
            )
        self.content_box.pack_start(grid, False, False, 0)
        grid.show_all()

    def _on_app_clicked(self, _button, info, name, path):
        try:
            launched = info.launch([], None)
        except Exception:
            LOGGER.exception("Could not launch custom app %s (%s)", name, path)
            return
        if launched is False:
            LOGGER.warning("Custom app did not launch: %s (%s)", name, path)
        else:
            LOGGER.info("Launched custom app %s (%s)", name, path)

    def destroy(self):
        self.window.destroy()


class CalendarCard:
    WEEKDAY_LABELS = ("MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN")

    def __init__(self, app, monitor):
        self.app = app
        today = datetime.date.today()
        self.today = today
        self.view_year = today.year
        self.view_month = today.month
        self.window = create_layer_window(
            monitor,
            "omarchy-calendar-widget",
            470,
            {
                GtkLayerShell.Edge.LEFT: True,
                GtkLayerShell.Edge.BOTTOM: True,
            },
            {
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
                GtkLayerShell.Edge.BOTTOM: app.config["margins"]["bottom"],
            },
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        main_box.get_style_context().add_class("card")

        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = make_label("CALENDAR", "title")
        title.set_hexpand(True)
        title_row.pack_start(title, True, True, 0)
        self.today_button = Gtk.Button(label="Today")
        self.today_button.set_relief(Gtk.ReliefStyle.NONE)
        self.today_button.set_can_focus(False)
        self.today_button.set_focus_on_click(False)
        self.today_button.get_style_context().add_class("cal-nav")
        self.today_button.connect("clicked", self._on_today_clicked)
        title_right = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=4
        )
        title_right.pack_start(self.today_button, False, False, 0)
        title_right.pack_start(
            make_update_button(
                lambda: self.app.refresh_widget("calendar"),
                "Update calendar",
            ),
            False,
            False,
            0,
        )
        title_row.pack_end(title_right, False, False, 0)
        main_box.pack_start(title_row, False, False, 0)

        month_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        prev_button = Gtk.Button(label="<")
        prev_button.set_relief(Gtk.ReliefStyle.NONE)
        prev_button.set_can_focus(False)
        prev_button.set_focus_on_click(False)
        prev_button.set_tooltip_text("Previous month")
        prev_button.get_style_context().add_class("cal-nav")
        prev_button.connect("clicked", self._on_prev_clicked)
        month_row.pack_start(prev_button, False, False, 0)
        self.month_label = make_label("", "cal-month", xalign=0.5)
        self.month_label.set_hexpand(True)
        month_row.pack_start(self.month_label, True, True, 0)
        next_button = Gtk.Button(label=">")
        next_button.set_relief(Gtk.ReliefStyle.NONE)
        next_button.set_can_focus(False)
        next_button.set_focus_on_click(False)
        next_button.set_tooltip_text("Next month")
        next_button.get_style_context().add_class("cal-nav")
        next_button.connect("clicked", self._on_next_clicked)
        month_row.pack_end(next_button, False, False, 0)
        main_box.pack_start(month_row, False, False, 0)

        weekday_grid = Gtk.Grid(column_spacing=2)
        weekday_grid.set_column_homogeneous(True)
        for column, label_text in enumerate(self.WEEKDAY_LABELS):
            weekday = make_label(label_text, "cal-weekday", xalign=0.5)
            weekday_grid.attach(weekday, column, 0, 1, 1)
        main_box.pack_start(weekday_grid, False, False, 0)

        self.day_grid = Gtk.Grid(column_spacing=2, row_spacing=1)
        self.day_grid.set_column_homogeneous(True)
        self.day_grid.set_row_homogeneous(True)
        main_box.pack_start(self.day_grid, False, False, 0)

        self._render()
        self.window.add(main_box)
        self.window.show_all()

    def _on_prev_clicked(self, _button):
        self._shift_month(-1)

    def _on_next_clicked(self, _button):
        self._shift_month(1)

    def _on_today_clicked(self, _button):
        today = datetime.date.today()
        self.today = today
        self.view_year = today.year
        self.view_month = today.month
        self._render()

    def _shift_month(self, delta):
        month_index = self.view_year * 12 + (self.view_month - 1) + delta
        self.view_year, zero_based_month = divmod(month_index, 12)
        self.view_month = zero_based_month + 1
        self._render()

    def refresh_today(self):
        today = datetime.date.today()
        if today != self.today:
            self.today = today
            self._render()

    def refresh_calendar(self):
        self.today = datetime.date.today()
        self._render()

    def _render(self):
        self.month_label.set_text(
            f"{calendar.month_name[self.view_month]} {self.view_year}".upper()
        )
        self.today_button.set_sensitive(
            not (
                self.view_year == self.today.year
                and self.view_month == self.today.month
            )
        )
        for child in self.day_grid.get_children():
            self.day_grid.remove(child)
        first = datetime.date(self.view_year, self.view_month, 1)
        start = first - datetime.timedelta(days=first.weekday())
        for index in range(42):
            day = start + datetime.timedelta(days=index)
            label = make_label(str(day.day), "cal-day", xalign=0.5)
            label.set_yalign(0.5)
            label.set_size_request(0, 24)
            context = label.get_style_context()
            if day.month != self.view_month:
                context.add_class("cal-day-other")
            if day.weekday() >= 5:
                context.add_class("cal-weekend")
            if day == self.today:
                context.add_class("cal-day-today")
            self.day_grid.attach(
                label, index % 7, index // 7, 1, 1
            )
            label.show()

    def destroy(self):
        self.window.destroy()


class DeepSeekCard:
    def __init__(self, app, monitor):
        self.app = app
        self.window = create_layer_window(
            monitor,
            "omarchy-deepseek-widget",
            600,
            {
                GtkLayerShell.Edge.BOTTOM: True,
                GtkLayerShell.Edge.RIGHT: True,
            },
            {
                GtkLayerShell.Edge.BOTTOM: app.config["margins"]["bottom"],
                GtkLayerShell.Edge.RIGHT: app.config["margins"]["right"],
            },
        )

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        main_box.get_style_context().add_class("card")

        hours = app.config["deepseek_window_hours"]
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label(f"DEEPSEEK · LAST {hours}H", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("deepseek"),
                "Update DeepSeek usage",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        self.values = {}
        self.details = {}
        for row_index, key in enumerate(("ACTIVE", "TOKENS", "COST")):
            key_label = make_label(key, "key")
            value_label = make_label("--", "value")
            detail_label = make_label("", "metric-detail")
            self.values[key] = value_label
            self.details[key] = detail_label
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(detail_label, 2, row_index, 1, 1)
        main_box.pack_start(grid, False, False, 0)

        self.footer = make_label("Loading DeepSeek usage...", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.window.add(main_box)
        self.window.show_all()

    def _reset(self):
        for value_label in self.values.values():
            value_label.set_text("--")
        for detail_label in self.details.values():
            detail_label.set_text("")

    def update(self, data: dict):
        if isinstance(data, dict) and data.get("ok"):
            self.values["ACTIVE"].set_text(
                _fmt_duration(data.get("active_ms") or 0)
            )
            self.details["ACTIVE"].set_text(
                f"{int(data.get('sessions') or 0)} sessions · "
                f"{int(data.get('turns') or 0)} turns · "
                f"{int(data.get('steps') or 0)} steps"
            )
            self.values["TOKENS"].set_text(
                _fmt_tokens(data.get("tokens") or 0)
            )
            self.details["TOKENS"].set_text(
                f"{_fmt_tokens(data.get('input'))} in · "
                f"{_fmt_tokens(data.get('output'))} out · "
                f"{_fmt_tokens(data.get('cache'))} cache"
            )
            self.values["COST"].set_text(_fmt_money(data.get("cost") or 0, "USD"))
            models = data.get("models") or []
            self.details["COST"].set_text(
                ", ".join(str(model) for model in models)
                if models
                else "deepseek-flash"
            )
            footer_parts = []
            balance = data.get("balance")
            if isinstance(balance, dict) and balance.get("total") is not None:
                footer_parts.append(
                    "Balance "
                    + _fmt_money(
                        balance.get("total"),
                        str(balance.get("currency") or "USD"),
                    )
                )
            fetched = float(data.get("fetched_at") or time.time())
            footer_parts.append(
                "Updated " + time.strftime("%H:%M", time.localtime(fetched))
            )
            if data.get("stale"):
                footer_parts.append("retrying")
            self.footer.set_text(" · ".join(footer_parts))
        elif isinstance(data, dict) and data.get("loading"):
            self._reset()
            self.footer.set_text("Loading DeepSeek usage...")
        else:
            self._reset()
            self.footer.set_text("DeepSeek usage unavailable, retrying")

    def destroy(self):
        self.window.destroy()


class DiskCard:
    def __init__(self, app, monitor):
        self.app = app
        self.data = None
        self.window = create_layer_window(
            monitor,
            "omarchy-disk-widget",
            600,
            {GtkLayerShell.Edge.RIGHT: True},
            {GtkLayerShell.Edge.RIGHT: app.config["margins"]["right"]},
        )

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label("DISK", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("disk"),
                "Update disk usage",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        top_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=24)
        pie_column = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=2
        )
        self.pie_chart = Gtk.DrawingArea()
        self.pie_chart.set_size_request(150, 104)
        self.pie_chart.connect("draw", self._on_pie_draw)
        pie_column.pack_start(self.pie_chart, False, False, 0)
        self.pie_caption = make_label("", "detail", xalign=0.5)
        pie_column.pack_start(self.pie_caption, False, False, 0)
        top_box.pack_start(pie_column, False, False, 0)

        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        grid.set_valign(Gtk.Align.CENTER)
        self.mount_rows = []
        for row_index in range(app.config["disk_max_mounts"]):
            key_label = make_label("", "key")
            value_label = make_label("", "value")
            detail_label = make_label("", "metric-detail")
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(detail_label, 2, row_index, 1, 1)
            self.mount_rows.append((key_label, value_label, detail_label))
        top_box.pack_start(grid, False, False, 0)
        main_box.pack_start(top_box, False, False, 0)

        self.files_heading = make_label("BIGGEST FILES", "topheading")
        self.files_heading.set_margin_top(4)
        main_box.pack_start(self.files_heading, False, False, 0)

        self.files_label = make_label("", "toplist")
        main_box.pack_start(self.files_label, False, False, 0)

        self.footer = make_label("Scanning largest files...", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.window.add(main_box)
        self.window.show_all()

    def update(self, data: dict):
        self.data = data
        if not isinstance(data, dict):
            return
        mounts = data.get("mounts") or []
        for index, (key_label, value_label, detail_label) in enumerate(
            self.mount_rows
        ):
            widgets = (key_label, value_label, detail_label)
            if index < len(mounts) and isinstance(mounts[index], dict):
                item = mounts[index]
                key_label.set_text(
                    _truncate_middle(str(item.get("mount") or ""), 16)
                )
                value_label.set_text(
                    f"{float(item.get('pct') or 0):.0f}%"
                )
                detail_label.set_text(
                    f"{float(item.get('used') or 0) / 1024**3:.1f}/"
                    f"{float(item.get('total') or 0) / 1024**3:.1f} GiB · "
                    f"{float(item.get('free') or 0) / 1024**3:.1f} free"
                )
                for widget in widgets:
                    widget.show()
            else:
                for widget in widgets:
                    widget.hide()

        if mounts and isinstance(mounts[0], dict):
            primary = mounts[0]
            self.pie_caption.set_text(
                f"{_truncate_middle(str(primary.get('mount') or ''), 12)} · "
                f"{float(primary.get('pct') or 0):.0f}% used"
            )
        else:
            self.pie_caption.set_text("")
        self.pie_chart.queue_draw()

        scan_label = str(data.get("scan_label") or "")
        heading = "BIGGEST FILES"
        if scan_label:
            heading += " " + scan_label
        self.files_heading.set_text(heading)

        biggest = data.get("biggest") or []
        if biggest:
            lines = []
            for index, item in enumerate(biggest, 1):
                if not isinstance(item, dict):
                    continue
                size_text = _fmt_file_size(item.get("size"))
                name = _display_disk_path(str(item.get("path") or ""))
                lines.append(f"{index:>2}. {size_text:>10}  {name}")
            self.files_label.set_text("\n".join(lines))
        else:
            self.files_label.set_text("")

        scanned_at = float(data.get("scanned_at") or 0)
        scanned_files = int(data.get("scanned_files") or 0)
        scan_error = data.get("scan_error") or ""
        if data.get("scanning"):
            self.footer.set_text("Scanning largest files...")
        elif scan_error:
            if biggest and scanned_at:
                self.footer.set_text(
                    "Scanned "
                    + time.strftime("%H:%M", time.localtime(scanned_at))
                    + " · retrying"
                )
            else:
                self.footer.set_text("Largest-file scan failed, retrying")
        elif biggest and scanned_at:
            footer = (
                "Scanned "
                + time.strftime("%H:%M", time.localtime(scanned_at))
                + f" · {len(biggest)} largest"
            )
            if scanned_files:
                footer += f" of {_fmt_tokens(scanned_files)} files"
            if data.get("stale"):
                footer += " · retrying"
            self.footer.set_text(footer)
        else:
            self.footer.set_text("No file scan data yet")

    def _on_pie_draw(self, widget, cr):
        data = self.data
        if not isinstance(data, dict):
            return False
        mounts = data.get("mounts") or []
        if not mounts or not isinstance(mounts[0], dict):
            return False
        primary = mounts[0]
        used = float(primary.get("used") or 0)
        free = float(primary.get("free") or 0)
        denominator = used + free
        if denominator <= 0:
            return False
        used_fraction = min(1.0, max(0.0, used / denominator))

        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width < 20 or height < 20:
            return False
        depth = 13.0
        radius_x = min(width * 0.38, 56.0)
        radius_y = radius_x * 0.50
        center_x = width / 2.0
        center_y = (height - depth) / 2.0

        colors = self.app.colors or {}
        accent = colors.get("accent", "#7daea3")
        foreground = colors.get("foreground", "#d4be98")
        opacity = max(0.0, min(1.0, self.app.opacity))

        slices = []
        if used_fraction > 0.0005:
            slices.append((used_fraction, accent, 0.95 * opacity, 0.60))
        if used_fraction < 0.9995:
            slices.append(
                (1.0 - used_fraction, foreground, 0.20 * opacity, 0.42)
            )
        if not slices:
            return False

        start_angle = -math.pi / 2.0
        ranges = []
        cursor = start_angle
        for fraction, color_hex, _top_alpha, side_factor in slices:
            end = cursor + 2.0 * math.pi * fraction
            ranges.append((cursor, end, color_hex, side_factor))
            cursor = end

        # Extruded front wall of the cylinder, split by slice colour.
        steps = 72
        for index in range(steps):
            angle0 = math.pi * index / steps
            angle1 = math.pi * (index + 1) / steps
            midpoint = (angle0 + angle1) / 2.0
            chosen = ranges[-1]
            for entry in ranges:
                if entry[0] <= midpoint <= entry[1]:
                    chosen = entry
                    break
            color_hex = chosen[2]
            side_factor = chosen[3]
            red, green, blue = _hex_to_rgb(color_hex)
            cr.set_source_rgba(
                red / 255.0 * side_factor,
                green / 255.0 * side_factor,
                blue / 255.0 * side_factor,
                opacity,
            )
            x0 = center_x + radius_x * math.cos(angle0)
            y0 = center_y + radius_y * math.sin(angle0)
            x1 = center_x + radius_x * math.cos(angle1)
            y1 = center_y + radius_y * math.sin(angle1)
            cr.move_to(x0, y0)
            cr.line_to(x1, y1)
            cr.line_to(x1, y1 + depth)
            cr.line_to(x0, y0 + depth)
            cr.close_path()
            cr.fill()

        # Top ellipse slices.
        cr.save()
        cr.translate(center_x, center_y)
        cr.scale(1.0, radius_y / radius_x)
        cursor = start_angle
        for fraction, color_hex, top_alpha, _side_factor in slices:
            end = cursor + 2.0 * math.pi * fraction
            red, green, blue = _hex_to_rgb(color_hex)
            cr.set_source_rgba(
                red / 255.0, green / 255.0, blue / 255.0, top_alpha
            )
            cr.move_to(0.0, 0.0)
            cr.arc(0.0, 0.0, radius_x, cursor, end)
            cr.close_path()
            cr.fill()
            cursor = end
        red, green, blue = _hex_to_rgb(foreground)
        cr.set_source_rgba(
            red / 255.0, green / 255.0, blue / 255.0, 0.28 * opacity
        )
        cr.set_line_width(1.0)
        cr.arc(0.0, 0.0, radius_x, 0.0, 2.0 * math.pi)
        cr.stroke()
        if len(slices) > 1:
            boundary = start_angle + 2.0 * math.pi * slices[0][0]
            cr.move_to(0.0, 0.0)
            cr.line_to(
                radius_x * math.cos(boundary),
                radius_x * math.sin(boundary),
            )
            cr.stroke()
        cr.restore()
        return False

    def destroy(self):
        self.window.destroy()


class BatteryCard:
    def __init__(self, app, monitor):
        self.app = app
        self.data = None
        self.window = create_layer_window(
            monitor,
            "omarchy-battery-widget",
            600,
            {
                GtkLayerShell.Edge.RIGHT: True,
                GtkLayerShell.Edge.TOP: True,
            },
            {
                GtkLayerShell.Edge.RIGHT: app.config["margins"]["right"],
                GtkLayerShell.Edge.TOP: app.config["margins"]["top"],
            },
        )
        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        main_box.get_style_context().add_class("card")

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label("BATTERY", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("battery"),
                "Update battery",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        summary = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        self.percent_label = make_label("--", "battery-percent")
        summary.pack_start(self.percent_label, False, False, 0)
        status_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        self.status_label = make_label("Reading battery...", "battery-status")
        self.substatus_label = make_label("", "footer")
        status_box.pack_start(self.status_label, False, False, 0)
        status_box.pack_start(self.substatus_label, False, False, 0)
        summary.pack_start(status_box, True, True, 0)
        main_box.pack_start(summary, False, False, 0)

        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        self.values = {}
        self.details = {}
        for row_index, key in enumerate(("DRAIN", "ENERGY", "POWER")):
            key_label = make_label(key, "key")
            value_label = make_label("--", "value")
            detail_label = make_label("", "metric-detail")
            self.values[key] = value_label
            self.details[key] = detail_label
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            grid.attach(detail_label, 2, row_index, 1, 1)
        main_box.pack_start(grid, False, False, 0)

        self.chart = Gtk.DrawingArea()
        self.chart.set_size_request(520, 58)
        self.chart.connect("draw", self._on_draw)
        main_box.pack_start(self.chart, False, False, 0)
        main_box.pack_start(
            make_label("DRAIN HISTORY · LAST 5 MIN", "footer"),
            False,
            False,
            0,
        )
        self.footer = make_label("", "footer")
        main_box.pack_start(self.footer, False, False, 0)

        self.window.add(main_box)
        self.window.show_all()

    @staticmethod
    def _fmt_value(value, digits=1, suffix=""):
        if isinstance(value, (int, float)):
            return f"{float(value):.{digits}f}{suffix}"
        return "--"

    def update(self, data: dict):
        self.data = data
        if not isinstance(data, dict) or not data.get("ok"):
            self.percent_label.set_text("--")
            self.status_label.set_text("No battery found")
            self.substatus_label.set_text("")
            for key in self.values:
                self.values[key].set_text("--")
                self.details[key].set_text("")
            self.footer.set_text("No battery device in /sys/class/power_supply")
            self.chart.queue_draw()
            return

        percent = data.get("percent")
        self.percent_label.set_text(
            f"{float(percent):.0f}%" if isinstance(percent, (int, float)) else "--"
        )
        status = str(data.get("status") or "Unknown")
        time_seconds = data.get("time_seconds")
        status_text = status
        if isinstance(time_seconds, (int, float)):
            duration = _fmt_duration(time_seconds * 1000.0)
            if "discharg" in status.lower():
                status_text = f"{status} · {duration} left"
            elif "charg" in status.lower():
                status_text = f"{status} · {duration} to full"
        self.status_label.set_text(status_text)
        ac_online = data.get("ac_online")
        ac_text = (
            "AC online"
            if ac_online is True
            else "AC offline"
            if ac_online is False
            else "AC unknown"
        )
        sampled = float(data.get("sampled_at") or time.time())
        self.substatus_label.set_text(
            f"{ac_text} · Updated "
            f"{time.strftime('%H:%M:%S', time.localtime(sampled))}"
        )

        power = data.get("power_w")
        avg = data.get("avg_power_w")
        low = data.get("min_power_w")
        high = data.get("max_power_w")
        self.values["DRAIN"].set_text(
            self._fmt_value(power, 1, " W")
        )
        drain_parts = []
        if isinstance(avg, (int, float)):
            drain_parts.append(f"avg {avg:.1f} W")
        if isinstance(low, (int, float)):
            drain_parts.append(f"low {low:.1f} W")
        if isinstance(high, (int, float)):
            drain_parts.append(f"peak {high:.1f} W")
        self.details["DRAIN"].set_text(
            " · ".join(drain_parts) or "Collecting samples..."
        )

        energy_now = data.get("energy_now_wh")
        energy_full = data.get("energy_full_wh")
        energy_design = data.get("energy_design_wh")
        if isinstance(energy_now, (int, float)) and isinstance(
            energy_full, (int, float)
        ):
            self.values["ENERGY"].set_text(
                f"{energy_now:.1f} / {energy_full:.1f} Wh"
            )
        else:
            self.values["ENERGY"].set_text("--")
        energy_parts = []
        if isinstance(energy_design, (int, float)):
            energy_parts.append(f"design {energy_design:.1f} Wh")
        health = data.get("health_pct")
        if isinstance(health, (int, float)):
            energy_parts.append(f"health {health:.0f}%")
        self.details["ENERGY"].set_text(
            " · ".join(energy_parts) or "--"
        )

        current = data.get("current_a")
        voltage = data.get("voltage_v")
        power_parts = []
        if isinstance(current, (int, float)):
            power_parts.append(f"{current:.2f} A")
        if isinstance(voltage, (int, float)):
            power_parts.append(f"{voltage:.2f} V")
        self.values["POWER"].set_text(" · ".join(power_parts) or "--")
        power_detail = [ac_text]
        cycles = data.get("cycles")
        if isinstance(cycles, (int, float)):
            power_detail.append(f"{int(cycles)} cycles")
        technology = data.get("technology")
        if technology:
            power_detail.append(str(technology))
        self.details["POWER"].set_text(" · ".join(power_detail))

        footer_parts = []
        manufacturer = str(data.get("manufacturer") or "")
        model = str(data.get("model") or "")
        name = " ".join(part for part in (manufacturer, model) if part)
        if name:
            footer_parts.append(name)
        serial = str(data.get("serial") or "")
        if serial:
            footer_parts.append(f"serial {serial}")
        self.footer.set_text(
            " · ".join(footer_parts) or "Battery information"
        )
        self.chart.queue_draw()

    def _on_draw(self, widget, cr):
        data = self.data
        width = widget.get_allocated_width()
        height = widget.get_allocated_height()
        if width <= 4 or height <= 4:
            return False
        colors = self.app.colors or {}
        foreground = colors.get("foreground", "#d4be98")
        accent = colors.get("accent", "#7daea3")
        fr, fg, fb = _hex_to_rgb(foreground)
        ar, ag, ab = _hex_to_rgb(accent)
        opacity = self.app.opacity
        cr.set_line_width(1.0)
        for fraction in (0.25, 0.5, 0.75):
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.10 * opacity
            )
            cr.move_to(0.0, height * fraction)
            cr.line_to(width, height * fraction)
            cr.stroke()
        history = (
            data.get("history")
            if isinstance(data, dict) and data.get("ok")
            else []
        )
        points = []
        for entry in history or []:
            if (
                isinstance(entry, (list, tuple))
                and len(entry) >= 2
                and isinstance(entry[0], (int, float))
                and isinstance(entry[1], (int, float))
            ):
                points.append((float(entry[0]), float(entry[1])))
        if len(points) < 2:
            cr.set_source_rgba(
                fr / 255.0, fg / 255.0, fb / 255.0, 0.55 * opacity
            )
            cr.select_font_face(
                "JetBrainsMono Nerd Font Mono",
                cairo.FONT_SLANT_NORMAL,
                cairo.FONT_WEIGHT_NORMAL,
            )
            cr.set_font_size(10)
            cr.move_to(4.0, height / 2.0 + 3.0)
            cr.show_text("Collecting drain history...")
            return False
        values = [value for _stamp, value in points]
        low = min(values)
        high = max(values)
        if high - low < 0.2:
            middle = (high + low) / 2.0
            low = middle - 0.2
            high = middle + 0.2
        time_start = points[0][0]
        time_end = points[-1][0]
        if time_end <= time_start:
            time_end = time_start + 1.0
        pad_top = 4.0
        pad_bottom = 4.0

        def x_at(timestamp):
            return (
                (timestamp - time_start) / (time_end - time_start)
            ) * (width - 2.0) + 1.0

        def y_at(value):
            return (
                height
                - pad_bottom
                - (value - low) / (high - low) * (height - pad_top - pad_bottom)
            )

        cr.move_to(x_at(points[0][0]), y_at(values[0]))
        for stamp, value in points[1:]:
            cr.line_to(x_at(stamp), y_at(value))
        cr.line_to(x_at(time_end), height)
        cr.line_to(x_at(time_start), height)
        cr.close_path()
        cr.set_source_rgba(
            ar / 255.0, ag / 255.0, ab / 255.0, 0.14 * opacity
        )
        cr.fill()

        cr.move_to(x_at(points[0][0]), y_at(values[0]))
        for stamp, value in points[1:]:
            cr.line_to(x_at(stamp), y_at(value))
        cr.set_source_rgba(
            ar / 255.0, ag / 255.0, ab / 255.0, 0.95 * opacity
        )
        cr.set_line_width(1.8)
        cr.set_line_join(cairo.LINE_JOIN_ROUND)
        cr.stroke()
        cr.arc(
            x_at (points[-1][0]),
            y_at(values[-1]),
            2.5,
            0.0,
            math.tau,
        )
        cr.fill()
        return False

    def destroy(self):
        self.window.destroy()


class YouTubeCard:
    QUALITY_OPTIONS = (
        ("best", "BEST"),
        ("1080", "1080P"),
        ("720", "720P"),
    )

    def __init__(self, app, monitor):
        self.app = app
        self.quality = "best"
        self.window = create_layer_window(
            monitor,
            "omarchy-youtube-widget",
            600,
            {
                GtkLayerShell.Edge.LEFT: True,
                GtkLayerShell.Edge.BOTTOM: True,
            },
            {
                GtkLayerShell.Edge.LEFT: app.config["margins"]["left"],
                GtkLayerShell.Edge.BOTTOM: app.config["margins"]["bottom"],
            },
        )
        GtkLayerShell.set_keyboard_mode(
            self.window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        self.window.set_accept_focus(True)

        main_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        main_box.get_style_context().add_class("card")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        title = make_label("YOUTUBE", "title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        header.pack_end(
            make_update_button(
                lambda: self.app.refresh_widget("youtube"),
                "Refresh download status",
            ),
            False,
            False,
            0,
        )
        main_box.pack_start(header, False, False, 0)

        url_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.url_entry = Gtk.Entry()
        self.url_entry.set_placeholder_text("Paste YouTube link")
        self.url_entry.set_hexpand(True)
        self.url_entry.get_style_context().add_class("yt-entry")
        self.url_entry.connect(
            "activate", lambda _entry: self._on_download_clicked()
        )
        self.paste_button = Gtk.Button(label="Paste")
        self.paste_button.set_relief(Gtk.ReliefStyle.NONE)
        self.paste_button.set_can_focus(False)
        self.paste_button.set_focus_on_click(False)
        self.paste_button.get_style_context().add_class("yt-btn")
        self.paste_button.connect("clicked", self._on_paste_clicked)
        self.download_button = Gtk.Button(label="Download")
        self.download_button.set_relief(Gtk.ReliefStyle.NONE)
        self.download_button.set_can_focus(False)
        self.download_button.set_focus_on_click(False)
        self.download_button.get_style_context().add_class("yt-btn")
        self.download_button.get_style_context().add_class("yt-download")
        self.download_button.connect(
            "clicked", self._on_download_clicked
        )
        url_row.pack_start(self.url_entry, True, True, 0)
        url_row.pack_start(self.paste_button, False, False, 0)
        url_row.pack_start(self.download_button, False, False, 0)
        main_box.pack_start(url_row, False, False, 0)

        options_row = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=8
        )
        music_label = make_label("Music only", "option-label")
        options_row.pack_start(music_label, False, False, 0)
        self.music_switch = Gtk.Switch()
        self.music_switch.set_active(False)
        self.music_switch.set_can_focus(False)
        self.music_switch.set_tooltip_text("Extract audio as MP3")
        self.music_switch.get_style_context().add_class("option-switch")
        options_row.pack_start(self.music_switch, False, False, 0)
        quality_wrap = Gtk.Box(
            orientation=Gtk.Orientation.HORIZONTAL, spacing=5
        )
        quality_wrap.pack_start(
            make_label("Video quality", "option-label"), False, False, 0
        )
        self.quality_buttons = {}
        for quality_key, quality_label in self.QUALITY_OPTIONS:
            button = Gtk.Button(label=quality_label)
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("range-btn")
            if quality_key == self.quality:
                button.get_style_context().add_class("active")
            button.connect(
                "clicked", self._on_quality_clicked, quality_key
            )
            quality_wrap.pack_start(button, False, False, 0)
            self.quality_buttons[quality_key] = button
        options_row.pack_end(quality_wrap, False, False, 0)
        main_box.pack_start(options_row, False, False, 0)

        self.progress_bar = Gtk.ProgressBar()
        self.progress_bar.set_show_text(False)
        self.progress_bar.set_fraction(0.0)
        self.progress_bar.get_style_context().add_class("yt-progress")
        main_box.pack_start(self.progress_bar, False, False, 0)

        self.status_label = make_label(
            "Paste a link to download", "footer"
        )
        self.status_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.status_label.set_max_width_chars(76)
        main_box.pack_start(self.status_label, False, False, 0)
        self.destination_label = make_label(
            "Folder: " + _display_disk_path(self.app.youtube.download_dir),
            "footer",
        )
        self.destination_label.set_ellipsize(Pango.EllipsizeMode.END)
        self.destination_label.set_max_width_chars(76)
        main_box.pack_start(self.destination_label, False, False, 0)

        self.window.add(main_box)
        self.window.show_all()
        self.update(self.app.youtube.data)

    def _on_paste_clicked(self, _button):
        try:
            clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
            text = clipboard.wait_for_text()
        except Exception:
            LOGGER.exception("Could not read clipboard")
            text = None
        if text:
            self.url_entry.set_text(text.strip())
        else:
            self.status_label.set_text("Could not read clipboard")

    def _on_download_clicked(self, _button=None):
        self.app.youtube.request_download(
            self.url_entry.get_text(),
            self.music_switch.get_active(),
            self.quality,
        )

    def _on_quality_clicked(self, _button, quality_key):
        self.quality = quality_key
        for key, button in self.quality_buttons.items():
            context = button.get_style_context()
            if key == quality_key:
                context.add_class("active")
            else:
                context.remove_class("active")

    def update(self, data: dict):
        if not isinstance(data, dict):
            return
        active = bool(data.get("active"))
        for widget in (
            self.url_entry,
            self.paste_button,
            self.download_button,
            self.music_switch,
            *self.quality_buttons.values(),
        ):
            widget.set_sensitive(not active)
        self.download_button.set_label(
            "Downloading..." if active else "Download"
        )
        progress = data.get("progress")
        try:
            fraction = min(1.0, max(0.0, float(progress or 0.0)))
        except (TypeError, ValueError):
            fraction = 0.0
        self.progress_bar.set_fraction(fraction)
        status = " ".join(
            str(data.get("status") or "Paste a link to download").split()
        )
        error = " ".join(str(data.get("error") or "").split())
        if error and not active:
            status = f"{status}: {error}"
        self.status_label.set_text(status)
        self.status_label.set_tooltip_text(status)
        path = str(data.get("path") or "")
        if path:
            destination = _display_disk_path(path)
            self.destination_label.set_text("Saved: " + destination)
            self.destination_label.set_tooltip_text(path)
        else:
            destination = str(
                data.get("destination") or self.app.youtube.download_dir
            )
            self.destination_label.set_text(
                "Folder: " + _display_disk_path(destination)
            )
            self.destination_label.set_tooltip_text(destination)

    def destroy(self):
        self.window.destroy()


def hyprland_cursor_pos():
    text = hyprland_request("cursorpos")
    if not text:
        return None
    try:
        x_text, y_text = text.strip().split(",", 1)
        return int(x_text.strip()), int(y_text.strip())
    except ValueError:
        return None


def _hyprland_socket_candidates():
    runtime = Path(
        os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    )
    signature = os.environ.get("HYPRLAND_INSTANCE_SIGNATURE")
    candidates = []
    if signature:
        candidates.append(runtime / "hypr" / signature / ".socket.sock")
    hypr_root = runtime / "hypr"
    try:
        if hypr_root.is_dir():
            for entry in sorted(hypr_root.iterdir()):
                candidate = entry / ".socket.sock"
                if candidate.exists() and candidate not in candidates:
                    candidates.append(candidate)
    except OSError:
        pass
    return candidates


def hyprland_request(command: str):
    for candidate in _hyprland_socket_candidates():
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
                sock.settimeout(0.5)
                sock.connect(str(candidate))
                sock.sendall(command.encode("utf-8"))
                chunks = []
                while True:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    chunks.append(chunk)
            return b"".join(chunks).decode("utf-8", "replace")
        except OSError:
            continue
    return None


def desktop_visibility_by_monitor():
    monitors_text = hyprland_request("j/monitors")
    clients_text = hyprland_request("j/clients")
    if not monitors_text or not clients_text:
        return None
    try:
        monitors = json.loads(monitors_text)
        clients = json.loads(clients_text)
    except (TypeError, ValueError):
        return None
    if not isinstance(monitors, list) or not isinstance(clients, list):
        return None
    visibility = {}
    for monitor in monitors:
        if not isinstance(monitor, dict):
            continue
        try:
            geometry = (
                int(monitor["x"]),
                int(monitor["y"]),
                int(monitor["width"]),
                int(monitor["height"]),
            )
        except (KeyError, TypeError, ValueError):
            continue
        if not monitor.get("dpmsStatus", True):
            visibility[geometry] = False
            continue
        active = monitor.get("activeWorkspace") or {}
        special = monitor.get("specialWorkspace") or {}
        workspace_ids = set()
        if active.get("id") is not None:
            workspace_ids.add(active["id"])
        if special.get("id") is not None:
            workspace_ids.add(special["id"])
        monitor_id = monitor.get("id")
        covered = False
        for client in clients:
            if not isinstance(client, dict):
                continue
            if client.get("monitor") != monitor_id:
                continue
            if not client.get("mapped", True) or client.get("hidden", False):
                continue
            workspace = client.get("workspace") or {}
            if workspace.get("id") in workspace_ids or client.get("pinned"):
                covered = True
                break
        visibility[geometry] = not covered
    return visibility


class BubbleField:
    SPRING = 0.35
    DAMPING = 0.80
    WANDER = 22.0
    SWIRL = 0.018
    MAX_SPEED = 190.0
    WALL_RESTITUTION = 0.72
    BUBBLE_RESTITUTION = 0.78
    REST_SPEED = 5.0
    REST_DELAY = 1.2
    WANDER_DECAY_SECONDS = 9.0

    def __init__(self, app, monitor):
        self.app = app
        self.monitor = monitor
        self.monitor_key = monitor_key(monitor)
        geometry = monitor.get_geometry()
        self.monitor_geometry = (
            int(geometry.x),
            int(geometry.y),
            int(geometry.width),
            int(geometry.height),
        )
        self.monitor_x = float(geometry.x)
        self.monitor_y = float(geometry.y)
        self.width = float(geometry.width)
        self.height = float(geometry.height)
        margins = app.config["margins"]
        self.initial_left = float(margins.get("left", 32))
        self.initial_right = float(margins.get("right", 32))
        self.initial_top = float(margins.get("top", 44))
        self.initial_bottom = float(margins.get("bottom", 32))
        self.side_inset = 10.0
        self.top_inset = 34.0
        self.bottom_inset = 12.0
        self.bubbles = []
        self.by_key = {}
        self.initialized = False
        self.elapsed = 0.0
        self.drag_bubble = None
        self.button_devices = []
        self.button_watches = []
        self.button_release_pending = False
        self.monitor_visible = True
        self.effect_enabled = True
        self.static = False
        self.wake_elapsed = 0.0
        self.rest_elapsed = 0.0
        self.rest_sample_elapsed = 0.0
        self.apply_settings()

    def apply_settings(self):
        config = self.app.config
        self.spring = float(config.get("bubble_spring", self.SPRING))
        self.damping = float(config.get("bubble_damping", self.DAMPING))
        self.wander = float(config.get("bubble_wander", self.WANDER))
        self.swirl = float(config.get("bubble_swirl", self.SWIRL))
        self.max_speed = float(config.get("bubble_max_speed", self.MAX_SPEED))
        self.bubble_restitution = float(
            config.get("bubble_bounce", self.BUBBLE_RESTITUTION)
        )
        self.rest_speed = float(
            config.get("bubble_rest_speed", self.REST_SPEED)
        )
        self.rest_delay = float(
            config.get("bubble_rest_delay", self.REST_DELAY)
        )
        self.effect_enabled = bool(config.get("bubbles_enabled", True))

    def needs_animation(self):
        if not self.monitor_visible:
            return False
        enabled_bubbles = [
            bubble
            for bubble in self.bubbles
            if bubble.get("enabled", True)
        ]
        if not enabled_bubbles:
            return False
        if (
            self.drag_bubble is not None
            and self.drag_bubble.get("enabled", True)
        ):
            return True
        if any(bubble.get("pressed") for bubble in enabled_bubbles):
            return True
        return self.effect_enabled and not self.static

    def wake(self):
        self.static = False
        self.wake_elapsed = 0.0
        self._reset_rest()

    def freeze(self):
        for bubble in self.bubbles:
            bubble["vx"] = 0.0
            bubble["vy"] = 0.0
        self._reset_rest()

    def _reset_rest(self):
        self.rest_elapsed = 0.0
        self.rest_sample_elapsed = 0.0
        for bubble in self.bubbles:
            bubble["rest_ref_x"] = bubble["x"]
            bubble["rest_ref_y"] = bubble["y"]

    def add_bubble(self, key: str, card):
        bubble = {
            "key": key,
            "card": card,
            "x": 0.0,
            "y": 0.0,
            "vx": 0.0,
            "vy": 0.0,
            "w": 0.0,
            "h": 0.0,
            "mass": 1.0,
            "enabled": True,
            "dragging": False,
            "use_ipc": False,
            "grab_dx": 0.0,
            "grab_dy": 0.0,
            "last_drag_ox": 0.0,
            "last_drag_oy": 0.0,
            "last_ix": None,
            "last_iy": None,
            "rest_ref_x": 0.0,
            "rest_ref_y": 0.0,
            "phase": (len(self.bubbles) + 1) * 1.6180339887,
        }
        self.bubbles.append(bubble)
        self.by_key[key] = bubble
        card._bubble_owner = (self, bubble)
        return bubble

    def _measure(self, bubble):
        window = bubble["card"].window
        try:
            width, height = window.get_size()
        except Exception:
            width = height = 0
        if width <= 10 or height <= 10:
            width = window.get_allocated_width()
            height = window.get_allocated_height()
        if width <= 10:
            requested = window.get_size_request()[0]
            width = requested if requested > 10 else 400
        if height <= 10:
            return 0, 0
        bubble["w"] = float(width)
        bubble["h"] = float(height)
        bubble["mass"] = max(1.0, (width * height) / 100000.0)
        return width, height

    def _clamp(self, bubble, x, y):
        min_x = self.side_inset
        max_x = max(min_x, self.width - self.side_inset - bubble["w"])
        min_y = self.top_inset
        max_y = max(min_y, self.height - self.bottom_inset - bubble["h"])
        return min(max(x, min_x), max_x), min(max(y, min_y), max_y)

    def initialize(self):
        if self.initialized:
            return True
        for bubble in self.bubbles:
            width, height = self._measure(bubble)
            if width <= 10 or height <= 10:
                return False
        for bubble in self.bubbles:
            width = bubble["w"]
            height = bubble["h"]
            key = bubble["key"]
            if key == "weather":
                x = self.initial_left
                y = self.initial_top
            elif key == "status":
                x = self.width - self.initial_right - width
                y = self.initial_top
            elif key == "currency":
                x = self.initial_left
                y = self.height - self.initial_bottom - height
            elif key == "deepseek":
                x = self.width - self.initial_right - width
                y = self.height - self.initial_bottom - height
            elif key == "disk":
                x = self.width - self.initial_right - width
                y = (self.height - height) / 2.0
            elif key == "apps":
                x = self.initial_left
                y = (self.height - height) / 2.0
            elif key == "calendar":
                x = (self.width - width) / 2.0
                y = self.height - self.initial_bottom - height
            elif key == "battery":
                x = (self.width - width) / 2.0
                y = (self.height - height) / 2.0 - 150.0
            elif key == "youtube":
                x = (self.width - width) / 2.0
                y = (self.height - height) / 2.0 + 150.0
            else:
                x = (self.width - width) / 2.0
                y = (self.height - height) / 2.0
            x, y = self._clamp(bubble, float(x), float(y))
            bubble["x"] = x
            bubble["y"] = y
            bubble["vx"] = 0.0
            bubble["vy"] = 0.0
        self.initialized = True
        for bubble in self.bubbles:
            self._apply(bubble, force=True)
        return True

    def _apply(self, bubble, force: bool = False):
        ix = int(round(bubble["x"]))
        iy = int(round(bubble["y"]))
        if (
            not force
            and ix == bubble["last_ix"]
            and iy == bubble["last_iy"]
        ):
            return
        window = bubble["card"].window
        GtkLayerShell.set_margin(window, GtkLayerShell.Edge.LEFT, ix)
        GtkLayerShell.set_margin(window, GtkLayerShell.Edge.TOP, iy)
        bubble["last_ix"] = ix
        bubble["last_iy"] = iy

    def drag_begin(self, bubble, start_x, start_y):
        if bubble.get("dragging") or bubble.get("pressed"):
            return
        bubble["pressed"] = True
        bubble["press_x"] = float(start_x)
        bubble["press_y"] = float(start_y)
        bubble["grab_dx"] = float(start_x)
        bubble["grab_dy"] = float(start_y)
        bubble["vx"] = 0.0
        bubble["vy"] = 0.0
        bubble["last_drag_ox"] = 0.0
        bubble["last_drag_oy"] = 0.0
        self._start_button_monitor()
        self.app.ensure_animation()

    def _start_button_monitor(self):
        if self.button_devices or evdev_module is None:
            return
        keys = evdev_module.ecodes
        devices = []
        watches = []
        for path in evdev_module.list_devices():
            device = None
            try:
                device = evdev_module.InputDevice(path)
                capabilities = device.capabilities(absinfo=False)
                if keys.BTN_LEFT not in capabilities.get(keys.EV_KEY, []):
                    device.close()
                    continue
                os.set_blocking(device.fd, False)
                watch_id = GLib.io_add_watch(
                    device.fd,
                    GLib.IO_IN | GLib.IO_HUP | GLib.IO_ERR,
                    self._on_button_device_event,
                )
            except OSError:
                if device is not None:
                    try:
                        device.close()
                    except OSError:
                        pass
                continue
            devices.append(device)
            watches.append(watch_id)
        self.button_devices = devices
        self.button_watches = watches

    def _on_button_device_event(self, _fd, condition):
        if condition & (GLib.IO_HUP | GLib.IO_ERR):
            return False
        for device in self.button_devices:
            try:
                for event in device.read():
                    if (
                        event.type == evdev_module.ecodes.EV_KEY
                        and event.code == evdev_module.ecodes.BTN_LEFT
                        and event.value == 0
                    ):
                        self.button_release_pending = True
                        GLib.idle_add(self._process_button_release)
                        return False
            except BlockingIOError:
                continue
            except OSError:
                return False
        return True

    def _process_button_release(self):
        if not self.button_release_pending:
            return False
        self.button_release_pending = False
        if self.drag_bubble is not None:
            self._end_drag()
            return False
        for bubble in self.bubbles:
            bubble["pressed"] = False
        self._stop_button_monitor()
        return False

    def _stop_button_monitor(self):
        context = GLib.MainContext.default()
        for watch_id in self.button_watches:
            try:
                if context.find_source_by_id(watch_id) is not None:
                    GLib.source_remove(watch_id)
            except Exception:
                pass
        self.button_watches = []
        for device in self.button_devices:
            try:
                device.close()
            except Exception:
                pass
        self.button_devices = []

    def _start_active_drag(self, bubble):
        if bubble.get("dragging"):
            return
        self.wake()
        bubble["dragging"] = True
        bubble["pressed"] = False
        bubble["use_ipc"] = hyprland_cursor_pos() is not None
        self.drag_bubble = bubble
        self.app.ensure_animation()

    def _end_drag(self):
        bubble = self.drag_bubble
        if bubble is not None:
            bubble["dragging"] = False
            bubble["pressed"] = False
            bubble["use_ipc"] = False
            bubble["vx"] = 0.0
            bubble["vy"] = 0.0
        self.drag_bubble = None
        self._stop_button_monitor()
        self.wake()
        self.app.ensure_animation()

    def drag_motion(self, bubble, local_x, local_y):
        if bubble.get("dragging"):
            return
        if not bubble.get("pressed"):
            return
        dx = float(local_x) - bubble["press_x"]
        dy = float(local_y) - bubble["press_y"]
        if math.hypot(dx, dy) >= 6.0:
            self._start_active_drag(bubble)

    def drag_end(self, bubble, offset_x=0.0, offset_y=0.0):
        if self.button_devices:
            return
        if bubble.get("dragging"):
            self._end_drag()
            return
        bubble["pressed"] = False
        if not any(item.get("pressed") for item in self.bubbles):
            self._stop_button_monitor()

    def _collide(self, a, b):
        if not a.get("enabled", True) or not b.get("enabled", True):
            return
        if a["dragging"] and b["dragging"]:
            return
        dx = (b["x"] + b["w"] / 2.0) - (a["x"] + a["w"] / 2.0)
        dy = (b["y"] + b["h"] / 2.0) - (a["y"] + a["h"] / 2.0)
        overlap_x = (a["w"] + b["w"]) / 2.0 - abs(dx)
        overlap_y = (a["h"] + b["h"]) / 2.0 - abs(dy)
        if overlap_x <= 0.0 or overlap_y <= 0.0:
            return
        if overlap_x < overlap_y:
            nx = 1.0 if dx >= 0 else -1.0
            ny = 0.0
            penetration = overlap_x
        else:
            nx = 0.0
            ny = 1.0 if dy >= 0 else -1.0
            penetration = overlap_y
        inv_a = (
            0.0
            if (a["dragging"] or a.get("pressed"))
            else 1.0 / a["mass"]
        )
        inv_b = (
            0.0
            if (b["dragging"] or b.get("pressed"))
            else 1.0 / b["mass"]
        )
        total_inv = inv_a + inv_b
        if total_inv <= 0.0:
            return
        a["x"] -= nx * penetration * (inv_a / total_inv)
        a["y"] -= ny * penetration * (inv_a / total_inv)
        b["x"] += nx * penetration * (inv_b / total_inv)
        b["y"] += ny * penetration * (inv_b / total_inv)
        relative_vx = b["vx"] - a["vx"]
        relative_vy = b["vy"] - a["vy"]
        normal_velocity = relative_vx * nx + relative_vy * ny
        if normal_velocity < 0.0:
            impulse = (
                -(1.0 + self.bubble_restitution)
                * normal_velocity
                / total_inv
            )
            a["vx"] -= impulse * nx * inv_a
            a["vy"] -= impulse * ny * inv_a
            b["vx"] += impulse * nx * inv_b
            b["vy"] += impulse * ny * inv_b

    def tick(self, dt: float):
        if not self.initialized:
            if not self.initialize():
                return
        dt = max(0.0, min(0.05, dt))
        if dt <= 0.0:
            return
        self.elapsed += dt
        if self.effect_enabled and not self.static:
            self.wake_elapsed += dt
        for bubble in self.bubbles:
            self._measure(bubble)

        cursor_position = None
        if any(
            bubble.get("enabled", True)
            and (
                bubble.get("pressed")
                or (bubble["dragging"] and bubble.get("use_ipc"))
            )
            for bubble in self.bubbles
        ):
            cursor_position = hyprland_cursor_pos()

        for bubble in self.bubbles:
            if not bubble.get("enabled", True):
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                continue
            if bubble["dragging"]:
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                if (
                    bubble.get("use_ipc")
                    and cursor_position is not None
                ):
                    x = (
                        cursor_position[0]
                        - self.monitor_x
                        - bubble["grab_dx"]
                    )
                    y = (
                        cursor_position[1]
                        - self.monitor_y
                        - bubble["grab_dy"]
                    )
                    bubble["x"], bubble["y"] = self._clamp(
                        bubble, float(x), float(y)
                    )
                continue
            if bubble.get("pressed"):
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                if cursor_position is not None:
                    press_x = (
                        self.monitor_x + bubble["x"] + bubble["press_x"]
                    )
                    press_y = (
                        self.monitor_y + bubble["y"] + bubble["press_y"]
                    )
                    if math.hypot(
                        cursor_position[0] - press_x,
                        cursor_position[1] - press_y,
                    ) >= 6.0:
                        self._start_active_drag(bubble)
                continue

            if not self.effect_enabled or self.static:
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                continue

            center_x = bubble["x"] + bubble["w"] / 2.0
            center_y = bubble["y"] + bubble["h"] / 2.0
            dx = self.width / 2.0 - center_x
            dy = self.height / 2.0 - center_y
            phase = bubble["phase"]
            scale = math.exp(-self.wake_elapsed / self.WANDER_DECAY_SECONDS)
            wander = self.wander * scale
            swirl = self.swirl * scale
            ax = (
                dx * self.spring
                - dy * swirl
                + wander * math.sin(self.elapsed * 0.55 + phase)
            )
            ay = (
                dy * self.spring
                + dx * swirl
                + wander * math.cos(self.elapsed * 0.47 + phase * 1.31)
            )
            ax -= self.damping * bubble["vx"]
            ay -= self.damping * bubble["vy"]
            bubble["vx"] += ax * dt
            bubble["vy"] += ay * dt
            speed = math.hypot(bubble["vx"], bubble["vy"])
            if speed > self.max_speed:
                scale = self.max_speed / speed
                bubble["vx"] *= scale
                bubble["vy"] *= scale
            bubble["x"] += bubble["vx"] * dt
            bubble["y"] += bubble["vy"] * dt

        if self.effect_enabled and not self.static:
            for _ in range(3):
                count = len(self.bubbles)
                for index_a in range(count):
                    for index_b in range(index_a + 1, count):
                        self._collide(
                            self.bubbles[index_a], self.bubbles[index_b]
                        )

        for bubble in self.bubbles:
            if not bubble.get("enabled", True):
                continue
            old_x = bubble["x"]
            old_y = bubble["y"]
            x, y = self._clamp(bubble, bubble["x"], bubble["y"])
            if x != bubble["x"]:
                if (x > old_x and bubble["vx"] > 0) or (
                    x < old_x and bubble["vx"] < 0
                ):
                    bubble["vx"] = -bubble["vx"] * self.WALL_RESTITUTION
                bubble["x"] = x
            if y != bubble["y"]:
                if (y > old_y and bubble["vy"] > 0) or (
                    y < old_y and bubble["vy"] < 0
                ):
                    bubble["vy"] = -bubble["vy"] * self.WALL_RESTITUTION
                bubble["y"] = y
            self._apply(bubble)

        if self.effect_enabled:
            enabled_bubbles = [
                bubble
                for bubble in self.bubbles
                if bubble.get("enabled", True)
            ]
            held = any(
                bubble.get("pressed") or bubble["dragging"]
                for bubble in enabled_bubbles
            )
            if not enabled_bubbles:
                self.rest_elapsed = 0.0
            elif held or self.wake_elapsed < 2.0:
                self._reset_rest()
            else:
                self.rest_sample_elapsed += dt
                sample_period = max(
                    0.1, min(0.5, self.rest_delay)
                )
                if self.rest_sample_elapsed >= sample_period:
                    max_displacement = 0.0
                    for bubble in enabled_bubbles:
                        ref_x = bubble.get("rest_ref_x")
                        ref_y = bubble.get("rest_ref_y")
                        if ref_x is None or ref_y is None:
                            ref_x = bubble["x"]
                            ref_y = bubble["y"]
                        max_displacement = max(
                            max_displacement,
                            math.hypot(
                                bubble["x"] - ref_x,
                                bubble["y"] - ref_y,
                            ),
                        )
                        bubble["rest_ref_x"] = bubble["x"]
                        bubble["rest_ref_y"] = bubble["y"]
                    visual_speed = (
                        max_displacement / self.rest_sample_elapsed
                    )
                    self.rest_sample_elapsed = 0.0
                    if visual_speed < self.rest_speed:
                        self.rest_elapsed += sample_period
                        if self.rest_elapsed >= self.rest_delay:
                            self.static = True
                            self.rest_elapsed = 0.0
                            for bubble in enabled_bubbles:
                                bubble["vx"] = 0.0
                                bubble["vy"] = 0.0
                            LOGGER.info(
                                "Bubbles settled on %s", self.monitor_key
                            )
                    else:
                        self.rest_elapsed = 0.0


def attach_bubble_drag(card, field, bubble):
    window = card.window
    window.add_events(
        Gdk.EventMask.BUTTON_PRESS_MASK
        | Gdk.EventMask.BUTTON_RELEASE_MASK
        | Gdk.EventMask.POINTER_MOTION_MASK
    )

    def on_press(_widget, event):
        if event.button == 1 and event.type == Gdk.EventType.BUTTON_PRESS:
            field.drag_begin(bubble, event.x, event.y)
        return False

    def on_motion(_widget, event):
        field.drag_motion(bubble, event.x, event.y)
        return False

    def on_release(_widget, event):
        if event.button == 1:
            field.drag_end(bubble)
        return False

    window.connect("button-press-event", on_press)
    window.connect("motion-notify-event", on_motion)
    window.connect("button-release-event", on_release)
    card._bubble_press_handler = on_press
    card._bubble_motion_handler = on_motion
    card._bubble_release_handler = on_release


class WidgetsApp:
    def __init__(self, config: dict):
        self.config = config
        self.opacity = float(config["opacity"])
        self.theme_mtime = None
        self.colors = {}
        self.currency_range = "1m"
        self.records = {}
        self.fields = {}
        self.controls = {}
        self.any_desktop_visible = True
        self.animation_timer_id = None
        self.visibility_timer_id = None
        self.config_save_timer_id = None
        self._syncing_options = False
        self.stats = None
        self.last_animation_time = time.monotonic()
        self.css_provider = Gtk.CssProvider()

        screen = Gdk.Screen.get_default()
        if screen is None:
            raise RuntimeError("No GDK screen available")
        Gtk.StyleContext.add_provider_for_screen(
            screen,
            self.css_provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

        self.display = Gdk.Display.get_default()
        if self.display is None:
            raise RuntimeError("No GDK display available")

        self.system = SystemMonitor(int(config["top_process_count"]))
        self.weather = WeatherService(config["weather"], self._on_weather)
        self.currency = CurrencyService(self._on_currency)
        self.deepseek = DeepSeekService(
            int(config["deepseek_window_hours"]) * 3600,
            self._on_deepseek,
        )
        self.disk = DiskService(
            config["disk_scan_paths"],
            int(config["disk_top_files"]),
            int(config["disk_max_mounts"]),
            self._on_disk,
        )
        self.battery = BatteryService(self._on_battery)
        self.youtube = YouTubeService(
            self._on_youtube, config["youtube_download_dir"]
        )
        self._apply_style(force=True)
        self.stats = self.system.sample()
        self._apply_style()

        self.display.connect("monitor-added", self._on_monitor_added)
        self.display.connect("monitor-removed", self._on_monitor_removed)
        for index in range(self.display.get_n_monitors()):
            self._add_monitor(self.display.get_monitor(index))

        self._refresh_visibility(resume=False)
        if self.any_desktop_visible and self._any_widget_visible():
            if self._widget_visible("weather"):
                self.weather.request_fetch()
            if self._widget_visible("currency"):
                self.currency.request_fetch()
            if self._widget_visible("deepseek"):
                self.deepseek.request_fetch()
            if (
                self._widget_visible("disk")
                and time.time()
                - float(self.disk.data.get("scanned_at") or 0)
                > 300
            ):
                self.disk.request_scan()
        else:
            LOGGER.info("Desktop widgets started paused")

        self.status_timer_id = GLib.timeout_add(
            max(500, int(config["system_refresh_seconds"] * 1000)),
            self._on_status_timer,
        )
        self.weather_timer_id = GLib.timeout_add_seconds(
            int(config["weather_refresh_seconds"]),
            self._on_weather_timer,
        )
        self.currency_timer_id = GLib.timeout_add_seconds(
            int(config["currency_refresh_seconds"]),
            self._on_currency_timer,
        )
        self.deepseek_timer_id = GLib.timeout_add_seconds(
            int(config["deepseek_refresh_seconds"]),
            self._on_deepseek_timer,
        )
        self.disk_timer_id = GLib.timeout_add_seconds(
            int(config["disk_refresh_seconds"]),
            self._on_disk_mount_timer,
        )
        self.disk_scan_timer_id = GLib.timeout_add_seconds(
            int(config["disk_scan_refresh_seconds"]),
            self._on_disk_scan_timer,
        )
        self.battery_timer_id = GLib.timeout_add(
            max(500, int(config["battery_refresh_seconds"] * 1000)),
            self._on_battery_timer,
        )
        self.ensure_animation()
        self.visibility_timer_id = GLib.timeout_add(
            500, self._on_visibility_timer
        )

    def _on_monitor_added(self, _display, monitor):
        try:
            self._add_monitor(monitor)
            self._refresh_visibility()
        except Exception:
            LOGGER.exception("Could not create widgets for added monitor")

    def _on_monitor_removed(self, _display, monitor):
        try:
            key = monitor_key(monitor)
            field = self.fields.pop(key, None)
            if field is not None:
                field._stop_button_monitor()
            record = self.records.pop(key, None)
            if record:
                for card in record.values():
                    card.destroy()
                LOGGER.info("Removed widgets for monitor %s", key)
            control = self.controls.pop(key, None)
            if control is not None:
                panel = control.get("options_window")
                if panel is not None:
                    panel.destroy()
                control["window"].destroy()
            self._refresh_visibility(resume=False)
        except Exception:
            LOGGER.exception("Could not remove widgets for removed monitor")

    def _add_monitor(self, monitor):
        key = monitor_key(monitor)
        if key in self.records:
            return
        labels = [location["label"] for location in self.config["weather"]]
        weather = WeatherCard(self, monitor, labels)
        status = StatusCard(self, monitor)
        currency = CurrencyCard(self, monitor)
        deepseek = DeepSeekCard(self, monitor)
        disk = DiskCard(self, monitor)
        apps = CustomAppsCard(self, monitor)
        calendar_card = CalendarCard(self, monitor)
        battery = BatteryCard(self, monitor)
        youtube = YouTubeCard(self, monitor)
        self.records[key] = {
            "weather": weather,
            "status": status,
            "currency": currency,
            "deepseek": deepseek,
            "disk": disk,
            "apps": apps,
            "calendar": calendar_card,
            "battery": battery,
            "youtube": youtube,
        }
        weather.update(self.weather.entries)
        if self.stats is not None:
            status.update(self.stats)
        currency.set_range(self.currency_range)
        currency.update(self.currency.ranges.get(self.currency_range))
        deepseek.update(self.deepseek.data)
        disk.update(self.disk.data)
        battery.update(self.battery.data)
        youtube.update(self.youtube.data)
        field = BubbleField(self, monitor)
        for card_key, card in (
            ("weather", weather),
            ("status", status),
            ("currency", currency),
            ("deepseek", deepseek),
            ("disk", disk),
            ("apps", apps),
            ("calendar", calendar_card),
            ("battery", battery),
            ("youtube", youtube),
        ):
            bubble = field.add_bubble(card_key, card)
            attach_bubble_drag(card, field, bubble)
        self.fields[key] = field
        field.initialize()
        self._create_controls(monitor, key)
        self._apply_widget_visibility()
        LOGGER.info("Created widgets for monitor %s", key)

    def _refresh_visibility(self, resume: bool = True):
        visibility = desktop_visibility_by_monitor()
        became_visible = False
        any_visible = False
        for field in self.fields.values():
            if visibility is None:
                visible = True
            else:
                visible = bool(
                    visibility.get(field.monitor_geometry, True)
                )
            if visible:
                any_visible = True
                if not field.monitor_visible:
                    became_visible = True
            field.monitor_visible = visible
        previous_any = self.any_desktop_visible
        self.any_desktop_visible = any_visible
        if previous_any != any_visible:
            LOGGER.info(
                "Desktop widgets %s",
                "active" if any_visible else "paused",
            )
        for key, control in self.controls.items():
            field = self.fields.get(key)
            self._set_control_visible(
                control,
                field.monitor_visible if field is not None else False,
            )
        if resume and became_visible and self._any_widget_visible():
            self._refresh_after_show()
        self.sync_animation_timer()

    def _set_control_visible(self, control, visible: bool):
        window = control.get("window")
        if window is None:
            return
        if not visible:
            panel = control.get("options_window")
            if panel is not None and panel.get_visible():
                panel.hide()
                self._update_gear_state(control)
        try:
            if visible:
                if not window.get_visible():
                    window.show_all()
            elif window.get_visible():
                window.hide()
        except Exception:
            LOGGER.exception("Could not update control visibility")

    def _on_visibility_timer(self):
        try:
            self._refresh_visibility()
        except Exception:
            LOGGER.exception("Could not check desktop visibility")
        return True

    def _widget_visible(self, key: str):
        visibility = self.config.get("widget_visibility")
        if not isinstance(visibility, dict):
            return True
        return bool(visibility.get(key, True))

    def _any_widget_visible(self):
        return any(
            self._widget_visible(key) for key, _label in WIDGET_OPTIONS
        )

    def _needs_animation(self):
        if not self._any_widget_visible():
            return False
        return any(
            field.needs_animation() for field in self.fields.values()
        )

    def ensure_animation(self):
        if self.animation_timer_id is not None:
            return
        if not self._needs_animation():
            return
        self.last_animation_time = time.monotonic()
        self.animation_timer_id = GLib.timeout_add(
            33, self._on_animation_tick
        )

    def sync_animation_timer(self):
        if self._needs_animation():
            self.ensure_animation()
            return
        if self.animation_timer_id is not None:
            try:
                GLib.source_remove(self.animation_timer_id)
            except Exception:
                pass
            self.animation_timer_id = None
            self.last_animation_time = time.monotonic()

    def _refresh_status(self):
        try:
            self.stats = self.system.sample()
            for record in self.records.values():
                record["status"].update(self.stats)
                calendar_card = record.get("calendar")
                if calendar_card is not None:
                    calendar_card.refresh_today()
            self._apply_style()
        except Exception:
            LOGGER.exception("System status update failed")

    def _refresh_after_show(self):
        if not self._any_widget_visible():
            return
        if self._widget_visible("status") or self._widget_visible("calendar"):
            self._refresh_status()
        now = time.time()
        if self._widget_visible("disk"):
            try:
                self.disk.refresh_mounts()
                for record in self.records.values():
                    record["disk"].update(self.disk.data)
            except Exception:
                LOGGER.exception("Disk usage update failed")
            if now - float(self.disk.data.get("scanned_at") or 0) >= float(
                self.config.get("disk_scan_refresh_seconds", 3600)
            ):
                self.disk.request_scan()
        if self._widget_visible("deepseek"):
            deepseek_data = (
                self.deepseek.data
                if isinstance(self.deepseek.data, dict)
                else {}
            )
            if now - float(deepseek_data.get("fetched_at") or 0) >= float(
                self.config.get("deepseek_refresh_seconds", 60)
            ):
                self.deepseek.request_fetch()
        if self._widget_visible("weather"):
            weather_ages = [
                float(entry.get("fetched_at") or 0)
                for entry in self.weather.entries
                if isinstance(entry, dict)
            ]
            if not weather_ages or now - max(weather_ages) >= float(
                self.config.get("weather_refresh_seconds", 600)
            ):
                self.weather.request_fetch()
        if self._widget_visible("currency"):
            currency_ages = [
                float(value.get("fetched_at") or 0)
                for value in self.currency.ranges.values()
                if isinstance(value, dict) and value.get("ok")
            ]
            if not currency_ages or now - max(currency_ages) >= float(
                self.config.get("currency_refresh_seconds", 1800)
            ):
                self.currency.request_fetch()
        if self._widget_visible("battery"):
            self.battery.sample()
        if self._widget_visible("youtube"):
            self.youtube.refresh()

    def refresh_widget(self, key: str):
        if key == "weather":
            self.weather.request_fetch()
        elif key == "status":
            self._refresh_status()
        elif key == "currency":
            self.currency.request_fetch()
        elif key == "deepseek":
            self.deepseek.request_fetch()
        elif key == "battery":
            self.battery.sample()
        elif key == "youtube":
            self.youtube.refresh()
        elif key == "disk":
            try:
                self.disk.refresh_mounts()
                for record in self.records.values():
                    record["disk"].update(self.disk.data)
            except Exception:
                LOGGER.exception("Disk usage update failed")
            self.disk.request_scan()
        elif key == "apps":
            for record in self.records.values():
                card = record.get("apps")
                if card is not None:
                    card.refresh_apps()
        elif key == "calendar":
            for record in self.records.values():
                card = record.get("calendar")
                if card is not None:
                    card.refresh_calendar()
        else:
            return
        LOGGER.info("Requested update for %s widget", key)

    def _state_status_text(self):
        states = read_saved_states()
        if not states:
            return "No saved presets yet"
        if len(states) == 1:
            return "Saved preset: " + next(iter(states))
        latest = max(
            states,
            key=lambda name: float(
                (states[name] or {}).get("saved_at") or 0
            ),
        )
        return f"{len(states)} saved presets · latest: {latest}"

    def _update_state_labels(self, text=None):
        for control in self.controls.values():
            label = control.get("state_label")
            if label is not None:
                label.set_text(text or self._state_status_text())

    def _state_snapshot(self):
        positions = {}
        for monitor_key, field in self.fields.items():
            positions[monitor_key] = {
                bubble["key"]: {
                    "x": float(bubble["x"]),
                    "y": float(bubble["y"]),
                }
                for bubble in field.bubbles
            }
        settings = {
            "opacity": self.opacity,
            "bubbles_enabled": self._bubbles_enabled(),
            "widget_visibility": {
                key: self._widget_visible(key)
                for key, _label in WIDGET_OPTIONS
            },
        }
        for key, _label, lower, upper, _step, _digits in BUBBLE_OPTION_DEFS:
            if key == "opacity":
                continue
            try:
                value = float(
                    self.config.get(key, DEFAULT_CONFIG.get(key, lower))
                )
            except (TypeError, ValueError):
                value = float(DEFAULT_CONFIG.get(key, lower))
            settings[key] = min(upper, max(lower, value))
        return {
            "version": 1,
            "saved_at": time.time(),
            "positions": positions,
            "static": {
                monitor_key: bool(field.static)
                for monitor_key, field in self.fields.items()
            },
            "settings": settings,
        }

    def _refresh_state_bubbles(self):
        states = read_saved_states()
        names = sorted(states)
        for control in self.controls.values():
            row = control.get("state_row")
            if row is not None:
                for child in list(row.get_children()):
                    child.destroy()
                for name in names:
                    button = Gtk.Button()
                    button.set_relief(Gtk.ReliefStyle.NONE)
                    button.set_can_focus(False)
                    button.set_focus_on_click(False)
                    button.set_tooltip_text(f"Restore preset {name}")
                    button.get_style_context().add_class("state-bubble")
                    label = Gtk.Label(label=name)
                    label.set_ellipsize(Pango.EllipsizeMode.END)
                    label.set_max_width_chars(14)
                    button.add(label)
                    button.connect(
                        "clicked", self._on_state_bubble_clicked, name
                    )
                    row.pack_start(button, False, False, 0)
                    button.show_all()
            self._refresh_presets_list(control, states)
            self._update_control_width(control)

    def _refresh_presets_list(self, control, states=None):
        rows = control.get("preset_rows")
        scroll = control.get("preset_scroll")
        if rows is None:
            return
        if states is None:
            states = read_saved_states()
        pending = control.get("pending_delete")
        if pending not in states:
            pending = None
            control["pending_delete"] = None
        for child in list(rows.get_children()):
            child.destroy()
        for name in sorted(states):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            label = Gtk.Label(label=name)
            label.set_xalign(0.0)
            label.set_hexpand(True)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(20)
            label.set_tooltip_text(name)
            label.get_style_context().add_class("preset-name")

            restore = Gtk.Button(label="Restore")
            restore.set_relief(Gtk.ReliefStyle.NONE)
            restore.set_can_focus(False)
            restore.set_focus_on_click(False)
            restore.set_tooltip_text(f"Restore preset {name}")
            restore.get_style_context().add_class("state-btn")
            restore.get_style_context().add_class("preset-btn")
            restore.connect(
                "clicked", self._on_preset_restore_clicked, control, name
            )

            confirming = pending == name
            delete = Gtk.Button(label="Confirm" if confirming else "Delete")
            delete.set_relief(Gtk.ReliefStyle.NONE)
            delete.set_can_focus(False)
            delete.set_focus_on_click(False)
            delete.set_tooltip_text(
                f"Click again to delete preset {name}"
                if confirming
                else f"Delete preset {name}"
            )
            delete.get_style_context().add_class("state-btn")
            delete.get_style_context().add_class("preset-btn")
            delete.get_style_context().add_class(
                "delete-confirm" if confirming else "preset-delete"
            )
            delete.connect(
                "clicked", self._on_preset_delete_clicked, control, name
            )

            row.pack_start(label, True, True, 0)
            row.pack_start(restore, False, False, 0)
            row.pack_start(delete, False, False, 0)
            rows.pack_start(row, False, False, 0)
        rows.show_all()
        if scroll is not None:
            if states:
                scroll.show_all()
            else:
                scroll.hide()
        window = control.get("options_window")
        if window is not None and window.get_visible():
            window.queue_resize()

    def _on_preset_restore_clicked(self, _button, control, name: str):
        control["pending_delete"] = None
        self._refresh_presets_list(control)
        self.restore_widget_state(name)

    def _on_preset_delete_clicked(self, _button, control, name: str):
        if control.get("pending_delete") != name:
            control["pending_delete"] = name
            self._refresh_presets_list(control)
            self._update_state_labels(f"Confirm delete: {name}")
            return
        control["pending_delete"] = None
        entry = control.get("state_name_entry")
        if entry is not None and entry.get_text().strip() == name:
            entry.set_text("")
        self.delete_widget_state(name)

    def delete_widget_state(self, name: str):
        states = read_saved_states()
        if name not in states:
            self._update_state_labels(f"No saved preset: {name}")
            return False
        del states[name]
        if not write_saved_states(states):
            self._update_state_labels("Could not save presets")
            return False
        for control in self.controls.values():
            if control.get("pending_delete") == name:
                control["pending_delete"] = None
        self._refresh_state_bubbles()
        self._update_state_labels(f"Deleted preset: {name}")
        LOGGER.info("Deleted widget state %s", name)
        return True

    def _update_control_width(self, control):
        box = control.get("box")
        window = control.get("window")
        monitor = control.get("monitor")
        if box is None or window is None or monitor is None:
            return
        try:
            _minimum, natural = box.get_preferred_width()
            width = max(210, int(natural) + 4)
        except Exception:
            width = 210
        control["width"] = width
        window.set_size_request(width, -1)
        geometry = monitor.get_geometry()
        left_margin = max(0, int((geometry.width - width) / 2.0))
        GtkLayerShell.set_margin(
            window, GtkLayerShell.Edge.LEFT, left_margin
        )

    def _on_state_bubble_clicked(self, _button, name: str):
        self.restore_widget_state(name)

    def save_widget_state(self, name: str):
        name = " ".join(str(name or "").split()).strip()
        states = read_saved_states()
        if not name:
            index = 1
            while f"Layout {index}" in states:
                index += 1
            name = f"Layout {index}"
        states[name] = self._state_snapshot()
        if write_saved_states(states):
            self._refresh_state_bubbles()
            self._update_state_labels(f"Saved preset: {name}")
            LOGGER.info("Saved widget state %s", name)
        return name

    def restore_widget_state(self, name: str):
        states = read_saved_states()
        state = states.get(name)
        if not isinstance(state, dict):
            self._update_state_labels(f"No saved preset: {name}")
            LOGGER.warning("No saved widget state named %s", name)
            return
        settings = state.get("settings")
        if not isinstance(settings, dict):
            settings = {}
        if "opacity" in settings:
            try:
                self.opacity = min(
                    1.0, max(0.30, float(settings["opacity"]))
                )
            except (TypeError, ValueError):
                pass
        self.config["opacity"] = self.opacity
        if "bubbles_enabled" in settings:
            self.config["bubbles_enabled"] = bool(
                settings["bubbles_enabled"]
            )
        saved_visibility = settings.get("widget_visibility")
        if isinstance(saved_visibility, dict):
            self.config["widget_visibility"] = {
                key: bool(saved_visibility.get(key, True))
                for key, _label in WIDGET_OPTIONS
            }
        for key, _label, lower, upper, _step, _digits in BUBBLE_OPTION_DEFS:
            if key == "opacity" or key not in settings:
                continue
            try:
                value = float(settings[key])
            except (TypeError, ValueError):
                continue
            self.config[key] = min(upper, max(lower, value))
        for field in self.fields.values():
            field.apply_settings()
        self._apply_widget_visibility()
        self._apply_style(force=True)
        positions = state.get("positions")
        if not isinstance(positions, dict):
            positions = {}
        static_map = state.get("static")
        if not isinstance(static_map, dict):
            static_map = {}
        for monitor_key, field in self.fields.items():
            saved_monitor = positions.get(monitor_key)
            if not isinstance(saved_monitor, dict):
                continue
            for bubble in field.bubbles:
                saved = saved_monitor.get(bubble["key"])
                if not isinstance(saved, dict):
                    continue
                try:
                    x = float(saved["x"])
                    y = float(saved["y"])
                except (KeyError, TypeError, ValueError):
                    continue
                field._measure(bubble)
                bubble["x"], bubble["y"] = field._clamp(bubble, x, y)
                bubble["vx"] = 0.0
                bubble["vy"] = 0.0
                field._apply(bubble, force=True)
            saved_static = static_map.get(monitor_key)
            field.static = (
                saved_static if isinstance(saved_static, bool) else True
            )
            if field.static:
                field.freeze()
            else:
                field.wake()
        self._update_control_labels()
        self._sync_option_widgets()
        self.sync_animation_timer()
        if self.any_desktop_visible and self._any_widget_visible():
            self._refresh_after_show()
        self._save_config_now()
        self._update_state_labels(f"Restored preset: {name}")
        LOGGER.info("Restored widget state %s", name)

    def _on_save_state_clicked(self, _button, control):
        control["pending_delete"] = None
        entry = control.get("state_name_entry")
        name = self.save_widget_state(
            entry.get_text() if entry is not None else ""
        )
        if entry is not None:
            entry.set_text(name)

    def _on_restore_state_clicked(self, _button, control):
        entry = control.get("state_name_entry")
        name = entry.get_text().strip() if entry is not None else ""
        states = read_saved_states()
        if name:
            if name in states:
                self.restore_widget_state(name)
            else:
                self._update_state_labels(f"No saved preset: {name}")
            return
        if not states:
            self._update_state_labels("No saved presets yet")
            return
        latest = max(
            states,
            key=lambda state_name: float(
                (states[state_name] or {}).get("saved_at") or 0
            ),
        )
        self._on_state_bubble_clicked(None, latest)

    def _bubbles_enabled(self):
        return bool(self.config.get("bubbles_enabled", True))

    def _create_controls(self, monitor, key: str):
        window = create_top_center_window(
            monitor, "omarchy-widget-controls", 210, 34
        )
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.get_style_context().add_class("widget-controls")
        toggle = Gtk.Button(label="Bubbles: On")
        toggle.set_relief(Gtk.ReliefStyle.NONE)
        toggle.set_can_focus(False)
        toggle.set_focus_on_click(False)
        toggle.get_style_context().add_class("control-btn")
        toggle.connect("clicked", self._on_bubble_toggle)
        box.pack_start(toggle, True, True, 0)
        state_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        box.pack_start(state_row, False, False, 0)
        gear = Gtk.Button()
        gear.set_relief(Gtk.ReliefStyle.NONE)
        gear.set_can_focus(False)
        gear.set_focus_on_click(False)
        gear.set_tooltip_text("Widget settings")
        gear.get_style_context().add_class("gear-btn")
        gear.add(
            Gtk.Image.new_from_icon_name(
                "emblem-system-symbolic", Gtk.IconSize.BUTTON
            )
        )
        gear.connect("clicked", self._on_options_clicked, key)
        box.pack_start(gear, False, False, 0)
        window.add(box)
        window.show_all()
        control = {
            "monitor": monitor,
            "window": window,
            "box": box,
            "state_row": state_row,
            "toggle": toggle,
            "gear": gear,
            "options_window": None,
            "option_scales": {},
            "option_values": {},
            "widget_switches": {},
            "state_name_entry": None,
            "state_label": None,
            "tab_stack": None,
            "tab_buttons": {},
            "active_tab": "widgets",
            "preset_rows": None,
            "preset_scroll": None,
            "pending_delete": None,
            "width": 210,
        }
        self.controls[key] = control
        self._update_control_label(control)
        self._refresh_state_bubbles()
        return control

    def _update_control_label(self, control):
        enabled = self._bubbles_enabled()
        toggle = control.get("toggle")
        if toggle is None:
            return
        toggle.set_label("Bubbles: On" if enabled else "Bubbles: Off")
        context = toggle.get_style_context()
        if enabled:
            context.add_class("on")
        else:
            context.remove_class("on")
        self._update_control_width(control)

    def _update_control_labels(self):
        for control in self.controls.values():
            self._update_control_label(control)

    def _on_bubble_toggle(self, _button):
        self.set_bubbles_enabled(not self._bubbles_enabled())

    def set_bubbles_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if enabled == self._bubbles_enabled():
            return
        self.config["bubbles_enabled"] = enabled
        for field in self.fields.values():
            field.apply_settings()
            if enabled:
                field.wake()
            else:
                field.freeze()
        self.sync_animation_timer()
        self._update_control_labels()
        self._sync_option_widgets()
        self._save_config_now()
        LOGGER.info(
            "Bubble effect %s", "enabled" if enabled else "disabled"
        )

    def _apply_widget_visibility(self):
        for field in self.fields.values():
            for key, bubble in field.by_key.items():
                bubble["enabled"] = self._widget_visible(key)
        for record in self.records.values():
            for widget_key, card in record.items():
                window = getattr(card, "window", None)
                if window is None:
                    continue
                visible = self._widget_visible(widget_key)
                try:
                    if visible:
                        if not window.get_visible():
                            window.show_all()
                    elif window.get_visible():
                        window.hide()
                except Exception:
                    LOGGER.exception("Could not update widget visibility")

    def set_widget_visible(self, key: str, visible: bool):
        visible = bool(visible)
        if visible == self._widget_visible(key):
            return
        visibility = self.config.setdefault("widget_visibility", {})
        visibility[key] = visible
        self._apply_widget_visibility()
        if visible:
            for field in self.fields.values():
                field.wake()
        self.sync_animation_timer()
        if visible and self.any_desktop_visible:
            self._refresh_after_show()
        self._sync_option_widgets()
        self._save_config_now()
        LOGGER.info(
            "Widget %s %s", key, "shown" if visible else "hidden"
        )

    def _on_widget_switch_changed(self, switch, _pspec, key: str):
        if self._syncing_options:
            return
        self.set_widget_visible(key, bool(switch.get_active()))

    def _create_options_window(self, control):
        window = create_top_center_window(
            control["monitor"], "omarchy-widget-options", 390, 86
        )
        GtkLayerShell.set_keyboard_mode(
            window, GtkLayerShell.KeyboardMode.ON_DEMAND
        )
        window.set_accept_focus(True)
        panel = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        panel.get_style_context().add_class("options-panel")
        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = make_label("WIDGET OPTIONS", "options-title")
        title.set_hexpand(True)
        header.pack_start(title, True, True, 0)
        close = Gtk.Button(label="Close")
        close.set_relief(Gtk.ReliefStyle.NONE)
        close.set_can_focus(False)
        close.set_focus_on_click(False)
        close.get_style_context().add_class("option-close")
        close.connect("clicked", self._on_options_close, control)
        header.pack_end(close, False, False, 0)
        panel.pack_start(header, False, False, 0)

        tabs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tabs.set_homogeneous(True)
        stack = Gtk.Stack()
        stack.set_transition_type(Gtk.StackTransitionType.NONE)
        stack.set_hhomogeneous(False)
        stack.set_vhomogeneous(False)
        for tab_key, tab_label in (
            ("widgets", "WIDGETS"),
            ("bubbles", "BUBBLES"),
            ("presets", "PRESETS"),
        ):
            tab = Gtk.Button(label=tab_label)
            tab.set_relief(Gtk.ReliefStyle.NONE)
            tab.set_can_focus(False)
            tab.set_focus_on_click(False)
            tab.get_style_context().add_class("tab-btn")
            tab.connect(
                "clicked", self._on_options_tab_clicked, control, tab_key
            )
            tabs.pack_start(tab, True, True, 0)
            control["tab_buttons"][tab_key] = tab
        panel.pack_start(tabs, False, False, 0)
        panel.pack_start(stack, False, False, 0)

        widgets_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5
        )
        widgets_page.pack_start(
            make_label("SHOW WIDGETS", "options-section"),
            False,
            False,
            0,
        )
        for widget_key, widget_label in WIDGET_OPTIONS:
            switch_row = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(widget_label, "option-label")
            name_label.set_hexpand(True)
            switch = Gtk.Switch()
            switch.set_active(self._widget_visible(widget_key))
            switch.set_can_focus(False)
            switch.get_style_context().add_class("option-switch")
            switch.connect(
                "notify::active",
                self._on_widget_switch_changed,
                widget_key,
            )
            switch_row.pack_start(name_label, True, True, 0)
            switch_row.pack_end(switch, False, False, 0)
            widgets_page.pack_start(switch_row, False, False, 0)
            control["widget_switches"][widget_key] = switch
        stack.add_named(widgets_page, "widgets")

        bubbles_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=5
        )
        bubbles_page.pack_start(
            make_label("BUBBLE PHYSICS", "options-section"),
            False,
            False,
            0,
        )
        for option_key, label, lower, upper, step, digits in BUBBLE_OPTION_DEFS:
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            heading = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=8
            )
            name_label = make_label(label, "option-label")
            name_label.set_hexpand(True)
            value_label = make_label("", "option-value", xalign=1.0)
            heading.pack_start(name_label, True, True, 0)
            heading.pack_end(value_label, False, False, 0)
            value = float(
                self.config.get(
                    option_key, DEFAULT_CONFIG.get(option_key, lower)
                )
            )
            adjustment = Gtk.Adjustment(
                value=value,
                lower=lower,
                upper=upper,
                step_increment=step,
                page_increment=max(step, (upper - lower) / 10.0),
                page_size=0,
            )
            scale = Gtk.Scale(
                orientation=Gtk.Orientation.HORIZONTAL,
                adjustment=adjustment,
            )
            scale.set_draw_value(False)
            scale.set_digits(digits)
            scale.set_hexpand(True)
            scale.set_can_focus(False)
            scale.get_style_context().add_class("option-scale")
            scale.connect("value-changed", self._on_option_changed, option_key)
            value_label.set_text(
                self._format_option_value(option_key, value)
            )
            row.pack_start(heading, False, False, 0)
            row.pack_start(scale, False, False, 0)
            bubbles_page.pack_start(row, False, False, 0)
            control["option_scales"][option_key] = scale
            control["option_values"][option_key] = value_label
        stack.add_named(bubbles_page, "bubbles")

        presets_page = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL, spacing=6
        )
        presets_page.pack_start(
            make_label("SAVE CURRENT LAYOUT", "options-section"),
            False,
            False,
            0,
        )
        name_entry = Gtk.Entry()
        name_entry.set_placeholder_text("Preset name")
        name_entry.set_max_length(24)
        name_entry.set_tooltip_text("Leave empty to auto-name")
        name_entry.get_style_context().add_class("state-entry")
        presets_page.pack_start(name_entry, False, False, 0)
        control["state_name_entry"] = name_entry
        state_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        save_button = Gtk.Button(label="Save preset")
        restore_button = Gtk.Button(label="Restore preset")
        for button in (save_button, restore_button):
            button.set_relief(Gtk.ReliefStyle.NONE)
            button.set_can_focus(False)
            button.set_focus_on_click(False)
            button.get_style_context().add_class("state-btn")
        save_button.connect(
            "clicked", self._on_save_state_clicked, control
        )
        restore_button.connect(
            "clicked", self._on_restore_state_clicked, control
        )
        state_row.pack_start(save_button, True, True, 0)
        state_row.pack_start(restore_button, True, True, 0)
        presets_page.pack_start(state_row, False, False, 0)
        state_label = make_label(self._state_status_text(), "footer")
        control["state_label"] = state_label
        presets_page.pack_start(state_label, False, False, 0)
        presets_page.pack_start(
            make_label("SAVED PRESETS", "options-section"),
            False,
            False,
            0,
        )
        preset_scroll = Gtk.ScrolledWindow()
        preset_scroll.set_policy(
            Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC
        )
        preset_scroll.set_max_content_height(210)
        preset_scroll.set_propagate_natural_height(True)
        preset_scroll.get_style_context().add_class("preset-scroll")
        preset_rows = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        preset_scroll.add(preset_rows)
        presets_page.pack_start(preset_scroll, False, False, 0)
        control["preset_rows"] = preset_rows
        control["preset_scroll"] = preset_scroll
        stack.add_named(presets_page, "presets")
        stack.set_visible_child_name("widgets")

        control["tab_stack"] = stack
        window.add(panel)
        window.show_all()
        window.hide()
        self._update_options_tab_buttons(control)
        self._refresh_presets_list(control)
        return window

    def _format_option_value(self, key: str, value: float) -> str:
        definition = BUBBLE_OPTION_MAP.get(key)
        digits = definition[5] if definition is not None else 2
        return f"{value:.{digits}f}"

    def _sync_option_widgets(self):
        self._syncing_options = True
        try:
            for control in self.controls.values():
                for widget_key, switch in control.get(
                    "widget_switches", {}
                ).items():
                    switch.set_active(self._widget_visible(widget_key))
                for key, scale in control.get("option_scales", {}).items():
                    try:
                        value = float(
                            self.config.get(
                                key, DEFAULT_CONFIG.get(key, 0.0)
                            )
                        )
                    except (TypeError, ValueError):
                        value = float(DEFAULT_CONFIG.get(key, 0.0))
                    scale.set_value(value)
                    label = control.get("option_values", {}).get(key)
                    if label is not None:
                        label.set_text(
                            self._format_option_value(key, value)
                        )
        finally:
            self._syncing_options = False

    def _on_option_changed(self, scale, key: str):
        if self._syncing_options:
            return
        try:
            value = float(scale.get_value())
        except (TypeError, ValueError):
            return
        self._apply_option(key, value)

    def _apply_option(self, key: str, value: float):
        if key == "opacity":
            value = min(1.0, max(0.30, float(value)))
            if abs(value - self.opacity) < 1e-6:
                return
            self.opacity = value
            self.config["opacity"] = value
            self._apply_style(force=True)
            self._sync_option_widgets()
            self._schedule_save_config()
            return
        definition = BUBBLE_OPTION_MAP.get(key)
        if definition is None:
            return
        lower, upper = definition[2], definition[3]
        value = min(upper, max(lower, float(value)))
        self.config[key] = value
        for field in self.fields.values():
            field.apply_settings()
            if self._bubbles_enabled():
                field.wake()
        self.sync_animation_timer()
        self._sync_option_widgets()
        self._schedule_save_config()

    def _on_options_clicked(self, _button, key: str):
        control = self.controls.get(key)
        if control is None:
            return
        panel = control.get("options_window")
        if panel is None:
            panel = self._create_options_window(control)
            control["options_window"] = panel
        if panel.get_visible():
            self._clear_pending_delete(control)
            panel.hide()
        else:
            self._clear_pending_delete(control)
            self._sync_option_widgets()
            panel.show_all()
            self._refresh_presets_list(control)
            self._select_options_tab(
                control, control.get("active_tab", "widgets")
            )
        self._update_gear_state(control)

    def _on_options_close(self, _button, control):
        panel = control.get("options_window")
        if panel is not None:
            self._clear_pending_delete(control)
            panel.hide()
        self._update_gear_state(control)

    def _clear_pending_delete(self, control):
        if control.get("pending_delete") is None:
            return
        control["pending_delete"] = None
        self._refresh_presets_list(control)
        self._update_state_labels()

    def _on_options_tab_clicked(self, _button, control, tab_key: str):
        self._select_options_tab(control, tab_key)

    def _select_options_tab(self, control, tab_key: str):
        stack = control.get("tab_stack")
        if stack is None or tab_key not in control.get("tab_buttons", {}):
            return
        self._clear_pending_delete(control)
        control["active_tab"] = tab_key
        stack.set_visible_child_name(tab_key)
        self._update_options_tab_buttons(control)
        window = control.get("options_window")
        if window is not None:
            window.queue_resize()

    def _update_options_tab_buttons(self, control):
        active = control.get("active_tab", "widgets")
        for key, button in control.get("tab_buttons", {}).items():
            context = button.get_style_context()
            if key == active:
                context.add_class("active")
            else:
                context.remove_class("active")

    def _update_gear_state(self, control):
        gear = control.get("gear")
        if gear is None:
            return
        panel = control.get("options_window")
        active = panel is not None and panel.get_visible()
        context = gear.get_style_context()
        if active:
            context.add_class("active")
        else:
            context.remove_class("active")

    def _schedule_save_config(self):
        if self.config_save_timer_id is not None:
            try:
                GLib.source_remove(self.config_save_timer_id)
            except Exception:
                pass
        self.config_save_timer_id = GLib.timeout_add(
            400, self._flush_config_save
        )

    def _flush_config_save(self):
        self.config_save_timer_id = None
        save_config(self.config)
        return False

    def _save_config_now(self):
        if self.config_save_timer_id is not None:
            try:
                GLib.source_remove(self.config_save_timer_id)
            except Exception:
                pass
            self.config_save_timer_id = None
        save_config(self.config)

    def set_currency_range(self, range_key: str):
        if range_key not in CURRENCY_RANGES:
            return
        self.currency_range = range_key
        for record in self.records.values():
            card = record["currency"]
            card.set_range(range_key)
            card.update(self.currency.ranges.get(range_key))

    def _on_weather(self, entries: list[dict]):
        for record in self.records.values():
            record["weather"].update(entries)

    def _on_currency(self, ranges: dict):
        for record in self.records.values():
            card = record["currency"]
            card.update(ranges.get(self.currency_range))

    def _on_deepseek(self, data: dict):
        for record in self.records.values():
            record["deepseek"].update(data)

    def _on_disk(self, data: dict):
        for record in self.records.values():
            record["disk"].update(data)

    def _on_battery(self, data: dict):
        for record in self.records.values():
            card = record.get("battery")
            if card is not None:
                card.update(data)

    def _on_youtube(self, data: dict):
        for record in self.records.values():
            card = record.get("youtube")
            if card is not None:
                card.update(data)

    def _on_battery_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("battery"):
            return True
        self.battery.sample()
        return True

    def _on_status_timer(self):
        if not self.any_desktop_visible or not (
            self._widget_visible("status")
            or self._widget_visible("calendar")
        ):
            return True
        self._refresh_status()
        return True

    def _on_weather_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("weather"):
            return True
        self.weather.request_fetch()
        return True

    def _on_currency_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("currency"):
            return True
        self.currency.request_fetch()
        return True

    def _on_deepseek_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("deepseek"):
            return True
        self.deepseek.request_fetch()
        return True

    def _on_disk_mount_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("disk"):
            return True
        try:
            self.disk.refresh_mounts()
            for record in self.records.values():
                record["disk"].update(self.disk.data)
        except Exception:
            LOGGER.exception("Disk usage update failed")
        return True

    def _on_disk_scan_timer(self):
        if not self.any_desktop_visible or not self._widget_visible("disk"):
            return True
        self.disk.request_scan()
        return True

    def _on_animation_tick(self):
        now = time.monotonic()
        elapsed = now - self.last_animation_time
        self.last_animation_time = now
        if elapsed > 0.1:
            elapsed = 0.016
        for field in list(self.fields.values()):
            if not field.needs_animation():
                continue
            try:
                field.tick(elapsed)
            except Exception:
                LOGGER.exception("Bubble physics update failed")
        if not self._needs_animation():
            self.animation_timer_id = None
            self.last_animation_time = time.monotonic()
            return False
        return True

    def _apply_style(self, force: bool = False):
        try:
            mtime = THEME_COLORS_PATH.stat().st_mtime_ns
        except OSError:
            mtime = None
        if not force and mtime == self.theme_mtime:
            return
        self.theme_mtime = mtime
        colors = load_theme_colors()
        self.colors = colors
        stylesheet = build_css(colors, self.opacity)
        try:
            self.css_provider.load_from_data(stylesheet.encode("utf-8"))
        except Exception:
            LOGGER.exception("Could not apply widget stylesheet")
        for record in getattr(self, "records", {}).values():
            currency = record.get("currency")
            if currency is not None:
                currency.chart.queue_draw()
            disk = record.get("disk")
            if disk is not None:
                disk.pie_chart.queue_draw()
            battery = record.get("battery")
            if battery is not None:
                battery.chart.queue_draw()


def main() -> int:
    lock_file = open(LOCK_PATH, "a+")
    try:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return 0
    lock_file.seek(0)
    lock_file.truncate()
    lock_file.write(str(os.getpid()))
    lock_file.flush()

    try:
        GLib.set_prgname("omarchy-desktop-widgets")
        GLib.set_application_name("Omarchy Desktop Widgets")
    except Exception:
        pass

    config = load_config()
    try:
        app = WidgetsApp(config)
    except Exception:
        LOGGER.exception("Could not start desktop widgets")
        print("Could not start desktop widgets; see widgets.log", file=sys.stderr)
        return 1

    LOGGER.info("Desktop widgets started (pid %s, opacity %.2f)", os.getpid(), app.opacity)
    Gtk.main()
    LOGGER.info("Desktop widgets stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
